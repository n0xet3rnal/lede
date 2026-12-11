import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from jsonschema import validate

from src import jobs
from src.fake import FakeSource
from src.server import create_app
from src.store import Store
from src.types import SourceError, Span

pytestmark = pytest.mark.stage1
SPAN = Span(date(2021, 1, 1), date(2023, 12, 31))
Q = "climate change"
ELIGIBLE = {"A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4", "N1", "N2", "L1"}


def run(source, store):
    jid = jobs.start(source, store, Q, SPAN)
    return jid, store.events_since(jid, 0)


@pytest.fixture(scope="module")
def baseline():
    src, st = FakeSource(), Store()
    jid, ev = run(src, st)
    return src, st, jid, ev


def test_s1_40_event_stream(baseline):
    """S1-40"""
    _, _, _, ev = baseline
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    nodes = [e["payload"]["code"] for e in ev if e["type"] == "node"]
    assert sorted(nodes) == sorted(ELIGIBLE)
    ex = [e["payload"] for e in ev if e["type"] == "excluded"]
    assert ex == [{"code": "X1", "reason": "low_volume"}]
    assert [e["type"] for e in ev].count("done") == 1 and ev[-1]["type"] == "done"
    assert ev[-1]["payload"]["status"] == "done"
    # edges only reference already-emitted nodes (UI requirement)
    seen = set()
    for e in ev:
        if e["type"] == "node":
            seen.add(e["payload"]["code"])
        if e["type"] == "edge":
            assert {e["payload"]["a"], e["payload"]["b"]} <= seen


def test_s1_41_volume_order(baseline):
    """S1-41"""
    vols = [e["payload"]["articles"] for e in baseline[3] if e["type"] == "node"]
    assert vols == sorted(vols, reverse=True)


def test_s1_44_repeat_zero_calls(baseline):
    """S1-44 / S1-51"""
    src, st, jid, _ = baseline
    n = len(src.calls)
    assert jobs.start(src, st, " Climate   CHANGE ", SPAN) == jid
    assert len(src.calls) == n


class Dying(FakeSource):
    """Simulates a killed process after k series calls."""
    def __init__(self, k):
        super().__init__()
        self.k = k

    def series(self, query, country, span, priority=1):
        if sum(c[0] == "series" for c in self.calls) >= self.k:
            raise KeyboardInterrupt
        return super().series(query, country, span, priority)


def strip(ev):
    return [(e["type"], e["payload"]) for e in ev]


def test_s1_42_resume(baseline):
    """S1-42"""
    st = Store()
    with pytest.raises(KeyboardInterrupt):
        jobs.start(Dying(5), st, Q, SPAN)
    src = FakeSource()
    jid, ev = run(src, st)
    assert sum(c[0] == "series" for c in src.calls) == 12 - 5
    assert not any(c[0] == "discover" for c in src.calls)
    assert strip(ev) == strip(baseline[3])


class Flaky(FakeSource):
    def series(self, query, country, span, priority=1):
        if country == "B2":
            raise SourceError("boom", query=query, country=country, status=500)
        return super().series(query, country, span, priority)


def test_s1_43_error_isolation():
    """S1-43"""
    st = Store()
    jid, ev = run(Flaky(), st)
    errs = [e["payload"] for e in ev if e["type"] == "error"]
    assert [e["code"] for e in errs] == ["B2"]
    assert ev[-1]["payload"]["status"] == "done_with_errors"
    assert st.get_job(jid)["status"] == "done_with_errors"
    assert len([e for e in ev if e["type"] == "node"]) == len(ELIGIBLE) - 1


SCHEMAS = {
    "events": {"type": "object", "required": ["v", "events"], "properties": {
        "events": {"type": "array", "items": {"type": "object", "required": ["seq", "type", "payload"]}}}},
    "country": {"type": "object", "required": ["v", "code", "series", "spikes"], "properties": {
        "series": {"type": "array", "items": {"type": "object", "required": ["date", "share"]}},
        "spikes": {"type": "array", "items": {"type": "string"}}}},
}


def test_s1_50_52_server():
    """S1-50, S1-51, S1-52"""
    src, st = FakeSource(), Store()
    c = TestClient(create_app(src, st, background=False))
    body = {"query": Q, "span": {"start": "2021-01-01", "end": "2023-12-31"}}
    jid = c.post("/jobs", json=body).json()["job_id"]
    ev = c.get(f"/jobs/{jid}/events?since=0").json()
    validate(ev, SCHEMAS["events"])
    last = ev["events"][-1]["seq"]
    assert c.get(f"/jobs/{jid}/events?since={last}").json()["events"] == []
    assert c.get("/jobs/nope/events").status_code == 404
    n = len(src.calls)
    assert c.post("/jobs", json=body).json()["job_id"] == jid  # S1-51
    co = c.get(f"/jobs/{jid}/country/A1").json()
    validate(co, SCHEMAS["country"])
    assert len(co["series"]) == 1096 - 1 and co["spikes"]
    assert len(src.calls) == n  # S1-52
    assert c.get(f"/jobs/{jid}/country/ZZ").status_code == 404


def test_s1_35_noise_has_no_edges_on_fakesource(baseline):
    """S1-35 on FakeSource through the full job path; also bloc recovery (S1-34 shape)."""
    ev = baseline[3]
    for e in (e["payload"] for e in ev if e["type"] == "edge"):
        assert not ({e["a"], e["b"]} & {"N1", "N2"}), e
    comm = [e["payload"]["assignment"] for e in ev if e["type"] == "community"][-1]
    assert len({comm[c] for c in ("A1", "A2", "A3", "A4")}) == 1
    assert len({comm[c] for c in ("B1", "B2", "B3", "B4")}) == 1
    assert comm["A1"] != comm["B1"]


class BulkFake(FakeSource):
    """Bulk source like BigQuery: one fetch_all, series() must never be needed."""
    def __init__(self):
        super().__init__()
        self.bulk_calls = 0

    def fetch_all(self, query, span):
        self.bulk_calls += 1
        return {c.code: super(BulkFake, self).series(query, c.code, span) for c in self.discover(query, span)}

    def series(self, *a, **k):
        raise AssertionError("series() must not be called for a bulk source")


def test_bulk_source_one_query_and_resume(baseline):
    """Bulk (BigQuery-style) source: exactly one fetch_all; resumed job makes zero; results equal per-country path."""
    st, src = Store(), BulkFake()
    jid, ev = run(src, st)
    assert src.bulk_calls == 1
    assert strip(ev)[-1] == ("done", {"status": "done"})
    assert [e for e in strip(ev) if e[0] in ("node", "edge")] == [e for e in strip(baseline[3]) if e[0] in ("node", "edge")]
    st.set_status(jid, "running")  # simulate a job that was killed before finishing
    src2 = BulkFake()
    run(src2, st)
    assert src2.bulk_calls == 0


def test_responses_are_gzipped():
    c = TestClient(create_app(FakeSource(), Store(), background=False))
    r = c.get("/openapi.json", headers={"accept-encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and r.json()["info"]["title"] == "Lede"
