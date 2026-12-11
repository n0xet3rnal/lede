"""SQLite cache + job log. Track C owns this file."""
import hashlib
import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from src.config import SCHEMA_VERSION

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS series(query_key TEXT, country TEXT, kind TEXT, date TEXT, value REAL, total REAL,
  PRIMARY KEY(query_key, country, kind, date));
CREATE TABLE IF NOT EXISTS fetch_log(query_key TEXT, country TEXT, kind TEXT, start TEXT, end TEXT, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY, query_key TEXT, span TEXT, status TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events(job_id TEXT, seq INTEGER, type TEXT, payload_json TEXT, PRIMARY KEY(job_id, seq));
CREATE TABLE IF NOT EXISTS domain_hourly(query_key TEXT, ts TEXT, domain TEXT, n INTEGER, PRIMARY KEY(query_key, ts, domain));
CREATE TABLE IF NOT EXISTS totals_all(ts TEXT, n INTEGER, res TEXT, PRIMARY KEY(ts, res));
CREATE TABLE IF NOT EXISTS theme_day(day TEXT, theme TEXT, n INTEGER, PRIMARY KEY(day, theme));
CREATE TABLE IF NOT EXISTS domain_day_tone(query_key TEXT, day TEXT, domain TEXT, n INTEGER, tone_sum REAL, tone_sumsq REAL,
  PRIMARY KEY(query_key, day, domain));
CREATE TABLE IF NOT EXISTS match_sample(query_key TEXT, day TEXT, domain TEXT, url TEXT, ts TEXT, PRIMARY KEY(query_key, day, domain, url));
CREATE TABLE IF NOT EXISTS domain_day_theme(query_key TEXT, day TEXT, domain TEXT, theme TEXT, n INTEGER,
  PRIMARY KEY(query_key, day, domain, theme));
"""
TOTAL_THEME = "__TOTAL__"  # theme_day row holding the day's total article count
_TS = "%Y-%m-%dT%H:%M:%S"


def query_key(query: str, **params) -> str:
    """Stable hash of normalised query + params + schema version. (S1-03)"""
    q = " ".join(query.lower().split())
    blob = json.dumps([q, sorted(params.items()), SCHEMA_VERSION], default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _d(x) -> str:
    return pd.Timestamp(x).strftime("%Y-%m-%d")


def _span(span):
    return _d(span.start), _d(span.end)


class Store:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
            self._db.executescript(SCHEMA)
            row = self._db.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
            if row is not None and row[0] != str(SCHEMA_VERSION):
                for (t,) in self._db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                    self._db.execute(f"DROP TABLE {t}")
                self._db.executescript(SCHEMA)
                row = None
            if row is None:
                self._db.execute("INSERT OR REPLACE INTO meta VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            self._db.commit()

    def get_series(self, qk, country, kind, span) -> pd.DataFrame:
        a, b = _span(span)
        with self._lock:
            rows = self._db.execute(
                "SELECT date,value,total FROM series WHERE query_key=? AND country=? AND kind=? "
                "AND date>=? AND date<=? ORDER BY date", (qk, country, kind, a, b)).fetchall()
        df = pd.DataFrame(rows, columns=["date", "count", "total"])
        df["date"] = pd.to_datetime(df["date"], utc=True)
        return df

    def put_series(self, qk, country, kind, df, span=None):
        """Idempotent upsert. Coverage logged = span if given, else df date range."""
        if len(df) == 0 and span is None:
            return
        dates = pd.to_datetime(df["date"], utc=True).dt.strftime("%Y-%m-%d")
        rows = [(qk, country, kind, d, float(c), float(t)) for d, c, t in zip(dates, df["count"], df["total"])]
        a, b = _span(span) if span is not None else (dates.min(), dates.max())
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO series VALUES(?,?,?,?,?,?)", rows)
            self._db.execute("INSERT INTO fetch_log VALUES(?,?,?,?,?,?)",
                             (qk, country, kind, a, b, datetime.now(timezone.utc).isoformat()))
            self._db.commit()

    def fetch_log(self, qk, country, kind):
        with self._lock:
            r = self._db.execute("SELECT start,end,fetched_at FROM fetch_log WHERE query_key=? AND country=? "
                                 "AND kind=? ORDER BY rowid", (qk, country, kind)).fetchall()
        return [{"start": s, "end": e, "fetched_at": f} for s, e, f in r]

    def missing_range(self, qk, country, kind, span):
        """None if span fully covered, else (start, end) dates still to fetch. (S1-20)"""
        a, b = _span(span)
        log = self.fetch_log(qk, country, kind)
        if not log:
            return span.start, span.end
        lo, hi = min(l["start"] for l in log), max(l["end"] for l in log)
        if lo <= a and b <= hi:
            return None
        # ponytail: coverage treated as one contiguous [lo,hi]; disjoint fetches / earlier-data gaps refetch whole span
        if hi < a or lo > a:
            return span.start, span.end
        return max(date.fromisoformat(hi) - timedelta(days=1), span.start), span.end

    # --- story layer: day-granular coverage on fetch_log (country='*') + hourly/theme tables ---
    def missing_days(self, qk, kind, span):
        """None if every day is covered, else ONE contiguous (start,end) spanning the uncovered days.
        Coverage is the exact union of logged ranges, so a gap between two cached blocks is never mistaken for cached data."""
        a, b = (date.fromisoformat(x) for x in _span(span))
        cov = set()
        for l in self.fetch_log(qk, "*", kind):
            d, e = date.fromisoformat(l["start"]), date.fromisoformat(l["end"])
            cov.update(d + timedelta(days=i) for i in range((e - d).days + 1))
        miss = [a + timedelta(days=i) for i in range((b - a).days + 1) if a + timedelta(days=i) not in cov]
        # ponytail: one query over the hull of the holes; holes on both sides of a cached middle re-scan that middle. Split into two queries if that ever matters.
        return (miss[0], miss[-1]) if miss else None

    def mark_covered(self, qk, kind, span):
        a, b = _span(span)
        with self._lock:
            self._db.execute("INSERT INTO fetch_log VALUES(?,?,?,?,?,?)", (qk, "*", kind, a, b, datetime.now(timezone.utc).isoformat()))
            self._db.commit()

    def put_domain_hourly(self, qk, df):
        rows = [(qk, pd.Timestamp(t).strftime(_TS), d, int(n)) for t, d, n in zip(df["ts"], df["domain"], df["n"])]
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO domain_hourly VALUES(?,?,?,?)", rows)
            self._db.commit()

    MAX_SAMPLE_DOMAINS, MAX_SAMPLE_URLS = 40, 3  # per day / per domain-day

    def put_match_samples(self, qk, rows):
        """rows: [(ts, domain, url)] -> keeps <=3 urls per (day, domain) and <=40 domains per day (the busiest-first order given)."""
        seen, doms, out = {}, {}, []
        for ts, dom, url in rows:
            t = pd.Timestamp(ts)
            day = t.strftime("%Y-%m-%d")
            d = doms.setdefault(day, [])
            if dom not in d:
                if len(d) >= self.MAX_SAMPLE_DOMAINS:
                    continue
                d.append(dom)
            k = seen.setdefault((day, dom), set())
            if len(k) < self.MAX_SAMPLE_URLS and url not in k:
                k.add(url)
                out.append((qk, day, dom, url, t.strftime(_TS)))
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO match_sample VALUES(?,?,?,?,?)", out)
            self._db.commit()

    def get_match_samples(self, qk, span):
        a, b = _span(span)
        with self._lock:
            r = self._db.execute("SELECT domain,url,ts FROM match_sample WHERE query_key=? AND day>=? AND day<=? ORDER BY ts,domain,url",
                                 (qk, a, b)).fetchall()
        return [{"domain": d, "url": u, "ts": t} for d, u, t in r]

    @staticmethod
    def _tsrange(span):
        return pd.Timestamp(span.start).strftime(_TS), (pd.Timestamp(span.end) + timedelta(days=1)).strftime(_TS)

    def get_domain_hourly(self, qk, span):
        a, b = self._tsrange(span)
        with self._lock:
            r = self._db.execute("SELECT ts,domain,n FROM domain_hourly WHERE query_key=? AND ts>=? AND ts<? ORDER BY ts,domain",
                                 (qk, a, b)).fetchall()
        df = pd.DataFrame(r, columns=["ts", "domain", "n"])
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        return df

    def put_cluster_tone(self, qk, df):
        rows = [(qk, _d(d), dom, int(n), float(a), float(b)) for d, dom, n, a, b in
                zip(df["day"], df["domain"], df["n"], df["tone_sum"], df["tone_sumsq"])]
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO domain_day_tone VALUES(?,?,?,?,?,?)", rows)
            self._db.commit()

    def get_cluster_tone(self, qk, span):
        a, b = _span(span)
        with self._lock:
            r = self._db.execute("SELECT day,domain,n,tone_sum,tone_sumsq FROM domain_day_tone WHERE query_key=? AND day>=? AND day<=? "
                                 "ORDER BY day,domain", (qk, a, b)).fetchall()
        return pd.DataFrame(r, columns=["day", "domain", "n", "tone_sum", "tone_sumsq"])

    def put_cluster_theme(self, qk, df):
        rows = [(qk, _d(d), dom, t, int(n)) for d, dom, t, n in zip(df["day"], df["domain"], df["theme"], df["n"])]
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO domain_day_theme VALUES(?,?,?,?,?)", rows)
            self._db.commit()

    def get_cluster_theme(self, qk, span):
        a, b = _span(span)
        with self._lock:
            r = self._db.execute("SELECT day,domain,theme,n FROM domain_day_theme WHERE query_key=? AND day>=? AND day<=? "
                                 "ORDER BY day,domain,theme", (qk, a, b)).fetchall()
        return pd.DataFrame(r, columns=["day", "domain", "theme", "n"])

    def put_totals(self, df, res="hour"):
        rows = [(pd.Timestamp(t).strftime(_TS), int(n), res) for t, n in zip(df["ts"], df["n"])]
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO totals_all VALUES(?,?,?)", rows)
            self._db.commit()

    def get_totals(self, span, res="hour"):
        a, b = self._tsrange(span)
        with self._lock:
            r = self._db.execute("SELECT ts,n FROM totals_all WHERE res=? AND ts>=? AND ts<? ORDER BY ts", (res, a, b)).fetchall()
        df = pd.DataFrame(r, columns=["ts", "n"])
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        return df

    def put_theme_day(self, df):
        """df[day,theme,n]; the per-day total goes in as theme TOTAL_THEME."""
        rows = [(_d(d), t, int(n)) for d, t, n in zip(df["day"], df["theme"], df["n"])]
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO theme_day VALUES(?,?,?)", rows)
            self._db.commit()

    def get_theme_day(self, span, theme=None):
        a, b = _span(span)
        q, args = "SELECT day,theme,n FROM theme_day WHERE day>=? AND day<=?", [a, b]
        if theme:
            q, args = q + " AND theme IN (?,?)", args + [theme, TOTAL_THEME]
        with self._lock:
            r = self._db.execute(q + " ORDER BY day,theme", args).fetchall()
        df = pd.DataFrame(r, columns=["day", "theme", "n"])
        df["day"] = pd.to_datetime(df["day"], utc=True)
        return df

    def search_themes(self, q, limit=20):
        """Case-insensitive substring (every word) over theme label; difflib fallback. -> [{theme,label,n}] by total n desc."""
        with self._lock:
            r = self._db.execute("SELECT theme,SUM(n) FROM theme_day WHERE theme<>? GROUP BY theme ORDER BY 2 DESC,1", (TOTAL_THEME,)).fetchall()
        items = [{"theme": t, "label": t.replace("_", " ").title(), "n": int(n)} for t, n in r]
        words = (q or "").lower().replace("_", " ").split()
        hit = [i for i in items if all(w in i["label"].lower() for w in words)]
        if not hit and words:
            import difflib
            near = set(difflib.get_close_matches(" ".join(words), [i["label"].lower() for i in items], n=limit, cutoff=0.6))
            hit = [i for i in items if i["label"].lower() in near]
        return hit[:limit]

    def get_meta(self, k):
        with self._lock:
            r = self._db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else None

    def put_meta(self, k, v):
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v)))
            self._db.commit()

    # --- jobs / events ---
    def create_job(self, job_id, qk, span):
        a, b = _span(span)
        with self._lock:
            self._db.execute("INSERT INTO jobs VALUES(?,?,?,?,?)",
                             (job_id, qk, f"{a}..{b}", "running", datetime.now(timezone.utc).isoformat()))
            self._db.commit()

    def set_status(self, job_id, status):
        with self._lock:
            self._db.execute("UPDATE jobs SET status=? WHERE job_id=?", (status, job_id))
            self._db.commit()

    def get_job(self, job_id):
        with self._lock:
            r = self._db.execute("SELECT job_id,query_key,span,status,created_at FROM jobs WHERE job_id=?",
                                 (job_id,)).fetchone()
        return dict(zip(("job_id", "query_key", "span", "status", "created_at"), r)) if r else None

    def find_finished_job(self, qk, span):
        a, b = _span(span)
        with self._lock:
            r = self._db.execute("SELECT job_id FROM jobs WHERE query_key=? AND span=? AND status LIKE 'done%' "
                                 "ORDER BY rowid DESC LIMIT 1", (qk, f"{a}..{b}")).fetchone()
        return r[0] if r else None

    def append_event(self, job_id, type, payload):
        with self._lock:
            seq = self._db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM events WHERE job_id=?", (job_id,)).fetchone()[0]
            self._db.execute("INSERT INTO events VALUES(?,?,?,?)", (job_id, seq, type, json.dumps(payload)))
            self._db.commit()
        return seq

    def events_since(self, job_id, seq):
        with self._lock:
            r = self._db.execute("SELECT seq,type,payload_json FROM events WHERE job_id=? AND seq>? ORDER BY seq",
                                 (job_id, seq)).fetchall()
        return [{"seq": s, "type": t, "payload": json.loads(p)} for s, t, p in r]
