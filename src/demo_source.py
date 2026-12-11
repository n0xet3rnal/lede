"""Offline, deterministic planted-story source with the StoryBQ interface (no BigQuery, no network, no cost).
Used by `python app.py --demo` and by tests. Planted story: onset 06:00, ~4-day decay; 3 leader domains appear 6-8h
before the rest. Pass a Store to also make the cluster / roles endpoints work (data is cached like StoryBQ does)."""
import numpy as np
import pandas as pd

from .store import TOTAL_THEME, query_key
from .types import SourceError

LEADERS = ["lead1.com", "lead2.com", "lead3.com"]
DOMAINS = LEADERS + [f"site{i}.com" for i in range(40)]
ONSET = pd.Timestamp("2026-10-21 06:00")
THEMES = ["ECON_INFLATION", "TAX_FNCACT", "WB_696_PUBLIC_SECTOR", "MEDIA_MSM", "EPU_POLICY", "GENERAL_GOVERNMENT"]


class ConfirmRequired(SourceError):
    pass


class FakeStory:
    mode = "demo"

    def __init__(self, needs_confirm=False, store=None):
        self.calls, self.needs_confirm, self.store = [], needs_confirm, store
        self.used = 1_000_000

    def budget_status(self):
        return {"month_used_bytes": self.used, "month_budget_bytes": 300_000_000_000}

    def _est(self, total):
        return {"total_bytes": total, "needs_confirm": self.needs_confirm, "month_used_bytes": self.used,
                "month_budget_bytes": 300_000_000_000, "cached_days": 0, "new_days": 0}

    def estimate_story(self, query, span):
        self.calls.append("estimate")
        return self._est(9_000_000_000 if self.needs_confirm else 600_000_000)

    def fetch_story(self, query, span, confirm_bytes=None):
        if self.needs_confirm and not confirm_bytes:
            raise ConfirmRequired("estimate exceeds confirm threshold")
        self.calls.append("fetch")
        self.used += 500_000_000
        rng = np.random.default_rng(3)
        hours = pd.date_range(span.start, span.end + pd.Timedelta(days=1), freq="h", inclusive="left")
        onset = ONSET
        if not pd.Timestamp(span.start) <= ONSET < pd.Timestamp(span.end) + pd.Timedelta(days=1):  # any span works
            onset = pd.Timestamp(span.start) + (hours[-1] - hours[0]) / 3
        rows = []
        for h in hours:
            dt = (h - onset) / pd.Timedelta(hours=1)
            for k, d in enumerate(DOMAINS):
                off = 0 if d in LEADERS else 7 + (k % 10)
                lam = 0.15 + (30 * np.exp(-(dt - off) / 96) if dt >= off else 0)
                n = int(rng.poisson(lam / 4))
                if n:
                    rows.append((h, d, n))
        dom = pd.DataFrame(rows, columns=["ts", "domain", "n"])
        tot = pd.DataFrame({"ts": hours, "n": 40_000})
        if self.store is not None:
            self.store.put_domain_hourly(query_key(query, kind="story"), dom.assign(ts=pd.to_datetime(dom["ts"], utc=True)))
        return dom, tot

    # --- clusters: deterministic per (day, domain) ---
    def estimate_cluster(self, query, span, tier):
        if tier not in ("tone", "angles"):
            raise SourceError(f"tier must be 'tone' or 'angles', got {tier!r}")
        return {**self._est(300_000_000 if tier == "tone" else 1_000_000_000), "needs_confirm": False, "tier": tier}

    def fetch_cluster(self, query, span, tier, confirm_bytes=None):
        self.estimate_cluster(query, span, tier)
        days = pd.date_range(span.start, span.end, tz="UTC")
        tone, theme = [], []
        for di, day in enumerate(days):
            for k, d in enumerate(DOMAINS):
                n = 6 + (k * 7 + di) % 9
                t = -4.0 + (k % 8) + (0 if d not in LEADERS else -1)
                tone.append((day, d, n, n * t, n * (t * t + 1)))
                for j in range(3):  # each domain leans on 3 themes; groups of domains share a theme set -> communities
                    theme.append((day, d, THEMES[(k % 3) * 2 + (j % 2)] if j < 2 else THEMES[(k + j) % 6], 2 + (k + j) % 5))
        tone = pd.DataFrame(tone, columns=["day", "domain", "n", "tone_sum", "tone_sumsq"])
        th = pd.DataFrame(theme, columns=["day", "domain", "theme", "n"]) if tier == "angles" else None
        return tone, th

    # --- themes ---
    def estimate_rollup(self, span=None):
        return self._est(0)

    def fetch_theme_rollup(self, span=None, confirm_bytes=None):
        return 0

    def theme_curve(self, theme, span):
        idx = pd.date_range(span.start, span.end, tz="UTC")
        c = (200 + 600 * np.exp(-np.abs(np.arange(len(idx)) - len(idx) / 3) / 4)).astype("int64")
        return pd.DataFrame({"date": idx, "count": c, "total": np.full(len(idx), 400_000, dtype="int64")})

    def seed_themes(self, span):
        """Populate the store's theme list so GET /themes?q= has something to search."""
        days = pd.date_range(span.start, span.end, tz="UTC")
        rows = [(d, t, 1000 * (i + 1)) for d in days for i, t in enumerate(THEMES)] + [(d, TOTAL_THEME, 500_000) for d in days]
        self.store.put_theme_day(pd.DataFrame(rows, columns=["day", "theme", "n"]))
