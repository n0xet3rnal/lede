"""Story data layer tests (DL-01..). Mock client only: no network."""
import os
import re
import tempfile
from datetime import date

import pytest

from src import config
from src.bigquery_source import BudgetError
from src.store import Store
from src.story_data import ConfirmRequired, StoryBQ, daytotal_sql, theme_sql, totals_sql
from src.types import SourceError, Span
from tests.bq_mock import StoryFake

pytestmark = pytest.mark.stage3
TODAY = date(2025, 1, 1)
A = Span(date(2024, 1, 1), date(2024, 1, 5))
A2 = Span(date(2024, 1, 1), date(2024, 1, 8))
Q = "theme:ECON_INFLATION"


def make(client=None, store=None, **kw):
    kw.setdefault("usage_path", os.path.join(tempfile.mkdtemp(), "u.json"))
    return StoryBQ(client or StoryFake(), store or Store(":memory:"), today=TODAY, **kw)


def test_dl01_delta_caching():
    """DL-01: identical call = zero queries; extended span queries only new days; rows equal a single full-span fetch."""
    c = StoryFake()
    s = make(c)
    d1, t1 = s.fetch_story(Q, A)
    n = len(c.calls)
    assert len(c.real()) == 2
    d1b, t1b = s.fetch_story(Q, A)
    assert len(c.calls) == n and d1b.equals(d1) and t1b.equals(t1)  # not even dry runs
    d2, t2 = s.fetch_story(Q, A2)
    new = [x for x in c.real()[2:]]
    assert len(new) == 2 and all("TIMESTAMP('2024-01-06')" in x[0] and "TIMESTAMP('2024-01-09')" in x[0] for x in new)
    full = make(StoryFake())
    d3, t3 = full.fetch_story(Q, A2)
    assert d2.equals(d3) and t2.equals(t3) and len(d2) == 8 * 4 * 2 and len(t2) == 8 * 24


def test_dl02_estimate_counts_only_new_days():
    """DL-02: estimate covers only uncached days; 0 and no calls when cached."""
    c = StoryFake(per_day=1_000_000)
    s = make(c)
    e = s.estimate_story(Q, A)
    assert (e["match_bytes"], e["totals_bytes"], e["new_days"], e["cached_days"]) == (5e6, 5e6, 5, 0)
    s.fetch_story(Q, A)
    k = len(c.calls)
    e = s.estimate_story(Q, A)
    assert e["total_bytes"] == 0 and e["cached_days"] == 5 and len(c.calls) == k
    e = s.estimate_story(Q, A2)
    assert (e["match_bytes"], e["new_days"], e["cached_days"]) == (3e6, 3, 5)
    # totals are shared across queries: a different query only pays for its match
    assert s.estimate_story("url:other", A)["totals_bytes"] == 0


def test_dl03_confirm_gating():
    """DL-03: over BQ_CONFIRM_BYTES needs confirm_bytes >= estimate; nothing real runs when refused."""
    c = StoryFake(per_day=config.BQ_CONFIRM_BYTES)  # 2 queries * 5 days >> threshold, but < per-query cap? raise cap
    s = make(c, max_query_bytes=10**12, monthly_budget_bytes=10**13)
    assert s.estimate_story(Q, A)["needs_confirm"]
    with pytest.raises(ConfirmRequired) as ei:
        s.fetch_story(Q, A)
    assert isinstance(ei.value, SourceError) and not c.real()
    with pytest.raises(ConfirmRequired):
        s.fetch_story(Q, A, confirm_bytes=1)
    s.fetch_story(Q, A, confirm_bytes=s.estimate_story(Q, A)["total_bytes"])
    assert len(c.real()) == 2


def test_dl04_budget_accumulates_and_guard():
    """DL-04: usage accumulates in the usage file; monthly refusal and per-query cap still block."""
    c = StoryFake(per_day=100)
    s = make(c, monthly_budget_bytes=1400)
    s.fetch_story(Q, A)  # 500 + 500
    assert s.budget_status() == {"month_used_bytes": 1000, "month_budget_bytes": 1400}
    with pytest.raises(BudgetError, match="monthly"):
        s.fetch_story(Q, A2)  # 300 match ok (1300) then totals 300 > 1400
    n = len(c.real())
    capped = make(StoryFake(per_day=100), max_query_bytes=50)
    with pytest.raises(BudgetError, match="cap"):
        capped.fetch_story(Q, A)
    assert not capped.client.real() and n == 3


