"""Budgeted story data layer on BigQuery: hourly per-domain match + hourly totals, and a daily theme rollup.
Everything is cached in the Store at day granularity; only days not yet covered are ever queried (dry runs are free).
Reuses BigQuerySource._run/_dry (partition guard, per-query cap, monthly budget)."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from . import config
from .bigquery_source import HOUR, BigQuerySource, _utc, build_sql, parse_query
from .store import TOTAL_THEME, query_key
from .types import SourceError, Span

TOTALS_QK, THEMES_QK = "__totals_hour__", "__themes__"


class ConfirmRequired(SourceError):
    pass


def _where(span):
    return (f"_PARTITIONTIME >= TIMESTAMP('{span.start.isoformat()}') "
            f"AND _PARTITIONTIME < TIMESTAMP('{(span.end + timedelta(days=1)).isoformat()}')")


def totals_sql(span):
    """Hourly article totals. References ONLY DATE (+ _PARTITIONTIME pseudo-column): no domain/URL/theme column is read."""
    return f"SELECT {HOUR} AS bucket, COUNT(*) AS n\nFROM `{config.BQ_TABLE}`\nWHERE {_where(span)}\nGROUP BY bucket"


def theme_sql(span):
    """Per (day, theme) distinct-per-article counts; theme = part of 'THEME,offset' before the comma."""
    return ("SELECT TIMESTAMP_TRUNC(_PARTITIONTIME, DAY) AS day, theme, COUNT(*) AS n\n"
            f"FROM `{config.BQ_TABLE}`,\n"
            "UNNEST(ARRAY(SELECT DISTINCT SPLIT(x, ',')[OFFSET(0)] FROM UNNEST(SPLIT(V2Themes, ';')) AS x WHERE x != '')) AS theme\n"
            f"WHERE {_where(span)}\nGROUP BY day, theme\nHAVING n >= {int(config.THEME_MIN_COUNT)}")


def daytotal_sql(span):
    """Articles per day: reads no billed column (partition pseudo-column only)."""
    return (f"SELECT TIMESTAMP_TRUNC(_PARTITIONTIME, DAY) AS day, COUNT(*) AS n\nFROM `{config.BQ_TABLE}`\n"
            f"WHERE {_where(span)}\nGROUP BY day")


ALL_THEME = "__ALL__"  # pseudo-theme added to every article: its row carries the (domain, day) tone aggregate for free
_TONE = "SAFE_CAST(SPLIT(V2Tone, ',')[OFFSET(0)] AS FLOAT64)"  # first V2Tone field = average tone
TIERS = ("tone", "angles")


def cluster_sql(span, tier, col, floor=None, theme_floor=None):
    """Tier 'tone': reads V2Tone only -> per (day, domain): n, tone_sum, tone_sumsq.
    Tier 'angles': ONE scan of V2Tone + V2Themes -> per (day, domain, theme) n (theme once per article); the pseudo-theme
    '__ALL__' row is the (day, domain) tone aggregate, so tone comes free. Floors (QUALIFY/HAVING) only shrink the output:
    billing is columns x all rows of scanned partitions either way. The match column (URL or V2Themes) is filtered on @pat."""
    floor = config.CLUSTER_MIN_DOMAIN_ARTICLES if floor is None else floor
    theme_floor = config.CLUSTER_MIN_THEME_COUNT if theme_floor is None else theme_floor
    where = _where(span) + (" AND V2Themes LIKE @pat" if col == "V2Themes" else " AND REGEXP_CONTAINS(LOWER(DocumentIdentifier), @pat)")
    day = "TIMESTAMP_TRUNC(_PARTITIONTIME, DAY) AS day, SourceCommonName AS domain"
    agg = "SUM(tone) AS tone_sum, SUM(tone * tone) AS tone_sumsq"
    if tier == "tone":
        return (f"SELECT day, domain, COUNT(*) AS n, {agg}\nFROM (SELECT {day}, {_TONE} AS tone\nFROM `{config.BQ_TABLE}`\nWHERE {where})\n"
                f"GROUP BY day, domain\nQUALIFY SUM(COUNT(*)) OVER (PARTITION BY domain) >= {int(floor)}")
    if tier == "angles":
        th = f"ARRAY_CONCAT(['{ALL_THEME}'], ARRAY(SELECT DISTINCT SPLIT(x, ',')[OFFSET(0)] FROM UNNEST(SPLIT(V2Themes, ';')) AS x WHERE x != '')) AS themes"
        return (f"SELECT day, domain, theme, COUNT(*) AS n, {agg}\nFROM (SELECT {day}, {_TONE} AS tone, {th}\n"
                f"FROM `{config.BQ_TABLE}`\nWHERE {where}), UNNEST(themes) AS theme\n"
                f"GROUP BY day, domain, theme\nHAVING theme = '{ALL_THEME}' OR n >= {int(theme_floor)}\n"
                f"QUALIFY SUM(IF(theme = '{ALL_THEME}', COUNT(*), 0)) OVER (PARTITION BY domain) >= {int(floor)}")
    raise ValueError(f"tier must be one of {TIERS}")


def _ndays(rng):
    return (rng[1] - rng[0]).days + 1 if rng else 0


class StoryBQ(BigQuerySource):
    def __init__(self, *a, today=None, **kw):
        super().__init__(*a, **kw)
        self._today = today  # injectable for tests

    def _yesterday(self):
        return (self._today or datetime.now(timezone.utc).date()) - timedelta(days=1)

    def _missing(self, qk, kind, span):
        r = self.store.missing_days(qk, kind, span)
        return Span(*r) if r else None

    def _cover(self, qk, kind, rng):
        """Log coverage, but never past yesterday: today's partition is still filling and must be refetched."""
        end = min(rng.end, self._yesterday())
        if end >= rng.start:
            self.store.mark_covered(qk, kind, Span(rng.start, end))

    def _month_info(self):
        monthly = self._monthly if self._monthly is not None else config.BQ_MONTHLY_BUDGET_BYTES
        return self._usage().get(self._month(), 0), monthly

    def budget_status(self):
        used, monthly = self._month_info()
        return {"month_used_bytes": used, "month_budget_bytes": monthly}

    def _est(self, parts, ndays, cached):
        total = sum(parts.values())
        used, monthly = self._month_info()
        return {**parts, "total_bytes": total, "cached_days": cached, "new_days": ndays,
                "month_used_bytes": used, "month_budget_bytes": monthly, "needs_confirm": total > config.BQ_CONFIRM_BYTES}

    # --- hourly story ---
    def _story_plan(self, query, span):
        qk = query_key(query, kind="story")
        return qk, self._missing(qk, "story_hourly", span), self._missing(TOTALS_QK, "totals_hour", span)

    def estimate_story(self, query, span):
        """Dry runs only; counts ONLY days not yet cached (no calls at all when fully cached)."""
        col, pat = parse_query(query)
        _, m, t = self._story_plan(query, span)
        n = (span.end - span.start).days + 1
        mb = self._dry(build_sql("match", m, col, True, samples=True), [("pat", "STRING", pat)]) if m else 0
        tb = self._dry(totals_sql(t), []) if t else 0
        nd = max(_ndays(m and (m.start, m.end)), _ndays(t and (t.start, t.end)))
        return self._est({"match_bytes": mb, "totals_bytes": tb}, nd, n - nd)

    @staticmethod
    def _gate(est, confirm_bytes):
        if est["needs_confirm"] and (confirm_bytes is None or confirm_bytes < est["total_bytes"]):
            raise ConfirmRequired(f"estimated {est['total_bytes']} bytes exceeds confirm threshold {config.BQ_CONFIRM_BYTES}; "
                                  f"pass confirm_bytes >= estimate")

    def fetch_story(self, query, span, confirm_bytes=None):
        """-> (domain_hourly DataFrame[ts,domain,n], totals DataFrame[ts,n]) for the full span, querying only missing days."""
        col, pat = parse_query(query)
        qk, m, t = self._story_plan(query, span)
        if m or t:
            self._gate(self.estimate_story(query, span), confirm_bytes)
        if m:
            rows = self._run(build_sql("match", m, col, True, samples=True), [("pat", "STRING", pat)])
            self.store.put_match_samples(qk, [(r["bucket"], r["domain"], u) for r in sorted(rows, key=lambda r: -int(r["n"]))
                                              for u in (r.get("urls") or [])])
            self.store.put_domain_hourly(qk, pd.DataFrame({"ts": [_utc(r["bucket"]) for r in rows], "domain": [r["domain"] for r in rows],
                                                           "n": [int(r["n"]) for r in rows]}, columns=["ts", "domain", "n"]))
            self._cover(qk, "story_hourly", m)
        if t:
            rows = self._run(totals_sql(t))
            self.store.put_totals(pd.DataFrame({"ts": [_utc(r["bucket"]) for r in rows], "n": [int(r["n"]) for r in rows]},
                                               columns=["ts", "n"]))
            self._cover(TOTALS_QK, "totals_hour", t)
        return self.store.get_domain_hourly(qk, span), self.store.get_totals(span)

    # --- theme rollup ---
    def default_rollup_span(self):
        y = self._yesterday()
        return Span(y - timedelta(days=config.THEME_ROLLUP_DEFAULT_DAYS - 1), y)

    def estimate_rollup(self, span=None):
        span = span or self.default_rollup_span()
        m = self._missing(THEMES_QK, "theme_day", span)
        n = (span.end - span.start).days + 1
        nd = _ndays(m and (m.start, m.end))
        b = (self._dry(theme_sql(m), []) + self._dry(daytotal_sql(m), [])) if m else 0
        return self._est({"rollup_bytes": b}, nd, n - nd)

    def fetch_theme_rollup(self, span=None, confirm_bytes=None):
        span = span or self.default_rollup_span()
        m = self._missing(THEMES_QK, "theme_day", span)
        if not m:
            return 0
        self._gate(self.estimate_rollup(span), confirm_bytes)
        rows = self._run(theme_sql(m))
        tot = self._run(daytotal_sql(m))
        df = pd.DataFrame({"day": [_utc(r["day"]) for r in rows] + [_utc(r["day"]) for r in tot],
                           "theme": [r["theme"] for r in rows] + [TOTAL_THEME] * len(tot),
                           "n": [int(r["n"]) for r in rows] + [int(r["n"]) for r in tot]}, columns=["day", "theme", "n"])
        self.store.put_theme_day(df)
        self._cover(THEMES_QK, "theme_day", m)
        return _ndays((m.start, m.end))

    def theme_curve(self, theme, span):
        """Daily DataFrame[date,count,total] from the local rollup only (zero BigQuery calls); None if span not covered."""
        if self.store.missing_days(THEMES_QK, "theme_day", span):
            return None
        d = self.store.get_theme_day(span, theme)
        idx = pd.date_range(span.start, span.end, tz="UTC")
        c = d[d["theme"] == theme].set_index("day")["n"].reindex(idx, fill_value=0)
        t = d[d["theme"] == TOTAL_THEME].set_index("day")["n"].reindex(idx, fill_value=0)
        return pd.DataFrame({"date": idx, "count": c.to_numpy("int64"), "total": pd.concat([t, c], axis=1).max(axis=1).to_numpy("int64")})

    # --- cluster tiers (T5): short window, day-granular delta cache, angles cover tone ---
    def _cluster_check(self, span, tier):
        if tier not in TIERS:
            raise SourceError(f"tier must be one of {TIERS}, got {tier!r}")
        n = (span.end - span.start).days + 1
        if n < 1 or n > config.CLUSTER_MAX_DAYS:  # before any dry-run
            raise SourceError(f"cluster window must be 1..{config.CLUSTER_MAX_DAYS} days, got {n}")
        return n

    def _cluster_plan(self, query, span, tier):
        """-> (qk, missing Span|None). 'angles' is covered only by angles; 'tone' by tone OR angles."""
        qk = query_key(query, kind="cluster")
        m = self._missing(qk, "cluster_angles", span)
        if tier == "tone" and m:
            t = self._missing(qk, "cluster_tone", span)
            # ponytail: hull of days neither tier covers (one query); disjoint holes between cached blocks refetch a few cached days
            m = self._missing(qk, "cluster_angles", t) if t else None
        return qk, m

    def estimate_cluster(self, query, span, tier):
        """Dry run only for uncached days; no calls at all when cached."""
        n = self._cluster_check(span, tier)
        col, pat = parse_query(query)
        _, m = self._cluster_plan(query, span, tier)
        b = self._dry(cluster_sql(m, tier, col), [("pat", "STRING", pat)]) if m else 0
        nd = _ndays(m and (m.start, m.end))
        return {**self._est({"cluster_bytes": b}, nd, n - nd), "tier": tier}

    def fetch_cluster(self, query, span, tier, confirm_bytes=None):
        """-> (tone DataFrame[day,domain,n,tone_sum,tone_sumsq], theme DataFrame[day,domain,theme,n] | None for tier 'tone').
        Cached rows may come from either tier; theme is None unless tier == 'angles'."""
        self._cluster_check(span, tier)
        col, pat = parse_query(query)
        qk, m = self._cluster_plan(query, span, tier)
        if m:
            self._gate(self.estimate_cluster(query, span, tier), confirm_bytes)
            rows = self._run(cluster_sql(m, tier, col), [("pat", "STRING", pat)])
            tone = [r for r in rows if tier == "tone" or r["theme"] == ALL_THEME]
            cols = ["day", "domain", "n", "tone_sum", "tone_sumsq"]
            self.store.put_cluster_tone(qk, pd.DataFrame({c: [r[c] if c != "day" else _utc(r["day"]) for r in tone] for c in cols}, columns=cols))
            if tier == "angles":
                th = [r for r in rows if r["theme"] != ALL_THEME]
                self.store.put_cluster_theme(qk, pd.DataFrame({"day": [_utc(r["day"]) for r in th], "domain": [r["domain"] for r in th],
                                                               "theme": [r["theme"] for r in th], "n": [int(r["n"]) for r in th]},
                                                              columns=["day", "domain", "theme", "n"]))
            self._cover(qk, f"cluster_{tier}", m)
        return self.store.get_cluster_tone(qk, span), (self.store.get_cluster_theme(qk, span) if tier == "angles" else None)
