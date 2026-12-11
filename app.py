"""python app.py [--demo] [--check] [--fake] [--no-browser] [--port N]
Default: the story app on real BigQuery (your own Google account, budget-guarded). If setup is incomplete it prints a
numbered fix list and starts in DEMO MODE (offline planted story, no BigQuery, free). --check only verifies setup."""
import argparse
import sys
import threading
import webbrowser

from src import auth, config


def _gb(n):
    return f"{n / 1e9:.1f} GB"


def build(mode, project=None, factory=None, db=None):
    """-> (app, story). mode 'demo' | 'live' | 'fake'. Nothing is queried here."""
    from src.server import create_app
    from src.store import Store
    db = db or config.GDELT_DB
    if mode == "fake":
        from src.fake import FakeSource
        return create_app(FakeSource(), Store(db)), None
    if mode == "demo":
        from datetime import date, timedelta
        from src.demo_source import FakeStory
        from src.types import Span
        store = Store(":memory:")
        story = FakeStory(store=store)
        story.seed_themes(Span(date.today() - timedelta(days=29), date.today()))
        return create_app(None, store, story=story), story
    from src.story_data import StoryBQ
    client, _, _ = (factory or auth.default_factory)(project)
    store = Store(db)
    story = StoryBQ(client, store)
    return create_app(None, store, story=story), story


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--demo", action="store_true", help="offline demo of a planted story (no BigQuery)")
    ap.add_argument("--check", action="store_true", help="check BigQuery setup (free dry run) and exit 0/1")
    ap.add_argument("--fake", action="store_true", help="old synthetic country demo")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(line_buffering=True)  # show URL/mode immediately even when piped

    if a.fake:
        mode, st = "fake", None
    elif a.demo:
        mode, st = "demo", None
    else:
        st = auth.check_bigquery()
        if a.check:
            if st["ok"]:
                print(f"BigQuery OK: project {st['project']}, account: {st['account_hint']}. "
                      f"Monthly cap {_gb(config.BQ_MONTHLY_BUDGET_BYTES)}, per-query cap {_gb(config.BQ_MAX_QUERY_BYTES)}.")
            else:
                print("BigQuery setup needs attention:\n" + auth.format_problems(st))
            return 0 if st["ok"] else 1
        mode = "live" if st["ok"] else "demo"
        if not st["ok"]:
            print("BigQuery is not ready, starting in DEMO MODE instead. To use real data:\n" + auth.format_problems(st) + "\n")
    app, story = build(mode, st and st["project"])
    url = f"http://{a.host}:{a.port}/"
    if mode == "live":
        b = story.budget_status()
        print(f"LIVE mode, project {st['project']}. This month: {_gb(b['month_used_bytes'])} used of the app's {_gb(b['month_budget_bytes'])} cap "
              f"(BigQuery free tier is 1 TB/month).")
    elif mode == "demo":
        print("DEMO MODE: offline planted story, no BigQuery, nothing is billed. Run `python app.py --check` after fixing setup.")
    print(f"Open {url}")
    if not a.no_browser:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    import uvicorn
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
