"""Job runner: discover -> order -> fetch (cache first) -> steps -> events. Persisted via store."""
import uuid

import pandas as pd

from . import config, pipeline
from .store import query_key
from .types import Country, SourceError, Span

KIND = "volume"


def job_key(query, span):
    return query_key(query, start=str(span.start), end=str(span.end), kind=KIND)


def new_job(store, query, span):
    """-> (job_id, cached). Returns an existing finished job (zero work) or creates a running one."""
    qk = job_key(query, span)
    done = store.find_finished_job(qk, span)
    if done:
        return done, True
    job_id = uuid.uuid4().hex[:12]
    store.create_job(job_id, qk, span)
    return job_id, False


def cached_series(source, store, qk, query, code, span, priority=config.P1):
    """Fetch only the missing days, then serve from the store."""
    miss = store.missing_range(qk, code, KIND, span)
    if miss:
        sub = Span(pd.Timestamp(miss[0]).date(), pd.Timestamp(miss[1]).date())
        store.put_series(qk, code, KIND, source.series(query, code, sub, priority), span=sub)
    return store.get_series(qk, code, KIND, span)


def _discover(source, store, qk, query, span):
    key = f"discover:{qk}"
    hit = store.get_meta(key)
    if hit is None:
        if hasattr(source, "fetch_all"):
            # Bulk source (BigQuery): ONE query returns every country. Persist all series before the discover
            # marker so a resumed job never re-queries (frugal: each query costs scanned bytes).
            data = source.fetch_all(query, span)
            for code, df in data.items():
                store.put_series(qk, code, KIND, df, span=span)
            hit = [[code, code, float(df["count"].sum())] for code, df in data.items()]
            share = getattr(source, "unmapped_share", None)
            if share is not None:
                top = sorted(getattr(source, "last_unmapped", {}).items(), key=lambda kv: -kv[1])[:10]
                store.put_meta(f"quality:{qk}", {"share": share, "top": [[d, n] for d, n in top]})
        else:
            hit = [[c.code, c.name, c.volume] for c in source.discover(query, span)]
        store.put_meta(key, hit)
    return sorted((Country(*c) for c in hit), key=lambda c: (-c.volume, c.code))


def run_job(source, store, job_id, query, span, seed=config.SEED):
    qk = job_key(query, span)
    emit = lambda t, p: store.append_event(job_id, t, p)
    errors = 0
    try:
        countries = _discover(source, store, qk, query, span)
    except SourceError as e:
        emit("error", {"code": None, "message": str(e)})
        emit("done", {"status": "failed"})
        store.set_status(job_id, "failed")
        return job_id
    ctx = pipeline.Ctx(pd.date_range(span.start, span.end), seed, max((c.volume for c in countries), default=1))
    ctx.extra.update(discovered=[c.code for c in countries], total_articles=sum(c.volume for c in countries),
                     errors=[], unmapped=store.get_meta(f"quality:{qk}"))
    for i, c in enumerate(countries, 1):
        try:
            df = cached_series(source, store, qk, query, c.code, span)
            for step in pipeline.STEPS_ON_COUNTRY:
                for t, p in step(ctx, c.code, df, c):
                    emit(t, p)
        except SourceError as e:
            errors += 1
            ctx.extra["errors"].append(c.code)
            emit("error", {"code": c.code, "message": str(e)})
        emit("progress", {"done": i, "total": len(countries)})
    for step in pipeline.STEPS_ON_DONE:
        for t, p in step(ctx):
            emit(t, p)
    status = "done_with_errors" if errors else "done"
    emit("done", {"status": status})
    store.set_status(job_id, status)
    return job_id


def start(source, store, query, span):
    """Synchronous convenience: new_job + run_job."""
    job_id, cached = new_job(store, query, span)
    return job_id if cached else run_job(source, store, job_id, query, span)