def test_dl05_totals_sql_golden():
    """DL-05: totals SQL reads nothing but DATE (+ _PARTITIONTIME)."""
    sql = totals_sql(Span(date(2024, 1, 1), date(2024, 1, 2)))
    assert sql == ("SELECT TIMESTAMP_TRUNC(PARSE_TIMESTAMP('%Y%m%d%H%M%S', CAST(DATE AS STRING)), HOUR) AS bucket, COUNT(*) AS n\n"
                   "FROM `gdelt-bq.gdeltv2.gkg_partitioned`\n"
                   "WHERE _PARTITIONTIME >= TIMESTAMP('2024-01-01') AND _PARTITIONTIME < TIMESTAMP('2024-01-03')\nGROUP BY bucket")
    idents = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", sql)) - {"SELECT", "TIMESTAMP_TRUNC", "PARSE_TIMESTAMP", "CAST", "AS", "STRING",
                                                                    "HOUR", "bucket", "COUNT", "n", "FROM", "WHERE", "AND", "TIMESTAMP",
                                                                    "GROUP", "BY", "gdelt", "bq", "gdeltv2", "gkg_partitioned", "Y", "m", "d", "H", "M", "S"}
    assert idents == {"DATE", "_PARTITIONTIME"}
    assert "_PARTITIONTIME" in daytotal_sql(A) and not {"V2Themes", "DATE", "SourceCommonName"} & set(re.findall(r"\w+", daytotal_sql(A)))


def test_dl06_theme_rollup_incremental_and_local_curve():
    """DL-06: rollup fetches only new days; theme_curve and search_themes make zero BigQuery calls; ranking by total n."""
    c = StoryFake()
    s = make(c)
    sp1, sp2 = Span(date(2024, 3, 1), date(2024, 3, 10)), Span(date(2024, 3, 1), date(2024, 3, 12))
    assert s.theme_curve("ECON_INFLATION", sp1) is None
    assert s.fetch_theme_rollup(sp1) == 10 and len(c.real()) == 2
    k = len(c.calls)
    cv = s.theme_curve("ECON_INFLATION", sp1)
    assert list(cv.columns) == ["date", "count", "total"] and len(cv) == 10 and (cv["total"] > 0).all() and cv["count"].ge(0).all()
    assert len(c.calls) == k
    assert s.fetch_theme_rollup(sp1) == 0 and len(c.calls) == k
    assert s.fetch_theme_rollup(sp2) == 2 and "TIMESTAMP('2024-03-11')" in c.real()[-1][0]
    assert s.theme_curve("ECON_INFLATION", sp2) is not None
    hits = s.store.search_themes("inflation")
    assert hits[0]["theme"] == "ECON_INFLATION" and hits[0]["label"] == "Econ Inflation"
    allt = s.store.search_themes("")  # sorted by total n desc
    assert [h["n"] for h in allt] == sorted((h["n"] for h in allt), reverse=True)
    assert s.store.search_themes("ECON infl")[0]["theme"] == "ECON_INFLATION" and s.store.search_themes("econ inflaton")[0]["theme"] == "ECON_INFLATION"
    assert "HAVING n >= 5" in theme_sql(sp1) and "SPLIT(V2Themes, ';')" in theme_sql(sp1)


