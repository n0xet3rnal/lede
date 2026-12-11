"""Story sources (the `sources` event): concentration, breadth and 'breakers'. Pure; RNG injected; never raises.

Input df[ts, domain, n] (hourly or daily). Timing is as OBSERVED in the GDELT feed (GKG timestamps can reflect
GDELT discovery time, not publication), so 'breaker' means 'seen early in GDELT', not 'published first'.
"""
import numpy as np
import pandas as pd
from scipy.stats import rankdata

from src.config import SEED

MIN_ARTICLES = 3      # a domain needs >= this many articles inside a burst to be ranked in it (one stray hit != a source)
MIN_DOMAINS = 5       # a burst needs >= this many ranked domains, else it is skipped (ranks of 3 domains mean nothing)
N_SHUFFLES = 1000
MIN_BURSTS_P = 3      # p_leader only with >= this many usable bursts (and for domains seen in >= this many)
MAX_BREAKERS = 20
# Concentration (inverse Herfindahl = 'equivalent number of equally big sources'): below 8 equivalent sources, or the top 3
# domains carrying over half the articles, one or two outlets (typically a wire) drive the story. >=30 equivalent
# sources with the top 3 under 30% is a wide spread. Between: moderate. No data -> 'moderate' (neutral; low_confidence set).
CONC_EFF, CONC_TOP3 = 8, 0.5
BROAD_EFF, BROAD_TOP3 = 30, 0.3
BURST_MIN_TOTAL = MIN_ARTICLES * MIN_DOMAINS  # detection floor on articles/day
# ONE definition of 'who was first' shared by sources.breakers, network.network_payload and clusters.role_clusters:
#   window     = [surge hour - SURGE_LEAD_H, +SURGE_HOURS): the surge hour is the first hour (on the lifecycle onset day..+3d) whose
#                story total clearly exceeds the normal hourly level (_onset), see surge_window
#   first seen = the hour of a domain's FIRST_HITS-th article in that window (one stray background hit is not 'first'), see first_seen
#   ranked     = domains with >= MIN_ARTICLES articles in the window
SURGE_LEAD_H = 6
SURGE_HOURS = 72
FIRST_HITS = 2
TIMING_NOTE = "Order is as seen in the GDELT feed, not verified publication time"


def _clean(df):
    if df is None or not hasattr(df, "columns") or not {"ts", "domain", "n"} <= set(df.columns):
        return pd.DataFrame({"ts": pd.to_datetime([]), "domain": [], "n": []})
    d = df[["ts", "domain", "n"]].copy()
    d["ts"] = pd.to_datetime(d["ts"], errors="coerce", utc=True).dt.tz_localize(None)
    d["n"] = pd.to_numeric(d["n"], errors="coerce")
    d = d.dropna(subset=["ts", "domain", "n"])
    d = d[d["n"] > 0]
    d["domain"] = d["domain"].astype(str)
    return d.reset_index(drop=True)


def detect_bursts(d):
    """Days whose total > max(median+3*1.4826*MAD, 2*median, BURST_MIN_TOTAL); runs separated by <=1 quiet day merge."""
    if d.empty:
        return []
    day = d.groupby(d["ts"].dt.normalize())["n"].sum()
    day = day.reindex(pd.date_range(day.index.min(), day.index.max(), freq="D"), fill_value=0.0)
    med = float(np.median(day))
    mad = float(np.median(np.abs(day - med)))
    hot = np.flatnonzero(day.to_numpy() > max(med + 3 * 1.4826 * mad, 2 * med, BURST_MIN_TOTAL))
    out = []
    for i in hot:
        if out and i - out[-1][1] <= 2:
            out[-1][1] = i
        else:
            out.append([i, i])
    return [(day.index[a], day.index[b]) for a, b in out]


def _window(d, start, end):
    s, e = pd.Timestamp(start), pd.Timestamp(end)
    s = s.tz_localize(None) if s.tzinfo else s
    e = e.tz_localize(None) if e.tzinfo else e
    if e == e.normalize():  # date-only end = through the end of that day
        e = e + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
    return d[(d["ts"] >= s) & (d["ts"] <= e)]


ONSET_MIN_HOURLY = 3  # an hour only counts as 'surge onset' with at least this many articles in total


def _is_hourly(d):
    u = np.sort(d["ts"].unique())
    return len(u) > 1 and float(np.median(np.diff(u)) / np.timedelta64(1, "h")) < 12


def _onset(d, w):
    """First hour of the window whose total clearly exceeds the story's normal hourly level, else None.
    Background articles from BEFORE the surge must not decide who is 'first' (they are what a keyword always matches)."""
    h = d.groupby(d["ts"].dt.floor("h"))["n"].sum()
    h = h.reindex(pd.date_range(h.index.min(), h.index.max(), freq="h"), fill_value=0.0)
    med = float(np.median(h))
    mad = float(np.median(np.abs(h - med)))
    thr = max(med + 3 * 1.4826 * mad, 2 * med, ONSET_MIN_HOURLY)
    wh = w.groupby(w["ts"].dt.floor("h"))["n"].sum()
    hot = wh[wh > thr]
    return hot.index.min() if len(hot) else None


