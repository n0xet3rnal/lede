"""Story replay network (the `network` event). Pure, seeded, never raises.
Nodes = busiest domains in a window; edges = hourly lead-lag (leadlag.lead_edge mechanism, hours instead of days).
Timing is as OBSERVED in the GDELT feed (sources.TIMING_NOTE)."""
import numpy as np
import pandas as pd
from scipy.stats import rankdata

from src.analysis import clusters, leadlag, sources
from src.config import SEED

MAX_HOURS = 168
MIN_NODE_ARTICLES = 3    # same floor as sources.MIN_ARTICLES / clusters.ROLE_MIN_ARTICLES
MAX_LAG_H = 12           # a lead of more than half a day is no longer 'the same wave'
SMOOTH_H = 3             # 3-hour box smooth: GDELT hour-binning jitter must not decide who leads
LEAD_MARGIN_H = 0.1      # peak |corr| must beat lag 0 by this (daily 0.05; 72 smoothed hourly points chance-correlate more)
FLOOR_H = 0.5            # practical floor (daily 0.2): smoothed independent hourly noise reaches 0.4-0.5 by chance; measured false-edge rate ~0.5%
MIN_SHIFT_H = 18         # null offsets 18..54 of 72h: >=18h from identity (keeps the trend out of the null), 37 distinct rotations
MAX_OUT = 3
NET_PERCENTILE = 99
MAX_EDGES = 80
LOW_NODES, LOW_EDGES, LOW_TOTAL = 6, 2, 40
FMT = "%Y-%m-%dT%H:%M"
EPOCH = "1970-01-01"


def _empty(start, hours):
    try:
        s = pd.Timestamp(start).tz_localize(None)
    except Exception:
        s = pd.Timestamp(EPOCH)
    if pd.isna(s):
        s = pd.Timestamp(EPOCH)
    return {"window": {"start": s.strftime(FMT), "end": (s + pd.Timedelta(hours=hours)).strftime(FMT)}, "hours": hours,
            "nodes": [], "edges": [], "low_confidence": True, "timing_note": sources.TIMING_NOTE}


def _unit(x):
    """sum-normalise, light smooth, centre, unit norm -> corr-like dot products. All-flat -> zeros (lead_edge skips)."""
    x = np.asarray(x, float)
    x = x / x.sum() if x.sum() > 0 else x
    x = np.convolve(x, np.ones(SMOOTH_H) / SMOOTH_H, mode="same")
    x = x - x.mean()
    nrm = np.linalg.norm(x)
    return x / nrm if nrm > 1e-12 else np.zeros_like(x)


def network_payload(dom_hourly, onset=None, hours=72, max_nodes=60, seed=SEED):
    """dom_hourly df[ts, domain, n] hourly, onset = lifecycle onset date (str/Timestamp/None) -> contract dict (no 'v').
    window = [start, start+hours): start = surge hour of the onset day (see _window_start). first_hour = hours after FIRST
    SIGHTING (earliest node = 0) of the domain's 2nd article in the window (as clusters.role_clusters). score = normalised
    min-rank (ties share the earlier rank) of first_hour (0 first .. 1 last). Edge a->b: hourly cross-correlation (+-12h) peaks at a lag >0 that beats
    lag 0 by 0.1, exceeds the 99th pct of 200 circular-shift maxima (offsets >=18h) and the 0.5 floor; a must be seen before b.
    weight = (corr - 0.5)/0.5. <=3 out-edges per node, <=40 total, strongest kept."""
    try:
        hours = int(min(max(int(hours), 1), MAX_HOURS))
    except Exception:
        hours = 72
    try:
        d = sources._clean(dom_hourly)
        if d.empty:
            return _empty(onset if onset is not None else EPOCH, hours)
        t0, on = sources.surge_window(d, onset, hours)
        d = d[(d["ts"] >= t0) & (d["ts"] < t0 + pd.Timedelta(hours=hours))].copy()
        roles = {r["id"]: r["role"] for r in clusters.role_rows(d, on)}
        d["h"] = ((d["ts"] - t0) // pd.Timedelta(hours=1)).astype(int)
        d = d.groupby(["domain", "h"], as_index=False)["n"].sum()
        total = float(d["n"].sum())
        art = d.groupby("domain")["n"].sum()
        art = art[art >= MIN_NODE_ARTICLES]
        if art.empty:
            return _empty(t0, hours)
        fs = sources.first_seen(d.assign(ts=t0 + pd.to_timedelta(d["h"], unit="h")))  # the shared 'first seen' rule (2nd article)
        fh = ((fs - t0) / pd.Timedelta(hours=1)).reindex(art.index)
        fh -= fh.min()  # 0 = the earliest ranked site, the same leader as sources.breakers
        order = art.iloc[np.lexsort((art.index.to_numpy(), -art.to_numpy()))]  # most articles, ties by name
        lead = sorted(art.index, key=lambda k: (fh[k], -art[k], k))[0]
        ids = list(order.index[:max_nodes])
        if lead not in ids:  # the leader is always on the map
            ids[-1] = lead
        top = art.reindex(ids)
        pos = {k: i for i, k in enumerate(ids)}
        s = d[d["domain"].isin(pos)]
        H = np.zeros((len(ids), hours))
        np.add.at(H, (s["domain"].map(pos).to_numpy(), s["h"].to_numpy()), s["n"].to_numpy())
        first = fh.reindex(ids).to_numpy(float)
        score = (rankdata(first, method="min") - 1) / max(len(ids) - 1, 1)
        U = [_unit(r) for r in H]
        cand = []
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = sorted((i, j), key=lambda k: ids[k])
                r = leadlag.lead_edge(U[a], U[b], seed, f"net|{ids[a]}|{ids[b]}", max_lag=MAX_LAG_H, margin=LEAD_MARGIN_H, min_shift=MIN_SHIFT_H, percentile=NET_PERCENTILE, floor=FLOOR_H)
                if not r:
                    continue
                src, dst = (a, b) if r[0] > 0 else (b, a)
                if first[src] < first[dst]:  # contract: a is seen before b
                    cand.append((min(1.0, (r[2] - FLOOR_H) / (1 - FLOOR_H)), src, dst, r[1]))
        cand.sort(key=lambda c: (-c[0], ids[c[1]], ids[c[2]]))
        out, edges = {}, []
        for w, src, dst, lag in cand:
            if len(edges) >= MAX_EDGES:
                break
            if out.get(src, 0) < MAX_OUT:
                out[src] = out.get(src, 0) + 1
                edges.append({"a": ids[src], "b": ids[dst], "lag_hours": float(lag), "weight": round(float(w), 3)})
        nodes = [{"id": k, "articles": int(top[k]), "first_hour": round(float(first[i]), 2), "score": round(float(score[i]), 3),
                  "role": roles.get(k, "oneoff"), "hourly": [int(v) for v in H[i]]} for i, k in enumerate(ids)]
        nodes.sort(key=lambda n: (n["first_hour"], -n["articles"], n["id"]))
        return {"window": {"start": t0.strftime(FMT), "end": (t0 + pd.Timedelta(hours=hours)).strftime(FMT)}, "hours": hours,
                "nodes": nodes, "edges": edges, "low_confidence": len(nodes) < LOW_NODES or len(edges) < LOW_EDGES or total < LOW_TOTAL,
                "timing_note": sources.TIMING_NOTE}
    except Exception:
        return _empty(EPOCH, hours)
