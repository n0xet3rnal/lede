"""Stage 3 lead-lag tests: S3-10 (direction + lag, synchronous pairs), S3-11 (null calibration), determinism,
incremental == batch, job integration on FakeSource. Daily resolution: FakeSource L1 lags bloc A by 1 day."""
from datetime import date

import numpy as np
import pytest

from src import jobs
from src.analysis import analyze_country, leadlag as ll, spearman_unit
from src.config import SEED
from src.fake import FakeSource
from src.store import Store
from src.types import Span
from tests import analysis_helpers as H

pytestmark = pytest.mark.stage3
SPAN = Span(date(2021, 1, 1), date(2023, 12, 31))


def _units(frames):
    idx = H.index()
    out = {}
    for c, df in frames.items():
        r, _, z, _ = analyze_country(df, idx)
        if not r:
            out[c] = spearman_unit(z)
    return out


@pytest.fixture(scope="module")
def fake_units():
    fs = FakeSource()
    return _units({c: fs.series("q", c, SPAN) for c in fs._frames})


def _planted(lag, seed=7):
    """local helper: P leads Q by `lag` days; S is a synchronous copy of P (independent count noise)."""
    rng = np.random.default_rng(seed)
    lat = H.latent(rng, "A")
    q = np.concatenate([np.zeros(lag), lat[:-lag]])
    return _units({"P": H.frame(rng, 80, lat), "Q": H.frame(rng, 80, q), "S": H.frame(rng, 80, lat)})


def test_s3_10_fake_l1_follows_bloc_a(fake_units):
    """S3-10: FakeSource L1 (1-day delayed copy of A) -> directed edges A*->L1, lag 1, none reversed; A-A pairs undirected."""
    e = ll.build(fake_units).edges
    got = {s for (s, t) in e if t == "L1"}
    assert got & set(H.BLOCS["A"]), e
    assert not any(s == "L1" for s, _ in e)
    assert all(e[(s, "L1")][0] == 1 for s in got)
    assert not any(s in H.BLOCS["A"] and t in H.BLOCS["A"] for s, t in e)  # synchronous: no directed edge
    assert not any(s[0] != t[0] and s[0] in "AB" and t[0] in "AB" for s, t in e)  # A vs B unrelated


def test_s3_10_planted_two_day_lag():
    """S3-10: planted 2-day lag detected, direction P->Q, lag within +/-1 of 2; synchronous copy S gives no edge."""
    u = _planted(2)
    e = ll.build(u).edges
    assert ("P", "Q") in e and abs(e[("P", "Q")][0] - 2) <= 1
    assert ("Q", "P") not in e
    assert not ({("P", "S"), ("S", "P")} & set(e))


def test_s3_10_zero_lag_no_edge(fake_units):
    """S3-10: zero-lag pairs give no directed edge (both orientations, all A and B pairs)."""
    for bloc in H.BLOCS.values():
        for i, a in enumerate(bloc):
            for b in bloc[i + 1:]:
                assert ll.lead_edge(fake_units[a], fake_units[b], SEED, f"{a}|{b}") is None
                assert ll.lead_edge(fake_units[b], fake_units[a], SEED, f"{b}|{a}") is None


def _false_pos(gen, n_pairs=200):
    rng = np.random.default_rng(99)
    return sum(ll.lead_edge(spearman_unit(gen(rng)), spearman_unit(gen(rng)), SEED, str(i)) is not None
               for i in range(n_pairs)) / n_pairs


def _ar1(rng, n=1095, phi=0.9):
    x = np.zeros(n)
    e = rng.normal(size=n)
    for t in range(1, n):
        x[t] = phi * x[t - 1] + e[t]
    return x


def test_s3_11_null_white_noise():
    """S3-11: <=10% directed edges on 200 white-noise pairs."""
    assert _false_pos(lambda r: r.normal(size=1095)) <= 0.10


def test_s3_11_null_ar1():
    """S3-11: <=10% directed edges on 200 AR(1) phi=0.9 pairs."""
    assert _false_pos(_ar1) <= 0.10


def test_s3_deterministic_and_edge_cases(fake_units):
    """Determinism given seed; all-zero / constant / NaN-derived inputs: no exceptions."""
    a, b = fake_units["A1"], fake_units["L1"]
    assert ll.lead_edge(a, b, 5, "k") == ll.lead_edge(a, b, 5, "k")
    assert ll.build(fake_units).edges == ll.build(fake_units).edges
    zero, const = np.zeros(300), spearman_unit(np.full(300, 3.0))
    nan = spearman_unit(np.r_[np.full(150, np.nan), np.arange(150.0)])
    for x in (zero, const):
        assert ll.lead_edge(x, a[:300], SEED, "e") is None
        assert ll.lead_edge(a[:300], x, SEED, "e") is None
    ll.lead_edge(nan, a[:300], SEED, "e")
    assert ll.lead_edge(a[:10], b[:10]) is None  # too short
    assert ll.ranking(ll.LeadNet()) == []


def test_s3_incremental_equals_batch(fake_units):
    """Incremental arrival (any order) == batch."""
    ref = ll.build(fake_units)
    order = ["L1", "B2", "A3", "N1", "A1", "B4", "A4", "N2", "B1", "A2", "B3"]
    ln, seen = ll.LeadNet(SEED), {}
    for c in order:
        ll.add_country(ln, c, fake_units[c], seen)
        seen[c] = fake_units[c]
    assert ln.edges == ref.edges and ll.ranking(ln) == ll.ranking(ref)


def test_s3_agenda_ranking(fake_units):
    """Out-strength ranking puts bloc A members (leaders of L1) first, L1 has in-strength only."""
    r = ll.ranking(ll.build(fake_units))
    assert r[0]["code"] in H.BLOCS["A"] and r[0]["out"] > 0
    l1 = next(x for x in r if x["code"] == "L1")
    assert l1["out"] == 0 and l1["in"] > 0


def test_s3_job_integration_lead_events():
    """S3-10 integration: job on FakeSource emits lead events a->L1 (a in A), none L1->A; agenda before done."""
    st = Store()
    jid = jobs.start(FakeSource(), st, "climate change", SPAN)
    ev = st.events_since(jid, 0)
    leads = [e["payload"] for e in ev if e["type"] == "lead"]
    assert any(p["b"] == "L1" and p["a"] in H.BLOCS["A"] and p["lag"] == 1 for p in leads)
    assert not any(p["a"] == "L1" for p in leads)
    ag = [e for e in ev if e["type"] == "agenda"]
    assert len(ag) == 1 and ev[-1]["type"] == "done" and ag[0]["seq"] < ev[-1]["seq"]
    assert ag[0]["payload"]["ranking"][0]["code"] in H.BLOCS["A"]
