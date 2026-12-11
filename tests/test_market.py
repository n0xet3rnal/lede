"""MK-01..: market event study + price cache (S3-01..S3-05). Fully offline: yfinance must never be imported."""
import json
import sys

import numpy as np
import pandas as pd
import pytest

from src.analysis.market import event_study, first_trading_after, market_payload
from src.market_data import MarketUnavailable, get_prices

pytestmark = pytest.mark.stage3


def make_prices(n=250, seed=0, start="2026-01-05", ret_scale=0.01, plant=None, events_idx=()):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=n)
    ret = rng.normal(0, ret_scale, n)
    vol = np.exp(rng.normal(0, 0.2, n)) * 1e6
    for e in events_idx:
        for k in (1, 2, 3):
            if e + k < n and plant:
                ret[e + k] *= plant
    close = 100 * np.cumprod(1 + ret)
    return pd.DataFrame({"date": dates, "close": close, "volume": vol})


# --- MK-01 (S3-01) statistic vs hand reference; effect on day t is not counted
def test_mk01_hand_reference_and_t_excluded():
    dates = pd.bdate_range("2026-03-02", periods=30)
    close = np.full(30, 100.0)
    vol = np.full(30, 1000.0)
    ev = 25  # event date index
    close[ev + 1], close[ev + 2], close[ev + 3] = 101.0, 101.0 * 0.98, 101.0 * 0.98 * 1.03
    vol[ev + 1:ev + 4] = [2000, 3000, 1000]
    df = pd.DataFrame({"date": dates, "close": close, "volume": vol})
    # day-t-only effect (huge move and volume on the event date itself)
    df2 = df.copy()
    df2.loc[ev, "close"] = 150.0
    df2.loc[ev, "volume"] = 9e6
    # closes after ev shift with the jump: restore relative path so t+1 return stays comparable is not needed:
    # compare only the volume stat (unaffected by prices) and return stat on windows t+2..t+3
    r = event_study(df, [dates[ev]], n_shuffles=0)
    ref_ret = np.mean([0.01, 0.02, 0.03])
    assert r["abs_return_mean"] == pytest.approx(ref_ret)
    assert r["abn_volume_mean"] == pytest.approx(np.mean([2.0, 3.0, 1.0]))
    r2 = event_study(df2, [dates[ev]], n_shuffles=0)
    assert r2["abn_volume_mean"] == pytest.approx(np.mean([2.0, 3.0, 1.0]))  # day-t volume spike not counted
    vol3 = vol.copy()
    vol3[ev] = 9e6
    r3 = event_study(pd.DataFrame({"date": dates, "close": close, "volume": vol3}), [dates[ev]], n_shuffles=0)
    assert r3["abn_volume_mean"] == pytest.approx(np.mean([2.0, 3.0, 1.0]))


def test_mk01b_abn_volume_is_past_only():
    dates = pd.bdate_range("2026-03-02", periods=40)
    vol = np.full(40, 1000.0)
    vol[30:33] = 5000  # spike inside window must not contaminate its own baseline
    df = pd.DataFrame({"date": dates, "close": 100.0, "volume": vol})
    r = event_study(df, [dates[29]], n_shuffles=0)
    assert r["abn_volume_mean"] == pytest.approx(5.0)


# --- MK-02 (S3-02) date mapping
def test_mk02_date_mapping_weekend_holiday():
    dates = pd.bdate_range("2026-03-02", "2026-03-27").delete(5)  # drop Mon 2026-03-09 (holiday)
    assert 9 not in dates.day
    idx = lambda s: dates[first_trading_after(dates, s)].strftime("%Y-%m-%d")
    assert idx("2026-03-04") == "2026-03-05"   # weekday -> next day (strictly after)
    assert idx("2026-03-06") == "2026-03-10"   # Fri -> skips weekend AND missing Monday
    assert idx("2026-03-07") == "2026-03-10"   # Sat
    assert idx("2026-03-08") == "2026-03-10"   # Sun
    assert idx("2026-03-09") == "2026-03-10"   # the holiday itself
    assert idx("2026-03-02 23:59") == "2026-03-03"
    assert first_trading_after(dates, "2026-03-27") == len(dates)  # after the data
    assert first_trading_after(dates, "2026-01-01") == 0


