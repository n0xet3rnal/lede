"""Cluster views: roles / tone bands / angle communities (pure) + cost conservation of the tone/angles tiers (mock BigQuery). IDs CL-xx."""
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.metrics import adjusted_rand_score

from src import config, story_jobs
from src.analysis import clusters as cl
from src.bigquery_source import BudgetError
from src.server import create_app
from src.store import Store
from src.story_data import ConfirmRequired, cluster_sql
from src.types import EVENT_TYPES, SourceError, Span
from tests.bq_mock import StoryFake
from tests.test_story_data import TODAY, make
from tests.test_story_jobs import LEADERS, ONSET, FakeStory

pytestmark = pytest.mark.stage3
Q = "nvidia"
C3, C5, CN = Span(date(2024, 3, 1), date(2024, 3, 3)), Span(date(2024, 3, 1), date(2024, 3, 5)), Span(date(2024, 3, 2), date(2024, 3, 3))
STORY = Span(date(2024, 3, 1), date(2024, 3, 14))
FIN = ["ECON_STOCKMARKET", "ECON_BANKRUPTCY", "WB_696_PUBLIC_SECTOR", "ECON_INTEREST_RATES", "TAX_FINANCE"]
TECH = ["SCIENCE_TECHNOLOGY", "WB_133_INFORMATION_AND_COMMUNICATION_TECHNOLOGIES", "SCIENCE_ARTIFICIAL_INTELLIGENCE", "MEDIA_SOCIAL", "CYBER"]
GROUP = np.array([0] * 10 + [1] * 10)


def planted(seed=0, days=3):
    """20 domains in 2 outlet groups: A (finance themes, tone -2), B (tech themes, +1.5), a theme every domain carries, 1 foreign noise theme."""
    rng = np.random.default_rng(seed)
    doms = [f"{'fin' if g == 0 else 'tech'}{i}.com" for i, g in enumerate(GROUP)]
    tone, theme = [], []
    for i, (dom, g) in enumerate(zip(doms, GROUP)):
        mu = (-2.0, 1.5)[g] + rng.normal(0, 0.2)
        for d in pd.date_range("2024-03-01", periods=days):
            n = int(rng.integers(5, 9))
            x = rng.normal(mu, 0.8, n)
            tone.append((d, dom, n, x.sum(), (x ** 2).sum()))
            theme.append((d, dom, "TAX_FNCACT", n))  # generic
            for t in (FIN, TECH)[g]:
                theme.append((d, dom, t, int(rng.integers(2, 6))))
            if i % 10 < 5:
                theme.append((d, dom, (TECH, FIN)[g][i % 10], 1))
    return (pd.DataFrame(tone, columns=["day", "domain", "n", "tone_sum", "tone_sumsq"]),
            pd.DataFrame(theme, columns=["day", "domain", "theme", "n"]), doms)


# ---------- pure analysis ----------
def test_cl01_tone_bands_separate_groups():
    """CL-01: negative band = group A, positive = group B, spread sane, status ok."""
    tone, _, doms = planted()
    out = cl.tone_clusters(tone)
    band = {n["id"]: n["band"] for n in out["nodes"]}
    assert out["status"] == "ok" and out["spread"] > 1.0 and sum(out["bands"].values()) == 20
    assert all(band[d] == "negative" for d in doms[:10]) and all(band[d] == "positive" for d in doms[10:])
    assert all(n["std"] > 0 and n["n"] >= cl.TONE_MIN_N for n in out["nodes"])


def test_cl02_communities_recover_planted_groups():
    """CL-02: Louvain communities recover the two theme groups (ARI >= 0.9 over 20 data+louvain seeds)."""
    aris = []
    for s in range(20):
        tone, theme, doms = planted(s)
        out = cl.angle_clusters(theme, tone.groupby("domain")["n"].sum(), seed=s)
        got = {n["id"]: n["cluster"] for n in out["nodes"]}
        aris.append(adjusted_rand_score(GROUP, [got[d] for d in doms]))
        assert out["status"] == "ok" and not out["low_confidence"]
    assert min(aris) >= 0.9, aris