def surge_window(d, onset=None, hours=SURGE_HOURS):
    """d = cleaned hourly df, onset = lifecycle onset day (None ok) -> (t0, on): window start t0 = on - SURGE_LEAD_H, `on` = surge hour.
    No hot hour within onset day..+3d: t0 = on = the onset date 00:00 (no onset: the data's own surge hour, else its first hour)."""
    try:
        day = pd.Timestamp(onset).tz_localize(None).normalize() if onset is not None else None
    except Exception:
        day = None
    if day is not None and pd.isna(day):
        day = None
    hourly = _is_hourly(d)
    if day is None:
        on = _onset(d, d) if hourly else None
        t0 = pd.Timestamp(on - pd.Timedelta(hours=SURGE_LEAD_H) if on is not None else d["ts"].min()).floor("h")
        return t0, (pd.Timestamp(on) if on is not None else t0)
    w = d[(d["ts"] >= day) & (d["ts"] < day + pd.Timedelta(days=3))]
    on = _onset(d, w) if len(w) and hourly else None
    return (pd.Timestamp(on) - pd.Timedelta(hours=SURGE_LEAD_H), pd.Timestamp(on)) if on is not None else (day, day)


def first_seen(w, col="ts", hits=FIRST_HITS):
    """w df[col, domain, n] -> Series domain -> value of `col` at the domain's `hits`-th article (cumulative n); a domain that never
    reaches it falls back to its first row."""
    w = w.sort_values(["domain", col])
    cum = w.groupby("domain")["n"].cumsum()
    return w[col].where(cum >= hits).groupby(w["domain"]).min().fillna(w.groupby("domain")[col].min())


def breakers(d, bursts, rng, n_shuffles=N_SHUFFLES):
    """-> (list of all domain dicts incl. p_leader, n_usable_bursts). Score 0 = always first .. 1 = always last."""
    per = []  # per usable burst: (domains, norm_rank, lag_hours, articles)
    hourly = _is_hourly(d) if len(d) else False
    for s, e in bursts:
        try:
            w = _window(d, s, e)
        except Exception:
            continue
        if hourly and len(w):
            t0, on = surge_window(d, s)  # shared definition, see top of file
            w = d[(d["ts"] >= t0) & (d["ts"] < t0 + pd.Timedelta(hours=SURGE_HOURS))]
        g = w.groupby("domain").agg(art=("n", "sum"))
        g["first"] = first_seen(w)
        g = g[g["art"] >= MIN_ARTICLES]
        if len(g) < MIN_DOMAINS:
            continue
        r = rankdata(g["first"].astype("int64").to_numpy(), method="average")  # ties -> average rank
        lag = (g["first"] - g["first"].min()).dt.total_seconds().to_numpy() / 3600
        per.append((g.index.to_numpy(), (r - 1) / (len(g) - 1), lag, g["art"].to_numpy()))
    if not per:
        return [], 0
    doms = sorted({x for p in per for x in p[0]})
    ix = {x: i for i, x in enumerate(doms)}
    D = len(doms)
    cnt, tot, arts = np.zeros(D), np.zeros(D), np.zeros(D)
    lags = [[] for _ in range(D)]
    for names, nr, lag, art in per:
        j = np.array([ix[x] for x in names])
        cnt[j] += 1
        tot[j] += nr
        arts[j] += art
        for k, jj in enumerate(j):
            lags[jj].append(lag[k])
    score = tot / cnt
    p = np.full(D, np.nan)
    if len(per) >= MIN_BURSTS_P:
        nul = np.zeros((n_shuffles, D))
        for names, nr, _, _ in per:
            j = np.array([ix[x] for x in names])
            nul[:, j] += rng.permuted(np.tile(nr, (n_shuffles, 1)), axis=1)  # shuffle domain order within the burst
        nul /= np.maximum(cnt, 1)
        p = (1 + (nul <= score + 1e-9).sum(axis=0)) / (1 + n_shuffles)
        p[cnt < MIN_BURSTS_P] = np.nan
    out = [{"domain": x, "score": round(float(score[i]), 3), "median_lag_hours": round(float(np.median(lags[i])), 2),
            "bursts": int(cnt[i]), "articles": int(arts[i]),
            "p_leader": None if np.isnan(p[i]) else round(float(p[i]), 4)} for i, x in enumerate(doms)]
    out.sort(key=lambda r: (r["score"], r["median_lag_hours"], -r["articles"], r["domain"]))
    return out, len(per)


def analyze_sources(df, bursts=None, rng=None, top=MAX_BREAKERS):
    """Return the `sources` payload dict (plus low_confidence and per-breaker p_leader). Never raises on odd input."""
    rng = rng if rng is not None else np.random.default_rng(SEED)
    d = _clean(df)
    res = {"v": 1, "n_domains": 0, "effective_sources": 0.0, "top3_share": 0.0, "concentration": "moderate",
           "breakers": [], "timing_basis": "gdelt_observed", "timing_note": TIMING_NOTE, "breadth_by_day": [],
           "low_confidence": True}
    if d.empty:
        return res
    tot = d.groupby("domain")["n"].sum().sort_values(ascending=False)
    p = (tot / tot.sum()).to_numpy()
    eff, top3 = float(1 / np.sum(p ** 2)), float(p[:3].sum())
    res.update(n_domains=int(len(tot)), effective_sources=round(eff, 1), top3_share=round(top3, 3),
               concentration="concentrated" if top3 > CONC_TOP3 or eff < CONC_EFF
               else "broad" if eff >= BROAD_EFF and top3 < BROAD_TOP3 else "moderate")
    b = d.groupby(d["ts"].dt.normalize())["domain"].nunique()
    res["breadth_by_day"] = [{"date": t.date().isoformat(), "domains": int(v)} for t, v in b.items()]
    if bursts is None:
        bursts = detect_bursts(d)
    try:
        allb, nb = breakers(d, list(bursts), rng)
    except Exception:  # never raise on odd bursts
        allb, nb = [], 0
    res["breakers"] = allb[:top]
    res["low_confidence"] = nb < MIN_BURSTS_P
    return res
