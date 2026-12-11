"""BigQuery source tests (S3-20..22). Fake client only: no network, google-cloud-bigquery not needed."""
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from src import config, domains
from src.bigquery_source import BigQuerySource, BudgetError, build_sql, parse_query
from src.store import Store
from src.types import Span

pytestmark = pytest.mark.stage3
DOMS = ["nytimes.com", "bbc.co.uk", "lemonde.fr", "unknown-outlet.example"]


class FakeJob:
    def __init__(self, rows, est, billed):
        self._rows, self.total_bytes_processed, self.total_bytes_billed = rows, est, billed

    def result(self):
        return self._rows


class FakeBQ:
    """Scripted client: rows derived from the SQL's date range; records every call."""
    def __init__(self, est=1_000_000, billed=None):
        self.calls, self.est, self.billed = [], est, est if billed is None else billed

    def query(self, sql, job_config):
        self.calls.append((sql, job_config))
        if job_config.get("dry_run"):
            return FakeJob([], self.est, 0)
        a, b = (date.fromisoformat(x) for x in re.findall(r"TIMESTAMP\('([\d-]+)'\)", sql))
        match = "@pat" in sql
        rows = []
        for i in range((b - a).days):
            d = a + timedelta(days=i)
            for k, dom in enumerate(DOMS):
                for h in ((3, 15) if "HOUR)" in sql else (0,)):
                    n = 1 + (d.toordinal() * (k + 3) + h) % 5
                    rows.append({"bucket": datetime(d.year, d.month, d.day, h, tzinfo=timezone.utc), "domain": dom,
                                 "n": n if match else n + 10})
        return FakeJob(rows, self.est, self.billed)

    def real(self):
        return [c for c in self.calls if not c[1]["dry_run"]]


def make(client=None, **kw):
    kw.setdefault("usage_path", os.path.join(tempfile.mkdtemp(), "u.json"))
    return BigQuerySource(client or FakeBQ(), **kw)


S = Span(date(2024, 1, 1), date(2024, 1, 5))


def test_parser():
    assert parse_query("theme:ECON_INFLATION") == ("V2Themes", "%ECON_INFLATION,%")
    assert parse_query("url:Ukraine") == parse_query("ukraine") == parse_query("UKRAINE")
    assert parse_query("ukraine")[0] == "DocumentIdentifier" and "ukraine" in parse_query("ukraine")[1]
    assert "50" in parse_query("url:50%_off")[1] and "%" not in parse_query("url:50%_off")[1]  # punctuation never reaches the pattern
    for bad in ["theme:econ_x", "theme:A'; DROP", "theme:", "url:", ""]:
        with pytest.raises(ValueError):
            parse_query(bad)


def test_golden_sql():
    a = build_sql("match", Span(date(2024, 1, 1), date(2024, 1, 2)), "V2Themes")
    assert a == ("SELECT TIMESTAMP_TRUNC(_PARTITIONTIME, DAY) AS bucket, "
                 "SourceCommonName AS domain, COUNT(*) AS n\n"
                 "FROM `gdelt-bq.gdeltv2.gkg_partitioned`\n"
                 "WHERE _PARTITIONTIME >= TIMESTAMP('2024-01-01') AND _PARTITIONTIME < TIMESTAMP('2024-01-03') "
                 "AND V2Themes LIKE @pat\nGROUP BY bucket, domain")
    h = build_sql("match", Span(date(2024, 1, 1), date(2024, 1, 2)), "V2Themes", hourly=True)
    assert "CAST(DATE AS STRING)" in h and "HOUR) AS bucket" in h and "DATE" not in a.replace("_PARTITIONTIME", "")
    b = build_sql("total", Span(date(2024, 1, 1), date(2024, 1, 2)))
    assert "@pat" not in b and "V2Themes" not in b and "DocumentIdentifier" not in b and "_PARTITIONTIME >=" in b
    assert "REGEXP_CONTAINS(LOWER(DocumentIdentifier), @pat)" in build_sql("match", S, "DocumentIdentifier")
    with pytest.raises(ValueError):
        build_sql("total", None)


def test_user_text_never_in_sql():
    c = FakeBQ()
    make(c).fetch_all("url:evil'; DROP TABLE x--", S)
    sql, cfg = c.real()[0]
    assert "evil" not in sql and "DROP" not in sql
    assert cfg["params"] == [("pat", "STRING", parse_query("url:evil'; DROP TABLE x--")[1])] and "'" not in cfg["params"][0][2]


