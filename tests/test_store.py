import threading
from datetime import date

import pytest

from src.store import Store, query_key
from src.types import Span

pytestmark = pytest.mark.stage1


def test_query_key_stable_and_param_sensitive():
    """S1-03"""
    assert query_key("Ukraine  War", a=1, b=2) == query_key(" ukraine war ", b=2, a=1)
    assert query_key("x", a=1) != query_key("x", a=2)
    assert query_key("x") != query_key("y")


def test_missing_days_is_exact(tmp_path):
    s = Store(str(tmp_path / "a.db"))
    full = Span(date(2024, 1, 1), date(2024, 1, 10))
    assert s.missing_days("q", "k", full) == (full.start, full.end)
    s.mark_covered("q", "k", full)
    assert s.missing_days("q", "k", full) is None
    assert s.missing_days("q", "k", Span(date(2024, 1, 1), date(2024, 1, 19))) == (date(2024, 1, 11), date(2024, 1, 19))
    assert s.missing_days("q", "other", full) == (full.start, full.end)
    s.mark_covered("q", "k", Span(date(2024, 1, 15), date(2024, 1, 19)))  # a second block leaves a real gap
    assert s.missing_days("q", "k", Span(date(2024, 1, 1), date(2024, 1, 19))) == (date(2024, 1, 11), date(2024, 1, 14))


def test_schema_version_rebuild(tmp_path):
    p = str(tmp_path / "a.db")
    s = Store(p)
    s.mark_covered("q", "k", Span(date(2024, 1, 1), date(2024, 1, 3)))
    s._db.execute("UPDATE meta SET v='0' WHERE k='schema_version'")
    s._db.commit()
    s._db.close()
    assert Store(p).fetch_log("q", "*", "k") == []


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


def test_second_click_joins_the_running_search(tmp_path):
    from src import story_jobs
    from src.types import Span
    from datetime import date
    st = Store(str(tmp_path / "t.db"))
    sp = Span(date(2026, 10, 1), date(2026, 10, 5))
    a, cached_a = story_jobs.new_story(st, "blue wave", sp)
    b, cached_b = story_jobs.new_story(st, "blue wave", sp)
    assert not cached_a and cached_b and a == b
    st.set_status(a, "failed")
    c, cached_c = story_jobs.new_story(st, "blue wave", sp)
    assert not cached_c and c != a
