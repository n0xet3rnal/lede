"""Directed lead-lag network on daily z-series (Track H). Pure; seeds passed in.

Input per country: the unit rank vector from analysis.spearman_unit (NaN z -> 0 already applied).
Edge a->b with lag k>=1 days: a leads b (corr(a[t], b[t+k]) peaks at +k).
"""
import zlib
from dataclasses import dataclass, field

import numpy as np

from src.config import MIN_EDGE_WEIGHT, NULL_PERCENTILE, NULL_SHIFTS, SEED

MAX_LAG = 7
LEAD_MARGIN = 0.05  # |corr| at the peak lag must beat |corr| at lag 0 by this much (synchronous pairs: no edge)


def _xc(ux, Y, lags):
    """Rows of Y (S,n) vs ux: out[s, i] = sum_t ux[t] * Y[s, t+lag_i] (overlap only)."""
    n = len(ux)
    out = np.empty((Y.shape[0], len(lags)))
    for i, k in enumerate(lags):
        out[:, i] = Y[:, k:] @ ux[:n - k] if k >= 0 else Y[:, :n + k] @ ux[-k:]
    return out


def crosscorr(ux, uy, max_lag=MAX_LAG):
    """(lags, c) with c[i] = corr(x[t], y[t+lags[i]]) for lags -max_lag..max_lag. Positive lag: x leads y."""
    lags = np.arange(-max_lag, max_lag + 1)
    return lags, _xc(np.asarray(ux, float), np.asarray(uy, float)[None, :], lags)[0]


def lead_edge(ux, uy, seed=SEED, key="", max_lag=MAX_LAG, shifts=NULL_SHIFTS, percentile=NULL_PERCENTILE,
              margin=LEAD_MARGIN, floor=MIN_EDGE_WEIGHT, min_shift=1):
    """None, or (direction, lag, weight): direction +1 means x->y, -1 means y->x; lag >= 1.
    min_shift: smallest circular offset of the null (hourly trending series: shifts near 0 keep the trend and inflate the null).
    Null: percentile of max_k |corr_k| over circular shifts of uy (same mechanism as analysis.null_threshold)."""
    ux, uy = np.asarray(ux, float), np.asarray(uy, float)
    n = len(ux)
    if n < 4 * max_lag or not ux.any() or not uy.any():
        return None
    lags, c = crosscorr(ux, uy, max_lag)
    pk = int(np.argmax(np.abs(c)))
    k, w, w0 = int(lags[pk]), abs(float(c[pk])), abs(float(c[max_lag]))
    if k == 0 or w < floor or w - w0 < margin:
        return None
    rng = np.random.default_rng([seed, zlib.crc32(key.encode())])
    offs = rng.integers(min_shift, n - min_shift + 1, size=shifts)
    Y = uy[(np.arange(n)[None, :] - offs[:, None]) % n]
    if w <= np.percentile(np.abs(_xc(ux, Y, lags)).max(axis=1), percentile):
        return None
    return (1 if k > 0 else -1), abs(k), w


@dataclass
class LeadNet:
    seed: int = SEED
    edges: dict = field(default_factory=dict)  # (src, dst) -> (lag, weight)
    codes: set = field(default_factory=set)


def add_country(lnet, code, u, units):
    """Incremental: test `code` against every country in `units` (code -> unit vector; may include code itself).
    Returns new directed edges [(src, dst, lag, weight)], O(k)."""
    new = []
    for other in sorted(units):
        if other == code:
            continue
        a, b = sorted((code, other))
        ua, ub = (u, units[other]) if a == code else (units[other], u)
        r = lead_edge(ua, ub, lnet.seed, f"lead|{a}|{b}")
        if r:
            d, lag, w = r
            s, t = (a, b) if d > 0 else (b, a)
            lnet.edges[(s, t)] = (lag, w)
            new.append((s, t, lag, w))
    lnet.codes.add(code)
    return new


def build(units, seed=SEED):
    """Batch equivalent of adding every country incrementally."""
    ln, seen = LeadNet(seed), {}
    for c in sorted(units):
        add_country(ln, c, units[c], seen)
        seen[c] = units[c]
    return ln


def ranking(lnet):
    """[{code,out,in}] sorted by out-strength desc (agenda setters), then code."""
    out = {c: 0.0 for c in lnet.codes}
    inn = dict(out)
    for (s, t), (_, w) in lnet.edges.items():
        out[s] += w
        inn[t] += w
    return sorted(({"code": c, "out": round(out[c], 4), "in": round(inn[c], 4)} for c in out),
                  key=lambda r: (-r["out"], r["code"]))
