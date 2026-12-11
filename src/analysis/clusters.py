"""Cluster views of a story's domain network (the `clusters` event). Pure; seed injected; never raises on odd input.
  roles   - free: first-seen hour vs surge onset + persistence, from the cached hourly domain data
  tone    - per-domain mean tone -> negative/neutral/positive framing bands
  angles  - domain x theme TF-IDF cosine graph -> Louvain communities labelled by distinguishing themes
Timing is as OBSERVED in the GDELT feed (see sources.TIMING_NOTE)."""
import re

import networkx as nx
import numpy as np
import pandas as pd

from src.analysis import sources
from src.config import SEED

# --- roles: hours after surge onset of the domain's first article ---
BREAKER_HOURS = sources.SURGE_LEAD_H        # seen within 6h of onset = breaker (the wire/leader tier; matches the network replay's first wave)
FAST_HOURS = 24          # within the first day = fast follower; later = late amplifier
ROLE_FIRST_HITS = sources.FIRST_HITS      # 'first seen' = hour of the domain's 2nd article: one stray background hit (keyword always matches some) must not make a breaker
ROLE_MIN_ARTICLES = 3    # fewer articles than this (same floor as sources.MIN_ARTICLES) = one-off mention, whenever it appeared
LATE_MIN_DAYS = 2        # a late domain seen on one day only and in < 3 distinct hours is a one-off, not an amplifier
LATE_MIN_HOURS = 3
MAX_ROLE_NODES = 100

# --- tone ---
TONE_MIN_N = 3           # a domain needs >= 3 articles in the window to get a tone (a mean of 1-2 is noise)
TONE_BAND_SD = 0.5       # band edge = window article-weighted mean +- 0.5 sd of the domain means: ~38% of a normal sits outside
TONE_MIN_DOMAINS = 6     # fewer domains with a tone, or fewer articles than TONE_MIN_TOTAL: flagged low_confidence
TONE_MIN_TOTAL = 40
TONE_MIN_SPREAD = 0.3    # sd of domain means below this (tone points) = everybody sounds alike -> all 'neutral'
MAX_TONE_NODES = 60

# --- angles ---
MAX_NODES = 30
MAX_COMMUNITIES = 8
GENERIC_FRAC = 0.6       # a theme present in > 60% of domains does not distinguish anyone (e.g. TAX_FNCACT)
MIN_THEME_N = 3          # theme needs >= 3 mentions overall and >= 2 domains to link anyone
MIN_THEME_DOMAINS = 2
SIM_MIN = 0.25           # cosine edge floor
TOP_K = 5                # each node keeps its 5 strongest neighbours (union of both directions)
ANGLE_MIN_DOMAINS = 6
ANGLE_MIN_MODULARITY = 0.15  # below this, communities are not distinguishable from one blob -> low_confidence
LABEL_THEMES = 3

ROLES = ("breaker", "fast", "late", "oneoff")


def _empty_roles(window=None):
    return {"window": window, "nodes": [], "counts": {r: 0 for r in ROLES}}


def role_rows(d, on):
    """d = cleaned hourly df already cut to the surge window (sources.surge_window), on = surge hour -> [{id,role,first_hour,days_active,articles}].
    first_hour = hours after `on` of the domain's 2nd article (sources.first_seen). A domain with no coverage in the window is absent (not rated)."""
    if d.empty:
        return []
    # built-in "nunique" on precomputed columns: ~20x faster than a Python lambda per domain
    g = d.assign(_day=d["ts"].dt.normalize(), _hr=d["ts"].dt.floor("h")).groupby("domain").agg(art=("n", "sum"), days=("_day", "nunique"), hours=("_hr", "nunique"))
    g["first"] = sources.first_seen(d)
    out = []
    for dom_, r in g.iterrows():
        fh = float((r["first"] - on) / pd.Timedelta(hours=1))
        if r["art"] < ROLE_MIN_ARTICLES:
            role = "oneoff"
        elif fh <= BREAKER_HOURS:
            role = "breaker"
        elif fh <= FAST_HOURS:
            role = "fast"
        else:
            role = "late" if (r["days"] >= LATE_MIN_DAYS or r["hours"] >= LATE_MIN_HOURS) else "oneoff"
        out.append({"id": dom_, "role": role, "first_hour": round(fh, 2), "days_active": int(r["days"]), "articles": int(r["art"])})
    out.sort(key=lambda x: (x["first_hour"], -x["articles"], x["id"]))
    return out


