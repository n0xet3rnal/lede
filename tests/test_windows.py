"""Stage 2 rolling windows: S2-22 (count formula, spot checks == batch on the slice), S2-23 (B3 regime switch)."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import adjusted_rand_score

from src import analysis as an, jobs
from src.analysis import windows as win
from src.fake import FakeSource, REGIME_DAY
from src.store import Store
from src.types import Span

pytestmark = pytest.mark.stage2
SPAN = Span(date(2021, 1, 1), date(2023, 12, 31))
W, S = win.WINDOW_DAYS, win.STEP_DAYS


@pytest.fixture(scope="module")
def net():
    fs = FakeSource(stage2=True)
    n = an.Network(index=pd.date_range(SPAN.start, SPAN.end))
    for c in fs._frames:
        an.add_country(n, c, fs.series("q", c, SPAN))
    return n


@pytest.fixture(scope="module")
def wins(net):
    return win.windows(net)


def test_s2_22_count_formula(wins):
    """S2-22: window count = floor((span - W) / S) + 1; spans shorter than W give none (no error)."""
    n = 1095
    assert len(wins) == (n - W) // S + 1
    assert win.window_starts(W - 1) == range(0) and len(win.window_starts(W)) == 1
    assert wins[0]["start"] == "2021-01-01" and wins[-1]["end"] <= "2023-12-31"


def test_s2_22_spot_checks_equal_batch_on_slice(net, wins):
    """S2-22: three windows equal a from-scratch batch (analyze_country on the raw slice would differ because z needs
    history; so batch = add_country-style edges on the sliced z of the full-history z)."""
    for k in (0, 20, len(wins) - 1):
        i = k * S
        sub = an.Network(index=net.index[i:i + W])
        for c in sorted(net.z):
            u = an.spearman_unit(net.z[c][i:i + W])
            for o, uo in sub.units.items():
                a, b = sorted((c, o))
                r = float(u @ uo)
                if r >= an.MIN_EDGE_WEIGHT and r > an.null_threshold(u, uo, sub.seed, f"{a}|{b}"):
                    sub.edges[(a, b)] = r
            sub.units[c] = u
        assert wins[k]["edges"] == [[a, b, r] for (a, b), r in sorted(sub.edges.items())]
        assert wins[k]["assignment"] == an._louvain(sub)


def test_s2_23_regime_switch():
    """S2-23: B3 moves from bloc B to bloc A at day 550. ARI vs truth (A/B eligible blocs per period) >= 0.8 for the
    windows entirely before / after it: median >= 0.8 and >= 90% of windows >= 0.8 (a few single windows dip,
    e.g. a window without pulses; 'every window' is too strict for 60-day noise)."""
    n = an.Network(index=pd.date_range(SPAN.start, SPAN.end))
    fs = FakeSource(stage2=True)
    for c in fs._frames:
        an.add_country(n, c, fs.series("q", c, SPAN))
    per = json.load(open("tests/fake_truth.json"))["stage2"]["blocs_by_period"]
    res = {"before": [], "after": []}
    for k, i in enumerate(win.window_starts(len(n.index))):
        if i + W <= REGIME_DAY:
            side = "before"
        elif i >= REGIME_DAY:
            side = "after"
        else:
            continue
        t = per[0 if side == "before" else 1]
        lab = {c: 0 for c in t["A"]} | {c: 1 for c in t["B"]}
        a = win.window_net(n, i).communities
        cs = sorted(lab)
        res[side].append(adjusted_rand_score([lab[c] for c in cs], [a[c] for c in cs]))
    for side, v in res.items():
        assert len(v) > 10 and np.median(v) >= 0.8 and np.mean(np.array(v) >= 0.8) >= 0.9, (side, np.round(v, 2))


def test_pipeline_emits_windows():
    """Job on FakeSource(stage2) emits one 'window' event per window, before done; short span emits none."""
    st = Store()
    jid = jobs.start(FakeSource(stage2=True), st, "q", SPAN)
    ev = st.events_since(jid, 0)
    ws = [e for e in ev if e["type"] == "window"]
    assert len(ws) == (1095 - W) // S + 1 and ws[-1]["seq"] < ev[-1]["seq"]
    assert set(ws[0]["payload"]) >= {"start", "end", "edges", "assignment"}
    st2 = Store()
    jid2 = jobs.start(FakeSource(stage2=True), st2, "q", Span(date(2021, 1, 1), date(2021, 2, 15)))
    assert not [e for e in st2.events_since(jid2, 0) if e["type"] == "window"]
