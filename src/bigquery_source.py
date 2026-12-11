"""BigQuery Source over gdelt-bq.gdeltv2.gkg_partitioned. Frugal by design: partition-pruned, minimal columns,
dry-run guard before every query, persisted monthly budget, totals cached by day.
The injected client exposes .query(sql, job_config) -> job; job_config is a plain dict
({"dry_run","use_query_cache","maximum_bytes_billed","params":[(name,type,value)]}); the real-client adapter
converts it to google QueryJobConfig. google-cloud-bigquery is imported lazily in make_bigquery_source only."""
import json
import re
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from . import config, domains
from .store import Store
from .types import Country, SourceError, Span

TOTALS_KEY, TOTALS_KIND, ALL = "__totals__", "total", "*"
# GKG DATE is INT64 YYYYMMDDHHMMSS; hour derived from it (partition filter still prunes by day)
HOUR = "TIMESTAMP_TRUNC(PARSE_TIMESTAMP('%Y%m%d%H%M%S', CAST(DATE AS STRING)), HOUR)"
# Daily bucket uses the _PARTITIONTIME pseudo-column: it is NOT a billed column, so daily queries scan fewer bytes
# than hourly ones (hourly must read the real DATE column).
DAY = "TIMESTAMP_TRUNC(_PARTITIONTIME, DAY)"
_THEME = re.compile(r"^[A-Z0-9_]+$")


class BudgetError(SourceError):
    pass


def _utc(x):
    x = pd.Timestamp(x)
    return x.tz_localize("UTC") if x.tzinfo is None else x.tz_convert("UTC")


def _like_escape(s):
    return re.sub(r"([\\%_])", r"\\\1", s)


_TOKEN = re.compile(r"[^\W_]+")  # letters/digits only: URLs separate words with - _ / . etc.
_GAP = r"(?:[^a-z0-9]+[a-z0-9]+){0,3}"  # loose phrase: up to 3 other words between ('jensen-huang-faces-scandal')
_SEP = r"[^a-z0-9]+"
_EDGE_L, _EDGE_R = r"(?:^|[^a-z0-9])", r"s?(?:[^a-z0-9]|$)"  # whole words; optional plural 's'


def _phrase(text, exact):
    words = _TOKEN.findall(text.lower())
    if not words:
        return None
    return _EDGE_L + (_SEP if exact else _GAP + _SEP).join(map(re.escape, words)) + _EDGE_R


def parse_query(q):
    """-> (column, pattern). 'theme:X' -> ('V2Themes', LIKE '%X,%').
    Anything else (optionally 'url:' prefixed) -> ('DocumentIdentifier', RE2 regex on the lowercased URL):
      blue wave          words in order, whole words, up to 3 other words between them
      "blue wave"        exact adjacent phrase
      a OR "b c"         either alternative
    Whole-word matching means 'apple' does not match 'pineapple' and 'ai' does not match 'said'."""
    q = (q or "").strip()
    kind, _, rest = q.partition(":")
    if kind.lower() == "theme":
        rest = rest.strip()
        if not _THEME.match(rest):
            raise ValueError(f"invalid theme name {rest!r} (must match ^[A-Z0-9_]+$)")
        # trailing comma anchors the full theme name (V2Themes is 'THEME,offset;...')
        return "V2Themes", f"%{rest},%"
    text = (rest if kind.lower() == "url" else q).strip()
    alts = []
    for part in re.split(r"\s+OR\s+", text):
        part = part.strip()
        exact = len(part) > 1 and part[0] == part[-1] == '"'
        pat = _phrase(part, exact)
        if pat:
            alts.append(pat)
    if not alts:
        raise ValueError("empty query")
    return "DocumentIdentifier", alts[0] if len(alts) == 1 else "|".join(f"(?:{a})" for a in alts)


