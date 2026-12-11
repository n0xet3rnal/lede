"""Lead-lag core: planted lag, no edge for synchronous copies, false-positive rate on noise. Synthetic data only."""
import numpy as np
import pytest
from scipy.stats import rankdata

from src.analysis import leadlag as ll
from src.config import SEED

pytestmark = pytest.mark.stage3
N = 1095


def unit(z):
    """Rank-transform, centre, scale to unit norm: the dot product of two units is their Spearman rho."""
    r = rankdata(np.nan_to_num(np.asarray(z, float), nan=0.0))
    r = r - r.mean()
    n = np.linalg.norm(r)
    return r / n if n > 0 else np.zeros_like(r)


def ar1(rng, n=N, phi=0.9):
    e, x = rng.normal(size=n), np.zeros(n)
    for t in range(1, n):
        x[t] = phi * x[t - 1] + e[t]
    return x


def planted(lag, seed=7):
    """P leads Q by `lag` days; S is a synchronous copy of P with its own noise; N1, N2 are unrelated."""
    rng = np.random.default_rng(seed)
    base = ar1(rng)
    for d in (200, 520, 840):  # shared pulses give the lag something to latch onto
        base[d:d + 3] += (4.0, 2.0, 1.0)
    noisy = lambda x: x + rng.normal(0, 0.3, N)
    q = np.concatenate([np.zeros(lag), base[:-lag]])
    return {c: unit(noisy(x)) for c, x in {"P": base, "Q": q, "S": base, "N1": ar1(rng), "N2": ar1(rng)}.items()}


def test_planted_two_day_lag():
    e = ll.build(planted(2)).edges
    assert ("P", "Q") in e and abs(e[("P", "Q")][0] - 2) <= 1
    assert ("Q", "P") not in e
    assert not ({("P", "S"), ("S", "P")} & set(e))  # synchronous copy: no directed edge
    assert not any("N1" in k or "N2" in k for k in e)  # unrelated series: no edge


def _false_pos(gen, n_pairs=200):
    rng = np.random.default_rng(99)
    return sum(ll.lead_edge(unit(gen(rng)), unit(gen(rng)), SEED, str(i)) is not None for i in range(n_pairs)) / n_pairs


def test_null_white_noise():
    assert _false_pos(lambda r: r.normal(size=N)) <= 0.10


def test_null_ar1():
    assert _false_pos(ar1) <= 0.10


def test_deterministic_and_edge_cases():
    u = planted(2)
    a, b = u["P"], u["Q"]
    assert ll.lead_edge(a, b, 5, "k") == ll.lead_edge(a, b, 5, "k")
    assert ll.build(u).edges == ll.build(u).edges
    zero, const = np.zeros(300), unit(np.full(300, 3.0))
    for x in (zero, const):
        assert ll.lead_edge(x, a[:300], SEED, "e") is None
        assert ll.lead_edge(a[:300], x, SEED, "e") is None
    assert ll.lead_edge(a[:10], b[:10]) is None  # too short
    assert ll.ranking(ll.LeadNet()) == []


def test_incremental_equals_batch():
    u = planted(2)
    ref = ll.build(u)
    ln, seen = ll.LeadNet(SEED), {}
    for c in ["Q", "N2", "S", "P", "N1"]:
        ll.add_country(ln, c, u[c], seen)
        seen[c] = u[c]
    assert ln.edges == ref.edges and ll.ranking(ln) == ll.ranking(ref)


def test_ranking_puts_the_leaders_first():
    r = ll.ranking(ll.build(planted(2)))
    assert {x["code"] for x in r[:2]} == {"P", "S"} and r[0]["out"] > 0  # S is a synchronous copy of P, so it leads Q too
    q = next(x for x in r if x["code"] == "Q")
    assert q["out"] == 0 and q["in"] > 0
