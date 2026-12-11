"""Story lifecycle (the `curve` and `lifecycle` events). Pure, NaN-safe, never raises on edge cases."""
import warnings

import numpy as np
import pandas as pd

from src.analysis import zscores
from src.config import SPIKE_MERGE_DAYS, Z_SPIKE, Z_WINDOW

BAND_SD = 2.0              # band = mean +- 2 sd of the previous Z_WINDOW (30) days; from the first wave's onset on it is HELD at its last
                           # pre-onset value (a rolling band would absorb the spike and balloon into a plateau covering the fade)
BAND_MIN_PAST = 5          # fewer valid past days -> band is null
MIN_DAYS = 14              # shorter series: no wave analysis (stage flat)
PERSIST_NONZERO = 0.90     # topic: nonzero on >= 90% of days ...
PERSIST_PEAK_RATIO = 3.0   # ... and peak/median < 3
WAVE_MIN_PEAK_Z = 8.0      # a cluster of z>2 days only counts as a wave if its peak z >= 8 (keeps flat Poisson noise from producing waves)
TAIL_AFTER_DAYS = 7        # tail_share = above-baseline volume after peak + 7 days
MIN_PEAK_COUNT = 10        # if counts are given, a wave peak needs >= 10 articles (tiny counts are noise)
HALF = 0.5                 # half-life: share back to baseline + HALF*(peak-baseline)


def _num(a):
    return None if not np.isfinite(a) else float(a)


def _band(s):
    n = len(s)
    padded = np.concatenate([np.full(Z_WINDOW, np.nan), s])
    w = np.lib.stride_tricks.sliding_window_view(padded, Z_WINDOW)[:n]  # w[t] = s[t-30:t], past only
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mu, sd = np.nanmean(w, axis=1), np.nanstd(w, axis=1, ddof=1)
    ok = np.isfinite(w).sum(axis=1) >= BAND_MIN_PAST
    sd = np.where(np.isfinite(sd), sd, 0.0)
    lo = np.where(ok, np.clip(mu - BAND_SD * sd, 0, None), np.nan)
    hi = np.where(ok, np.clip(mu + BAND_SD * sd, 0, None), np.nan)
    return lo, hi


def _hold_band(lo, hi, waves, idx):
    """From the first wave's onset on, freeze the band at its value on the day before the onset ('normal' = before the story). Past-only."""
    if not waves:
        return lo, hi
    a = int(idx.get_loc(pd.Timestamp(waves[0]["start"])))
    if a == 0:
        return lo, hi
    lo, hi = lo.copy(), hi.copy()
    lo[a:], hi[a:] = lo[a - 1], hi[a - 1]
    return lo, hi


def _robust_z(s):
    """Whole-series z from median/MAD (falls back to mean abs deviation when MAD is 0). Catches slow ramps the rolling z adapts to."""
    v = s[np.isfinite(s)]
    if len(v) < 3:
        return np.full(len(s), np.nan)
    med = np.median(v)
    sd = 1.4826 * np.median(np.abs(v - med)) or 1.2533 * np.mean(np.abs(v - med))  # MAD=0 (mostly-constant): mean abs deviation, which a lone spike barely inflates
    return (s - med) / sd if sd > 0 else np.full(len(s), np.nan)


def _day(ts):
    ts = pd.Timestamp(ts)
    return f"{ts:%b} {ts.day}"


def _days(k):
    return f"{k} day" + ("" if k == 1 else "s")


def _summary(kind, stage, onset, peak, ttp, hl, waves, main):
    if kind == "topic":
        return "A steady, ongoing topic with no single surge."
    if stage == "flat":
        return "No clear surge: coverage stays within its normal range."
    if stage == "rising":
        return f"Coverage is still climbing: it started on {_day(onset)} and has not peaked yet."
    if stage == "peaked":
        head = f"Coverage peaked on {_day(peak)}"
        return head + (f", {_days(ttp)} after it started." if ttp else ", the same day it started.")
    head = (f"A sharp one-day surge on {_day(peak)}" if ttp == 0
            else f"A surge that built for {_days(ttp)} to a peak on {_day(peak)}")
    head += f" that halved within {_days(hl)}" if hl is not None else " that has not yet halved"
    others = [w for i, w in enumerate(waves) if i != main]
    if len(others) == 1:
        o = others[0]
        head += f", with a smaller {'second' if o['start'] > waves[main]['start'] else 'earlier'} wave on {_day(o['peak'])}"
    elif others:
        head += f", with {len(others)} smaller waves"
    return head + "."


def _iso(idx, i):
    return idx[int(i)].strftime("%Y-%m-%d")