def describe_query(q):
    """Plain-language reading of parse_query, for the search-as-you-type hint. Never raises.
    -> {mode:'words'|'phrase'|'any'|'theme', alternatives:[str], hint:str, valid:bool}"""
    q = (q or "").strip()
    kind, _, rest = q.partition(":")
    if kind.lower() == "theme":
        ok = bool(_THEME.match(rest.strip()))
        return {"mode": "theme", "alternatives": [rest.strip()] if ok else [], "valid": ok,
                "hint": "articles tagged with this GDELT theme" if ok else "theme names use capital letters, digits and underscores, e.g. theme:ECON_INFLATION"}
    text = (rest if kind.lower() == "url" else q).strip()
    alts, exact = [], []
    for part in re.split(r"\s+OR\s+", text):
        part = part.strip()
        ex = len(part) > 1 and part[0] == part[-1] == '"'
        words = _TOKEN.findall(part.lower())
        if words:
            alts.append(" ".join(words)); exact.append(ex)
    if not alts:
        return {"mode": "words", "alternatives": [], "valid": False, "hint": "type a word or two"}
    if len(alts) > 1:
        mode, hint = "any", "any of these; each is matched as whole words"
    elif exact[0]:
        mode, hint = "phrase", "exact phrase, words side by side"
    elif len(alts[0].split()) > 1:
        mode, hint = "words", "words in order, up to 3 words between; wrap in quotes for the exact phrase"
    else:
        mode, hint = "words", "whole word only, so 'apple' will not match 'pineapple'"
    return {"mode": mode, "alternatives": alts, "valid": True, "hint": hint}


def build_sql(kind, span, column=None, hourly=False, samples=False):
    """Pure SQL builder. kind 'match' (needs column) -> per (day,domain) counts; 'total' -> per (day,domain) totals.
    Partition filter on _PARTITIONTIME is mandatory; only needed columns are touched."""
    if span is None:
        raise ValueError("refusing to build SQL without a _PARTITIONTIME span")
    end = span.end + timedelta(days=1)
    where = f"_PARTITIONTIME >= TIMESTAMP('{span.start.isoformat()}') AND _PARTITIONTIME < TIMESTAMP('{end.isoformat()}')"
    if kind == "match":
        if column == "V2Themes":
            where += " AND V2Themes LIKE @pat"
        elif column == "DocumentIdentifier":
            where += " AND REGEXP_CONTAINS(LOWER(DocumentIdentifier), @pat)"
        else:
            raise ValueError(f"bad match column {column!r}")
    elif kind != "total":
        raise ValueError(kind)
    # samples: ARRAY_AGG over DocumentIdentifier, a column the regex match already reads -> same billed bytes
    extra = ", ARRAY_AGG(DocumentIdentifier LIMIT 3) AS urls" if samples and kind == "match" and column == "DocumentIdentifier" else ""
    return (f"SELECT {HOUR if hourly else DAY} AS bucket, SourceCommonName AS domain, COUNT(*) AS n{extra}\n"
            f"FROM `{config.BQ_TABLE}`\nWHERE {where}\nGROUP BY bucket, domain")