def test_cl03_generics_dropped_labels_and_limits():
    """CL-03: generic theme never labels a cluster; labels come from the group's own themes; <=30 nodes, <=8 communities (+other)."""
    _, theme, _ = planted()
    out = cl.angle_clusters(theme)
    allt = {t for c in out["clusters"] for t in c["top_themes"]}
    assert "Tax fncact" not in allt and len(out["clusters"]) == 2
    lab = " ".join(c["label"] for c in out["clusters"]).lower()
    assert "stock" in lab or "econ" in lab
    assert "technology" in lab or "artificial" in lab
    assert all(len(c["top_themes"]) == 3 for c in out["clusters"])
    assert cl.theme_label("WB_696_PUBLIC_SECTOR") == "Public sector"
    assert cl.theme_label("TAX_FNCACT_GOVERNOR") == "Governor" and cl.theme_label("EPU_CATS_NATIONAL_SECURITY") == "National security"
    rng = np.random.default_rng(1)
    big = pd.DataFrame([("2024-03-01", f"d{i}.com", f"T{j}", int(rng.integers(1, 6))) for i in range(60) for j in rng.choice(40, 6, replace=False)],
                       columns=["day", "domain", "theme", "n"])
    o = cl.angle_clusters(big)
    assert len(o["nodes"]) <= 30 and len(o["clusters"]) <= 9 and sum(c["size"] for c in o["clusters"]) == len(o["nodes"])


def test_cl04_deterministic():
    """CL-04: same inputs + seed -> identical payloads; row order of the input is irrelevant."""
    tone, theme, _ = planted(3)
    a = cl.angle_clusters(theme, seed=7)
    assert a == cl.angle_clusters(theme, seed=7) == cl.angle_clusters(theme.sample(frac=1, random_state=1), seed=7)
    assert cl.tone_clusters(tone) == cl.tone_clusters(tone.sample(frac=1, random_state=2))


def test_cl05_never_raises_on_odd_input():
    """CL-05: None = not_loaded; empty / NaN / one domain / junk degrade to low_confidence, roles empty."""
    assert cl.tone_clusters(None)["status"] == "not_loaded" and cl.angle_clusters(None)["status"] == "not_loaded"
    e = pd.DataFrame({"day": [], "domain": [], "n": [], "tone_sum": [], "tone_sumsq": []})
    assert cl.tone_clusters(e)["status"] == "low_confidence"
    assert cl.angle_clusters(pd.DataFrame({"domain": [], "theme": [], "n": []}))["status"] == "low_confidence"
    nan = pd.DataFrame({"day": ["2024-03-01"] * 2, "domain": ["a", "b"], "n": [np.nan, 5], "tone_sum": [np.nan, np.nan], "tone_sumsq": [1, 2]})
    assert cl.tone_clusters(nan)["status"] == "low_confidence"
    one = pd.DataFrame({"day": ["2024-03-01"], "domain": ["a.com"], "n": [9], "tone_sum": [-9.0], "tone_sumsq": [30.0]})
    o = cl.tone_clusters(one)
    assert o["status"] == "low_confidence" and o["nodes"][0]["band"] == "neutral" and o["spread"] == 0.0
    assert cl.angle_clusters(pd.DataFrame({"domain": ["a"], "theme": ["X"], "n": [3]}))["status"] == "low_confidence"
    assert cl.angle_clusters(pd.DataFrame({"foo": [1]}))["status"] == "low_confidence"
    assert cl.tone_clusters(pd.DataFrame({"foo": [1]}))["nodes"] == []
    empty = {"window": None, "nodes": [], "counts": {"breaker": 0, "fast": 0, "late": 0, "oneoff": 0}}
    for bad in (None, pd.DataFrame(), pd.DataFrame({"ts": [pd.NaT], "domain": ["a"], "n": [np.nan]}), "junk"):
        assert cl.role_clusters(bad) == empty
    p = cl.clusters_payload({"start": "a", "end": "b", "days": 3}, None)
    assert p["tone"]["status"] == p["angles"]["status"] == "not_loaded" and p["billing"]["tier"] is None


