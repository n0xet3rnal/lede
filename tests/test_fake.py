import itertools

import numpy as np
import pytest
from scipy.stats import spearmanr

from src.fake import BLOC_A, BLOC_B, NOISE, START, FakeSource
from src.types import Span

pytestmark = pytest.mark.stage1
FULL = Span(START, START.replace(year=START.year + 3))


def zseries(df, window=30):
    """Past-only rolling z: reference = previous `window` days (excludes today)."""
    c = df["count"].astype(float)
    past = c.shift(1).rolling(window)
    return ((c - past.mean()) / past.std().replace(0, np.nan)).dropna().to_numpy()


def _rho(a, b):
    return spearmanr(a, b)[0]


def test_s1_00_fake_structure():
    """S1-00: within-bloc Spearman(z) >= 0.3; across-bloc and noise |rho| <= 0.1."""
    src = FakeSource()
    z = {c: zseries(src.series("q", c, FULL)) for c in BLOC_A + BLOC_B + NOISE}
    for grp in (BLOC_A, BLOC_B):
        for a, b in itertools.combinations(grp, 2):
            assert _rho(z[a], z[b]) >= 0.3, (a, b)
    for a, b in itertools.product(BLOC_A, BLOC_B):
        assert abs(_rho(z[a], z[b])) <= 0.1, (a, b)
    for n in NOISE:
        for o in z:
            if o != n:
                assert abs(_rho(z[n], z[o])) <= 0.1, (n, o)


def test_fake_deterministic_and_stage2_flag():
    """S1-00 support: same seed -> identical; stage2 flag changes data; X1 below eligibility."""
    a, b = FakeSource().series("q", "A1", FULL), FakeSource().series("q", "A1", FULL)
    assert a.equals(b) and len(a) == 1095
    assert not a.equals(FakeSource(stage2=True).series("q", "A1", FULL))
    assert FakeSource().series("q", "X1", FULL)["count"].mean() < 5
