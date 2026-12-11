"""Scripted BigQuery client for story-layer tests (extends the FakeBQ idea). No network. Rows are a pure function of
(day, hour, domain/theme) so results of split vs. single queries must agree. Bytes estimate = per_day * days in SQL range."""
import re
from datetime import date, datetime, timedelta, timezone

DOMS = ["nytimes.com", "bbc.co.uk", "lemonde.fr", "unknown-outlet.example"]
THEMES = ["ECON_INFLATION", "TAX_FNCACT", "WB_696_PUBLIC_SECTOR", "RARE_THEME"]


class FakeJob:
    def __init__(self, rows, est, billed):
        self._rows, self.total_bytes_processed, self.total_bytes_billed = rows, est, billed

    def result(self, page_size=None):
        return self._rows


def _ts(d, h=0):
    return datetime(d.year, d.month, d.day, h, tzinfo=timezone.utc)


class StoryFake:
    def __init__(self, per_day=1_000_000, hourly_extra=0):
        self.calls, self.per_day = [], per_day

    def query(self, sql, job_config):
        self.calls.append((sql, job_config))
        a, b = (date.fromisoformat(x) for x in re.findall(r"TIMESTAMP\('([\d-]+)'\)", sql))
        days = [a + timedelta(days=i) for i in range((b - a).days)]
        est = self.per_day * len(days)
        if job_config.get("dry_run"):
            return FakeJob([], est, 0)
        rows = []
        for d in days:
            if "V2Tone" in sql:  # cluster tiers: per (day, domain) tone aggregate; angles add per-theme rows
                for k, dom in enumerate(DOMS):
                    n, t = 4 + k, -2.0 + k
                    agg = {"n": n, "tone_sum": n * t, "tone_sumsq": n * (t * t + 1)}
                    if "UNNEST(themes)" in sql:
                        rows += [{"day": _ts(d), "domain": dom, "theme": "__ALL__", **agg}]
                        rows += [{"day": _ts(d), "domain": dom, "theme": th, **{**agg, "n": 2 + j}} for j, th in enumerate(THEMES[:3])]
                    else:
                        rows.append({"day": _ts(d), "domain": dom, **agg})
            elif "UNNEST" in sql:
                rows += [{"day": _ts(d), "theme": t, "n": (d.toordinal() * (k + 2)) % 9 + (5 if k < 3 else 0)}
                         for k, t in enumerate(THEMES)]
            elif "AS day" in sql:
                rows.append({"day": _ts(d), "n": 1000 + d.toordinal() % 50})
            elif "@pat" in sql:
                rows += [{"bucket": _ts(d, h), "domain": dom, "n": 1 + (d.toordinal() * (k + 3) + h) % 5,
                          **({"urls": [f"https://{dom}/a-{d}-{h}-{j}" for j in range(3)]} if "ARRAY_AGG(DocumentIdentifier" in sql else {})}
                         for k, dom in enumerate(DOMS) for h in (3, 15)]
            else:
                rows += [{"bucket": _ts(d, h), "n": 100 + (d.toordinal() + h) % 7} for h in range(24)]
        return FakeJob(rows, est, est)

    def real(self):
        return [c for c in self.calls if not c[1]["dry_run"]]
