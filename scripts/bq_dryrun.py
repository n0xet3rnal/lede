"""Dry-run ONLY (free, scans nothing): estimated bytes. Needs BQ_PROJECT (env or .env) + application-default login.
Usage: python scripts/bq_dryrun.py "theme:ECON_INFLATION" 2024-01-01 2024-03-31
       add --story (hourly story estimate, only uncached days; cache db from env GDELT_DB, default gdelt_cache.db)
       or  --rollup (theme rollup estimate; query arg ignored, pass "-")"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import auth, config  # noqa: F401  (config loads .env)
from src.bigquery_source import BigQuerySource
from src.types import Span

if __name__ == "__main__":
    flag = next((a for a in sys.argv[1:] if a in ("--story", "--rollup")), None)
    args = [a for a in sys.argv[1:] if a != flag]
    if len(args) != 3:
        sys.exit(__doc__)
    q, a, b = args
    span = Span(date.fromisoformat(a), date.fromisoformat(b))
    st = auth.check_bigquery()
    if not st["ok"]:
        sys.exit("BigQuery setup needs attention:\n" + auth.format_problems(st))
    client = auth.default_factory(st["project"])[0]
    if flag:
        from src.store import Store
        from src.story_data import StoryBQ
        s = StoryBQ(client, Store(config.GDELT_DB))
        print(s.estimate_story(q, span) if flag == "--story" else s.estimate_rollup(span))  # dry runs only, nothing billed
        sys.exit(0)
    m, t = BigQuerySource(client).estimate(q, span)
    print(f"match query: {m/1e9:.3f} GB   totals query: {t/1e9:.3f} GB   (dry runs, nothing billed)")