def test_cl06_roles_on_planted_story():
    """CL-06: planted leaders are breakers, the 7-16h followers 'fast', a day-3 arrival 'late', a lone hit 'oneoff'."""
    dom, _ = FakeStory().fetch_story("q", Span(date(2026, 10, 1), date(2026, 11, 29)))
    late = [(ONSET + pd.Timedelta(days=1, hours=h), "late.com", 2) for h in (10, 12, 14)]  # ~34-38h after onset, inside the 72h surge window
    once = [(ONSET + pd.Timedelta(days=1), "once.com", 1)]
    dom = pd.concat([dom, pd.DataFrame(late + once, columns=["ts", "domain", "n"])])
    r = cl.role_clusters(dom, ONSET)
    role = {n["id"]: n["role"] for n in r["nodes"]}
    assert all(role[d] == "breaker" for d in LEADERS)
    assert role["late.com"] == "late" and role["once.com"] == "oneoff"
    assert r["counts"]["fast"] >= 20 and len(LEADERS) <= r["counts"]["breaker"] <= len(LEADERS) + 4  # the 6h lead-in of the shared surge window lets a background hit plus one surge article count as early
    assert all(0 <= n["first_hour"] <= cl.BREAKER_HOURS for n in r["nodes"] if n["role"] == "breaker")


# ---------- SQL + cost conservation ----------
def test_cl07_sql_golden():
    """CL-07: tone SQL reads V2Tone only; angles = ONE query with V2Tone + V2Themes; partition filter present."""
    col = "DocumentIdentifier"
    t, a = cluster_sql(C3, "tone", col), cluster_sql(C3, "angles", col)
    assert "V2Tone" in t and "V2Themes" not in t and "SUM(tone * tone)" in t and "QUALIFY" in t
    assert "V2Tone" in a and "V2Themes" in a and a.count("FROM `") == 1 and "HAVING theme = '__ALL__' OR n >= 2" in a
    assert "SPLIT(V2Tone, ',')[OFFSET(0)]" in t and "SELECT DISTINCT SPLIT(x, ',')[OFFSET(0)]" in a
    assert "_PARTITIONTIME >= TIMESTAMP('2024-03-01') AND _PARTITIONTIME < TIMESTAMP('2024-03-04')" in t and ">= 3" in t
    # same matcher as the story query: parse_query returns a regex for URLs, so LIKE would match nothing
    assert all("REGEXP_CONTAINS(LOWER(DocumentIdentifier), @pat)" in q and "LIKE @pat" not in q for q in (t, a))
    assert "V2Themes LIKE @pat" in cluster_sql(C3, "tone", "V2Themes")
    with pytest.raises(ValueError):
        cluster_sql(C3, "x", col)


def test_cl08_tone_roundtrip_and_repeat_is_free():
    """CL-08: tone = ONE real query w/o themes; repeat and narrower window = zero calls (not even dry runs); data intact."""
    c = StoryFake()
    s = make(c)
    tone, theme = s.fetch_cluster(Q, C3, "tone")
    assert theme is None and len(c.real()) == 1 and "V2Themes" not in c.real()[0][0]
    assert len(tone) == 3 * 4 and set(tone.columns) == {"day", "domain", "n", "tone_sum", "tone_sumsq"}
    k = len(c.calls)
    t2, _ = s.fetch_cluster(Q, C3, "tone")
    assert len(c.calls) == k and t2.equals(tone)
    t3, _ = s.fetch_cluster(Q, CN, "tone")
    assert len(t3) == 2 * 4 and s.estimate_cluster(Q, CN, "tone")["total_bytes"] == 0 and len(c.calls) == k


def test_cl09_extension_fetches_only_new_days():
    """CL-09: extending 3 -> 5 days queries exactly the 2 new days (SQL bounds); result == a single 5-day fetch."""
    c = StoryFake()
    s = make(c)
    s.fetch_cluster(Q, C3, "tone")
    t5, _ = s.fetch_cluster(Q, C5, "tone")
    assert len(c.real()) == 2
    sql = c.real()[1][0]
    assert "TIMESTAMP('2024-03-04')" in sql and "TIMESTAMP('2024-03-06')" in sql and "2024-03-01" not in sql
    full, _ = make(StoryFake()).fetch_cluster(Q, C5, "tone")
    assert t5.equals(full) and s.estimate_cluster(Q, C5, "tone")["new_days"] == 0