# --- MK-03 (S3-03) calibration
def test_mk03_calibration_no_effect():
    sims, hits = 300, 0
    for i in range(sims):
        rng = np.random.default_rng(1000 + i)
        df = make_prices(n=300, seed=i)
        ev = rng.choice(np.arange(25, 290), 20, replace=False)
        r = event_study(df, df.date.iloc[ev], n_shuffles=500, seed=i)
        assert not r["underpowered"] and r["p_abs_return"] is not None
        hits += r["p_abs_return"] < 0.05
    assert 0.02 <= hits / sims <= 0.10, hits / sims


# --- MK-04 (S3-04) power
def test_mk04_power_doubled_abs_returns():
    sims, hits = 100, 0
    for i in range(sims):
        rng = np.random.default_rng(5000 + i)
        ev = np.sort(rng.choice(np.arange(25, 280, 8), 20, replace=False))
        df = make_prices(n=300, seed=i, plant=2.0, events_idx=ev)
        r = event_study(df, df.date.iloc[ev], n_shuffles=500, seed=i)
        hits += r["p_abs_return"] < 0.05
    assert hits / sims >= 0.80, hits / sims


# --- MK-05 (S3-05) underpowered + exploratory
def test_mk05_underpowered_nulls_and_exploratory():
    df = make_prices(seed=3)
    evs = df.date.iloc[[40, 80, 120, 160, 200]]
    r = event_study(df, evs, n_shuffles=200)
    assert r["underpowered"] and r["p_abn_volume"] is None and r["p_abs_return"] is None
    assert r["abs_return_mean"] is not None and r["abs_return_ratio"] is not None
    evs15 = df.date.iloc[np.arange(30, 240, 14)]  # 15 events -> reported
    r15 = event_study(df, evs15, n_shuffles=200)
    assert r15["n_events"] == 15 and not r15["underpowered"] and r15["p_abs_return"] is not None
    r14 = event_study(df, evs15[:14], n_shuffles=200)
    assert r14["underpowered"] and r14["p_abs_return"] is None
    p = market_payload("NVDA", evs, df, n_shuffles=200, exploratory=True)
    assert p["verdict"].startswith("Exploratory: ")
    assert p["stats"]["underpowered"] and p["stats"]["p_abs_return"] is None


def test_mk06_edge_cases_never_raise():
    df = make_prices(n=10)
    assert event_study(df, [], n_shuffles=10)["n_events"] == 0
    assert event_study(df, ["2030-01-01"], n_shuffles=10)["n_events"] == 0  # window beyond data dropped
    assert event_study(df.iloc[:1], ["2026-01-05"])["n_events"] == 0
    z = df.assign(volume=0.0)
    assert event_study(z, [df.date.iloc[7 - 5]], n_shuffles=10)["abn_volume_mean"] is None
    n = df.assign(close=np.nan)
    event_study(n, [df.date.iloc[2]], n_shuffles=10)


def test_mk07_determinism():
    df = make_prices(seed=9)
    evs = df.date.iloc[np.arange(30, 240, 10)]
    a = event_study(df, evs, n_shuffles=300, seed=7)
    assert a == event_study(df, evs, n_shuffles=300, seed=7)


# --- payload + verdict
def test_mk08_payload_shape_matches_sample():
    sample = json.load(open("tests/fixtures/sample_story.json"))
    ref = [e for e in sample if e["type"] == "market"][0]["payload"]
    df = make_prices(n=60, seed=1)
    p = market_payload("NVDA", [df.date.iloc[30]], df, n_shuffles=50)
    assert set(p) == set(ref) and set(p["stats"]) == set(ref["stats"]) and set(p["series"][0]) == set(ref["series"][0])
    assert p["status"] == "ok" and p["v"] == 1 and p["events"] == [df.date.iloc[30].strftime("%Y-%m-%d")]
    json.dumps(p)  # JSON-safe (no numpy / NaN types)
    for status, pl in (("no_ticker", market_payload(None, [], None)),
                       ("unavailable", market_payload("NVDA", [], MarketUnavailable("boom")))):
        assert pl["status"] == status and set(pl) == set(ref) and set(pl["stats"]) == set(ref["stats"])
        json.dumps(pl)
    assert "boom" in market_payload("NVDA", [], MarketUnavailable("boom"))["verdict"]