def test_dl07_rollup_estimate_and_confirm():
    """DL-07: rollup estimate counts new days only, gated by confirm."""
    c = StoryFake(per_day=config.BQ_CONFIRM_BYTES // 10)
    s = make(c, max_query_bytes=10**12, monthly_budget_bytes=10**13)
    e = s.estimate_rollup()
    assert e["new_days"] == config.THEME_ROLLUP_DEFAULT_DAYS and e["needs_confirm"]
    with pytest.raises(ConfirmRequired):
        s.fetch_theme_rollup()
    assert not c.real()
    s.fetch_theme_rollup(confirm_bytes=e["total_bytes"])
    assert s.estimate_rollup()["total_bytes"] == 0


def test_dl08_store_roundtrip_idempotent(tmp_path):
    """DL-08: puts are idempotent, survive reopen, and coverage is day-granular (no last-day refetch)."""
    p = tmp_path / "s.db"
    c = StoryFake()
    s = make(c, Store(str(p)))
    d, t = s.fetch_story(Q, A)
    s.store.put_domain_hourly("x", d)
    s.store.put_domain_hourly("x", d)
    assert len(s.store.get_domain_hourly("x", A)) == len(d)
    s2 = make(StoryFake(), Store(str(p)))
    d2, t2 = s2.fetch_story(Q, A)
    assert not s2.client.calls and d2.equals(d) and t2.equals(t)
    assert s2.store.missing_days("__totals_hour__", "totals_hour", Span(date(2024, 1, 6), date(2024, 1, 7))) == (date(2024, 1, 6), date(2024, 1, 7))
    assert s2.store.missing_days("__totals_hour__", "totals_hour", A2) == (date(2024, 1, 6), date(2024, 1, 8))


def test_dl09_hourly_daily_consistency():
    """DL-09: daily sums derived from hourly rows equal the sum of the hourly counts, for matches and totals."""
    s = make()
    d, t = s.fetch_story(Q, A2)
    assert d["n"].sum() == d.groupby(d["ts"].dt.normalize())["n"].sum().sum()
    day = t.groupby(t["ts"].dt.normalize())["n"].sum()
    assert len(day) == 8 and day.sum() == t["n"].sum()
    assert (d.groupby(d["ts"].dt.normalize())["n"].sum() < day).all()  # matches never exceed day totals


def test_dl10_today_not_marked_covered():
    """DL-10: the still-filling current day is refetched next time (coverage capped at yesterday)."""
    c = StoryFake()
    s = make(c)
    sp = Span(date(2024, 12, 30), TODAY)
    s.fetch_story(Q, sp)
    assert s.estimate_story(Q, sp)["new_days"] == 1
    s.fetch_story(Q, sp)
    assert "TIMESTAMP('2025-01-01')" in c.real()[-1][0]


def test_dl06_repeat_estimates_share_one_dry_run():
    """Estimate, gate and pre-flight ask for the same dry run: only the first goes to Google."""
    c = StoryFake(per_day=1_000_000)
    s = make(c)
    s.estimate_story(Q, A)
    n = len(c.calls)
    s.estimate_story(Q, A)
    s.estimate_story(Q, A)
    assert len(c.calls) == n
    s.estimate_story(Q, A2)  # a different window is a different query
    assert len(c.calls) > n


def test_dl07_gap_between_cached_blocks_is_fetched():
    """Two separate cached blocks must not make the days between them look cached (they used to read as zero coverage)."""
    c = StoryFake(per_day=1_000_000)
    s = make(c)
    s.fetch_story(Q, Span(date(2024, 1, 1), date(2024, 1, 5)))
    s.fetch_story(Q, Span(date(2024, 1, 9), date(2024, 1, 12)))
    e = s.estimate_story(Q, Span(date(2024, 1, 1), date(2024, 1, 12)))
    assert e["new_days"] == 3 and e["cached_days"] == 9 and e["match_bytes"] == 3e6


def test_dl08_widening_both_sides_scans_only_new_days():
    """A cached middle is never re-scanned: each missing block is its own query."""
    c = StoryFake(per_day=1_000_000)
    s = make(c)
    s.fetch_story(Q, Span(date(2024, 1, 11), date(2024, 1, 20)))
    e = s.estimate_story(Q, Span(date(2024, 1, 1), date(2024, 1, 31)))
    assert (e["new_days"], e["cached_days"], e["match_bytes"]) == (21, 10, 21e6)
    s.fetch_story(Q, Span(date(2024, 1, 1), date(2024, 1, 31)))
    assert s.estimate_story(Q, Span(date(2024, 1, 1), date(2024, 1, 31)))["total_bytes"] == 0