def test_cl10_angles_cover_tone_and_upgrade():
    """CL-10: angles = one query incl. tone; then tone is free; tone->angles upgrade = ONE new query; angles repeat free."""
    c = StoryFake()
    s = make(c)
    tone_a, theme = s.fetch_cluster(Q, C3, "angles")
    sql = c.real()[0][0]
    assert len(c.real()) == 1 and "V2Tone" in sql and "V2Themes" in sql
    assert len(tone_a) == 12 and set(theme["theme"]) == {"ECON_INFLATION", "TAX_FNCACT", "WB_696_PUBLIC_SECTOR"}
    k = len(c.calls)
    tone_b, th_b = s.fetch_cluster(Q, C3, "tone")  # satisfied from the angles rows
    assert len(c.calls) == k and tone_b.equals(tone_a) and th_b is None
    s.fetch_cluster(Q, C5, "tone")  # extension with tone only: new days cost a tone-only query
    assert len(c.real()) == 2 and "V2Themes" not in c.real()[1][0] and "TIMESTAMP('2024-03-04')" in c.real()[1][0]
    s.fetch_cluster(Q, C5, "angles")  # upgrade: exactly one more query, only days angles does not have yet (4-5)
    assert len(c.real()) == 3 and "V2Themes" in c.real()[2][0] and "TIMESTAMP('2024-03-04')" in c.real()[2][0] and "2024-03-01" not in c.real()[2][0]
    k = len(c.calls)
    s.fetch_cluster(Q, C5, "angles")
    s.fetch_cluster(Q, C5, "tone")
    assert len(c.calls) == k


def test_cl11_tone_only_first_call_and_query_isolation():
    """CL-11: tone-only call never extracts themes; a different query shares no cache."""
    c = StoryFake()
    s = make(c)
    s.fetch_cluster("theme:ECON_INFLATION", C3, "tone")
    assert "UNNEST" not in c.real()[0][0]
    s.fetch_cluster(Q, C3, "tone")
    assert len(c.real()) == 2


def test_cl12_window_cap_before_any_call():
    """CL-12: > 7 days (and bad tier / inverted window) -> SourceError with zero dry runs; exactly 7 is allowed."""
    c = StoryFake()
    s = make(c)
    for fn in (s.estimate_cluster, s.fetch_cluster):
        with pytest.raises(SourceError, match="1..7"):
            fn(Q, Span(date(2024, 3, 1), date(2024, 3, 8)), "tone")
        with pytest.raises(SourceError):
            fn(Q, C3, "bogus")
        with pytest.raises(SourceError):
            fn(Q, Span(date(2024, 3, 5), date(2024, 3, 1)), "tone")
    assert not c.calls
    s.fetch_cluster(Q, Span(date(2024, 3, 1), date(2024, 3, 7)), "tone")
    assert len(c.real()) == 1


def test_cl13_estimate_is_dry_run_only_and_new_days_only():
    """CL-13: estimate never issues a real query; bytes = per_day * uncached days; extension estimate counts only new days."""
    c = StoryFake(per_day=1_000_000)
    s = make(c)
    e = s.estimate_cluster(Q, C3, "tone")
    assert (e["cluster_bytes"], e["total_bytes"], e["new_days"], e["cached_days"], e["tier"]) == (3e6, 3e6, 3, 0, "tone") and not c.real()
    s.fetch_cluster(Q, C3, "tone")
    k = len(c.calls)
    e = s.estimate_cluster(Q, C5, "tone")
    assert (e["total_bytes"], e["new_days"], e["cached_days"]) == (2e6, 2, 3)
    assert s.estimate_cluster(Q, C5, "angles")["new_days"] == 5  # tone cache does not cover angles
    assert all(x[1]["dry_run"] for x in c.calls[k:]) and len(c.real()) == 1


