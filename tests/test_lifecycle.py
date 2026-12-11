"""Stage 3 story lifecycle (src/analysis/lifecycle.py): LC-01..LC-17, synthetic curves with known truth."""
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.analysis.lifecycle import analyze_story

pytestmark = pytest.mark.stage3
TOTAL = 1_000_000
BASE = 100.0  # expected daily count at baseline (share 1e-4)


def dates(n, start="2026-01-01"):
    return pd.date_range(start, periods=n, freq="D")


def run(lam, seed=0, start="2026-01-01"):
    """Poisson counts from expected-count curve `lam`."""
    lam = np.asarray(lam, float)
    c = np.random.default_rng(seed).poisson(lam)
    return analyze_story(dates(len(lam), start), count=c, total=np.full(len(lam), TOTAL))


def spike(n, at, amp, tau):
    lam = np.full(n, BASE)
    t = np.arange(n) - at
    lam[at:] += amp * np.exp(-t[t >= 0] / tau)
    return lam


def test_lc01_exponential_halflife():
    """LC-01: spike-decay with tau: onset within 1 day, half-life = tau*ln2 within 1 day, fading, one-day rise."""
    for tau in (4, 8, 12):
        r = run(spike(120, 40, 2000, tau), seed=tau)["lifecycle"]
        assert r["kind"] == "story" and r["stage"] == "fading"
        assert abs(pd.Timestamp(r["onset"]) - pd.Timestamp("2026-02-10")).days <= 1
        assert r["time_to_peak_days"] <= 1
        assert abs(r["half_life_days"] - tau * math.log(2)) <= 1.0
        assert 0 <= r["tail_share"] <= 1


def test_lc02_slow_burn():
    """LC-02: 30-day linear ramp then decay: onset well before the peak, time_to_peak long."""
    lam = np.full(150, BASE)
    lam[50:80] += np.linspace(0, 1500, 30)
    lam[80:] += 1500 * np.exp(-np.arange(70) / 10)
    r = run(lam)["lifecycle"]
    assert r["stage"] == "fading" and r["time_to_peak_days"] >= 15
    assert "built for" in r["summary"]


def test_lc03_two_wave():
    """LC-03: two separated spikes -> two waves, main = the larger; summary mentions the smaller later wave."""
    lam = spike(160, 30, 2000, 4) + (spike(160, 90, 900, 4) - BASE)
    r = run(lam)["lifecycle"]
    assert len(r["waves"]) == 2
    assert r["peak"] == "2026-01-31" and r["waves"][1]["peak"] == "2026-04-01"
    assert "smaller second wave on Apr 1" in r["summary"]


def test_lc04_flat_noise():
    """LC-04: flat low-rate noise (many zero days) -> no onset, no peak, no waves, stage flat; many seeds."""
    for seed in range(20):
        r = run(np.full(150, 0.6), seed)["lifecycle"]
        assert r["stage"] == "flat" and r["onset"] is None and r["peak"] is None and r["waves"] == []


def test_lc05_persistent_topic():
    """LC-05: steady nonzero series with mild variation -> kind topic, stage persistent, no onset/peak."""
    r = run(np.full(200, BASE) * (1 + 0.3 * np.sin(np.arange(200) / 7)))["lifecycle"]
    assert (r["kind"], r["stage"], r["onset"], r["peak"]) == ("topic", "persistent", None, None)
    assert r["summary"] == "A steady, ongoing topic with no single surge."


def test_lc06_all_zero_constant_short_nan():
    """LC-06: degenerate inputs never raise and give valid payloads."""
    z = analyze_story(dates(60), count=np.zeros(60), total=np.full(60, TOTAL))
    assert z["lifecycle"]["stage"] == "flat" and z["lifecycle"]["kind"] == "story"
    c = analyze_story(dates(60), share=np.full(60, 1e-4))
    assert c["lifecycle"]["stage"] == "persistent"
    for n in (0, 1, 2, 5, 13, 20):
        r = analyze_story(dates(n), share=np.random.default_rng(n).random(n) * 1e-3)
        assert len(r["curve"]["dates"]) == n and r["lifecycle"]["onset"] is None or n >= 14
    e = analyze_story([], share=[])
    assert e["curve"]["dates"] == [] and e["lifecycle"]["stage"] == "flat"
    assert analyze_story(dates(40), share=[np.nan] * 40)["lifecycle"]["stage"] == "flat"
    json.dumps(e), json.dumps(z)


