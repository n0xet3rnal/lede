import threading
from datetime import date

import pandas as pd
import pytest

from src.store import Store, query_key
from src.types import Span

pytestmark = pytest.mark.stage1


def frame(start, n):
    d = pd.date_range(start, periods=n, freq="D", tz="UTC")
    return pd.DataFrame({"date": d, "count": range(n), "total": [100] * n})


def test_query_key_stable_and_param_sensitive():
    """S1-03"""
    assert query_key("Ukraine  War", a=1, b=2) == query_key(" ukraine war ", b=2, a=1)
    assert query_key("x", a=1) != query_key("x", a=2)
    assert query_key("x") != query_key("y")


def test_series_roundtrip_idempotent_and_kinds(tmp_path):
    """S1-21"""
    s = Store(str(tmp_path / "a.db"))
    span = Span(date(2024, 1, 1), date(2024, 1, 5))
    s.put_series("q", "US", "vol", frame("2024-01-01", 10))
    s.put_series("q", "US", "vol", frame("2024-01-01", 10))
    s.put_series("q", "US", "tone", frame("2024-01-01", 3))
    out = s.get_series("q", "US", "vol", span)
    assert len(out) == 5 and out["date"].is_monotonic_increasing
    assert str(out["date"].dtype).startswith("datetime64")
    assert len(s.get_series("q", "US", "tone", span)) == 3
    assert s._db.execute("SELECT COUNT(*) FROM series").fetchone()[0] == 13


def test_missing_range_delta(tmp_path):
    """S1-20"""
    s = Store(str(tmp_path / "a.db"))
    full = Span(date(2024, 1, 1), date(2024, 1, 10))
    assert s.missing_range("q", "US", "vol", full) == (full.start, full.end)
    s.put_series("q", "US", "vol", frame("2024-01-01", 10))
    assert s.missing_range("q", "US", "vol", full) is None
    ext = Span(date(2024, 1, 1), date(2024, 1, 19))
    assert s.missing_range("q", "US", "vol", ext) == (date(2024, 1, 9), date(2024, 1, 19))
    assert s.missing_range("q", "FR", "vol", full) == (full.start, full.end)


def test_schema_version_rebuild(tmp_path):
    """S1-22"""
    p = str(tmp_path / "a.db")
    s = Store(p)
    s.put_series("q", "US", "vol", frame("2024-01-01", 3))
    s._db.execute("UPDATE meta SET v='0' WHERE k='schema_version'")
    s._db.commit()
    s._db.close()
    s2 = Store(p)
    assert len(s2.get_series("q", "US", "vol", Span(date(2024, 1, 1), date(2024, 1, 3)))) == 0
    assert s2.fetch_log("q", "US", "vol") == []


def test_jobs_and_events(tmp_path):
    """S1-40 (seq contract)"""
    s = Store(str(tmp_path / "a.db"))
    span = Span(date(2024, 1, 1), date(2024, 1, 5))
    s.create_job("j1", "q", span)
    assert s.find_finished_job("q", span) is None
    s.set_status("j1", "done")
    assert s.get_job("j1")["status"] == "done"
    assert s.find_finished_job("q", span) == "j1"
    for i in range(5):
        s.append_event("j1", "progress", {"i": i})
    ev = s.events_since("j1", 0)
    assert [e["seq"] for e in ev] == [1, 2, 3, 4, 5]
    assert [e["seq"] for e in s.events_since("j1", 3)] == [4, 5]
    assert ev[0]["payload"] == {"i": 0}


def test_events_threadsafe_no_gaps(tmp_path):
    """S1-40"""
    s = Store(str(tmp_path / "a.db"))
    ts = [threading.Thread(target=lambda: [s.append_event("j", "progress", {}) for _ in range(25)]) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert [e["seq"] for e in s.events_since("j", 0)] == list(range(1, 101))
