"""POLISH track: roles judged inside the surge window, one 'who is first' definition across roles / network / breakers."""
import numpy as np
import pandas as pd
import pytest

from src.analysis import clusters, network, sources
from tests.test_network import LEADERS, T0, planted

pytestmark = pytest.mark.stage3


def with_noise(seed=3, n_bg=120, n_pre_only=40):
    """planted story + keyword chatter that is always there (n_bg sites, ~0.15 articles/h, 5 days before and 4 days after)
    + n_pre_only sites that only chatter BEFORE the surge window (must stay unrated)."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n_bg):
        for h in range(-120, 96):
            if (n := rng.poisson(0.15)):
                rows.append((T0 + pd.Timedelta(hours=54 + h), f"bg{i}.com", n))
    for i in range(n_pre_only):
        for h in rng.choice(np.arange(-130, -30), 6, replace=False):
            rows.append((T0 + pd.Timedelta(hours=54 + int(h)), f"pre{i}.com", 1))
    return pd.concat([planted(), pd.DataFrame(rows, columns=["ts", "domain", "n"])], ignore_index=True)


def breaker_payload(dom):
    return sources.analyze_sources(dom, bursts=[(T0, T0 + pd.Timedelta(days=1))], rng=np.random.default_rng(0))


@pytest.mark.parametrize("shape", ["planted", "noise"])
def test_po01_roles_inside_surge_window(shape):
    """PO-01: roles are measured in the surge window (not the whole span); leaders are breakers, pre-surge-only sites are not rated, counts describe the window."""
    dom = planted() if shape == "planted" else with_noise()
    r = clusters.role_clusters(dom, T0)
    role = {n["id"]: n["role"] for n in r["nodes"]}
    assert r["window"]["hours"] == sources.SURGE_HOURS
    assert all(role[d] == "breaker" for d in LEADERS)
    assert r["counts"]["breaker"] >= 3 and (shape == "planted" or r["counts"]["fast"] + r["counts"]["late"] > 0)
    assert not any(k.startswith("pre") for k in role)
    d = sources._clean(dom)
    t0, _ = sources.surge_window(d, T0)
    inwin = d[(d["ts"] >= t0) & (d["ts"] < t0 + pd.Timedelta(hours=72))]
    assert sum(r["counts"].values()) == inwin["domain"].nunique()  # every site with coverage in the window is rated; nobody else is


def test_po02_network_nodes_all_have_roles_and_match_clusters():
    """PO-02: every network node carries a role, equal to the clusters role for the same site."""
    dom = with_noise()
    n = network.network_payload(dom, T0)
    roles = {x["id"]: x["role"] for x in clusters.role_clusters(dom, T0)["nodes"]}
    assert n["nodes"] and all(x["role"] in clusters.ROLES for x in n["nodes"])
    assert all(roles[x["id"]] == x["role"] for x in n["nodes"] if x["id"] in roles)


@pytest.mark.parametrize("shape", ["planted", "noise"])
def test_po03_leader_agrees_network_vs_breakers(shape):
    """PO-03: the top network node is the top breaker and the 'behind the leader' hours equal the network's first_hour."""
    dom = planted() if shape == "planted" else with_noise()
    net = network.network_payload(dom, T0)
    br = breaker_payload(dom)["breakers"]
    assert net["nodes"][0]["id"] == br[0]["domain"] and br[0]["median_lag_hours"] == 0 and net["nodes"][0]["first_hour"] == 0
    fh = {n["id"]: n["first_hour"] for n in net["nodes"]}
    shared = [b for b in br if b["domain"] in fh]
    assert len(shared) >= 5 and all(b["median_lag_hours"] == fh[b["domain"]] for b in shared)


def test_po04_leader_outside_top_by_volume_is_on_the_map():
    """PO-04: an early but low-volume site is still a node (the leader is never cut by the 30-node volume limit)."""
    dom = planted(n_follow=60)
    dom = dom[~dom["domain"].isin(LEADERS)]
    early = T0 + pd.Timedelta(hours=54)  # the first hour of the surge window, before every follower's first article
    dom = pd.concat([dom, pd.DataFrame([(early, "tiny.com", 2), (early + pd.Timedelta(hours=1), "tiny.com", 1)], columns=["ts", "domain", "n"])])
    net = network.network_payload(dom, T0, max_nodes=10)
    br = breaker_payload(dom)["breakers"]
    assert net["nodes"][0]["id"] == br[0]["domain"] == "tiny.com" and len(net["nodes"]) <= 10


def test_po05_stale_finished_job_is_refreshed_locally_and_idempotently():
    """PO-05: a finished job stored before POLISH (network nodes without role, rolling band) gets fresh curve/sources/clusters/network events, no source calls."""
    from tests.test_network import NoCalls, _old_job, _nets
    from src import story_jobs
    st, jid, span = _old_job()
    story_jobs.ensure_network(st, jid)
    st._db.execute("DELETE FROM events WHERE job_id=? AND type='network'", (jid,))
    old = story_jobs.network.network_payload(st.get_domain_hourly(story_jobs.query_key("nvidia", kind=story_jobs.KIND_QK), span), "2026-10-21")
    for n in old["nodes"]:
        n.pop("role")
    st.append_event(jid, "network", {"v": 1, **old})
    st._db.commit()
    n_before = len(st.events_since(jid, 0))
    assert story_jobs.ensure_network(st, jid) is True and story_jobs.ensure_network(st, jid) is False
    last = {e["type"]: e["payload"] for e in st.events_since(jid, 0)}
    assert len(st.events_since(jid, 0)) > n_before and all("role" in n for n in last["network"]["nodes"])
    on = last["curve"]["dates"].index(last["lifecycle"]["onset"])
    assert len(set(last["curve"]["band"]["hi"][on:])) == 1 and last["clusters"]["roles"]["window"]["hours"] == 72
