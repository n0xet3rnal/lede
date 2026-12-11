"""Story-dynamics job: fetch (budgeted, cached) -> attention curve + lifecycle -> sources/first movers -> market overlay.
Emits the story events through the same store/event stream as country jobs."""
import uuid
from datetime import timedelta

import numpy as np
import pandas as pd

from . import config
from .analysis import clusters, lifecycle, market, network, sources
from .market_data import get_prices
from .store import query_key
from .types import SourceError, Span

KIND = "story"
KIND_QK = "story"  # StoryBQ caches hourly domain data under query_key(query, kind="story")


def story_key(query, span, ticker=None):
    return query_key(query, start=str(span.start), end=str(span.end), kind=KIND, ticker=ticker or "")


def new_story(store, query, span, ticker=None):
    """-> (job_id, cached). Finished identical story returns instantly with zero work."""
    qk = story_key(query, span, ticker)
    done = store.find_finished_job(qk, span)
    if done:
        ensure_network(store, done)
        return done, True
    running = store.find_running_job(qk, span)
    if running:  # the same search is already being fetched: join it instead of scanning again
        return running, True
    job_id = uuid.uuid4().hex[:12]
    store.create_job(job_id, qk, span)
    return job_id, False


def ensure_network(store, job_id):
    """Backfill for finished story jobs from before the current analysis: adds a missing `network` event, and re-derives the
    events whose definition changed (band held after onset, roles in the surge window, first-seen rule) from the cached hourly
    domain data and the stored curve. Appends only (the UI reads the latest event of each type). Idempotent, local only
    (no source/BigQuery), never raises. -> True if events were added."""
    try:
        j = store.get_job(job_id)
        ev = store.events_since(job_id, 0)
        if not j or not str(j["status"]).startswith("done"):
            return False
        last = {e["type"]: e["payload"] for e in ev}
        net = last.get("network")
        if net is not None and (not net.get("nodes") or "role" in net["nodes"][0]):
            return False
        ctx = job_context(store, job_id)
        if ctx is None:
            return False
        query, span, onset = ctx
        try:
            dom = store.get_domain_hourly(query_key(query, kind=KIND_QK), span)
        except Exception:
            dom = None
        emit = lambda t, p: store.append_event(job_id, t, {"v": 1, **p})
        if net is not None and dom is not None and len(dom) and "curve" in last and "lifecycle" in last:  # stale, not missing
            cv, lc = last["curve"], last["lifecycle"]
            res = lifecycle.analyze_story(pd.to_datetime(cv["dates"]), count=cv["count"], total=cv["total"])
            emit("curve", {k: v for k, v in res["curve"].items() if k != "v"})
            bursts = [(w["start"], w["end"]) for w in lc["waves"]] or None
            src = sources.analyze_sources(dom.assign(ts=pd.to_datetime(dom["ts"], utc=True).dt.tz_localize(None)), bursts=bursts, rng=np.random.default_rng(config.SEED))
            emit("sources", {k: v for k, v in src.items() if k != "v"})
            old = last.get("clusters") or {}
            new = clusters.clusters_payload(old.get("window") or cluster_window(span, onset), dom, onset=onset)
            emit("clusters", {**old, "roles": new["roles"]} if old else new)
        emit("network", network.network_payload(dom, onset))
        return True
    except Exception:
        return False


def _daily(df, col, idx):
    d = pd.to_datetime(df["ts"], utc=True).dt.tz_localize(None).dt.floor("D")
    return df.groupby(d)[col].sum().reindex(idx, fill_value=0)


def match_samples(source, query, dom, span, limit=12):
    """-> [{domain,url,ts}] <=12, busiest domains first, one url each. [] when the source keeps no samples (theme queries, fakes)."""
    st = getattr(source, "store", None)
    if st is None or not hasattr(st, "get_match_samples"):
        return []
    rows = st.get_match_samples(query_key(query, kind=KIND_QK), span)
    if not rows:
        return []
    cnt = dom.groupby("domain")["n"].sum().to_dict() if len(dom) else {}
    first = {}
    for r in rows:
        first.setdefault(r["domain"], r)
    order = sorted(first, key=lambda k: (-cnt.get(k, 0), k))[:limit]
    return [{"domain": k, "url": first[k]["url"], "ts": first[k]["ts"]} for k in order]