def test_lc07_short_series_under_30d():
    """LC-07: 20-day series with a spike still analyses (robust z), band null while history < 5 days."""
    lam = spike(20, 10, 3000, 3)
    r = run(lam)
    assert r["lifecycle"]["onset"] == "2026-01-11" or r["lifecycle"]["onset"] == "2026-01-10"
    assert r["curve"]["band"]["lo"][0] is None and r["curve"]["band"]["lo"][19] is not None


def test_lc08_nan_gaps():
    """LC-08: NaN days and missing dates do not break the analysis; onset still near the planted day."""
    lam = spike(120, 60, 2000, 6)
    c = np.random.default_rng(3).poisson(lam).astype(float)
    tot = np.full(120, float(TOTAL))
    tot[[10, 11, 12, 70]] = np.nan
    d = dates(120).delete([20, 21, 90])  # fully missing days
    keep = np.delete(np.arange(120), [20, 21, 90])
    r = analyze_story(d, count=c[keep], total=tot[keep])
    assert len(r["curve"]["dates"]) == 120 and r["curve"]["share"][10] is None
    assert abs(pd.Timestamp(r["lifecycle"]["onset"]) - pd.Timestamp("2026-03-02")).days <= 1
    json.dumps(r)


def test_lc09_onset_accuracy():
    """LC-09: onset within +-1 day of the planted day across seeds and plant positions."""
    for seed, at in zip(range(8), (35, 50, 70, 90, 40, 55, 75, 100)):
        r = run(spike(140, at, 1500, 5), seed)["lifecycle"]
        want = pd.Timestamp("2026-01-01") + pd.Timedelta(days=at)
        assert abs(pd.Timestamp(r["onset"]) - want).days <= 1, (seed, at)


def test_lc10_deterministic_json():
    """LC-10: identical input -> byte-identical JSON."""
    lam = spike(100, 40, 1500, 5)
    a, b = (json.dumps(run(lam, 1), sort_keys=True) for _ in range(2))
    assert a == b


def test_lc11_band_no_lookahead():
    """LC-11: changing a future value leaves every earlier band entry unchanged; band is clipped >= 0."""
    sh = np.random.default_rng(0).random(100) * 1e-3
    a = analyze_story(dates(100), share=sh)["curve"]["band"]
    sh2 = sh.copy()
    sh2[70] = 5.0
    b = analyze_story(dates(100), share=sh2)["curve"]["band"]
    for k in ("lo", "hi"):
        assert a[k][:70] == b[k][:70]
        assert all(x is None or x >= 0 for x in a[k])
    assert a['hi'][71] != b['hi'][71]  # without a surge the band keeps rolling (and the spike enters it)
    # band at t is mean+-2sd of the previous 30 days
    w = sh[40:70]
    assert a["hi"][70] == pytest.approx(w.mean() + 2 * w.std(ddof=1))


def test_lc12_stage_rising_peaked():
    """LC-12: series ending on its peak -> rising/peaked; the day after the peak -> peaked."""
    lam = np.full(70, BASE)
    lam[60:] += np.array([300, 800, 1500, 2500, 4000, 6000, 9000, 12000, 16000, 20000])
    r = run(lam)["lifecycle"]
    assert r["stage"] == "rising" and "still climbing" in r["summary"] and r["half_life_days"] is None
    lam2 = lam.copy()
    lam2[69] = 12000
    assert run(lam2)["lifecycle"]["stage"] == "peaked"


def test_lc13_never_halves():
    """LC-13: peak that stays high -> half_life null, summary says not yet halved."""
    lam = np.full(80, BASE)
    lam[60:] += 1500
    r = run(lam)["lifecycle"]
    assert r["half_life_days"] is None and "has not yet halved" in r["summary"]