def role_clusters(dom, onset=None):
    """dom df[ts, domain, n] hourly, onset = lifecycle onset day -> {window:{start,end,hours}, nodes:[{id,role,first_hour,days_active,articles}], counts}.
    Roles are judged INSIDE the surge window (sources.surge_window: surge hour - 6h, +72h) relative to the surge hour, so background chatter
    before the surge cannot make everyone 'late'. Counts describe that window only. Never raises."""
    try:
        d = sources._clean(dom)
        if d.empty:
            return _empty_roles()
        t0, on = sources.surge_window(d, onset)
        e = t0 + pd.Timedelta(hours=sources.SURGE_HOURS)
        win = {"start": t0.strftime("%Y-%m-%dT%H:%M"), "end": e.strftime("%Y-%m-%dT%H:%M"), "hours": sources.SURGE_HOURS}
        out = role_rows(d[(d["ts"] >= t0) & (d["ts"] < e)], on)
        counts = {r: sum(x["role"] == r for x in out) for r in ROLES}
        # keep the informative ones when truncating: everything but one-offs first, by articles
        keep = sorted(out, key=lambda x: (x["role"] == "oneoff", -x["articles"], x["id"]))[:MAX_ROLE_NODES]
        return {"window": win, "nodes": sorted(keep, key=lambda x: (x["first_hour"], x["id"])), "counts": counts}
    except Exception:
        return _empty_roles()


def _tone_empty(status):
    return {"status": status, "nodes": [], "bands": {"negative": 0, "neutral": 0, "positive": 0}, "spread": 0.0}


def tone_clusters(df):
    """df[day, domain, n, tone_sum, tone_sumsq] (None = tier not loaded) -> tone payload part. Never raises."""
    if df is None:
        return _tone_empty("not_loaded")
    try:
        d = df[["domain", "n", "tone_sum", "tone_sumsq"]].copy()
        for c in ("n", "tone_sum", "tone_sumsq"):
            d[c] = pd.to_numeric(d[c], errors="coerce")
        d = d.dropna()
        d = d[d["n"] > 0]
        g = d.groupby("domain")[["n", "tone_sum", "tone_sumsq"]].sum()
        g = g[g["n"] >= TONE_MIN_N]
        if g.empty:
            return _tone_empty("low_confidence")
        mean = g["tone_sum"] / g["n"]
        var = ((g["tone_sumsq"] - g["n"] * mean ** 2) / (g["n"] - 1)).clip(lower=0)  # sample variance from sums
        mu = float(g["tone_sum"].sum() / g["n"].sum())  # article-weighted window mean
        spread = float(mean.std(ddof=0)) if len(mean) > 1 else 0.0
        edge = TONE_BAND_SD * spread
        band = pd.Series("neutral", index=mean.index)
        if spread >= TONE_MIN_SPREAD:
            band[mean < mu - edge] = "negative"
            band[mean > mu + edge] = "positive"
        nodes = [{"id": k, "mean": round(float(mean[k]), 3), "std": round(float(np.sqrt(var[k])), 3), "n": int(g.loc[k, "n"]),
                  "band": band[k]} for k in g.sort_values(["n"], ascending=False).index[:MAX_TONE_NODES]]
        bands = {b: int((band == b).sum()) for b in ("negative", "neutral", "positive")}
        ok = len(g) >= TONE_MIN_DOMAINS and g["n"].sum() >= TONE_MIN_TOTAL
        return {"status": "ok" if ok else "low_confidence", "nodes": nodes, "bands": bands, "spread": round(spread, 3)}
    except Exception:
        return _tone_empty("low_confidence")


def theme_label(code):
    """'WB_696_PUBLIC_SECTOR' -> 'Public sector'; 'TAX_FNCACT_GOVERNOR' -> 'Governor'; 'ECON_STOCKMARKET' -> 'Econ stockmarket'."""
    s = re.sub(r"^(WB_\d+|TAX_FNCACT|EPU_CATS|EPU_POLICY)_", "", str(code)).replace("_", " ").strip().lower()
    return s[:1].upper() + s[1:] if s else str(code)


def _angles_empty(status):
    return {"status": status, "nodes": [], "edges": [], "clusters": [], "low_confidence": True}


