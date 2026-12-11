"""Setup / auth checks with injected fakes. No network, no google calls. IDs SU-xx."""
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import auth, config
from src.demo_source import FakeStory
from src.server import create_app
from src.store import Store

pytestmark = pytest.mark.stage3
ROOT = Path(__file__).resolve().parent.parent
SECRET = "ya29.SECRET-TOKEN-do-not-print"


class Job:
    total_bytes_processed = 123


class Client:
    def __init__(self, exc=None):
        self.exc, self.calls = exc, []

    def query(self, sql, job_config):
        self.calls.append((sql, job_config))
        if self.exc:
            raise self.exc
        return Job()


def fac(client=None, project="proj-x", hint="me", exc=None):
    def f(p):
        if exc:
            raise exc
        return client, p or project, hint
    return f


def codes(st):
    return [p["code"] for p in st["problems"]]


class DefaultCredentialsError(Exception):
    pass


class RefreshError(Exception):
    pass


class Forbidden(Exception):
    pass


class NotFound(Exception):
    pass


def test_su01_ok_uses_free_dry_run_only():
    c = Client()
    st = auth.check_bigquery(client_factory=fac(c), environ={})
    assert st["ok"] and st["problems"] == [] and st["project"] == "proj-x"
    (sql, cfg), = c.calls
    assert cfg["dry_run"] is True and "_PARTITIONTIME" in sql and "gkg_partitioned" in sql


def test_su02_not_installed():
    st = auth.check_bigquery(client_factory=fac(exc=ImportError("no module")), environ={})
    assert codes(st) == ["not_installed"] and "pip install" in st["problems"][0]["fix"]


def test_su03_no_credentials():
    st = auth.check_bigquery(client_factory=fac(exc=DefaultCredentialsError("x")), environ={})
    assert codes(st) == ["no_credentials"] and "gcloud auth application-default login" in st["problems"][0]["fix"]


def test_su04_expired_credentials():
    assert codes(auth.check_bigquery(client_factory=fac(exc=RefreshError("invalid_grant")), environ={})) == ["credentials_expired"]


def test_su05_no_project():
    st = auth.check_bigquery(client_factory=lambda p: (None, None, "me"), environ={})
    assert codes(st) == ["no_project"] and "BQ_PROJECT" in st["problems"][0]["fix"]


def test_su06_project_precedence_arg_env_adc():
    seen = []
    f = lambda p: (seen.append(p), (Client(), p or "adc-proj", "me"))[1]
    assert auth.check_bigquery("arg-p", f, {"BQ_PROJECT": "env-p"})["project"] == "arg-p"
    assert auth.check_bigquery(None, f, {"BQ_PROJECT": "env-p"})["project"] == "env-p"
    assert auth.check_bigquery(None, f, {})["project"] == "adc-proj"


@pytest.mark.parametrize("exc,code", [(Forbidden("403 API has not been used"), "permission_denied"),
                                       (NotFound("404 Not found: table"), "dataset_unreachable"),
                                       (ConnectionError("boom"), "connect_failed")])
def test_su07_query_errors_classified(exc, code):
    st = auth.check_bigquery(client_factory=fac(Client(exc)), environ={})
    assert codes(st) == [code] and not st["ok"]
    assert "boom" not in auth.format_problems(st)  # arbitrary error text is not echoed


def test_su08_no_secret_in_status_or_report():
    e = DefaultCredentialsError(SECRET)
    st = auth.check_bigquery(client_factory=fac(exc=e), environ={})
    assert SECRET not in repr(st) + auth.format_problems(st)


def test_su09_env_file_parsing(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# c\nBQ_PROJECT=my-proj  # trailing\nexport A='quoted val'\nB=\"dq\"\n\nbad line\nKEEP=file\n")
    env = {"KEEP": "real"}
    got = config.load_env(f, env)
    assert env == {"KEEP": "real", "BQ_PROJECT": "my-proj", "A": "quoted val", "B": "dq"} and "KEEP" not in got
    assert config.load_env(tmp_path / "nope", {}) == []


def test_su10_env_overrides_config_and_defaults_kept(monkeypatch):
    saved = (config.BQ_MAX_QUERY_BYTES, config.BQ_MONTHLY_BUDGET_BYTES, config.BQ_CONFIRM_BYTES)
    try:
        config.apply_env({"BQ_MONTHLY_BUDGET_GB": "100", "BQ_MAX_QUERY_GB": "2.5", "BQ_CONFIRM_GB": "oops"})
        assert config.BQ_MONTHLY_BUDGET_BYTES == 100 * 10**9 and config.BQ_MAX_QUERY_BYTES == 2_500_000_000
        assert config.BQ_CONFIRM_BYTES == saved[2]  # bad value ignored
    finally:
        config.BQ_MAX_QUERY_BYTES, config.BQ_MONTHLY_BUDGET_BYTES, config.BQ_CONFIRM_BYTES = saved
    out = subprocess.run([sys.executable, "-c", "import src.config as c;print(c.BQ_MAX_QUERY_BYTES, c.BQ_MONTHLY_BUDGET_BYTES)"],
                         cwd=ROOT, env=_clean_env(), capture_output=True, text=True).stdout.split()
    assert out == [str(20 * 10**9), str(300 * 10**9)] or (ROOT / ".env").exists()


def _clean_env(**extra):
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "LANG")}
    return {**keep, "HOME": "/nonexistent", "GOOGLE_APPLICATION_CREDENTIALS": "/nonexistent/creds.json", **extra}


def test_su11_check_exit_codes_scrubbed_env(tmp_path):
    r = subprocess.run([sys.executable, "app.py", "--check"], cwd=ROOT, env=_clean_env(GCE_METADATA_HOST="127.0.0.1:1"),
                       capture_output=True, text=True, timeout=50)
    out = r.stdout + r.stderr
    assert r.returncode == 1 and "fix:" in out and "Traceback" not in out


def test_su12_demo_app_serves_story_and_status():
    from app import build
    app, story = build("demo", db=":memory:")
    c = TestClient(app)
    assert c.get("/status").json()["mode"] == "demo"
    assert c.get("/").status_code == 200
    assert c.get("/themes", params={"q": "econ"}).json()["themes"]
    body = {"query": "nvidia", "span": {"start": "2026-10-01", "end": "2026-11-29"}}
    jid = c.post("/stories", json=body).json()["job_id"]
    import time
    for _ in range(100):
        ev = c.get(f"/jobs/{jid}/events").json()["events"]
        if ev and ev[-1]["type"] == "done":
            break
        time.sleep(0.2)
    assert [e["payload"]["status"] for e in ev if e["type"] == "done"] == ["done"]
    r = c.post(f"/stories/{jid}/clusters", json={"tier": "angles"})
    assert r.status_code == 200 and story.mode == "demo"


def test_su13_demo_is_deterministic_and_free():
    from src.types import Span
    s = Span(date(2026, 10, 1), date(2026, 10, 5))
    a, b = FakeStory().fetch_story("q", s)[0], FakeStory().fetch_story("q", s)[0]
    assert a.equals(b)


def test_su14_live_build_uses_injected_client_and_no_query_at_startup():
    from app import build
    c = Client()
    app, story = build("live", "p", factory=fac(c), db=":memory:")
    assert c.calls == [] and TestClient(app).get("/status").json()["mode"] == "live"
