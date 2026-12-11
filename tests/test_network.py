"""Story replay network (analysis.network + run_story wiring). IDs NT-xx."""
import json
import time
from datetime import date

import numpy as np
import pandas as pd
import pytest

from src import story_jobs
from src.analysis import network, sources
from src.store import Store
from src.types import Span
from tests.test_story_jobs import FakeStory

pytestmark = pytest.mark.stage3
SAMPLE = {e["type"]: e["payload"] for e in json.load(open("tests/fixtures/sample_story.json"))}["network"]
T0 = pd.Timestamp("2026-11-04")
LEADERS = ("lead1.com", "lead2.com", "lead3.com")


def planted(seed=1, n_follow=25):
    """Surge at T0 06:00 after 48h of sparse background (T0 = onset day); leaders surge at once, followers 6-8h later; same decaying shape."""
    rng = np.random.default_rng(seed)
    rows = []
    for k, d in enumerate(list(LEADERS) + [f"f{i}.com" for i in range(n_follow)]):
        off = 0 if d in LEADERS else 6 + k % 3
        for h in range(-48, 96):
            dt = h - off
            lam = 0.05 + (6 * np.exp(-max(dt, 0) / 20) if dt >= 0 else 0)
            if (n := rng.poisson(lam)):
                rows.append((T0 + pd.Timedelta(hours=54 + h), d, n))
    return pd.DataFrame(rows, columns=["ts", "domain", "n"])


