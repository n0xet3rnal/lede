"""Breadth (S2-20): per-day share of eligible countries spiking (z > 1)."""
import numpy as np

Z_BREADTH, GLOBAL_SHARE, LOCAL_SHARE = 1.0, 0.5, 0.35


def breadth(zs):
    """zs: list of z arrays (eligible countries). Share of finite-z countries with z > 1 per day; NaN where none finite."""
    if not zs:
        return np.array([])
    z = np.array(zs, float)
    n = np.isfinite(z).sum(axis=0)
    hit = (np.nan_to_num(z, nan=0.0) > Z_BREADTH).sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, hit / n, np.nan)


def global_days(share):
    return np.flatnonzero(np.nan_to_num(share, nan=-1.0) >= GLOBAL_SHARE)


def local_days(share, spike_mask):
    """Days where some country spikes (spike_mask) and share <= 0.35."""
    s = np.nan_to_num(share, nan=2.0)
    return np.flatnonzero((s <= LOCAL_SHARE) & np.asarray(spike_mask, bool))