def test_budget_guard_refuses_before_running():
    c = FakeBQ(est=50 * 10**9)
    with pytest.raises(BudgetError):
        make(c).fetch_all("ukraine", S)
    assert c.real() == [] and len(c.calls) == 1 and c.calls[0][1]["dry_run"] and c.calls[0][1]["use_query_cache"] is False


def test_monthly_budget_accumulates_and_max_billed_set(tmp_path):
    u = str(tmp_path / "u.json")
    c = FakeBQ(est=100 * 10**6, billed=120 * 10**6)
    s = BigQuerySource(c, usage_path=u, monthly_budget_bytes=400 * 10**6)
    s.fetch_all("a", S)  # match + totals = 2 queries
    used = list(json.load(open(u)).values())[0]
    assert used == 240 * 10**6
    assert all(cfg["maximum_bytes_billed"] == 20 * 10**9 or cfg["maximum_bytes_billed"] <= 400 * 10**6 for _, cfg in c.real())
    assert c.real()[0][1]["maximum_bytes_billed"] == 400 * 10**6  # min(per-query cap, remaining monthly)
    with pytest.raises(BudgetError, match="monthly"):
        BigQuerySource(c, usage_path=u, monthly_budget_bytes=400 * 10**6).fetch_all("b", S)  # 240+100 ok, then 360+100 > 400
    assert len(c.real()) == 3  # second source's match ran, its totals were refused? totals cached? no: new store -> refused


def test_totals_delta_caching():
    c = FakeBQ()
    s = make(c)
    s.fetch_all("a", S)
    s.fetch_all("b", Span(S.start, S.end + timedelta(days=3)))  # extends: only missing days of totals
    tot = [sql for sql, cfg in c.real() if "@pat" not in sql]
    assert len(tot) == 2
    assert "TIMESTAMP('2024-01-04')" in tot[1] and "TIMESTAMP('2024-01-09')" in tot[1]  # 1-day overlap, not from 01-01
    s.fetch_all("c", S)  # fully covered -> no new totals query
    assert len([1 for sql, _ in c.real() if "@pat" not in sql]) == 2


def test_bulk_memo_one_query_pair():
    c = FakeBQ()
    s = make(c)
    cs = s.discover("ukraine", S)
    for x in cs:
        s.series("ukraine", x.code, S)
    s.series("ukraine", cs[0].code, Span(date(2024, 1, 2), date(2024, 1, 3)))  # sub-span served from memo
    assert len(c.real()) == 2
    assert {x.code for x in cs} == {"US", "GB", "FR"}
    assert s.last_unmapped == {"unknown-outlet.example": sum(1 + (d.toordinal() * 6 + h) % 5 for h in (0,) for d in
                                                              (S.start + timedelta(i) for i in range(5)))}
    assert 0 < s.unmapped_share < 1


def test_hourly_same_query_pair_and_daily_is_sum_of_hours():
    c = FakeBQ()
    s = make(c)
    hr, day = s.fetch_all_hourly("ukraine", S), s.fetch_all("ukraine", S)
    assert len(c.real()) == 2 and len(c.calls) == 4  # one dry run + one scan per query, shared by both resolutions
    assert "GROUP BY bucket, domain" in c.real()[0][0] and "CAST(DATE AS STRING)" in c.real()[0][0]
    for cc, h in hr.items():
        assert len(h) == 5 * 24 and (h["total"] >= h["count"]).all() and h["date"].is_monotonic_increasing
        d = h.set_index("date").resample("D").sum().reset_index()
        assert d["count"].tolist() == day[cc]["count"].tolist() and d["total"].tolist() == day[cc]["total"].tolist()
    sub = s.fetch_all_hourly("ukraine", Span(date(2024, 1, 2), date(2024, 1, 2)))["US"]
    assert len(sub) == 24 and len(c.real()) == 2


def test_series_values():
    s = make()
    df = s.series("ukraine", "US", S)
    assert len(df) == 5 and (df["total"] >= df["count"]).all() and (df["total"] > 0).all()


def test_shared_store_totals_persist():
    st, c = Store(), FakeBQ()
    make(c, store=st).fetch_all("a", S)
    make(c, store=st).fetch_all("b", S)
    assert len([1 for sql, _ in c.real() if "@pat" not in sql]) == 1


