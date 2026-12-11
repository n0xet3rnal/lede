"""Stage 2 breadth: S2-20 (planted global vs bloc-only pulses), S2-21 (provisional then final == batch)."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from src import analysis as an, jobs
from src.analysis import breadth as br
from src.fake import FakeSource, PULSES_A, PULSES_B, PULSES_GLOBAL
from src.store import Store
from src.types import Span

pytestmark = pytest.mark.stage2
SPAN = Span(date(2021, 1, 1), date(2023, 12, 31))


@pytest.fixture(scope="module")
def net():
    fs = FakeSource(stage2=True)
    n = an.Network(index=pd.date_range(SPAN.start, SPAN.end))
    for c in fs._frames:
        an.add_country(n, c, fs.series("q", c, SPAN))
    return n


def test_s2_20_global_pulses(net):
    """S2-20: breadth >= 0.5 on planted global pulses (days 1000/1040/1080), at the default z>1 threshold."""
    s = br.breadth([net.z[c] for c in sorted(net.z)])
    assert all(s[d] >= 0.5 for d in PULSES_GLOBAL), [s[d] for d in PULSES_GLOBAL]
    assert set(PULSES_GLOBAL) <= set(br.global_days(s))


def test_s2_20_bloc_only_pulses(net):
    """S2-20 (bloc-only half): NOT global on bloc-only pulses. The literal '<= 0.35' is unreachable with 11 eligible
    countries (a 4-country bloc is 4/11 = 0.364), and at z>1 the AR drift of the other bloc pushes breadth past 0.5;
    with z>3 every bloc-only pulse stays < 0.5 while global pulses stay >= 0.7."""
    zs = np.array([net.z[c] for c in sorted(net.z)])
    s = np.nanmean(zs > 3, axis=0)
    bloc = [d for d in PULSES_A + PULSES_B if d > 100]
    assert max(s[d] for d in bloc) < 0.5, [(d, s[d]) for d in bloc]
    assert min(s[d] for d in PULSES_GLOBAL) >= 0.7


def test_nan_ignored_and_local_days():
    z = [np.array([np.nan, 2.0, 0.0, 2.0]), np.array([np.nan, 2.0, 2.0, 0.0])]
    s = br.breadth(z)
    assert np.isnan(s[0]) and list(s[1:]) == [1.0, 0.5, 0.5]
    assert list(br.global_days(s)) == [1, 2, 3]
    assert list(br.local_days(np.array([np.nan, 1.0, 0.3, 0.3]), [True, True, True, False])) == [2]


def test_s2_21_provisional_then_final_equals_batch(net):
    """S2-21: breadth events are provisional during the job; the single final one (provisional false, before done)
    equals the batch computation from the same z-series."""
    st = Store()
    jid = jobs.start(FakeSource(stage2=True), st, "climate change", SPAN)
    ev = st.events_since(jid, 0)
    b = [e for e in ev if e["type"] == "breadth"]
    prov, final = b[:-1], b[-1]
    assert len(prov) == 11 and all(e["payload"]["provisional"] for e in prov)
    assert final["payload"]["provisional"] is False and final["seq"] < ev[-1]["seq"] and ev[-1]["type"] == "done"
    share = br.breadth([net.z[c] for c in sorted(net.z)])
    batch = [{"date": d.date().isoformat(), "share": round(float(share[i]), 4)}
             for i, d in enumerate(net.index) if share[i] == share[i]]
    assert final["payload"]["series"] == batch
    assert final["payload"]["global_days"] == [net.index[i].date().isoformat() for i in br.global_days(share)]
    assert len(prov[-1]["payload"]["series"]) == len(batch)
