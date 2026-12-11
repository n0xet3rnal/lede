"""Backend for the Lede UI: match samples (free), network event, /suggest, /estimate month fields. No network."""
import os
import tempfile
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src import story_jobs
from src.server import create_app, plain_theme
from src.store import Store, query_key
from src.story_data import StoryBQ
from src.types import Span
from tests.bq_mock import DOMS, StoryFake
from tests.test_story_jobs import SPAN, FakeStory, prices

pytestmark = pytest.mark.stage3
TODAY = date(2025, 1, 1)
A = Span(date(2024, 1, 1), date(2024, 1, 5))


def make(client=None, store=None):
    return StoryBQ(client or StoryFake(), store or Store(":memory:"), today=TODAY,
                   usage_path=os.path.join(tempfile.mkdtemp(), "u.json"))


def test_match_samples_free_and_capped():
    """Regex queries keep <=3 sample urls per (day, domain) at the same dry-run bytes; theme queries keep none."""
    c = StoryFake()
    s = make(c)
    assert s.estimate_story("blue wave", A)["match_bytes"] == 5e6
    s.fetch_story("blue wave", A)
    assert "ARRAY_AGG(DocumentIdentifier LIMIT 3)" in c.real()[0][0]
    rows = s.store.get_match_samples(query_key("blue wave", kind="story"), A)
    per = {}
    for r in rows:
        per.setdefault((r["ts"][:10], r["domain"]), []).append(r["url"])
    assert rows and max(len(v) for v in per.values()) == 3 and {r["domain"] for r in rows} == set(DOMS)
    s2 = make(StoryFake())
    s2.fetch_story("theme:ECON_INFLATION", A)
    assert s2.store.get_match_samples(query_key("theme:ECON_INFLATION", kind="story"), A) == []


def test_sample_domain_cap():
    st = Store(":memory:")
    st.put_match_samples("q", [("2026-01-01T03:00:00", f"d{i}.com", f"https://d{i}.com/x") for i in range(60)])
    assert len(st.get_match_samples("q", Span(date(2026, 1, 1), date(2026, 1, 1)))) == 40


def test_story_emits_network_and_matches():
    """network event is bounded and well-formed; matches event has <=12 plain url samples from the real source's store."""
    st, src = Store(), FakeStory()
    src.store = Store()
    src.store.put_match_samples(query_key("nvidia", kind="story"),
                                [("2026-10-21T07:00:00", f"site{i}.com", f"https://site{i}.com/nvidia-news") for i in range(20)])
    jid, _ = story_jobs.new_story(st, "nvidia", SPAN, "NVDA")
    story_jobs.run_story(src, st, jid, "nvidia", SPAN, "NVDA", prices_fn=prices)
    by = {e["type"]: e["payload"] for e in st.events_since(jid, 0)}
    n = by["network"]
    assert 3 <= len(n["nodes"]) <= 30 and 12 <= n["hours"] <= 72 and all(len(x["hourly"]) == n["hours"] for x in n["nodes"])
    ids = {x["id"] for x in n["nodes"]}
    assert all(e["a"] in ids and e["b"] in ids and e["lag_hours"] > 0 and 0 < e["weight"] <= 1 for e in n["edges"])
    assert n["timing_note"].startswith("Order is as seen")
    m = by["matches"]["samples"]
    assert 0 < len(m) <= 12 and all(set(x) == {"domain", "url", "ts"} for x in m)


def test_story_without_samples_has_no_matches_event():
    st = Store()
    jid, _ = story_jobs.new_story(st, "nvidia", SPAN)
    story_jobs.run_story(FakeStory(), st, jid, "nvidia", SPAN)
    assert "matches" not in {e["type"] for e in st.events_since(jid, 0)}


def test_suggest_and_estimate():
    st = Store()
    st.put_theme_day(pd.DataFrame({"day": pd.to_datetime(["2026-12-01"] * 2, utc=True),
                                   "theme": ["ECON_INFLATION", "WB_698_TRADE"], "n": [900, 100]}))
    c = TestClient(create_app(st, FakeStory(), background=False))
    r = c.get("/suggest", params={"q": "inflation"}).json()
    assert r["v"] == 1 and r["parsed"]["mode"] == "words" and r["parsed"]["hint"]
    assert r["themes"] == [{"theme": "ECON_INFLATION", "label": "Economic inflation", "n": 900}]
    r = c.get("/suggest", params={"q": '"blue wave" OR red'}).json()
    assert r["parsed"]["mode"] == "any" and r["parsed"]["alternatives"] == ["blue wave", "red"]
    assert c.get("/suggest", params={"q": "theme:ECON_INFLATION"}).json()["parsed"]["mode"] == "theme"
    empty = c.get("/suggest", params={"q": ""}).json()
    assert empty["themes"] == [] and empty["parsed"]["alternatives"] == []
    e = c.get("/estimate", params={"query": "x", "start": "2026-10-01", "end": "2026-11-29"}).json()
    assert e["total_bytes"] and e["month_budget_bytes"] > e["month_used_bytes"]
    assert plain_theme("WB_696_PUBLIC_SECTOR") == "Public sector" and plain_theme("ECON_INFLATION") == "Economic inflation"


def test_responses_are_gzipped():
    c = TestClient(create_app(Store(), FakeStory()))
    r = c.get("/openapi.json", headers={"accept-encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and r.json()["info"]["title"] == "Lede"