class BigQuerySource:
    def __init__(self, client, store=None, usage_path=None, max_query_bytes=None, monthly_budget_bytes=None,
                 resolution="day"):
        if resolution not in ("day", "hour"):
            raise ValueError("resolution must be 'day' or 'hour'")
        self.resolution = resolution  # default query resolution; "day" is cheapest (no DATE column read)
        self.client = client
        self.store = store or Store(":memory:")  # in-memory store = per-instance memo of day totals
        self.usage_path = usage_path or config.BQ_USAGE_FILE
        self._max, self._monthly = max_query_bytes, monthly_budget_bytes
        self._memo = []  # [{q, span, hrs, daily, hourly}]
        self._hrtot, self._hrcov = {}, None  # hourly totals {(cc, hour): n} and their date coverage
        self.last_unmapped = {}  # domain -> match count dropped for lack of a country
        self.unmapped_share = 0.0

    # --- cost guard ---
    def _usage(self):
        try:
            with open(self.usage_path) as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):
            return {}

    def _month(self):
        return datetime.now(timezone.utc).strftime("%Y-%m")

    _DRY_TTL = 600  # seconds; a Run click repeats the estimate several times, each one a network round trip to Google

    def _dry(self, sql, params):
        key, now = (sql, repr(params)), time.monotonic()
        memo = self.__dict__.setdefault("_dry_memo", {})
        if key in memo and now - memo[key][0] < self._DRY_TTL:
            return memo[key][1]
        job = self.client.query(sql, job_config={"dry_run": True, "use_query_cache": False, "params": params})
        memo[key] = (now, int(job.total_bytes_processed))
        return memo[key][1]

    def _run(self, sql, params=()):
        if "_PARTITIONTIME" not in sql:
            raise ValueError("refusing query without partition filter")
        params = list(params)
        est = self._dry(sql, params)
        cap = self._max if self._max is not None else config.BQ_MAX_QUERY_BYTES
        monthly = self._monthly if self._monthly is not None else config.BQ_MONTHLY_BUDGET_BYTES
        used = self._usage().get(self._month(), 0)
        if est > cap:
            raise BudgetError(f"estimated {est} bytes exceeds per-query cap {cap}", query=sql)
        if used + est > monthly:
            raise BudgetError(f"estimated {est} + monthly usage {used} exceeds monthly budget {monthly}", query=sql)
        job = self.client.query(sql, job_config={"dry_run": False, "params": params,
                                                 "maximum_bytes_billed": min(cap, monthly - used)})
        rows = list(job.result())
        u = self._usage()
        u[self._month()] = used + int(getattr(job, "total_bytes_billed", None) or 0)
        with open(self.usage_path, "w") as f:
            json.dump(u, f)
        return rows

    def estimate(self, query, span, resolution=None):
        """Dry runs only (free): estimated bytes for (match query, totals query) at the given resolution."""
        hourly = (resolution or self.resolution) == "hour"
        col, pat = parse_query(query)
        return (self._dry(build_sql("match", span, col, hourly), [("pat", "STRING", pat)]),
                self._dry(build_sql("total", span, hourly=hourly), []))

    # --- totals: queried hourly, cached by day in the store; hourly kept in a per-instance memo (store is daily-only) ---
    def _query_totals(self, sub, hourly=False):
        rows = self._run(build_sql("total", sub, hourly=hourly))
        agg, _ = domains.aggregate((_utc(r["bucket"]), r["domain"], int(r["n"])) for r in rows)
        if hourly:
            self._hrtot.update(agg)
            lo, hi = sub.start, sub.end
            if self._hrcov and sub.start <= self._hrcov[1] + timedelta(days=1) and sub.end >= self._hrcov[0] - timedelta(days=1):
                lo, hi = min(lo, self._hrcov[0]), max(hi, self._hrcov[1])
            self._hrcov = (lo, hi)
        by = {}
        for (cc, h), n in agg.items():
            by.setdefault(cc, {}).setdefault(h.tz_localize(None).normalize(), 0)
            by[cc][h.tz_localize(None).normalize()] += n
        for cc, m in by.items():
            df = pd.DataFrame({"date": list(m), "count": list(m.values())}).sort_values("date")
            df["total"] = df["count"]
            self.store.put_series(TOTALS_KEY, cc, TOTALS_KIND, df, span=sub)
        self.store.put_meta(TOTALS_KEY + ":countries", sorted(set(self.store.get_meta(TOTALS_KEY + ":countries") or []) | set(by)))
        self.store.put_series(TOTALS_KEY, ALL, TOTALS_KIND, pd.DataFrame({"date": [], "count": [], "total": []}), span=sub)

    def _ensure_totals(self, span, hourly=False):
        if hourly:  # hourly totals live only in the memo; one hourly scan also refreshes the daily store cache
            c = self._hrcov
            if not (c and c[0] <= span.start and span.end <= c[1]):
                self._query_totals(span, True)  # ponytail: refetches whole span when hourly totals not in memo (warm store, fresh instance)
            return
        miss = self.store.missing_range(TOTALS_KEY, ALL, TOTALS_KIND, span)
        if miss:
            self._query_totals(Span(pd.Timestamp(miss[0]).date(), pd.Timestamp(miss[1]).date()))

    # --- bulk + Source API ---
    def _entry(self, query, span, hourly):
        for e in self._memo:  # an hourly entry also serves daily requests (daily = sum of hours); not the reverse
            if e["q"] == query and e["span"].start <= span.start and span.end <= e["span"].end and (e["hourly_q"] or not hourly):
                return e

    @staticmethod
    def _cut(res, span, hourly):
        lo, hi = pd.Timestamp(span.start, tz="UTC"), pd.Timestamp(span.end + timedelta(days=1 if hourly else 0), tz="UTC")
        ok = (lambda d: (d >= lo) & (d < hi)) if hourly else (lambda d: (d >= lo) & (d <= hi))
        return {cc: df[ok(df["date"])].reset_index(drop=True) for cc, df in res.items()}

    def _load(self, query, span, hourly=False):
        hourly = hourly or self.resolution == "hour"
        e = self._entry(query, span, hourly)
        if e:
            return e
        col, pat = parse_query(query)
        rows = self._run(build_sql("match", span, col, hourly), [("pat", "STRING", pat)])
        agg, un = domains.aggregate((_utc(r["bucket"]), r["domain"], int(r["n"])) for r in rows)
        self.last_unmapped = dict(un)
        tot = sum(agg.values()) + sum(un.values())
        self.unmapped_share = sum(un.values()) / tot if tot else 0.0
        hrs = {}
        for (cc, h), n in agg.items():
            hrs.setdefault(cc, {})[h] = n
        e = {"q": query, "span": span, "hrs": hrs, "daily": None, "hourly": None, "hourly_q": hourly}
        self._memo.append(e)
        return e

    def fetch_all(self, query, span):
        """ONE bulk result for all countries: {country_code: DataFrame[date,count,total]} DAILY, full span, zero-filled."""
        e = self._load(query, span)
        if e["daily"] is None:
            sp = e["span"]
            self._ensure_totals(sp, hourly=self.resolution == "hour")
            idx = pd.date_range(sp.start, sp.end, tz="UTC")
            out = {}
            for cc, m in e["hrs"].items():
                c = pd.Series(m).groupby(lambda h: h.normalize()).sum().reindex(idx, fill_value=0)
                t = self.store.get_series(TOTALS_KEY, cc, TOTALS_KIND, sp).set_index("date")["count"].reindex(idx, fill_value=0)
                out[cc] = pd.DataFrame({"date": idx, "count": c.to_numpy(dtype="int64"),
                                        "total": pd.concat([t, c], axis=1).max(axis=1).to_numpy(dtype="int64")})
            e["daily"] = out
        return self._cut(e["daily"], span, False)

    def fetch_all_hourly(self, query, span):
        """Same memoised query pair, hourly UTC frames {country: DataFrame[date,count,total]}, zero-filled."""
        e = self._load(query, span, hourly=True)
        if e["hourly"] is None:
            sp = e["span"]
            self._ensure_totals(sp, hourly=True)
            idx = pd.date_range(sp.start, sp.end + timedelta(days=1), freq="h", tz="UTC", inclusive="left")
            out = {}
            for cc, m in e["hrs"].items():
                c = pd.Series(m).reindex(idx, fill_value=0)
                t = pd.Series({h: n for (k, h), n in self._hrtot.items() if k == cc}, dtype="int64").reindex(idx, fill_value=0)
                out[cc] = pd.DataFrame({"date": idx, "count": c.to_numpy(dtype="int64"),
                                        "total": pd.concat([t, c], axis=1).max(axis=1).to_numpy(dtype="int64")})
            e["hourly"] = out
        return self._cut(e["hourly"], span, True)

    def discover(self, query, span):
        res = self.fetch_all(query, span)
        cs = [Country(cc, domains.NAMES.get(cc, cc), float(df["count"].sum())) for cc, df in res.items()]
        return sorted((c for c in cs if c.volume > 0), key=lambda c: (-c.volume, c.code))

    def series(self, query, country, span, priority=1):
        df = self.fetch_all(query, span).get(country)
        if df is None:  # country with no matches: all-zero series
            idx = pd.date_range(span.start, span.end, tz="UTC")
            df = pd.DataFrame({"date": idx, "count": 0, "total": 0})
        return df.copy()


class _RealClient:
    """Adapts dict job_config to google QueryJobConfig."""
    def __init__(self, bq, client):
        self.bq, self.c = bq, client

    def query(self, sql, job_config):
        kw = {k: v for k, v in job_config.items() if k != "params"}
        kw["query_parameters"] = [self.bq.ScalarQueryParameter(n, t, v) for n, t, v in job_config.get("params", [])]
        return self.c.query(sql, job_config=self.bq.QueryJobConfig(**kw))


def make_bigquery_source(project, store=None, usage_path=None, **kw):
    from google.cloud import bigquery  # lazy: optional dependency
    return BigQuerySource(_RealClient(bigquery, bigquery.Client(project=project)), store, usage_path, **kw)