def angle_clusters(theme, articles=None, seed=SEED):
    """theme df[domain, theme, n] (None = not loaded); articles optional Series domain -> article count (node size).
    -> angles payload part. Deterministic for a given seed. Never raises."""
    if theme is None:
        return _angles_empty("not_loaded")
    try:
        t = theme[["domain", "theme", "n"]].copy()
        t["n"] = pd.to_numeric(t["n"], errors="coerce")
        t = t.dropna()
        t = t[t["n"] > 0].groupby(["domain", "theme"], as_index=False)["n"].sum()
        if t.empty:
            return _angles_empty("low_confidence")
        nd = t["domain"].nunique()
        pres = t.groupby("theme").agg(dn=("domain", "nunique"), tot=("n", "sum"))
        keep = pres[(pres["dn"] / nd <= GENERIC_FRAC) & (pres["tot"] >= MIN_THEME_N) & (pres["dn"] >= MIN_THEME_DOMAINS)].index
        t = t[t["theme"].isin(keep)]
        if t.empty:
            return _angles_empty("low_confidence")
        top = t.groupby("domain")["n"].sum().sort_values(ascending=False).index[:MAX_NODES]
        m = t[t["domain"].isin(top)].pivot_table(index="domain", columns="theme", values="n", aggfunc="sum", fill_value=0).sort_index()
        if len(m) < 2:
            return _angles_empty("low_confidence")
        X = m.to_numpy(float)
        tf = np.log1p(X)
        idf = np.log((1 + len(m)) / (1 + (X > 0).sum(axis=0))) + 1
        W = tf * idf
        W /= np.maximum(np.linalg.norm(W, axis=1, keepdims=True), 1e-12)
        S = W @ W.T
        ids = list(m.index)
        edges = set()
        for i in range(len(ids)):
            s = S[i].copy()
            s[i] = -1
            for j in np.argsort(-s, kind="stable")[:TOP_K]:
                if s[j] >= SIM_MIN:
                    edges.add((min(i, j), max(i, j)))
        g = nx.Graph()
        g.add_nodes_from(range(len(ids)))
        g.add_weighted_edges_from((a, b, float(S[a, b])) for a, b in sorted(edges))
        parts = nx.community.louvain_communities(g, weight="weight", seed=seed)  # same helper pattern as analysis._louvain
        parts = sorted((sorted(p) for p in parts), key=lambda p: (-len(p), p[0]))
        main = [p for p in parts if len(p) >= 2][:MAX_COMMUNITIES]
        rest = sorted(i for p in parts if p not in main for i in p)
        groups = main + ([rest] if rest else [])
        mod = nx.community.modularity(g, [set(p) for p in parts], weight="weight") if edges else 0.0
        centre = W.mean(axis=0)
        cols = list(m.columns)
        clusters, cl = [], {}
        for k, p in enumerate(groups):
            is_other = bool(rest) and p is rest
            for i in p:
                cl[i] = k
            top3 = [] if is_other else [cols[j] for j in np.argsort(-(W[p].mean(axis=0) - centre), kind="stable")[:LABEL_THEMES]
                                        if W[p].mean(axis=0)[j] - centre[j] > 0]
            clusters.append({"id": k, "label": "Other" if is_other else ", ".join(theme_label(c) for c in top3) or "Mixed",
                             "top_themes": [theme_label(c) for c in top3], "size": len(p)})
        art = (articles.reindex(ids) if articles is not None else m.sum(axis=1)).fillna(0)
        nodes = [{"id": ids[i], "cluster": cl[i], "articles": int(art.iloc[i])} for i in range(len(ids))]
        ed = [{"a": ids[a], "b": ids[b], "sim": round(float(S[a, b]), 3)} for a, b in sorted(edges)]
        low = len(ids) < ANGLE_MIN_DOMAINS or mod < ANGLE_MIN_MODULARITY
        return {"status": "low_confidence" if low else "ok", "nodes": nodes, "edges": ed, "clusters": clusters, "low_confidence": low}
    except Exception:
        return _angles_empty("low_confidence")


def clusters_payload(window, dom, tone=None, theme=None, billing=None, seed=SEED, onset=None):
    """Assemble the `clusters` event payload (without v). window {start,end,days}; tone/theme None = not loaded."""
    articles = None
    if tone is not None and len(tone):
        articles = tone.groupby("domain")["n"].sum()
    return {"window": window, "roles": role_clusters(dom, onset), "tone": tone_clusters(tone),
            "angles": angle_clusters(theme, articles, seed),
            "billing": billing or {"estimate_bytes": 0, "billed_bytes": 0, "tier": None}}
