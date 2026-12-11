"""JSON API + static site. Payloads carry "v":1; UI tolerates unknown fields."""
import csv
import io
import math
import threading
from datetime import date
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import analysis as an
from . import jobs
from .bigquery_source import describe_query
from .types import Span

_PLAIN = {"ECON": "economic", "EPU": "policy uncertainty", "WB": "", "TAX": "", "FNCACT": "roles", "SOC": "social", "ENV": "environment",
          "GEN": "general", "UNGP": "UN principles", "MEDIA": "media", "CRISISLEX": "crisis", "USPEC": "US policy", "EDU": "education"}


def plain_theme(theme):
    """ECON_INFLATION -> 'Economic inflation'; WB_696_PUBLIC_SECTOR -> 'Public sector'. Drops numeric World Bank ids."""
    words = [_PLAIN.get(w, w.lower()) for w in theme.split("_") if not w.isdigit()]
    t = " ".join(w for w in words if w)
    return t[:1].upper() + t[1:] if t else theme


SITE = Path(__file__).resolve().parent.parent / "site"


class SpanIn(BaseModel):
    start: date
    end: date


class JobIn(BaseModel):
    query: str
    span: SpanIn


def create_app(source, store, background=True, story=None):
    app = FastAPI(title="Lede")
    app.add_middleware(GZipMiddleware, minimum_size=1024)  # JSON events and JS shrink ~5x

    @app.post("/jobs")
    def post_job(body: JobIn):
        span = Span(body.span.start, body.span.end)
        job_id, cached = jobs.new_job(store, body.query, span)
        if not cached:
            args = (source, store, job_id, body.query, span)
            if background:
                threading.Thread(target=jobs.run_job, args=args, daemon=True).start()
            else:
                jobs.run_job(*args)
        return {"v": 1, "job_id": job_id}

    def _job(job_id):
        j = store.get_job(job_id)
        if not j:
            raise HTTPException(404, "unknown job")
        return j

    @app.get("/jobs/{job_id}/events")
    def events(job_id: str, since: int = 0):
        _job(job_id)
        if story is not None and since == 0:
            from . import story_jobs
            story_jobs.ensure_network(store, job_id)  # finished jobs from before the network event get it once, locally
        return {"v": 1, "events": store.events_since(job_id, since)}

    @app.get("/jobs/{job_id}/country/{code}")
    def country(job_id: str, code: str):
        j = _job(job_id)
        a, b = j["span"].split("..")
        span = Span(date.fromisoformat(a), date.fromisoformat(b))
        df = store.get_series(j["query_key"], code, jobs.KIND, span)
        if df.empty:
            raise HTTPException(404, "no cached data for country")
        _, share, _, spikes = an.analyze_country(df, pd.date_range(span.start, span.end))
        dates = pd.date_range(span.start, span.end)
        series = [{"date": d.date().isoformat(), "share": None if math.isnan(s) else float(s)}
                  for d, s in zip(dates, share)]
        return {"v": 1, "code": code, "series": series, "spikes": [d.date().isoformat() for d in spikes]}

    def _csv(job_id, name, header, rows):
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{job_id}_{name}.csv"'})

    @app.get("/jobs/{job_id}/export/series.csv")
    def export_series(job_id: str):
        j = _job(job_id)
        a, b = j["span"].split("..")
        span = Span(date.fromisoformat(a), date.fromisoformat(b))
        codes = sorted(c[0] for c in store.get_meta(f"discover:{j['query_key']}") or [])
        rows = []
        for code in codes:  # cache only: no source calls
            df = store.get_series(j["query_key"], code, jobs.KIND, span)
            for d, n, t in zip(df["date"], df["count"], df["total"]):
                rows.append((code, d.date().isoformat(), n, t, n / t if t else ""))
        return _csv(job_id, "series", ["country", "date", "count", "total", "share"], rows)

    @app.get("/jobs/{job_id}/export/edges.csv")
    def export_edges(job_id: str):
        _job(job_id)
        rows = []
        for e in store.events_since(job_id, 0):
            p = e["payload"]
            if e["type"] == "edge":
                rows.append(("corr", p["a"], p["b"], p["weight"], ""))
            elif e["type"] == "lead":
                rows.append(("lead", p["a"], p["b"], p["weight"], p["lag"]))
        return _csv(job_id, "edges", ["type", "a", "b", "weight", "lag"], rows)

    if story is not None:
        from . import story_jobs

        class StoryIn(BaseModel):
            query: str
            span: SpanIn
            ticker: str | None = None
            confirm_bytes: int | None = None

        @app.get("/estimate")
        def estimate(query: str, start: date, end: date):
            try:
                est = story.estimate_story(query, Span(start, end))
            except ValueError as e:  # parse_query: unusable search text
                raise HTTPException(400, str(e))
            return {"v": 1, **story.budget_status(), **est}

        @app.post("/stories")
        def post_story(body: StoryIn):
            span = Span(body.span.start, body.span.end)
            job_id, cached = story_jobs.new_story(store, body.query, span, body.ticker)
            if cached:
                return {"v": 1, "job_id": job_id}
            try:
                est = story.estimate_story(body.query, span)
            except ValueError as e:
                store.set_status(job_id, "cancelled")
                raise HTTPException(400, str(e))
            if est["needs_confirm"] and (body.confirm_bytes or 0) < est["total_bytes"]:
                store.set_status(job_id, "cancelled")
                raise HTTPException(409, {"needs_confirm": True, "estimate": est})
            args = (story, store, job_id, body.query, span, body.ticker, body.confirm_bytes)
            if background:
                threading.Thread(target=story_jobs.run_story, args=args, daemon=True).start()
            else:
                story_jobs.run_story(*args)
            return {"v": 1, "job_id": job_id}

        from .types import SourceError

        class ClustersIn(BaseModel):
            tier: str | None = None
            days: int | None = None
            start: date | None = None
            confirm_bytes: int | None = None

        def _cluster_ctx(job_id, tier, days, start):
            if tier not in (None, "tone", "angles"):
                raise HTTPException(400, "tier must be 'tone' or 'angles'")
            j = _job(job_id)
            ctx = story_jobs.job_context(store, job_id) if j["status"].startswith("done") else None
            if ctx is None:
                raise HTTPException(400, "job is not a finished story")
            try:
                win = story_jobs.cluster_window(ctx[1], ctx[2], days, start)
            except SourceError as e:
                raise HTTPException(400, str(e))
            return ctx[0], ctx[1], win, Span(date.fromisoformat(win["start"]), date.fromisoformat(win["end"]))

        @app.get("/clusters/estimate")
        def cluster_estimate(job_id: str, tier: str, days: int | None = None, start: date | None = None):
            q, _, win, w = _cluster_ctx(job_id, tier, days, start)
            return {"v": 1, "window": win, **story.estimate_cluster(q, w, tier)}

        @app.post("/stories/{job_id}/clusters")
        def post_clusters(job_id: str, body: ClustersIn):
            q, span, win, w = _cluster_ctx(job_id, body.tier, body.days, body.start)
            if body.tier:
                est = story.estimate_cluster(q, w, body.tier)
                if est["needs_confirm"] and (body.confirm_bytes or 0) < est["total_bytes"]:
                    raise HTTPException(409, {"needs_confirm": True, "estimate": est})
            story_jobs.run_clusters(story, store, job_id, q, span, body.tier, body.days, body.confirm_bytes, body.start)
            return {"v": 1, "job_id": job_id, "window": win}

        @app.get("/status")
        def status():  # "demo" = offline planted story, no BigQuery; "live" = real data, budget-guarded
            return {"v": 1, "mode": getattr(story, "mode", "live"), **story.budget_status()}

        @app.get("/suggest")
        def suggest(q: str = ""):
            """Free, local: how the search text will be read + matching themes from the local rollup (empty until a rollup exists)."""
            parsed = describe_query(q)
            words = parsed["alternatives"][0] if parsed["mode"] != "any" and parsed["alternatives"] else " ".join(parsed["alternatives"])
            themes = store.search_themes(words, 5) if parsed["valid"] else []
            return {"v": 1, "parsed": {k: parsed[k] for k in ("mode", "alternatives", "hint")},
                    "themes": [{**t, "label": plain_theme(t["theme"])} for t in themes]}

        @app.get("/themes")
        def themes(q: str, limit: int = 10):
            return {"v": 1, "themes": store.search_themes(q, limit)}

    if SITE.exists():
        app.mount("/", StaticFiles(directory=SITE, html=True), name="site")
    return app
