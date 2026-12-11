"""Stage 3 sources tests SRC-01..: concentration, breakers (planted / null calibration / ties), edge cases, contract shape."""
import json
import pathlib

import numpy as np
import pandas as pd
import pytest

from src.analysis import sources as S

pytestmark = pytest.mark.stage3
T0 = pd.Timestamp("2026-10-01")
GAP = [pd.Timedelta(days=10 * k) for k in range(5)]


def _bursts(k=5):
    return [(T0 + GAP[i], T0 + GAP[i] + pd.Timedelta(days=2)) for i in range(k)]


def _story(rng, k=5, n_leaders=3, n_other=25, planted=True):
    """k bursts; leaders first (hour 0) when planted, everyone else hours 6..48 random; n=4 articles per hit."""
    rows = []
    for i in range(k):
        for d in range(n_leaders + n_other):
            name = f"lead{d}.com" if d < n_leaders else f"oth{d}.com"
            h = 0 if (planted and d < n_leaders) else int(rng.integers(6, 48)) if planted else int(rng.integers(0, 48))
            rows.append((T0 + GAP[i] + pd.Timedelta(hours=h), name, 4))
    return pd.DataFrame(rows, columns=["ts", "domain", "n"])


def test_src01_planted_leaders_recovered():
    df = _story(np.random.default_rng(1))
    r = S.analyze_sources(df, _bursts(), np.random.default_rng(2))
    top = {b["domain"]: b for b in r["breakers"][:3]}
    assert set(top) == {"lead0.com", "lead1.com", "lead2.com"}
    for b in top.values():
        assert b["score"] < 0.2 and b["p_leader"] < 0.05 and b["bursts"] == 5
    assert r["low_confidence"] is False


def test_src02_null_calibration():
    flagged = total = 0
    for seed in range(200):
        rng = np.random.default_rng(seed)
        df = _story(rng, planted=False, n_leaders=0, n_other=20)
        d = S._clean(df)
        allb, _ = S.breakers(d, _bursts(), np.random.default_rng(seed + 999), n_shuffles=200)
        flagged += sum(b["p_leader"] < 0.05 for b in allb)
        total += len(allb)
    assert total == 200 * 20 and flagged / total <= 0.10


def test_src03_concentration_cases():
    wire = pd.DataFrame({"ts": [T0] * 12, "domain": ["ap.com"] * 10 + ["a.com", "b.com"], "n": [80] * 10 + [5, 5]})
    wire = pd.concat([wire, pd.DataFrame({"ts": [T0], "domain": ["c.com"], "n": [10]})])
    r = S.analyze_sources(wire)
    assert r["concentration"] == "concentrated" and r["top3_share"] > 0.5
    eq = pd.DataFrame({"ts": [T0] * 300, "domain": [f"d{i}.com" for i in range(300)], "n": 1})
    r = S.analyze_sources(eq)
    assert r["concentration"] == "broad" and r["n_domains"] == 300 and r["effective_sources"] == 300.0
    mid = pd.DataFrame({"ts": [T0] * 15, "domain": [f"d{i}.com" for i in range(15)], "n": 1})
    assert S.analyze_sources(mid)["concentration"] == "moderate"  # eff 15, top3 .2


def test_src04_breadth_by_day():
    df = pd.DataFrame({"ts": [T0, T0 + pd.Timedelta(hours=5), T0 + pd.Timedelta(hours=30)], "domain": ["a", "a", "b"], "n": 1})
    assert S.analyze_sources(df)["breadth_by_day"] == [{"date": "2026-10-01", "domains": 1}, {"date": "2026-10-02", "domains": 1}]


def test_src05_ties_average_rank():
    # 6 domains all first at the same instant in every burst -> all score 0.5, lag 0
    rows = [(T0 + GAP[i], f"d{j}", 3) for i in range(4) for j in range(6)]
    r = S.analyze_sources(pd.DataFrame(rows, columns=["ts", "domain", "n"]), _bursts(4), np.random.default_rng(0))
    assert all(b["score"] == 0.5 and b["median_lag_hours"] == 0 for b in r["breakers"])
    assert all(b["p_leader"] > 0.05 for b in r["breakers"])


