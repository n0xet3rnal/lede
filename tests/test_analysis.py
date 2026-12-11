"""Stage 1 analysis tests: S1-30 .. S1-37 (+ S1-00-style self-check of the local generator)."""
import itertools
import json

import numpy as np
import pandas as pd
import pytest
from scipy.stats import spearmanr

from src.analysis import (Network, add_country, coverage_share, null_threshold, snapshot, spearman_unit,
                          zscores, analyze_country, find_spikes)
from src.config import SEED, Z_WINDOW
from tests.analysis_helpers import BLOCS, TRUTH_LABELS, ari, index, make_world, pulse_dates

pytestmark = pytest.mark.stage1

GOLDEN_NOISE_SPIKES = {"N1": 25, "N2": 32}  # seed 1234, analysis_helpers.NOISE_STREAM


@pytest.fixture(scope="module")
def world():
    return make_world(SEED)


def run(world, order=None, seed=SEED):
    net = Network(index(), seed)
    for c in order or sorted(world):
        add_country(net, c, world[c])
    return net


@pytest.fixture(scope="module")
def net(world):
    return run(world)


def ref_z(c, w=Z_WINDOW):
    out = np.full(len(c), np.nan)
    for t in range(w, len(c)):
        past = c[t - w:t]
        m = sum(past) / w
        sd = (sum((x - m) ** 2 for x in past) / (w - 1)) ** 0.5
        out[t] = (c[t] - m) / sd
    return out


def test_s1_30_z_matches_reference(world):
    """S1-30: z equals slow reference (1e-9)."""
    s = coverage_share(world["A1"]["count"], world["A1"]["total"])
    z = zscores(s)
    assert np.isnan(z[:Z_WINDOW]).all()
    assert np.allclose(z[Z_WINDOW:], ref_z(list(s))[Z_WINDOW:], atol=1e-9, rtol=0)


def test_s1_30_no_lookahead(world):
    """S1-30: perturbing a future value never changes earlier z."""
    s = coverage_share(world["A1"]["count"], world["A1"]["total"])
    z = zscores(s)
    for t in (50, 400, 1000):
        s2 = s.copy()
        s2[t] *= 7
        z2 = zscores(s2)
        assert np.array_equal(z[:t], z2[:t], equal_nan=True)
        assert z[t] != z2[t]


def test_s1_31_spikes_detect_planted(net):
    """S1-31: >=90% of planted pulses found (+/-1 day) in bloc countries."""
    hit = tot = 0
    for bloc, codes in BLOCS.items():
        for c in codes:
            found = net.spikes[c]
            for p in pulse_dates(bloc):
                tot += 1
                hit += any(abs((f - p).days) <= 1 for f in found)
    assert hit / tot >= 0.9, (hit, tot)


def test_s1_31_noise_spikes_golden(net):
    """S1-31: spike counts on noise countries equal seeded golden values."""
    assert {c: len(net.spikes[c]) for c in ("N1", "N2")} == GOLDEN_NOISE_SPIKES


def test_s1_31_merge():
    """S1-31: spikes within 5 days merge to one."""
    z = np.zeros(40)
    z[[10, 12, 15, 30]] = 3
    assert len(find_spikes(z, pd.date_range("2021-01-01", periods=40))) == 2  # 10-15 chained, 30


@pytest.mark.parametrize("seed", range(5))
def test_s1_32_incremental_equals_batch(world, seed):
    """S1-32: random arrival order -> rho equals batch Spearman matrix (1e-9)."""
    order = list(np.random.default_rng(seed).permutation(sorted(world)))
    n = run(world, order)
    codes = sorted(n.units)
    Z = np.column_stack([np.nan_to_num(analyze_country(world[c], n.index)[2]) for c in codes])
    batch = spearmanr(Z).statistic
    for (a, b), r in n.rho.items():
        assert abs(r - batch[codes.index(a), codes.index(b)]) < 1e-9
    assert len(n.rho) == len(codes) * (len(codes) - 1) // 2


def test_s1_32_order_independent_graph(world, net):
    """S1-32: the final edge set does not depend on arrival order."""
    other = run(world, list(reversed(sorted(world))))
    assert snapshot(other)["edges"] == snapshot(net)["edges"]


def _false_pos(gen, n_pairs=200):
    rng = np.random.default_rng(99)
    fp = 0
    for i in range(n_pairs):
        ux, uy = spearman_unit(gen(rng)), spearman_unit(gen(rng))
        fp += float(ux @ uy) > null_threshold(ux, uy, SEED, str(i))
    return fp / n_pairs


