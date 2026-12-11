import csv
import io
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src import jobs
from src import quality as qm
from src.fake import FakeSource
from src.server import create_app
from src.store import Store
from src.types import SourceError, Span

pytestmark = pytest.mark.stage2
SPAN = Span(date(2021, 1, 1), date(2023, 12, 31))
Q = "climate change"


class Flaky(FakeSource):
    def series(self, query, country, span, priority=1):
        if country == "B2":
            raise SourceError("boom", query=query, country=country, status=500)
        return super().series(query, country, span, priority)


class Bulk:
    """Bulk-source stub exposing unmapped_share like BigQuerySource."""
    unmapped_share = 0.125
    last_unmapped = {f"d{i}.com": 100 - i for i in range(15)}

    def __init__(self):
        self.inner = FakeSource()

    def fetch_all(self, query, span):
        return {c.code: self.inner.series(query, c.code, span) for c in self.inner.discover(query, span)}

    def series(self, *a, **k):
        raise AssertionError("bulk source must not be queried per country")


def quality(store, jid):
    q = [e["payload"] for e in store.events_since(jid, 0) if e["type"] == "quality"]
    assert len(q) == 1
    return q[0]


def test_s2_24_reconciliation():
    """S2-24"""
    src, st = FakeSource(), Store()
    q = quality(st, jobs.start(src, st, Q, SPAN))
    assert q["eligible"] + len(q["excluded"]) == q["discovered"] and q["excluded"] == {"X1": "low_volume"}
    assert q["total_articles"] > 0 and q["provisional"] == [] and "unmapped_share" not in q


def test_s2_24_error_country_is_excluded_with_reason():
    """S2-24"""
    st = Store()
    q = quality(st, jobs.start(Flaky(), st, Q, SPAN))
    assert q["excluded"]["B2"] == "fetch_error"
    assert q["eligible"] + len(q["excluded"]) == q["discovered"]


def test_s2_24_unmapped_passthrough():
    """S2-24"""
    st = Store()
    q = quality(st, jobs.start(Bulk(), st, Q, SPAN))
    assert q["unmapped_share"] == 0.125 and len(q["top_unmapped"]) == 10 and q["top_unmapped"][0] == ["d0.com", 100]


def test_s2_24_reconciliation_guard():
    """S2-24"""
    with pytest.raises(ValueError):
        qm.build(["A", "B"], ["A"], {}, 1)
    with pytest.raises(ValueError):
        qm.build(["A", "B"], ["A"], {"B": ""}, 1)


def test_s2_25_exports():
    """S2-25"""
    src, st = FakeSource(), Store()
    jid = jobs.start(src, st, Q, SPAN)
    c = TestClient(create_app(src, st, background=False))
    r = c.get(f"/jobs/{jid}/export/series.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and ".csv" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["country", "date", "count", "total", "share"]
    codes = {x[0] for x in rows[1:]}
    assert len(rows) - 1 == len(codes) * 1095 and "X1" in codes
    for code in ("A1", "L1"):
        df = src.series(Q, code, SPAN)
        got = [(x[1], int(float(x[2])), int(float(x[3]))) for x in rows[1:] if x[0] == code]
        want = [(d.date().isoformat(), int(a), int(b)) for d, a, b in zip(df["date"], df["count"], df["total"])]
        assert got == want
    r = c.get(f"/jobs/{jid}/export/edges.csv")
    assert r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["type", "a", "b", "weight", "lag"]
    ev = st.events_since(jid, 0)
    want = [({"edge": "corr", "lead": "lead"}[e["type"]], e["payload"]["a"], e["payload"]["b"]) for e in ev
            if e["type"] in ("edge", "lead")]
    assert [tuple(x[:3]) for x in rows[1:]] == want and want
    assert all(x[4] for x in rows[1:] if x[0] == "lead")


def test_s2_25_zero_source_calls_and_404():
    """S2-25"""
    src, st = FakeSource(), Store()
    jid = jobs.start(src, st, Q, SPAN)
    before = list(src.calls)
    c = TestClient(create_app(src, st, background=False))
    c.get(f"/jobs/{jid}/export/series.csv")
    c.get(f"/jobs/{jid}/export/edges.csv")
    assert src.calls == before
    for f in ("series.csv", "edges.csv"):
        assert c.get(f"/jobs/nope/export/{f}").status_code == 404