def noise(seed, n_dom=20):
    """Simultaneous pure-noise domains: shared window, independent Poisson, no lead structure."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range(T0, periods=96, freq="h")
    return pd.DataFrame([(t, f"n{i}.com", int(c)) for i in range(n_dom) for t, c in zip(ts, rng.poisson(1.5, 96)) if c],
                        columns=["ts", "domain", "n"])


def test_nt01_leaders_first_with_edges():
    p = network.network_payload(planted(), T0)
    first = {n["id"]: n["first_hour"] for n in p["nodes"]}
    assert p["nodes"][0]["first_hour"] == 0 and p["nodes"][0]["score"] == 0
    assert {n["id"] for n in p["nodes"][:3]} == set(LEADERS), p["nodes"][:4]
    assert max(first[d] for d in LEADERS) < min(v for k, v in first.items() if k.startswith("f"))
    assert p["edges"], "no leader->follower edges"
    assert all(first[e["a"]] < first[e["b"]] and e["lag_hours"] > 0 and 0 <= e["weight"] <= 1 for e in p["edges"])
    assert sum(e["a"] in LEADERS for e in p["edges"]) >= 6  # leaders fill (nearly) all their 3 out-slots
    assert not p["low_confidence"]


def test_nt02_noise_false_edge_rate():
    """NT-02: simultaneous noise domains -> edges / pairs <= 5% over 20 seeds."""
    pairs = edges = 0
    for s in range(20):
        p = network.network_payload(noise(s), T0)
        k = len(p["nodes"])
        pairs += k * (k - 1) // 2
        edges += len(p["edges"])
    assert edges / pairs <= 0.05, (edges, pairs)


def test_nt03_contract_keys_and_limits():
    p = network.network_payload(planted(), T0, hours=72, max_nodes=10)
    assert set(SAMPLE) - {"v"} == set(p)
    assert set(SAMPLE["nodes"][0]) | {"role"} == set(p["nodes"][0]) and set(SAMPLE["window"]) == set(p["window"])
    assert p["timing_note"] == sources.TIMING_NOTE
    assert p["hours"] == 72 and all(len(n["hourly"]) == 72 for n in p["nodes"]) and len(p["nodes"]) <= 10
    full = network.network_payload(planted(n_follow=60), T0)
    assert len(full["nodes"]) <= 30 and len(full["edges"]) <= 40
    assert all(set(e) == set(SAMPLE["edges"][0]) for e in full["edges"])
    out = {}
    for e in full["edges"]:
        out[e["a"]] = out.get(e["a"], 0) + 1
    assert max(out.values(), default=0) <= 3


def test_nt04_deterministic():
    assert json.dumps(network.network_payload(planted(), T0)) == json.dumps(network.network_payload(planted(), T0))


def test_nt05_never_raises_and_fast():
    for bad in (None, pd.DataFrame(), pd.DataFrame({"ts": [], "domain": [], "n": []}), "x", 5):
        p = network.network_payload(bad, None)
        assert p["nodes"] == [] and p["low_confidence"] is True
    one = pd.DataFrame({"ts": [T0 + pd.Timedelta(hours=h) for h in range(5)], "domain": "a.com", "n": [3, 2, 1, 1, 1]})
    assert network.network_payload(one, T0)["low_confidence"] is True
    nan = planted().assign(n=lambda d: d["n"].astype(float))
    nan.loc[::7, "n"] = np.nan
    nan.loc[3, "ts"] = pd.NaT
    assert network.network_payload(nan, T0)["nodes"]
    assert network.network_payload(planted(), "garbage", hours="x")["hours"] == 72
    rng = np.random.default_rng(0)
    big = pd.DataFrame({"ts": T0 + pd.to_timedelta(rng.integers(0, 1000, 200_000), unit="h"),
                        "domain": [f"d{i}.com" for i in rng.integers(0, 5000, 200_000)], "n": rng.integers(1, 4, 200_000)})
    t = time.time()
    network.network_payload(big, T0)
    assert time.time() - t < 5


def test_nt06_tz_aware_equals_naive():
    d = planted()
    assert network.network_payload(d.assign(ts=d["ts"].dt.tz_localize("UTC")), T0) == network.network_payload(d, T0)


def test_nt07_nov4_shape_1000_domains():
    """Sparse 45-day baseline over 1,084 domains, then a sharp surge on Nov 4 led by a few."""
    rng = np.random.default_rng(7)
    ts = pd.date_range("2026-10-10", periods=45 * 24, freq="h")
    surge = int(np.flatnonzero(ts >= pd.Timestamp("2026-11-04 08:00"))[0])
    rows = []
    for k in range(1084):
        n = rng.poisson(0.02, len(ts))
        off = 0 if k < 8 else int(rng.integers(3, 30))
        amp = 8 if k < 40 else 0.5
        h = np.arange(surge + off, len(ts))
        n[h] += rng.poisson(amp * np.exp(-(h - surge - off) / 24))
        rows += [(ts[i], f"d{k}.com", int(n[i])) for i in np.flatnonzero(n)]
    df = pd.DataFrame(rows, columns=["ts", "domain", "n"])
    t = time.time()
    p = network.network_payload(df, "2026-11-04")
    assert time.time() - t < 10
    assert p["window"]["start"] == "2026-11-04T02:00", p["window"]
    assert len(p["nodes"]) == 30 and p["nodes"][0]["first_hour"] == 0 and not p["low_confidence"]
    assert sum(n["id"] in {f"d{i}.com" for i in range(8)} for n in p["nodes"][:12]) >= 5
    assert len(p["edges"]) <= 40


def test_nt08_run_story_emits_network():
    span = Span(date(2026, 10, 1), date(2026, 11, 29))
    st = Store()
    jid, _ = story_jobs.new_story(st, "nvidia", span, None)
    story_jobs.run_story(FakeStory(), st, jid, "nvidia", span, None)
    ev = st.events_since(jid, 0)
    types = [e["type"] for e in ev]
    assert types.index("network") == types.index("sources") + 1
    net = next(e["payload"] for e in ev if e["type"] == "network")
    assert set(SAMPLE) <= set(net) and net["nodes"] and len(net["nodes"][0]["hourly"]) == net["hours"]
    assert ev[-1]["type"] == "done"


class NoCalls:
    def __getattr__(self, name):
        raise AssertionError(f"source touched: {name}")


def _old_job():
    """A finished story job as stored before the `network` event existed."""
    span = Span(date(2026, 10, 1), date(2026, 11, 29))
    st, src = Store(), FakeStory()
    jid, _ = story_jobs.new_story(st, "nvidia", span, None)
    story_jobs.run_story(src, st, jid, "nvidia", span, None)
    st.put_domain_hourly(story_jobs.query_key("nvidia", kind=story_jobs.KIND_QK), src.fetch_story("nvidia", span)[0])  # what StoryBQ caches
    st._db.execute("DELETE FROM events WHERE job_id=? AND type='network'", (jid,))
    st._db.commit()
    return st, jid, span


def _nets(st, jid):
    return [e for e in st.events_since(jid, 0) if e["type"] == "network"]


def test_nt09_backfill_adds_one_idempotent():
    st, jid, span = _old_job()
    assert not _nets(st, jid)
    assert story_jobs.ensure_network(st, jid) is True and story_jobs.ensure_network(st, jid) is False
    (net,) = _nets(st, jid)
    assert set(SAMPLE) <= set(net["payload"]) and net["payload"]["nodes"]


def test_nt10_backfill_via_new_story_and_events_endpoint_no_source_calls():
    st, jid, span = _old_job()
    assert story_jobs.new_story(st, "nvidia", span, None) == (jid, True) and len(_nets(st, jid)) == 1
    assert story_jobs.new_story(st, "nvidia", span, None) == (jid, True) and len(_nets(st, jid)) == 1
    st2, jid2, _ = _old_job()
    from fastapi.testclient import TestClient
    from src.server import create_app
    r = TestClient(create_app(NoCalls(), st2, story=NoCalls())).get(f"/jobs/{jid2}/events").json()
    assert sum(e["type"] == "network" for e in r["events"]) == 1


def test_nt11_backfill_without_cached_domain_data_degrades():
    st = Store()
    span = Span(date(2026, 10, 1), date(2026, 10, 10))
    jid, _ = story_jobs.new_story(st, "ghost", span, None)
    st.append_event(jid, "story_meta", {"v": 1, "query": "ghost", "span": {"start": "2026-10-01", "end": "2026-10-10"}})
    st.set_status(jid, "done")
    assert story_jobs.ensure_network(st, jid) is True
    p = _nets(st, jid)[0]["payload"]
    assert p["nodes"] == [] and p["edges"] == [] and p["low_confidence"] is True
    assert story_jobs.ensure_network(st, "nope") is False