def _ar1(rng, n=1095, phi=0.9):
    x = np.zeros(n)
    e = rng.normal(size=n)
    for t in range(1, n):
        x[t] = phi * x[t - 1] + e[t]
    return x


def test_s1_33_null_white_noise():
    """S1-33: <=10% flagged on 200 white-noise pairs."""
    assert _false_pos(lambda r: r.normal(size=1095)) <= 0.10


def test_s1_33_null_ar1():
    """S1-33: <=10% flagged on 200 AR(1) phi=0.9 pairs."""
    assert _false_pos(_ar1) <= 0.10


def test_s1_33_null_deterministic():
    """S1-33: threshold is deterministic given seed+key."""
    r = np.random.default_rng(0)
    u, v = spearman_unit(r.normal(size=300)), spearman_unit(r.normal(size=300))
    assert null_threshold(u, v, 5, "k") == null_threshold(u, v, 5, "k")


def test_s1_34_communities_ari(net):
    """S1-34: ARI >= 0.9 vs planted blocs for A1-A4, B1-B4."""
    codes = sorted(TRUTH_LABELS)
    assert ari([net.communities[c] for c in codes], [TRUTH_LABELS[c] for c in codes]) >= 0.9


def test_s1_35_noise_and_ineligible(net):
    """S1-35: N1/N2 have no significant edges; X1 excluded low_volume."""
    assert not [e for e in net.edges if {"N1", "N2"} & set(e)]
    assert {"N1", "N2"} <= set(snapshot(net)["outliers"])
    assert net.excluded == {"X1": "low_volume"}


def test_s1_36_determinism(world):
    """S1-36: byte-identical JSON across reruns."""
    a = json.dumps(snapshot(run(world)), sort_keys=True)
    b = json.dumps(snapshot(run(world)), sort_keys=True)
    assert a == b


def _df(idx, count, total):
    return pd.DataFrame({"date": idx, "count": count, "total": total})


def test_s1_37_edge_cases(world):
    """S1-37: degenerate inputs never raise; exclusion reasons documented."""
    idx, n = index(), len(index())
    rng = np.random.default_rng(1)
    pois = rng.poisson(50, n)
    tot = np.full(n, 10000)
    gaps = _df(idx, pois, tot).drop(range(0, n, 3)).reset_index(drop=True)  # 1/3 missing
    nan_tot = _df(idx, pois, np.where(np.arange(n) % 2 == 0, np.nan, 10000.0))
    cases = {
        "zero": (_df(idx, 0, tot), "low_volume"),
        "const": (_df(idx, 50, tot), "constant_series"),
        "gaps": (gaps, "too_many_gaps"),
        "nan_total": (nan_tot, "too_many_gaps"),
        "all_nan_total": (_df(idx, pois, np.nan), "no_data"),
        "empty": (_df(idx[:0], [], []), "no_data"),
        "none": (None, "no_data"),
    }
    for name, (df, reason) in cases.items():
        nt = Network(idx)
        assert add_country(nt, name, df)["excluded"] == reason, name
        assert snapshot(nt)["excluded"] == {name: reason}
    one = Network(idx)
    add_country(one, "A1", world["A1"])
    assert snapshot(one)["edges"] == [] and snapshot(one)["outliers"] == ["A1"]
    two = Network(idx)
    for c in ("A1", "A2"):
        add_country(two, c, world[c])
    assert set(two.communities) == {"A1", "A2"} and len(two.rho) == 1
    # edge case countries mixed into a real run are simply excluded
    mixed = Network(idx)
    for c, (df, _) in cases.items():
        add_country(mixed, c, df)
    add_country(mixed, "A1", world["A1"])
    assert list(mixed.units) == ["A1"]


def test_generator_selfcheck(world, net):
    """S1-00-style: within-bloc rho >= 0.3, cross-bloc and noise |rho| <= 0.15 (AR(1) latents shrink effective n, so 0.1 is ~3 sigma)."""
    r = lambda a, b: net.rho[tuple(sorted((a, b)))]
    for codes in BLOCS.values():
        assert all(r(a, b) >= 0.3 for a, b in itertools.combinations(codes, 2))
    assert max(abs(r("A1", "B1")), abs(r("N1", "N2")), abs(r("N1", "A1"))) <= 0.15


