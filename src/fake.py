"""Synthetic Source with planted structure (test plan section 1). Deterministic per (seed, stage2)."""
import json
import sys
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .config import SEED
from .types import Country, SourceError

START = date(2021, 1, 1)
DAYS = 1095
BLOC_A, BLOC_B = ["A1", "A2", "A3", "A4"], ["B1", "B2", "B3", "B4"]
NOISE, LAG, INELIGIBLE = ["N1", "N2"], "L1", "X1"
PULSES_A, PULSES_B = [100, 300, 500, 700, 900], [200, 400, 600, 800]
PULSES_GLOBAL = [1000, 1040, 1080]
REGIME_DAY = 550
AMP, DECAY = 4.0, (1.0, 0.6, 0.3)  # pulse = AMP * DECAY[k] on days t..t+2
BASE = {"A1": 40, "A2": 60, "A3": 80, "A4": 100, "B1": 45, "B2": 65, "B3": 85, "B4": 105,
        "N1": 70, "N2": 90, "L1": 75, "X1": 2}
PHI = 0.9


def _latent(rng, n, pulses):
    # slow AR(1) (phi 0.9) + planted pulses
    e = rng.normal(0, 0.2 * np.sqrt(1 - PHI ** 2), n)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = PHI * x[i - 1] + e[i]
    for p in pulses:
        for k, d in enumerate(DECAY):
            if p + k < n:
                x[p + k] += AMP * d
    return x


class FakeSource:
    def __init__(self, seed=SEED, stage2=False):
        self.seed, self.stage2, self.calls = seed, stage2, []
        n = DAYS
        rng = np.random.default_rng(seed)
        pa, pb = list(PULSES_A), list(PULSES_B)
        if stage2:
            pa, pb = pa + PULSES_GLOBAL, pb + PULSES_GLOBAL
        sa, sb = _latent(rng, n, pa), _latent(rng, n, pb)
        sig = {c: sa for c in BLOC_A} | {c: sb for c in BLOC_B}
        if stage2:
            sig["B3"] = np.where(np.arange(n) >= REGIME_DAY, sa, sb)
        sig[LAG] = np.concatenate([[0.0], sa[:-1]])
        for c in NOISE + [INELIGIBLE]:
            sig[c] = np.zeros(n)
        self._frames = {}
        dates = pd.date_range(START, periods=n, freq="D")
        for c, base in BASE.items():  # fixed order -> deterministic draws
            count = rng.poisson(base * np.clip(1 + sig[c], 0.05, None))
            total = np.maximum(count, rng.normal(10000, 100, n).round().astype(int))
            self._frames[c] = pd.DataFrame({"date": dates, "count": count.astype(int), "total": total})

    @staticmethod
    def _slice(df, span):
        m = (df.date >= pd.Timestamp(span.start)) & (df.date <= pd.Timestamp(span.end))
        return df[m].reset_index(drop=True).copy()

    def discover(self, query, span):
        self.calls.append(("discover", query))
        out = [Country(c, c, float(self._slice(f, span)["count"].sum())) for c, f in self._frames.items()]
        return sorted(out, key=lambda c: -c.volume)

    def series(self, query, country, span, priority=1):
        self.calls.append(("series", query, country, span))
        if country not in self._frames:
            raise SourceError("unknown country", query=query, country=country)
        return self._slice(self._frames[country], span)


def truth():
    d = lambda i: (START + timedelta(days=i)).isoformat()
    return {
        "seed": SEED, "start": START.isoformat(), "days": DAYS,
        "blocs": {"A": BLOC_A, "B": BLOC_B},
        "pulses": {"A": PULSES_A, "B": PULSES_B, "dates_A": [d(i) for i in PULSES_A],
                   "dates_B": [d(i) for i in PULSES_B]},
        "lagged": {LAG: {"source": "A", "lag_days": 1}},
        "noise": NOISE, "ineligible": [INELIGIBLE],
        "stage2": {"global_pulses": PULSES_GLOBAL, "global_dates": [d(i) for i in PULSES_GLOBAL],
                   "regime_switch": {"country": "B3", "day": REGIME_DAY, "date": d(REGIME_DAY)},
                   "blocs_by_period": [
                       {"from_day": 0, "to_day": REGIME_DAY - 1, "A": BLOC_A, "B": BLOC_B},
                       {"from_day": REGIME_DAY, "to_day": DAYS - 1,
                        "A": BLOC_A + ["B3"], "B": [c for c in BLOC_B if c != "B3"]}]},
    }


def write_truth(path="tests/fake_truth.json"):
    with open(path, "w") as f:
        json.dump(truth(), f, indent=1)


if __name__ == "__main__":
    write_truth(*sys.argv[1:])
