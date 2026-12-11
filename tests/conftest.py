"""Tests never touch the network: story jobs get deterministic offline prices unless a test injects its own."""
import numpy as np
import pandas as pd
import pytest


def offline_prices(ticker, start, end):
    d = pd.bdate_range(pd.Timestamp(start), pd.Timestamp(end))
    rng = np.random.default_rng(sum(map(ord, ticker)))
    return pd.DataFrame({"date": d, "close": 100 + np.cumsum(rng.normal(0, 1, len(d))), "volume": rng.normal(4e7, 2e6, len(d)).astype(int)})


@pytest.fixture(autouse=True)
def _no_market_network(monkeypatch):
    monkeypatch.setattr("src.story_jobs.get_prices", offline_prices)