def run_story(source, store, job_id, query, span, ticker=None, confirm_bytes=None, prices_fn=None):
    emit = lambda t, p: store.append_event(job_id, t, {"v": 1, **p})
    steps = 5
    prog = lambda i: emit("progress", {"done": i, "total": steps})
    try:
        before = source.budget_status()["month_used_bytes"]
        est = source.estimate_story(query, span)
        dom, tot = source.fetch_story(query, span, confirm_bytes=confirm_bytes)
        prog(1)
        idx = pd.date_range(span.start, span.end)
        count, total = _daily(dom, "n", idx), _daily(tot, "n", idx)
        res = lifecycle.analyze_story(idx, count=count.to_numpy(float), total=total.to_numpy(float))
        lc = res["lifecycle"]
        emit("story_meta", {"query": query, "kind": lc["kind"], "span": {"start": str(span.start), "end": str(span.end)},
                            "resolution": "hour", "ticker": ticker, "n_domains": int(dom["domain"].nunique())})
        emit("curve", {k: v for k, v in res["curve"].items() if k != "v"})
        emit("lifecycle", {k: v for k, v in lc.items() if k != "v"})
        prog(2)
        bursts = [(w["start"], w["end"]) for w in lc["waves"]] or None
        src = sources.analyze_sources(dom.assign(ts=pd.to_datetime(dom["ts"], utc=True).dt.tz_localize(None)), bursts=bursts,
                                      rng=np.random.default_rng(config.SEED))
        emit("sources", {k: v for k, v in src.items() if k != "v"})
        emit("network", network.network_payload(dom, lc["onset"]))
        prog(3)
        ms = match_samples(source, query, dom, span)
        if ms:
            emit("matches", {"samples": ms})
        emit("clusters", {k: v for k, v in clusters.clusters_payload(cluster_window(span, lc["onset"]), dom, onset=lc["onset"]).items()})  # roles are free
        events = [w["start"] for w in lc["waves"]]
        if not ticker:
            mk = market.market_payload(None, events, None)
        else:
            try:
                px = (prices_fn or get_prices)(ticker, span.start - pd.Timedelta(days=45), span.end + pd.Timedelta(days=7))
            except Exception as e:  # MarketUnavailable or any fetch failure: the story still completes
                px = e
            mk = market.market_payload(ticker, events, px)
        emit("market", {k: v for k, v in mk.items() if k != "v"})
        prog(4)
        used = source.budget_status()
        emit("budget", {"estimate_bytes": est["total_bytes"], "billed_bytes": used["month_used_bytes"] - before,
                        "month_used_bytes": used["month_used_bytes"], "month_budget_bytes": used["month_budget_bytes"]})
        prog(5)
        emit("done", {"status": "done"})
        store.set_status(job_id, "done")
    except SourceError as e:  # includes ConfirmRequired / BudgetError: surfaced, never silent
        emit("error", {"code": type(e).__name__, "message": str(e)})
        emit("done", {"status": "failed"})
        store.set_status(job_id, "failed")
    return job_id


def cluster_window(span, onset, days=None, start=None):
    """Window of `days` (default 3, hard cap 7 -> SourceError) from `start` (default lifecycle onset, else span start),
    clamped to the story span. -> {start,end,days} as ISO dates."""
    days = config.CLUSTER_DEFAULT_DAYS if days is None else int(days)
    if not 1 <= days <= config.CLUSTER_MAX_DAYS:
        raise SourceError(f"window must be 1..{config.CLUSTER_MAX_DAYS} days, got {days}")
    a = pd.Timestamp(start or onset or span.start).date()
    a = min(max(a, span.start), span.end)
    e = min(a + timedelta(days=days - 1), span.end)
    a = max(span.start, e - timedelta(days=days - 1)) if (e - a).days + 1 < days else a  # near the end: slide back, keep `days`
    return {"start": a.isoformat(), "end": e.isoformat(), "days": (e - a).days + 1}


def job_context(store, job_id):
    """-> (query, span, onset) of a finished story job, from its stored events. None if it has no story_meta."""
    ev = {e["type"]: e["payload"] for e in store.events_since(job_id, 0)}
    if "story_meta" not in ev:
        return None
    sp = ev["story_meta"]["span"]
    span = Span(pd.Timestamp(sp["start"]).date(), pd.Timestamp(sp["end"]).date())
    return ev["story_meta"]["query"], span, (ev.get("lifecycle") or {}).get("onset")


def run_clusters(source, store, job_id, query, span, tier=None, days=None, confirm_bytes=None, start=None):
    """Append a `clusters` event to a finished story job. tier None = roles only (no query at all)."""
    emit = lambda t, p: store.append_event(job_id, t, {"v": 1, **p})
    try:
        ctx = job_context(store, job_id)
        win = cluster_window(span, ctx[2] if ctx else None, days, start)
        w = Span(pd.Timestamp(win["start"]).date(), pd.Timestamp(win["end"]).date())
        dom = source.store.get_domain_hourly(query_key(query, kind=KIND_QK), span)
        tone = theme = None
        billing = {"estimate_bytes": 0, "billed_bytes": 0, "tier": tier}
        if tier:
            before = source.budget_status()["month_used_bytes"]
            est = source.estimate_cluster(query, w, tier)
            tone, theme = source.fetch_cluster(query, w, tier, confirm_bytes=confirm_bytes)
            billing.update(estimate_bytes=est["total_bytes"], billed_bytes=source.budget_status()["month_used_bytes"] - before)
        emit("clusters", clusters.clusters_payload(win, dom, tone, theme, billing, onset=ctx[2] if ctx else None))
    except SourceError as e:  # ConfirmRequired / BudgetError surfaced; the finished story job stays finished
        emit("error", {"code": type(e).__name__, "message": str(e)})
