"""Daily prices with an on-disk per-ticker cache. yfinance is imported lazily, only by the default fetch."""
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone

import pandas as pd

TICKER_RE = re.compile(r"^[A-Z0-9.\-^=]{1,12}$")
FETCH_TIMEOUT = 15  # seconds, passed to yfinance
DAY = pd.Timedelta(days=1)
COLS = ["date", "close", "volume"]


class MarketUnavailable(Exception):
    pass


def _d(x):
    t = pd.Timestamp(x)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.normalize()


def _yf_fetch(ticker, start, end):
    try:
        import yfinance as yf  # lazy: optional dependency
    except ImportError as e:
        raise MarketUnavailable("yfinance is not installed") from e
    df = yf.download(ticker, start=start.strftime("%Y-%m-%d"), end=(end + DAY).strftime("%Y-%m-%d"),
                     progress=False, auto_adjust=False, timeout=FETCH_TIMEOUT, threads=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.reset_index().rename(columns={"Date": "date", "Close": "close", "Volume": "volume"})
    return df[COLS]


def _norm(df):
    if df is None or len(df) == 0:
        return pd.DataFrame({"date": pd.to_datetime([]), "close": [], "volume": []})
    dt = pd.to_datetime(df["date"])
    if dt.dt.tz is not None:
        dt = dt.dt.tz_convert("UTC").dt.tz_localize(None)
    out = pd.DataFrame({"date": dt.dt.normalize().values,
                        "close": pd.to_numeric(df["close"], errors="coerce").values,
                        "volume": pd.to_numeric(df["volume"], errors="coerce").values})
    out = out.dropna(subset=["date", "close"]).drop_duplicates("date", keep="last")
    return out.sort_values("date").reset_index(drop=True)


def _load(path):
    try:
        with open(path) as f:
            c = json.load(f)
        return _d(c["start"]), _d(c["end"]), _norm(pd.DataFrame(c["rows"], columns=COLS))
    except (OSError, ValueError, KeyError, TypeError):
        return None  # missing or corrupt: refetch


def get_prices(ticker, start, end, fetch=None, cache_dir="cache/market"):
    """-> DataFrame[date, close, volume]; fetch(ticker, start, end) -> DataFrame is injectable."""
    if not isinstance(ticker, str) or not TICKER_RE.match(ticker):
        raise MarketUnavailable(f"invalid ticker {ticker!r}")
    start, end = _d(start), _d(end)
    if end < start:
        raise MarketUnavailable("end before start")
    fetch = fetch or _yf_fetch
    path = os.path.join(cache_dir, ticker + ".json")
    cached = _load(path)
    # coverage is planned only up to yesterday so a later call can extend to new days without refetching the past
    want_end = min(end, _d(datetime.now(timezone.utc).date() - timedelta(days=1)))
    rows = _norm(None)
    if want_end < start:
        gaps = []
    elif cached is None:
        gaps, ns, ne = [(start, want_end)], start, want_end
    else:
        cs, ce, rows = cached
        ns, ne = min(start, cs), max(want_end, ce)
        gaps = ([(ns, cs - DAY)] if ns < cs else []) + ([(ce + DAY, ne)] if ne > ce else [])
    if gaps:
        parts = [rows]
        for a, b in gaps:
            try:
                parts.append(_norm(fetch(ticker, a, b)))
            except MarketUnavailable:
                raise
            except Exception as e:  # network, rate limit, parse...
                raise MarketUnavailable(f"fetch failed for {ticker}: {type(e).__name__}: {e}") from e
        rows = _norm(pd.concat(parts, ignore_index=True))
        if rows.empty:
            raise MarketUnavailable(f"no price data for {ticker}")
        os.makedirs(cache_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache_dir, suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump({"start": ns.strftime("%Y-%m-%d"), "end": ne.strftime("%Y-%m-%d"),
                       "rows": [[d.strftime("%Y-%m-%d"), c, None if v != v else v]
                                for d, c, v in rows.itertuples(index=False)]}, f)
        os.replace(tmp, path)
    elif cached is not None:
        rows = cached[2]
    out = rows[(rows.date >= start) & (rows.date <= end)].reset_index(drop=True)
    if out.empty:
        raise MarketUnavailable(f"no price data for {ticker} in range")
    return out
