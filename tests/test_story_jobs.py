"""Story pipeline integration on a planted synthetic story (no BigQuery, no network). IDs SJ-xx."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import story_jobs
from src.demo_source import LEADERS, ONSET, ConfirmRequired, FakeStory  # noqa: F401
from src.market_data import MarketUnavailable
from src.server import create_app
from src.store import Store
from src.types import SourceError, Span

pytestmark = pytest.mark.stage3
SPAN = Span(date(2026, 10, 1), date(2026, 11, 29))  # 60 days
SAMPLE = {e["type"]: e["payload"] for e in json.load(open("tests/fixtures/sample_story.json"))}


def prices(ticker, start, end):
    d = pd.bdate_range(start, end)
    rng = np.random.default_rng(5)
    vol = rng.normal(4e7, 2e6, len(d))
    vol[(d > ONSET.normalize()) & (d <= ONSET.normalize() + pd.Timedelta(days=4))] *= 2
    return pd.DataFrame({"date": d, "close": 100 + np.cumsum(rng.normal(0, 1, len(d))), "volume": vol.astype(int)})


@pytest.fixture(scope="module")
def run():
    st, src = Store(), FakeStory()
    jid, _ = story_jobs.new_story(st, "nvidia", SPAN, "NVDA")
    story_jobs.run_story(src, st, jid, "nvidia", SPAN, "NVDA", prices_fn=prices)
    ev = st.events_since(jid, 0)
    return st, src, jid, ev, {e["type"]: e["payload"] for e in ev}


def test_sj01_events_complete_and_ordered(run):
    """SJ-01: contract events present, seq gapless, done last with status done."""
    _, _, _, ev, by = run
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    for t in ("story_meta", "curve", "lifecycle", "sources", "market", "budget", "done"):
        assert t in by, t
    assert ev[-1]["type"] == "done" and by["done"]["status"] == "done"


def test_sj02_payload_keys_match_contract(run):
    """SJ-02: every contract key from tests/fixtures/sample_story.json is present in our payloads."""
    by = run[4]
    for t, sample in SAMPLE.items():
        if t in by:
            assert set(sample) <= set(by[t]), (t, set(sample) - set(by[t]))
    assert set(SAMPLE["market"]["stats"]) <= set(by["market"]["stats"])


def test_sj03_lifecycle_finds_planted_story(run):
    """SJ-03: onset within +-1 day of planted, kind story, plain summary."""
    lc = run[4]["lifecycle"]
    assert lc["kind"] == "story" and lc["onset"] is not None
    assert abs((pd.Timestamp(lc["onset"]) - ONSET.normalize()).days) <= 1
    assert lc["summary"] and lc["peak"]


def test_sj04_leaders_found(run):
    """SJ-04: planted leader domains rank at the top of the first movers."""
    src = run[4]["sources"]
    assert src["timing_basis"] == "gdelt_observed" and src["timing_note"]
    top = [b["domain"] for b in src["breakers"][:5]]
    assert len(set(top) & set(LEADERS)) >= 2, top


def test_sj05_market_underpowered_descriptive(run):
    """SJ-05: one surge -> status ok, underpowered, null p-values (never a fake significance)."""
    mk = run[4]["market"]
    assert mk["status"] == "ok" and mk["stats"]["underpowered"] is True and mk["stats"]["p_abn_volume"] is None


def test_sj06_market_paths():
    """SJ-06: no ticker -> no_ticker; fetch failure -> unavailable and the story still completes."""
    for ticker, fn, want in ((None, None, "no_ticker"), ("NVDA", lambda *a: (_ for _ in ()).throw(MarketUnavailable("x")), "unavailable")):
        st = Store()
        jid, _ = story_jobs.new_story(st, "nvidia", SPAN, ticker)
        story_jobs.run_story(FakeStory(), st, jid, "nvidia", SPAN, ticker, prices_fn=fn)
        by = {e["type"]: e["payload"] for e in st.events_since(jid, 0)}
        assert by["market"]["status"] == want and by["done"]["status"] == "done"


def test_sj07_repeat_is_free(run):
    """SJ-07: identical story returns the finished job with zero source calls."""
    st, src, jid, _, _ = run
    n = len(src.calls)
    assert story_jobs.new_story(st, "NVIDIA ", SPAN, "NVDA") == (jid, True)
    assert len(src.calls) == n


def test_sj08_budget_event(run):
    """SJ-08: budget event reports estimate and billed delta."""
    b = run[4]["budget"]
    assert b["estimate_bytes"] == 600_000_000 and b["billed_bytes"] == 500_000_000 and b["month_budget_bytes"] > b["month_used_bytes"]


def test_sj09_confirm_required_surfaces_error():
    """SJ-09: over-threshold story without confirmation fails loudly, no data, status failed."""
    st = Store()
    jid, _ = story_jobs.new_story(st, "theme:ECON_INFLATION", SPAN)
    story_jobs.run_story(FakeStory(needs_confirm=True), st, jid, "theme:ECON_INFLATION", SPAN)
    ev = st.events_since(jid, 0)
    assert [e["type"] for e in ev][-2:] == ["error", "done"] and ev[-1]["payload"]["status"] == "failed"
    assert st.get_job(jid)["status"] == "failed" and not any(e["type"] == "curve" for e in ev)


def test_sj10_server_endpoints():
    """SJ-10: /estimate, 409 gate when confirm needed, /stories happy path, /themes."""
    st = Store()
    st.put_theme_day(pd.DataFrame({"day": pd.to_datetime(["2026-12-01"] * 2), "theme": ["ECON_INFLATION", "WB_698_TRADE"], "n": [900, 100]})) \
        if hasattr(st, "put_theme_day") else None
    c = TestClient(create_app(None, st, background=False, story=FakeStory(needs_confirm=True)))
    body = {"query": "x", "span": {"start": "2026-10-01", "end": "2026-11-29"}}
    assert c.get("/estimate", params={"query": "x", "start": "2026-10-01", "end": "2026-11-29"}).json()["needs_confirm"] is True
    r = c.post("/stories", json=body)
    assert r.status_code == 409 and r.json()["detail"]["needs_confirm"] is True
    ok = TestClient(create_app(None, st, background=False, story=FakeStory()))
    jid = ok.post("/stories", json={**body, "query": "y"}).json()["job_id"]
    types = [e["type"] for e in ok.get(f"/jobs/{jid}/events?since=0").json()["events"]]
    assert types[-1] == "done" and "lifecycle" in types
    assert ok.get("/themes", params={"q": "inflation"}).status_code == 200
