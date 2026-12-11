"""Pure analysis (design 4.6). No I/O, no globals; RNG seeds are passed in.

Per arrival call `add_country(net, code, df)`; read results with `snapshot(net)`.
"""
import warnings
import zlib
from dataclasses import dataclass, field

import networkx as nx
import numpy as np
import pandas as pd
from scipy.stats import rankdata

from src.config import (MIN_DAYS_PRESENT, MIN_MEAN_DAILY_COUNT, MIN_NONZERO_DAY_SHARE, NULL_PERCENTILE, MIN_EDGE_WEIGHT,
                        NULL_SHIFTS, SEED, SPIKE_MERGE_DAYS, Z_SPIKE, Z_WINDOW)
from src.types import EXCL_FLAT, EXCL_GAPS, EXCL_LOW_VOLUME, EXCL_NO_DATA


def coverage_share(count, total):
    """count/total; NaN where total is NaN or <= 0 or count is NaN."""
    c, t = np.asarray(count, float), np.asarray(total, float)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(np.isfinite(c) & np.isfinite(t) & (t > 0), c / t, np.nan)


def zscores(share, window=Z_WINDOW):
    """z[t] = (c[t] - mean(c[t-window:t])) / std(same window, ddof=1). Past only, NaN-aware.
    NaN for the first `window` days, where fewer than window/2 valid past days or the window is flat (std ~ 0)."""
    c = np.asarray(share, float)
    n = len(c)
    padded = np.concatenate([np.full(window, np.nan), c])
    w = np.lib.stride_tricks.sliding_window_view(padded, window)[:n]  # w[t] = c[t-window:t]
    valid = np.isfinite(w).sum(axis=1)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mu = np.nanmean(w, axis=1)
        sd = np.nanstd(w, axis=1, ddof=1)
        z = (c - mu) / sd
    bad = (valid < max(window // 2, 2)) | ~(sd > 1e-12 * np.abs(mu)) | ~np.isfinite(z)
    bad[:window] = True  # warm-up: need a full past window
    return np.where(bad, np.nan, z)


def find_spikes(z, dates, threshold=Z_SPIKE, merge_days=SPIKE_MERGE_DAYS):
    """Dates where z > threshold; a spike within merge_days of the previous one joins its cluster.
    One date per cluster: the day of its peak z (first on ties)."""
    z = np.nan_to_num(np.asarray(z, float), nan=0.0)
    idx = np.flatnonzero(z > threshold)
    out, cluster = [], []
    for i in idx:
        if cluster and i - cluster[-1] > merge_days:
            out.append(cluster)
            cluster = []
        cluster.append(i)
    if cluster:
        out.append(cluster)
    return [pd.Timestamp(dates[c[int(np.argmax(z[c]))]]) for c in out]


def eligibility(count, share, expected_days):
    """None if eligible, else a reason code. Order: no_data, too_many_gaps, low_volume, constant_series."""
    c, s = np.asarray(count, float), np.asarray(share, float)
    ok = np.isfinite(s) & np.isfinite(c)
    if not ok.any():
        return EXCL_NO_DATA
    if ok.sum() < MIN_DAYS_PRESENT * expected_days:
        return EXCL_GAPS
    if c[ok].mean() < MIN_MEAN_DAILY_COUNT or (c[ok] > 0).mean() < MIN_NONZERO_DAY_SHARE:
        return EXCL_LOW_VOLUME
    if np.ptp(s[ok]) == 0:
        return EXCL_FLAT
    return None


def spearman_unit(z):
    """Rank-transform z (NaN -> 0 = missing), centre, scale to unit norm. rho(x,y) = u_x . u_y exactly."""
    r = rankdata(np.nan_to_num(np.asarray(z, float), nan=0.0))
    r = r - r.mean()
    nrm = np.linalg.norm(r)
    return r / nrm if nrm > 0 else np.zeros_like(r)


def null_threshold(ux, uy, seed=SEED, key="", shifts=NULL_SHIFTS, percentile=NULL_PERCENTILE):
    """Percentile of |rho| over circular shifts of uy (keeps autocorrelation). Deterministic in (seed, key)."""
    n = len(ux)
    rng = np.random.default_rng([seed, zlib.crc32(key.encode())])
    offs = rng.integers(1, n, size=shifts)
    idx = (np.arange(n)[None, :] - offs[:, None]) % n
    return float(np.percentile(np.abs(uy[idx] @ ux), percentile))


@dataclass
class Network:
    index: pd.DatetimeIndex            # shared daily date index
    seed: int = SEED
    units: dict = field(default_factory=dict)    # code -> unit rank vector
    z: dict = field(default_factory=dict)        # code -> z-series (eligible countries; for breadth/windows)
    spikes: dict = field(default_factory=dict)   # code -> [Timestamp]
    excluded: dict = field(default_factory=dict) # code -> reason
    rho: dict = field(default_factory=dict)      # (a,b) a<b -> spearman
    edges: dict = field(default_factory=dict)    # (a,b) a<b -> weight (significant only)
    communities: dict = field(default_factory=dict)


def analyze_country(df, index):
    """df[date,count,total] -> (reason|None, share, z, spikes). Reindexed to `index`; missing days = NaN."""
    if df is None or len(df) == 0:
        nan = np.full(len(index), np.nan)
        return EXCL_NO_DATA, nan, nan, []
    df = df.assign(date=pd.to_datetime(df["date"]).dt.tz_localize(None) if pd.to_datetime(df["date"]).dt.tz is not None
                   else pd.to_datetime(df["date"]))  # accept UTC-aware (store) or naive (fake)
    d = df.drop_duplicates("date").set_index("date").reindex(index)
    count = d["count"].to_numpy(float)
    share = coverage_share(count, d["total"].to_numpy(float))
    reason = eligibility(count, share, len(index))
    z = zscores(share)
    return reason, share, z, ([] if reason else find_spikes(z, index))


def _louvain(net):
    g = nx.Graph()
    g.add_nodes_from(sorted(net.units))
    g.add_weighted_edges_from((a, b, w) for (a, b), w in sorted(net.edges.items()))
    parts = nx.community.louvain_communities(g, weight="weight", seed=net.seed)
    parts = sorted(parts, key=min)
    return {c: i for i, p in enumerate(parts) for c in sorted(p)}


def edge_weight(u, uo, seed, a, b):
    """Spearman rho of two unit vectors if it is a significant edge (floor + circular-shift null), else None."""
    r = float(u @ uo)
    return r if r >= MIN_EDGE_WEIGHT and r > null_threshold(u, uo, seed, f"{a}|{b}") else None


def add_country(net, code, df):
    """Process one arriving country: eligibility, spikes, O(k) correlations + nulls, Louvain.
    Mutates `net`. Returns {"code","excluded","spikes","new_edges":[(a,b,w)],"communities"}."""
    reason, _, z, spikes = analyze_country(df, net.index)
    if reason:
        net.excluded[code] = reason
        return {"code": code, "excluded": reason, "spikes": [], "new_edges": [], "communities": net.communities}
    u = spearman_unit(z)
    new = []
    for other, uo in net.units.items():
        a, b = sorted((code, other))
        net.rho[(a, b)] = float(u @ uo)
        w = edge_weight(u, uo, net.seed, a, b)
        if w is not None:
            net.edges[(a, b)] = w
            new.append((a, b, w))
    net.units[code], net.spikes[code], net.z[code] = u, spikes, z
    net.communities = _louvain(net)
    return {"code": code, "excluded": None, "spikes": spikes, "new_edges": new, "communities": net.communities}


def outliers(net):
    """Eligible countries with no significant edge."""
    linked = {c for e in net.edges for c in e}
    return sorted(set(net.units) - linked)


def snapshot(net):
    """JSON-ready, order-independent summary of the current state."""
    return {
        "nodes": {c: [d.date().isoformat() for d in net.spikes[c]] for c in sorted(net.units)},
        "excluded": dict(sorted(net.excluded.items())),
        "edges": [[a, b, w] for (a, b), w in sorted(net.edges.items())],
        "communities": dict(sorted(net.communities.items())),
        "outliers": outliers(net),
    }