def test_mk09_verdict_golden():
    dates = pd.bdate_range("2026-03-02", periods=60)
    vol = np.full(60, 1000.0)
    vol[41:44] = 1700
    df = pd.DataFrame({"date": dates, "close": 100.0, "volume": vol})
    one = market_payload("X", [dates[40]], df, n_shuffles=10)["verdict"]
    assert one == ("1 attention surge: too few to test. Volume ran about 1.7x normal in the 3 trading days "
                   "after the Apr 27 surge.")
    two = market_payload("X", [dates[40], dates[20]], df, n_shuffles=10)["verdict"]
    assert two.startswith("2 attention surges: too few to test. Volume ran about")
    assert "cause" not in two and "buy" not in two.lower()
    assert market_payload("X", [], df)["verdict"] == "No attention surges had market data to compare."
    assert market_payload(None, [], None)["verdict"] == "No ticker given, so no market comparison."
    # powered, planted volume effect -> association wording, never causal claims
    ev = np.arange(30, 330, 15)
    d2 = make_prices(n=360, seed=2)
    d2["volume"] = d2["volume"].to_numpy()
    for e in ev:
        d2.loc[e + 1:e + 3, "volume"] *= 3
    v = market_payload("X", d2.date.iloc[ev], d2, n_shuffles=500)
    assert v["stats"]["p_abn_volume"] < 0.05 and "association, not evidence of cause" in v["verdict"]
    assert v["verdict"].startswith("20 attention surges. Trading volume")


# --- cache / fetch
class Fetcher:
    def __init__(self):
        self.calls = []

    def __call__(self, t, a, b):
        self.calls.append((t, a.strftime("%Y-%m-%d"), b.strftime("%Y-%m-%d")))
        d = pd.bdate_range(a, b)
        return pd.DataFrame({"date": d, "close": 100.0 + d.dayofyear, "volume": 1000.0})


def test_mk10_cache_and_extension(tmp_path):
    f, c = Fetcher(), str(tmp_path)
    a = get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=f, cache_dir=c)
    assert len(f.calls) == 1 and a.columns.tolist() == ["date", "close", "volume"]
    assert a.date.is_monotonic_increasing and a.date.is_unique
    get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=f, cache_dir=c)
    sub = get_prices("AAPL", "2026-03-05", "2026-03-10", fetch=f, cache_dir=c)
    assert len(f.calls) == 1 and sub.date.min() >= pd.Timestamp("2026-03-05") and sub.date.max() <= pd.Timestamp("2026-03-10")
    b = get_prices("AAPL", "2026-02-23", "2026-03-27", fetch=f, cache_dir=c)
    assert f.calls[1:] == [("AAPL", "2026-02-23", "2026-03-01"), ("AAPL", "2026-03-21", "2026-03-27")]
    assert b.date.is_unique and len(b) == len(pd.bdate_range("2026-02-23", "2026-03-27"))
    assert (tmp_path / "AAPL.json").exists()


def test_mk11_failures_are_market_unavailable(tmp_path):
    for bad in ("nvda", "A B", "", "X" * 13, "../etc", None):
        with pytest.raises(MarketUnavailable):
            get_prices(bad, "2026-03-02", "2026-03-20", fetch=Fetcher(), cache_dir=str(tmp_path))

    def boom(t, a, b):
        raise TimeoutError("slow")

    with pytest.raises(MarketUnavailable):
        get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=boom, cache_dir=str(tmp_path))
    with pytest.raises(MarketUnavailable):
        get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=lambda t, a, b: pd.DataFrame(), cache_dir=str(tmp_path))
    assert not list(tmp_path.glob("*.json"))  # failures are not cached
    (tmp_path / "AAPL.json").write_text("{corrupt")
    f = Fetcher()
    get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=f, cache_dir=str(tmp_path))
    assert len(f.calls) == 1


def test_mk12_default_fetch_never_imports_yfinance_offline(tmp_path):
    assert "yfinance" not in sys.modules
    get_prices("AAPL", "2026-03-02", "2026-03-20", fetch=Fetcher(), cache_dir=str(tmp_path))
    assert "yfinance" not in sys.modules