def test_src06_daily_resolution():
    rows = []
    for i in range(3):
        for j in range(8):
            rows.append((T0 + GAP[i] + pd.Timedelta(days=0 if j < 2 else 1 + j % 2), f"d{j}", 5))
    r = S.analyze_sources(pd.DataFrame(rows, columns=["ts", "domain", "n"]), _bursts(3), np.random.default_rng(0))
    names = [b["domain"] for b in r["breakers"]]
    assert set(names[:2]) == {"d0", "d1"} and r["breakers"][0]["score"] < 0.2 and r["breakers"][-1]["median_lag_hours"] >= 24
    assert r["breakers"][0]["p_leader"] is not None  # 3 bursts -> allowed


def test_src07_few_domains_or_bursts():
    few = pd.DataFrame({"ts": [T0 + pd.Timedelta(hours=i) for i in range(4)], "domain": list("abcd"), "n": 9})
    assert S.analyze_sources(few, [(T0, T0 + pd.Timedelta(days=1))])["breakers"] == []
    df = _story(np.random.default_rng(3), k=2)
    r = S.analyze_sources(df, _bursts(2), np.random.default_rng(0))
    assert r["low_confidence"] is True and r["breakers"] and all(b["p_leader"] is None for b in r["breakers"])
    assert r["breakers"][0]["domain"].startswith("lead")


def test_src08_min_articles_filter():
    df = _story(np.random.default_rng(4), k=4)
    df.loc[df["domain"] == "lead0.com", "n"] = 2  # below MIN_ARTICLES in every burst -> never ranked
    r = S.analyze_sources(df, _bursts(4), np.random.default_rng(0), top=100)
    assert "lead0.com" not in {b["domain"] for b in r["breakers"]}


def test_src09_detect_bursts_when_omitted():
    rng = np.random.default_rng(5)
    rows = [(T0 + pd.Timedelta(days=d), f"b{j}", 1) for d in range(40) for j in range(3)]
    for d in (10, 25):
        rows += [(T0 + pd.Timedelta(days=d, hours=int(rng.integers(0, 24))), f"s{j}", 6) for j in range(30)]
    d = S._clean(pd.DataFrame(rows, columns=["ts", "domain", "n"]))
    assert [(a.day, b.day) for a, b in S.detect_bursts(d)] == [(11, 11), (26, 26)]


def test_src10_empty_and_garbage_never_raise():
    for bad in (None, pd.DataFrame(), pd.DataFrame({"ts": [], "domain": [], "n": []}), "x",
                pd.DataFrame({"ts": [T0], "domain": ["a"], "n": [0]}),
                pd.DataFrame({"ts": ["bad", None], "domain": ["a", "b"], "n": [np.nan, 1]})):
        r = S.analyze_sources(bad)
        assert r["n_domains"] == 0 and r["breakers"] == [] and r["low_confidence"] is True
    one = pd.DataFrame({"ts": [T0], "domain": ["a"], "n": [5]})
    r = S.analyze_sources(one, [("junk", "junk"), (T0, T0)], np.random.default_rng(0))
    assert r["n_domains"] == 1 and r["breakers"] == []


def test_src11_determinism():
    df = _story(np.random.default_rng(6))
    a = S.analyze_sources(df, _bursts(), np.random.default_rng(7))
    b = S.analyze_sources(df, _bursts(), np.random.default_rng(7))
    assert a == b
    json.dumps(a)  # plain types only


def test_src12_contract_shape():
    sample = json.loads(pathlib.Path("tests/fixtures/sample_story.json").read_text())
    want = next(e["payload"] for e in sample if e["type"] == "sources")
    r = S.analyze_sources(_story(np.random.default_rng(8)), _bursts(), np.random.default_rng(0))
    assert set(want) <= set(r) and set(r) - set(want) == {"low_confidence"}
    for k in ("v", "n_domains", "timing_basis"):
        assert type(r[k]) is type(want[k]) and (k != "timing_basis" or r[k] == want[k])
    assert isinstance(r["effective_sources"], float) and isinstance(r["top3_share"], float)
    assert r["concentration"] in ("broad", "moderate", "concentrated")
    assert r["timing_note"].lower().rstrip(".") == want["timing_note"].lower().rstrip(".")
    assert set(want["breakers"][0]) <= set(r["breakers"][0])
    assert set(r["breakers"][0]) - set(want["breakers"][0]) == {"p_leader"}
    assert set(want["breadth_by_day"][0]) == set(r["breadth_by_day"][0])