def analyze_story(dates, share=None, count=None, total=None):
    """-> {"curve": {...}, "lifecycle": {...}} matching the story event format. Give `share`, or `count`+`total`.
    Dates are reindexed to a full daily range; missing/NaN days stay NaN (null in the share/band lists).
    curve.band = 'normal range': mean +- 2 sd of the previous 30 days (past-only, null until 5 valid past days); from the first
    wave's onset on it is held at its value on the day before the onset, so the surge never inflates 'normal'."""
    d = pd.to_datetime(pd.Series(list(dates)), errors="coerce", utc=True).dt.tz_localize(None)
    ok = d.notna().to_numpy()
    d = d[ok]

    def col(x):
        a = np.full(len(ok), np.nan) if x is None else np.asarray(list(x), float)[: len(ok)]
        return np.pad(a, (0, len(ok) - len(a)), constant_values=np.nan)[ok]
    c, t, s = col(count), col(total), col(share)
    if share is None:
        with np.errstate(all="ignore"):
            s = np.where(np.isfinite(c) & np.isfinite(t) & (t > 0), c / t, np.nan)
    df = pd.DataFrame({"s": s, "c": c, "t": t}, index=d.dt.normalize().to_numpy()).sort_index()
    df = df[~df.index.duplicated()]
    if len(df):
        df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="D"))
    idx = df.index
    s, c, t = df["s"].to_numpy(float), df["c"].to_numpy(float), df["t"].to_numpy(float)
    s = np.where(np.isfinite(s) & (s >= 0), s, np.nan)
    lo, hi = _band(s)
    life = _lifecycle(idx, s, c if np.isfinite(c).any() else None)
    lo, hi = _hold_band(lo, hi, life["waves"], idx)
    curve = {"v": 1, "dates": [x.strftime("%Y-%m-%d") for x in idx], "share": [_num(x) for x in s],
             "count": [int(x) if np.isfinite(x) else 0 for x in c], "total": [int(x) if np.isfinite(x) else 0 for x in t],
             "band": {"lo": [_num(x) for x in lo], "hi": [_num(x) for x in hi]}}
    return {"curve": curve, "lifecycle": life}


def _lifecycle(idx, s, c=None):
    n = len(s)
    out = {"v": 1, "kind": "story", "stage": "flat", "onset": None, "peak": None, "peak_share": None,
           "time_to_peak_days": None, "half_life_days": None, "waves": [], "tail_share": None}
    fin = np.isfinite(s)
    flat = lambda: out.update(summary=_summary("story", "flat", None, None, None, None, [], 0)) or out
    if n < MIN_DAYS or fin.sum() < MIN_DAYS or not (s[fin] > 0).any():
        return flat()
    v = s[fin]
    if (v > 0).mean() >= PERSIST_NONZERO and v.max() / np.median(v) < PERSIST_PEAK_RATIO:
        out.update(kind="topic", stage="persistent", summary=_summary("topic", "persistent", None, None, None, None, [], 0))
        return out
    rz = _robust_z(s)
    z = np.fmax(zscores(s), rz)
    z = np.where(np.isfinite(z), z, -np.inf)
    clusters, cur = [], []
    for i in np.flatnonzero(z > Z_SPIKE):  # same merge rule as analysis.find_spikes
        if cur and i - cur[-1] > SPIKE_MERGE_DAYS:
            clusters.append(cur)
            cur = []
        cur.append(i)
    if cur:
        clusters.append(cur)
    clusters = [k for k in clusters if np.nanmax(rz[k]) >= WAVE_MIN_PEAK_Z
                and (c is None or np.nanmax(c[k]) >= MIN_PEAK_COUNT)]  # gate on the whole-series z: rolling z blows up on sparse windows
    for i, k in enumerate(clusters):  # onset = start of the unbroken z>2 run into the peak (a stray noisy day before it is not onset)
        p = k[int(np.argmax(s[k]))]
        a = p
        while a > 0 and z[a - 1] > Z_SPIKE:
            a -= 1
        clusters[i] = [x for x in k if x >= a]
    if not clusters:
        return flat()
    peaks = [k[int(np.argmax(s[k]))] for k in clusters]
    waves = [{"start": _iso(idx, k[0]), "peak": _iso(idx, p), "end": _iso(idx, k[-1]), "height_z": round(float(z[p]), 1)}
             for k, p in zip(clusters, peaks)]
    main = int(np.argmax([s[p] for p in peaks]))
    on, pk = clusters[main][0], peaks[main]
    mask = np.ones(n, bool)
    for k in clusters:
        mask[k] = False
    base_v = s[mask & fin]
    base = float(np.median(base_v)) if len(base_v) else 0.0
    ps = float(s[pk])
    half_level = base + HALF * (ps - base)
    after = np.flatnonzero(fin[pk + 1:] & (s[pk + 1:] <= half_level)) + pk + 1
    hl = None
    if len(after):
        j = after[0]
        prev = s[j - 1] if fin[j - 1] else s[j]
        frac = (prev - half_level) / (prev - s[j]) if prev > s[j] else 0.0  # interpolate the crossing
        hl = max(int(round(j - 1 - pk + frac)), 1)
    excess = np.clip(np.nan_to_num(s, nan=0.0) - base, 0, None)
    tail = float(excess[pk + TAIL_AFTER_DAYS + 1:].sum() / excess.sum()) if excess.sum() > 0 else 0.0
    last = n - 1
    prev = s[last - 1]
    recent = np.nanmean(s[-3:]) if fin[-3:].any() else np.nan
    before = np.nanmean(s[-6:-3]) if fin[-6:-3].any() else np.nan
    if pk == last and np.isfinite(prev) and s[last] > prev:
        stage = "rising"
    elif pk >= last - 1:
        stage = "peaked"
    elif z[last] > Z_SPIKE and recent > before:
        stage = "rising"  # a later wave is still building
    else:
        stage = "fading"
    ttp = int(pk - on)
    out.update(stage=stage, onset=_iso(idx, on), peak=_iso(idx, pk), peak_share=ps, time_to_peak_days=ttp,
               half_life_days=hl, waves=waves, tail_share=round(tail, 2),
               summary=_summary("story", stage, idx[on], idx[pk], ttp, hl, waves, main))
    return out