def test_domain_mapping_s3_22():
    assert domains.country_of("bbc.co.uk") == "GB" and domains.country_of("www.nytimes.com") == "US"
    assert domains.country_of("edition.cnn.com") == "US" and domains.country_of("foo.uk") == "GB"
    assert domains.country_of("example.com") is None and domains.country_of("x.tv") is None
    top = (Path(__file__).parent / "fixtures" / "top_domains.txt").read_text().split()
    share, un = domains.coverage(top)
    assert share >= 0.9 and un  # unmapped are reported, not dropped
    agg, unm = domains.aggregate([(1, "nytimes.com", 3), (1, "blogspot.com", 2)])
    assert agg[("US", 1)] == 3 and unm["blogspot.com"] == 2


def test_lazy_import():
    import sys
    import src.bigquery_source  # noqa: F401
    assert "google.cloud.bigquery" not in sys.modules


def test_daily_default_reads_no_date_column_and_multiword_url():
    """Resolution control: default 'day' never reads the DATE column; hourly entry serves later daily calls free."""
    c = FakeBQ()
    s = make(c)
    s.fetch_all("Jensen Huang Scandal", S)
    assert all("CAST(DATE" not in q[0] for q in c.real()) and len(c.real()) == 2
    assert c.real()[0][1]["params"] == [("pat", "STRING", parse_query("Jensen Huang Scandal")[1])]
    c2 = FakeBQ()
    s2 = make(c2)
    s2.fetch_all_hourly("x", S)
    n = len(c2.real())
    s2.fetch_all("x", S)  # daily from hourly memo: zero new queries
    assert len(c2.real()) == n
    c3 = FakeBQ()
    make(c3).estimate("x", S, resolution="hour")
    assert "CAST(DATE" in c3.calls[0][0] and not c3.real()
    with pytest.raises(ValueError):
        BigQuerySource(FakeBQ(), resolution="minute")


def test_search_precision():
    """Whole words, loose phrase (<=3 words between), quoted exact phrase, OR. Same column read as before."""
    import re
    def hit(q, url):
        return bool(re.search(parse_query(q)[1], url.lower()))
    for q, url, want in [
        ("apple", "x.com/pineapple-recipes", False), ("apple", "x.com/apple-launches-phone", True),
        ("ai", "x.com/he-said-so", False), ("ai", "x.com/ai-chips-rally", True),
        ("nvidia", "x.com/nvidias-earnings", True), ("nvidia", "x.com/invidia", False),
        ("blue wave", "x.com/democrats-blue-wave-2026", True), ("blue wave", "bluesky.com/tidal-wave", False),
        ('"blue wave"', "x.com/blue-origin-launch-wave", False), ('"blue wave"', "x.com/the-blue-wave-arrives", True),
        ("jensen huang scandal", "x.com/jensen-huang-faces-scandal", True),
        ('"blue wave" OR "democratic surge"', "x.com/a-democratic-surge", True),
    ]:
        assert hit(q, url) is want, (q, url)
    with pytest.raises(ValueError):
        parse_query('"" OR !!')


def test_describe_query():
    """describe_query mirrors parse_query's tokenizer and never raises."""
    from src.bigquery_source import describe_query as dq
    assert dq("nvidia")["mode"] == "words" and dq("nvidia")["alternatives"] == ["nvidia"]
    d = dq("Blue  wave!")
    assert d["mode"] == "words" and d["alternatives"] == ["blue wave"] and "quotes" in d["hint"]
    assert dq('"blue wave"')["mode"] == "phrase"
    d = dq('"blue wave" OR democratic surge')
    assert d["mode"] == "any" and d["alternatives"] == ["blue wave", "democratic surge"]
    assert dq("theme:ECON_INFLATION")["mode"] == "theme" and dq("theme:bad name")["valid"] is False
    assert dq("")["valid"] is False and dq('"" OR !!')["valid"] is False
    for q in ("nvidia", "a OR b", '"x y"', "url:foo-bar"):  # valid here iff parse_query accepts it
        assert dq(q)["valid"] is True and parse_query(q)


def test_samples_sql_same_column_only():
    """ARRAY_AGG(DocumentIdentifier) only for regex matches (column already read); theme queries and totals unchanged."""
    sp = Span(date(2026, 1, 1), date(2026, 1, 2))
    assert "ARRAY_AGG(DocumentIdentifier LIMIT 3)" in build_sql("match", sp, "DocumentIdentifier", True, samples=True)
    assert "ARRAY_AGG" not in build_sql("match", sp, "V2Themes", True, samples=True)
    assert "ARRAY_AGG" not in build_sql("match", sp, "DocumentIdentifier", True)
    assert "ARRAY_AGG" not in build_sql("total", sp, None, True, samples=True)