def test_cl14_confirm_gate_budget_and_usage():
    """CL-14: over-threshold needs confirm_bytes >= estimate; per-query cap / monthly budget refuse; usage accumulates."""
    c = StoryFake(per_day=config.BQ_CONFIRM_BYTES // 2)
    s = make(c, max_query_bytes=10**12, monthly_budget_bytes=10**13)
    assert s.estimate_cluster(Q, C3, "angles")["needs_confirm"]
    with pytest.raises(ConfirmRequired):
        s.fetch_cluster(Q, C3, "angles")
    with pytest.raises(ConfirmRequired):
        s.fetch_cluster(Q, C3, "angles", confirm_bytes=1)
    assert not c.real()
    s.fetch_cluster(Q, C3, "angles", confirm_bytes=s.estimate_cluster(Q, C3, "angles")["total_bytes"])
    assert len(c.real()) == 1 and s.budget_status()["month_used_bytes"] == 3 * (config.BQ_CONFIRM_BYTES // 2)
    b = make(StoryFake(per_day=100), monthly_budget_bytes=250)
    with pytest.raises(BudgetError, match="monthly"):
        b.fetch_cluster(Q, C3, "tone")
    capped = make(StoryFake(per_day=100), max_query_bytes=50)
    with pytest.raises(BudgetError, match="cap"):
        capped.fetch_cluster(Q, C3, "tone")
    assert not b.client.real() and not capped.client.real()
    u = make(StoryFake(per_day=100))
    u.fetch_cluster(Q, C3, "tone")
    u.fetch_cluster(Q, C5, "tone")
    assert u.budget_status()["month_used_bytes"] == 500  # 3 + 2 days, nothing billed twice


def test_cl15_today_not_covered_and_store_roundtrip(tmp_path):
    """CL-15: the still-filling day is refetched; the cache survives a reopen (zero calls)."""
    s = make(StoryFake())
    sp = Span(date(2024, 12, 30), TODAY)
    s.fetch_cluster(Q, sp, "tone")
    assert s.estimate_cluster(Q, sp, "tone")["new_days"] == 1
    p = tmp_path / "s.db"
    a = make(StoryFake(), Store(str(p)))
    d1, _ = a.fetch_cluster(Q, C3, "angles")
    b = make(StoryFake(), Store(str(p)))
    d2, th = b.fetch_cluster(Q, C3, "angles")
    assert not b.client.calls and d1.equals(d2) and len(th) == 36


# ---------- jobs + server ----------
def story_env(per_day=1_000_000):
    c = StoryFake(per_day=per_day)
    s = make(c)
    jid, _ = story_jobs.new_story(s.store, Q, STORY)
    story_jobs.run_story(s, s.store, jid, Q, STORY)
    return c, s, jid


def test_cl16_story_emits_roles_for_free_and_contract_keys():
    """CL-16: run_story emits a `clusters` event (roles filled, tiers not_loaded) with no extra query; type registered."""
    c, s, jid = story_env()
    assert "clusters" in EVENT_TYPES
    ev = [e for e in s.store.events_since(jid, 0) if e["type"] == "clusters"][0]["payload"]
    assert {"v", "window", "roles", "tone", "angles", "billing"} <= set(ev) and ev["v"] == 1
    assert ev["tone"] == {"status": "not_loaded", "nodes": [], "bands": {"negative": 0, "neutral": 0, "positive": 0}, "spread": 0.0}
    assert ev["angles"]["status"] == "not_loaded" and ev["angles"]["edges"] == [] and ev["roles"]["nodes"]
    assert ev["window"]["days"] == 3 and len(c.real()) == 2  # match + totals only
    n = len(c.calls)
    story_jobs.run_clusters(s, s.store, jid, Q, STORY)  # roles only: no query
    assert len(c.calls) == n


def test_cl17_run_clusters_tiers_and_billing():
    """CL-17: tone, angles, tone-again on the job: events appended, billing from the budget delta; window clamping."""
    c, s, jid = story_env()
    n0 = len(c.real())
    story_jobs.run_clusters(s, s.store, jid, Q, STORY, "tone")
    story_jobs.run_clusters(s, s.store, jid, Q, STORY, "angles", days=3)
    story_jobs.run_clusters(s, s.store, jid, Q, STORY, "tone")  # free: angles cover it
    evs = [e["payload"] for e in s.store.events_since(jid, 0) if e["type"] == "clusters"]
    assert len(evs) == 4 and len(c.real()) == n0 + 2
    assert evs[1]["tone"]["nodes"] and evs[1]["angles"]["status"] == "not_loaded"
    assert evs[1]["billing"]["billed_bytes"] == 3_000_000 == evs[1]["billing"]["estimate_bytes"]
    assert evs[2]["angles"]["status"] in ("ok", "low_confidence") and evs[2]["billing"]["tier"] == "angles"
    assert evs[3]["billing"] == {"estimate_bytes": 0, "billed_bytes": 0, "tier": "tone"}
    assert story_jobs.cluster_window(STORY, "2024-03-13", 5) == {"start": "2024-03-10", "end": "2024-03-14", "days": 5}
    with pytest.raises(SourceError):
        story_jobs.cluster_window(STORY, None, 8)


def test_cl18_run_clusters_confirm_error_event():
    """CL-18: over-threshold + no confirm -> `error` event, no data, story job stays done."""
    c, s, jid = story_env()
    c.per_day = config.BQ_CONFIRM_BYTES
    s._max, s._monthly = 10**12, 10**13
    n = len(c.real())
    story_jobs.run_clusters(s, s.store, jid, Q, STORY, "angles")
    assert s.store.events_since(jid, 0)[-1]["type"] == "error" and len(c.real()) == n and s.store.get_job(jid)["status"] == "done"


def test_cl19_server_paths():
    """CL-19: estimate endpoint, 200 run, 409 with estimate, 400 window>7 / bad tier, 404 unknown job."""
    c, s, jid = story_env()
    cli = TestClient(create_app(None, s.store, background=False, story=s))
    r = cli.get("/clusters/estimate", params={"job_id": jid, "tier": "tone"})
    assert r.status_code == 200 and r.json()["tier"] == "tone" and r.json()["window"]["days"] == 3 and r.json()["new_days"] == 3
    n_real = len(c.real())
    assert cli.get("/clusters/estimate", params={"job_id": jid, "tier": "tone", "days": 8}).status_code == 400
    assert cli.get("/clusters/estimate", params={"job_id": jid, "tier": "zzz"}).status_code == 400
    assert cli.post(f"/stories/{jid}/clusters", json={"tier": "tone", "days": 9}).status_code == 400
    assert cli.post(f"/stories/{jid}/clusters", json={"tier": "nope"}).status_code == 400
    assert cli.post("/stories/nope/clusters", json={}).status_code == 404
    assert len(c.real()) == n_real
    r = cli.post(f"/stories/{jid}/clusters", json={"tier": "tone", "days": 4, "start": "2024-03-02"})
    assert r.status_code == 200 and r.json()["window"] == {"start": "2024-03-02", "end": "2024-03-05", "days": 4} and len(c.real()) == n_real + 1
    assert cli.post(f"/stories/{jid}/clusters", json={}).status_code == 200  # roles only
    assert [e["type"] for e in s.store.events_since(jid, 0)][-2:] == ["clusters", "clusters"]
    c.per_day = config.BQ_CONFIRM_BYTES
    s._max, s._monthly = 10**12, 10**13
    r = cli.post(f"/stories/{jid}/clusters", json={"tier": "angles"})
    assert r.status_code == 409 and r.json()["detail"]["needs_confirm"] and r.json()["detail"]["estimate"]["tier"] == "angles"
    assert len(c.real()) == n_real + 1
    need = r.json()["detail"]["estimate"]["total_bytes"]
    assert cli.post(f"/stories/{jid}/clusters", json={"tier": "angles", "confirm_bytes": need}).status_code == 200 and len(c.real()) == n_real + 2


# ---------- sample for the UI ----------
def build_sample():
    """Full `clusters` payload on the planted data (20 domains, both tiers loaded)."""
    tone, theme, doms = planted(0)
    rows = []
    for i, d in enumerate(doms):
        first = 0 if i < 3 else (i * 2 if i < 14 else 30 + i)
        for h in range(72):
            if h >= first and h % 3 == i % 3:
                rows.append((pd.Timestamp("2024-03-01") + pd.Timedelta(hours=h), d, 2 if h < first + 12 else 1))
    dom = pd.DataFrame(rows, columns=["ts", "domain", "n"])
    p = cl.clusters_payload({"start": "2024-03-01", "end": "2024-03-03", "days": 3}, dom, tone, theme,
                            {"estimate_bytes": 1_031_000_000, "billed_bytes": 1_031_000_000, "tier": "angles"})
    return {"v": 1, **p}


def test_cl20_sample_fixture():
    """CL-20: write tests/fixtures/sample_clusters.json for the UI; complete payload, json-serialisable."""
    s = build_sample()
    path = Path(__file__).parent / "fixtures" / "sample_clusters.json"
    path.write_text(json.dumps(s, indent=1, sort_keys=True))
    assert s["tone"]["status"] == s["angles"]["status"] == "ok" and sum(s["roles"]["counts"].values()) > 10
    assert json.loads(path.read_text()) == json.loads(json.dumps(s))
