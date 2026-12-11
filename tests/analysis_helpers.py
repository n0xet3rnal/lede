"""Independent synthetic generator for analysis tests (test plan section 1). Does not use src/fake.py."""
import numpy as np
import pandas as pd

N_DAYS = 1095
START = "2021-01-01"
PULSES = {"A": [100, 300, 500, 700, 900], "B": [200, 400, 600, 800]}
BLOCS = {"A": ["A1", "A2", "A3", "A4"], "B": ["B1", "B2", "B3", "B4"]}
TRUTH_LABELS = {**{c: 0 for c in BLOCS["A"]}, **{c: 1 for c in BLOCS["B"]}}
NOISE_STREAM = 6
AR_SD = 0.25  # stationary sd of the slow AR(1) component (relative to baseline)


def index(n=N_DAYS):
    return pd.date_range(START, periods=n, freq="D")


def latent(rng, bloc, n=N_DAYS):
    e = rng.normal(0, AR_SD * np.sqrt(1 - 0.9**2), n)
    x = np.zeros(n)
    x[0] = rng.normal(0, AR_SD)
    for t in range(1, n):
        x[t] = 0.9 * x[t - 1] + e[t]
    for d in PULSES[bloc]:
        for k, a in enumerate((4.0, 2.0, 1.0)):  # 4x baseline, 3-day decay
            if d + k < n:
                x[d + k] += a
    return x


def frame(rng, base, lat=None, n=N_DAYS):
    mult = 1.0 if lat is None else np.clip(1 + lat, 0.05, None)
    count = rng.poisson(base * mult)
    total = np.maximum(rng.normal(10000, 100, n).round().astype(int), count)
    return pd.DataFrame({"date": index(n), "count": count, "total": total})


def make_world(seed=1234, n=N_DAYS):
    """dict code -> frame, for A1-A4, B1-B4, N1, N2, L1, X1."""
    rng = np.random.default_rng(seed)
    lat = {k: latent(rng, k, n) for k in "AB"}
    out = {}
    for k, codes in BLOCS.items():
        for i, c in enumerate(codes):
            out[c] = frame(rng, 150 + 50 * i, lat[k], n)
    nrng = np.random.default_rng([seed, NOISE_STREAM])  # separate stream for noise countries
    for c in ("N1", "N2"):
        out[c] = frame(nrng, 200, None, n)
    out["L1"] = frame(rng, 200, np.roll(lat["A"], 1), n)
    out["X1"] = frame(rng, 2, None, n)
    return out


def pulse_dates(bloc):
    return [index()[d] for d in PULSES[bloc]]


def ari(a, b):
    """Adjusted Rand Index of two label lists (sklearn-free)."""
    a, b = np.asarray(a), np.asarray(b)
    ua, ia = np.unique(a, return_inverse=True)
    ub, ib = np.unique(b, return_inverse=True)
    m = np.zeros((len(ua), len(ub)))
    np.add.at(m, (ia, ib), 1)
    c2 = lambda x: x * (x - 1) / 2
    sij, sa, sb = c2(m).sum(), c2(m.sum(1)).sum(), c2(m.sum(0)).sum()
    exp = sa * sb / c2(len(a))
    mx = (sa + sb) / 2
    return 1.0 if mx == exp else (sij - exp) / (mx - exp)
