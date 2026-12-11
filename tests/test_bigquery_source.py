"""BigQuery source tests (S3-20..22). Fake client only: no network, google-cloud-bigquery not needed."""
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone

import pytest

from src import config
from src.bigquery_source import BigQuerySource, BudgetError, build_sql, parse_query
from src.types import Span

pytestmark = pytest.mark.stage3
DOMS = ["nytimes.com", "bbc.co.uk", "lemonde.fr", "unknown-outlet.example"]


class FakeJob:
    def __init__(self, rows, est, billed):
        self._rows, self.total_bytes_processed, self.total_bytes_billed = rows, est, billed

    def result(self, page_size=None):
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


def run(s, q):
    """One real (budget-guarded) match query for text q: the path every fetch goes through."""
    col, pat = parse_query(q)
    return s._run(build_sql("match", S, col), [("pat", "STRING", pat)])


def test_user_text_never_in_sql():
    c = FakeBQ()
    run(make(c), "url:evil'; DROP TABLE x--")
    sql, cfg = c.real()[0]
    assert "evil" not in sql and "DROP" not in sql
    assert cfg["params"] == [("pat", "STRING", parse_query("url:evil'; DROP TABLE x--")[1])] and "'" not in cfg["params"][0][2]


def test_budget_guard_refuses_before_running():
    c = FakeBQ(est=50 * 10**9)
    with pytest.raises(BudgetError):
        run(make(c), "ukraine")
    assert c.real() == [] and len(c.calls) == 1 and c.calls[0][1]["dry_run"] and c.calls[0][1]["use_query_cache"] is False


def test_monthly_budget_accumulates_and_max_billed_set(tmp_path):
    u = str(tmp_path / "u.json")
    c = FakeBQ(est=100 * 10**6, billed=120 * 10**6)
    mk = lambda: BigQuerySource(c, usage_path=u, monthly_budget_bytes=400 * 10**6)
    run(mk(), "a")
    assert list(json.load(open(u)).values())[0] == 120 * 10**6
    assert c.real()[0][1]["maximum_bytes_billed"] == 400 * 10**6  # min(per-query cap, remaining monthly)
    run(mk(), "b")  # 120 + 100 ok -> 240
    run(mk(), "c")  # 240 + 100 ok -> 360
    with pytest.raises(BudgetError, match="monthly"):
        run(mk(), "d")  # 360 + 100 > 400
    assert len(c.real()) == 3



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


def test_lazy_import():
    import sys
    import src.bigquery_source  # noqa: F401
    assert "google.cloud.bigquery" not in sys.modules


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

