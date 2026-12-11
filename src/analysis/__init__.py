"""Shared statistics for the story analysis."""
import warnings

import numpy as np

from src.config import Z_WINDOW


def zscores(share, window=Z_WINDOW):
    """z[t] = (c[t] - mean(c[t-window:t])) / std(same window, ddof=1). Past only, NaN-aware.
    NaN for the first `window` days, where fewer than window/2 valid past days or the window is flat (std ~ 0)."""
    c = np.asarray(share, float)
    n = len(c)
    padded = np.concatenate([np.full(window, np.nan), c])
    w = np.lib.stride_tricks.sliding_window_view(padded, window)[:n]  # w[t] = c[t-window:t]
    valid = np.isfinite(w).sum(axis=1)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore")
        mu = np.nanmean(w, axis=1)
        sd = np.nanstd(w, axis=1, ddof=1)
        z = (c - mu) / sd
    bad = (valid < max(window // 2, 2)) | ~(sd > 1e-12 * np.abs(mu)) | ~np.isfinite(z)
    bad[:window] = True  # warm-up: need a full past window
    return np.where(bad, np.nan, z)
