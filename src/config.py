"""All constants in one place."""
SEED = 1234
SCHEMA_VERSION = 1

# Client / scheduler
MIN_SPACING = 6.0          # seconds between HTTP calls (GDELT asks for 1 per 5 s)
BACKOFF_BASE = 10.0        # seconds; doubles per retry
BACKOFF_CAP = 120.0
BACKOFF_JITTER = 0.25      # +/- fraction
MAX_RETRIES = 4
REQUEST_TIMEOUT = 30.0

# Priorities (lower = more urgent)
P0, P1, P2, P3 = 0, 1, 2, 3

# Analysis
Z_WINDOW = 30
Z_SPIKE = 2.0
SPIKE_MERGE_DAYS = 5
MIN_MEAN_DAILY_COUNT = 5.0   # eligibility: mean daily article count
MIN_NONZERO_DAY_SHARE = 0.5  # eligibility: share of days with count > 0
NULL_SHIFTS = 200
NULL_PERCENTILE = 95
MIN_EDGE_WEIGHT = 0.2        # practical-significance floor on top of the null (S1-35: ~20 noise pairs, 5% null alone leaks)
MIN_DAYS_PRESENT = 0.9

API_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

# BigQuery source (cost guard, S3-21)
BQ_TABLE = "gdelt-bq.gdeltv2.gkg_partitioned"
BQ_MAX_QUERY_BYTES = 20 * 10**9        # refuse any single query estimated above this
BQ_MONTHLY_BUDGET_BYTES = 300 * 10**9  # refuse if persisted monthly usage + estimate exceeds this
BQ_USAGE_FILE = "bq_usage.json"

# Story data layer (T4)
BQ_CONFIRM_BYTES = 5 * 10**9     # estimates above this need explicit confirm_bytes
THEME_MIN_COUNT = 5              # theme rollup HAVING n >= this (per day)
THEME_ROLLUP_DEFAULT_DAYS = 30

# Cluster views (T5): short window, extra columns (tone / themes) => costly per day, so hard-capped
CLUSTER_DEFAULT_DAYS = 3
CLUSTER_MAX_DAYS = 7
CLUSTER_MIN_DOMAIN_ARTICLES = 3  # server-side floor: domain needs >= this many articles in the fetched range
CLUSTER_MIN_THEME_COUNT = 2      # server-side floor per (domain, day, theme)


# --- env overrides (README/.env.example): optional .env in the repo root; real environment variables win ---
import os as _os
from pathlib import Path as _Path


def load_env(path=None, environ=None):
    """Tiny .env parser (KEY=VALUE, '#' comments, optional quotes). Never overrides variables already set. -> keys loaded."""
    environ = _os.environ if environ is None else environ
    path = _Path(path) if path else _Path(__file__).resolve().parent.parent / ".env"
    got = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return got
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, _, v = ln.partition("=")
        k, v = k.strip().removeprefix("export ").strip(), v.strip()
        if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #")[0].strip()
        if k and k not in environ:
            environ[k] = v
            got.append(k)
    return got


def apply_env(environ=None):
    """Re-read the BQ_* limits from the environment into this module (GB are 10**9 bytes). Bad values are ignored."""
    environ = _os.environ if environ is None else environ
    g = globals()
    for var, name in (("BQ_MAX_QUERY_GB", "BQ_MAX_QUERY_BYTES"), ("BQ_MONTHLY_BUDGET_GB", "BQ_MONTHLY_BUDGET_BYTES"),
                      ("BQ_CONFIRM_GB", "BQ_CONFIRM_BYTES")):
        try:
            v = float(environ[var])
            if v > 0:
                g[name] = int(v * 10**9)
        except (KeyError, ValueError):
            pass
    if environ.get("GDELT_DB"):
        g["GDELT_DB"] = environ["GDELT_DB"]


GDELT_DB = "gdelt_cache.db"
load_env()
apply_env()
