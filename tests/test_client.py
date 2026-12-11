import pytest

from src import config
from src.client import Client, make_request
from src.clock import FakeClock
from src.types import SourceError

pytestmark = pytest.mark.stage1


class Script:
    """Tiny scripted transport: per-request-id list of statuses (default 200); records order."""
    def __init__(self, script=None, hook=None):
        self.script, self.order, self.hook = script or {}, [], hook

    def __call__(self, url, params):
        rid = params["id"]
        self.order.append(rid)
        if self.hook:
            self.hook(rid)
        st = self.script.get(rid, [])
        s = st.pop(0) if st else 200
        if s == "timeout":
            raise TimeoutError
        return s, f"body-{rid}"


def req(i, **kw):
    return make_request("u", {"id": i, "query": "q", **kw})


def mk(script=None, hook=None, cache=None):
    clk = FakeClock()
    t = Script(script=script, hook=hook)
    return Client(t, clk, cache=cache), t, clk


def test_s1_10_spacing():
    """S1-10: 50 queued requests, all gaps >= MIN_SPACING."""
    c, t, _ = mk()
    futs = [c.submit(req(i), config.P1) for i in range(50)]
    c.run_until_idle()
    assert len(c.call_log) == 50 and all(f.result() for f in futs)
    assert all(b - a >= config.MIN_SPACING for a, b in zip(c.call_log, c.call_log[1:]))


def test_s1_11_priority_p0_next():
    """S1-11: P0 submitted while 10 P1 + 5 P2 queued is dispatched right after the in-flight call."""
    def hook(rid):
        if rid == "p1-0":
            c.submit(req("P0"), config.P0)
    c, t, _ = mk(hook=hook)
    for i in range(10):
        c.submit(req(f"p1-{i}"), config.P1)
    for i in range(5):
        c.submit(req(f"p2-{i}"), config.P2)
    c.run_until_idle()
    assert t.order[:3] == ["p1-0", "P0", "p1-1"]
    assert t.order[-5:] == [f"p2-{i}" for i in range(5)]  # FIFO within priority


def test_s1_12_backoff_growth_cap_and_error():
    """S1-12: 429 pauses dispatch, exponential growth with jitter, SourceError after MAX_RETRIES, later proceed."""
    c, t, clk = mk(script={"bad": [429] * 99})
    bad, ok = c.submit(req("bad"), config.P1), c.submit(req("ok"), config.P1)
    c.run_until_idle()
    with pytest.raises(SourceError) as e:
        bad.result()
    assert e.value.status == 429 and e.value.query == "q"
    assert ok.result() == "body-ok"                       # later request proceeds
    assert t.order == ["bad"] * (config.MAX_RETRIES + 1) + ["ok"]   # ok waited out the backoffs
    j = config.BACKOFF_JITTER
    assert len(c.backoff_log) == config.MAX_RETRIES
    for n, d in enumerate(c.backoff_log):
        nominal = config.BACKOFF_BASE * 2 ** n
        assert min(nominal * (1 - j), config.BACKOFF_CAP) - 1e-9 <= d <= min(nominal * (1 + j), config.BACKOFF_CAP) + 1e-9
    assert c.backoff_log[1] > c.backoff_log[0]
    assert all(b - a >= config.MIN_SPACING for a, b in zip(c.call_log, c.call_log[1:]))


def test_s1_12_cap(monkeypatch):
    """S1-12: delays never exceed BACKOFF_CAP."""
    monkeypatch.setattr(config, "MAX_RETRIES", 8)
    c, _, _ = mk(script={"bad": [503] * 99})
    c.submit(req("bad"))
    c.run_until_idle()
    assert max(c.backoff_log) <= config.BACKOFF_CAP and c.backoff_log[-1] > 0.7 * config.BACKOFF_CAP


def test_s1_12_timeout_then_success():
    """S1-12: timeouts are retried like 5xx."""
    c, t, _ = mk(script={"a": ["timeout", 500]})
    f = c.submit(req("a"))
    c.run_until_idle()
    assert f.result() == "body-a" and len(t.order) == 3


def test_s1_13_dedupe():
    """S1-13: identical requests -> one HTTP call, same future/value."""
    c, t, _ = mk()
    f1, f2 = c.submit(req("x")), c.submit(req("x"))
    c.run_until_idle()
    assert f1 is f2 and f1.result() == "body-x" and t.order == ["x"]


def test_s1_14_cache_first():
    """S1-14: cache hit -> zero HTTP calls."""
    c, t, _ = mk(cache=lambda r: "cached")
    f = c.submit(req("x"))
    c.run_until_idle()
    assert f.result() == "cached" and t.order == [] and c.call_log == []


def test_s1_15_promotion():
    """S1-15: queued P2 re-submitted as P0 is dispatched next; no duplicate call."""
    def hook(rid):
        if rid == "p1-0":
            c.submit(req("p2-3"), config.P0)
    c, t, _ = mk(hook=hook)
    for i in range(3):
        c.submit(req(f"p1-{i}"), config.P1)
    f = [c.submit(req(f"p2-{i}"), config.P2) for i in range(5)]
    c.run_until_idle()
    assert t.order[:3] == ["p1-0", "p2-3", "p1-1"] and t.order.count("p2-3") == 1
    assert f[3].result() == "body-p2-3"


def test_background_thread():
    """Real worker thread resolves futures (FakeClock sleeps instantly)."""
    c, t, _ = mk()
    c.start()
    try:
        assert [c.submit(req(i)).result(timeout=5) for i in range(3)] == ["body-0", "body-1", "body-2"]
    finally:
        c.stop()