def test_lc14_tail_share():
    """LC-14: fast decay has small tail, slow decay has large tail."""
    fast = run(spike(200, 40, 2000, 2))["lifecycle"]["tail_share"]
    slow = run(spike(200, 40, 2000, 25))["lifecycle"]["tail_share"]
    assert fast < 0.2 < 0.5 < slow


def test_lc15_summary_golden():
    """LC-15: summary wording is fixed and grammatically correct (singular/plural)."""
    r = analyze_story(dates(60), share=[1e-4] * 30 + [1e-3] + [2e-4, 1.2e-4] + [1e-4] * 27)["lifecycle"]
    assert r["summary"] == "A sharp one-day surge on Jan 31 that halved within 1 day."
    r = analyze_story(dates(120), count=np.random.default_rng(1).poisson(spike(120, 40, 2000, 8)),
                      total=np.full(120, TOTAL))["lifecycle"]
    assert r["summary"] == "A sharp one-day surge on Feb 10 that halved within 6 days."
    r = run(np.full(150, 0.6), 1)["lifecycle"]
    assert r["summary"] == "No clear surge: coverage stays within its normal range."


def test_lc16_curve_shape():
    """LC-16: curve lists align, share = count/total, ints for count/total, v=1."""
    r = run(spike(60, 30, 500, 3))["curve"]
    n = len(r["dates"])
    assert r["v"] == 1 and all(len(r[k]) == n for k in ("share", "count", "total")) and len(r["band"]["lo"]) == n
    assert r["share"][5] == pytest.approx(r["count"][5] / r["total"][5])


SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "sample_story.json").read_text())


def _shape(x):
    if isinstance(x, dict):
        return {k: _shape(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_shape(x[0])] if x else []
    return "num" if isinstance(x, (int, float)) and not isinstance(x, bool) else type(x).__name__


def test_lc17_matches_sample_payload():
    """LC-17: key sets and value types of curve/lifecycle equal tests/fixtures/sample_story.json (null-able fields allowed)."""
    samp = {e["type"]: e["payload"] for e in SAMPLE}
    mine = run(spike(70, 20, 1500, 5) + 0)
    for name in ("curve", "lifecycle"):
        s, m = samp[name], mine[name]
        assert set(s) == set(m), name
        for k in s:
            if k != "band" and _shape(s[k]) != _shape(m[k]):
                assert m[k] is None or s[k] is None, (name, k)
    assert set(samp["curve"]["band"]) == set(mine["curve"]["band"])
    assert set(samp["lifecycle"]["waves"][0]) == set(mine["lifecycle"]["waves"][0])


def test_lc18_band_held_after_onset():
    """LC-18 (POLISH): after the first wave's onset the band stays at its last pre-onset value (no plateau through the fade);
    before the onset it is the unchanged past-only rolling band; changing a post-onset value cannot change the pre-onset band."""
    lam = spike(100, 40, 1500, 5)
    r = run(lam, 3)
    on = r["curve"]["dates"].index(r["lifecycle"]["onset"])
    for k in ("lo", "hi"):
        b = r["curve"]["band"][k]
        assert b[on - 1] is not None and all(x == b[on - 1] for x in b[on:])
    hi = r["curve"]["band"]["hi"]
    assert hi[on] < 0.5 * max(r["curve"]["share"][on:])  # the surge is far outside the held band
    lam2 = lam.copy()
    lam2[on + 10:] += 800
    r2 = run(lam2, 3)
    assert r2["curve"]["band"]["hi"][:on] == r["curve"]["band"]["hi"][:on]


def test_lc19_band_hold_null_when_no_history():
    """LC-19: an onset inside the first 5 days keeps the band null (nothing 'normal' to hold)."""
    lam = np.full(60, BASE)
    lam[3:12] += np.array([3000, 6000, 5000, 4000, 3000, 2000, 1000, 500, 300])
    r = run(lam, 1)
    assert r["lifecycle"]["onset"] == "2026-01-04" and all(x is None for x in r["curve"]["band"]["hi"][3:])
