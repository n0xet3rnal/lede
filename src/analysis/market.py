"""Event study: do attention surges precede unusual volume / price moves? Pure (seeded RNG), never raises on odd data.
Window = next WIN trading days strictly after the event's UTC date. Baseline = random non-overlapping-with-events windows."""
import numpy as np
import pandas as pd

from src.config import SEED

WIN = 3
VOL_LOOKBACK = 20
VOL_MIN_HIST = 5
MIN_EVENTS = 15
ALPHA = 0.05


def _prep(prices):
    df = prices.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    dates = pd.DatetimeIndex(pd.to_datetime(df["date"])).normalize()
    close = df["close"].to_numpy(float)
    vol = df["volume"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        absret = np.abs(close[1:] / close[:-1] - 1)
    absret = np.concatenate([[np.nan], absret])
    v = pd.Series(vol)
    med = v.shift(1).rolling(VOL_LOOKBACK, min_periods=VOL_MIN_HIST).median()  # past-only
    with np.errstate(divide="ignore", invalid="ignore"):
        abn = (v / med).where(med > 0).to_numpy(float)
    return dates, absret, abn


def first_trading_after(dates, event):
    """Index of the first trading day strictly after the UTC date `event` (weekends/holidays = missing dates)."""
    return int(dates.searchsorted(pd.Timestamp(event).normalize(), side="right"))


def _win_stats(arr):
    n = len(arr)
    out = np.full(n, np.nan)
    for s in range(n - WIN + 1):
        w = arr[s:s + WIN]
        if np.isfinite(w).all():
            out[s] = w.mean()
    return out


def _metric(stat, starts, n_shuffles, rng, test):
    ev = stat[starts] if len(starts) else np.array([])
    ev = ev[np.isfinite(ev)]
    res = {"mean": float(ev.mean()) if len(ev) else None, "p": None, "ratio": None, "effect": None, "base": None}
    m = len(stat)
    blocked = np.zeros(m, bool)
    for s in starts:
        blocked[max(0, s - WIN + 1):s + WIN] = True
    valid = np.flatnonzero(np.isfinite(stat) & ~blocked)
    if len(valid) == 0 or len(ev) == 0:
        return res
    base = stat[valid]
    res["base"] = float(base.mean())
    if res["base"] > 0:
        res["ratio"] = res["mean"] / res["base"]
    if test:
        null = stat[rng.choice(valid, size=(n_shuffles, len(ev)))].mean(axis=1)
        sd = null.std()
        res["effect"] = float((res["mean"] - null.mean()) / sd) if sd > 0 else None
        res["p"] = float((1 + (null >= res["mean"]).sum()) / (n_shuffles + 1))
    return res


def event_study(prices, events, n_shuffles=10000, seed=SEED, exploratory=False):
    """events: UTC dates. Returns stats dict (p-values None when underpowered)."""
    out = {"n_events": 0, "underpowered": True, "exploratory": bool(exploratory), "n_shuffles": n_shuffles,
           "abn_volume_mean": None, "p_abn_volume": None, "abs_return_mean": None, "p_abs_return": None,
           "abn_volume_ratio": None, "abs_return_ratio": None, "abn_volume_effect": None, "abs_return_effect": None}
    if prices is None or len(prices) < 2:
        return out
    dates, absret, abn = _prep(prices)
    starts = sorted({first_trading_after(dates, e) for e in events if pd.notna(e)})
    starts = [s for s in starts if s + WIN <= len(dates)]
    n = len(starts)
    out["n_events"] = n
    out["underpowered"] = n < MIN_EVENTS
    test = not out["underpowered"] and n_shuffles > 0
    rng = np.random.default_rng(seed)
    for key, arr in (("abn_volume", abn), ("abs_return", absret)):
        r = _metric(_win_stats(arr), starts, n_shuffles, rng, test)
        out[key + "_mean"], out["p_" + key] = r["mean"], r["p"]
        out[key + "_ratio"], out[key + "_effect"] = r["ratio"], r["effect"]
    return out


def _r(x, k):
    return None if x is None or not np.isfinite(x) else round(float(x), k)


def _day(d):
    d = pd.Timestamp(d)
    return f"{d:%b} {d.day}"


def _verdict(st, events, exploratory):
    n = st["n_events"]
    noun = "attention surge" if n == 1 else "attention surges"
    ab, ar = st["abn_volume_mean"], st["abs_return_mean"]
    vol = ""
    if ab is not None:
        x = f"about normal" if 0.9 <= ab <= 1.1 else f"about {ab:.1f}x normal"
        when = f"after the {_day(events[0])} surge" if n == 1 else "after each surge, on average"
        vol = f" Volume ran {x} in the 3 trading days {when}."
    if n == 0:
        s = "No attention surges had market data to compare."
    elif st["underpowered"]:
        s = f"{n} {noun}: too few to test.{vol}"
    else:
        hits = [name for name, p in (("trading volume", st["p_abn_volume"]), ("price moves", st["p_abs_return"]))
                if p is not None and p < ALPHA]
        if hits:
            s = (f"{n} {noun}. {' and '.join(hits).capitalize()} in the 3 trading days after were larger than "
                 f"on random days.{vol} This is an association, not evidence of cause.")
        else:
            s = f"{n} {noun}: no clear effect on volume or price moves compared with random days.{vol}"
    return ("Exploratory: " + s) if exploratory else s


def market_payload(ticker, events, prices_or_error, n_shuffles=10000, seed=SEED, exploratory=False):
    """The `market` event payload. prices_or_error: DataFrame, or an Exception / None -> 'unavailable'."""
    evs = sorted({pd.Timestamp(e).normalize() for e in (events if events is not None else [])})
    iso = [e.strftime("%Y-%m-%d") for e in evs]
    blank = {"n_events": len(evs), "underpowered": len(evs) < MIN_EVENTS, "abn_volume_mean": None,
             "p_abn_volume": None, "abs_return_mean": None, "p_abs_return": None, "n_shuffles": 0}
    base = {"v": 1, "ticker": ticker or None, "series": [], "events": iso}
    if not ticker:
        return {**base, "status": "no_ticker", "stats": blank, "verdict": "No ticker given, so no market comparison."}
    if not isinstance(prices_or_error, pd.DataFrame) or len(prices_or_error) < 2:
        why = f" ({prices_or_error})" if isinstance(prices_or_error, Exception) and str(prices_or_error) else ""
        return {**base, "status": "unavailable", "stats": blank,
                "verdict": f"Market data for {ticker} is unavailable right now{why}."}
    st = event_study(prices_or_error, evs, n_shuffles, seed, exploratory)
    dates, _, abn = _prep(prices_or_error)
    df = prices_or_error.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    series = [{"date": d.strftime("%Y-%m-%d"), "close": _r(c, 4),
               "volume": None if not np.isfinite(v) else int(v), "abn_volume": _r(a, 3)}
              for d, c, v, a in zip(dates, df["close"], df["volume"].astype(float), abn)]
    stats = {"n_events": st["n_events"], "underpowered": st["underpowered"],
             "abn_volume_mean": _r(st["abn_volume_mean"], 3), "p_abn_volume": _r(st["p_abn_volume"], 4),
             "abs_return_mean": _r(st["abs_return_mean"], 4), "p_abs_return": _r(st["p_abs_return"], 4),
             "n_shuffles": n_shuffles}
    return {**base, "status": "ok", "series": series, "stats": stats,
            "verdict": _verdict(st, [e for e in evs if first_trading_after(dates, e) + WIN <= len(dates)], exploratory)}
