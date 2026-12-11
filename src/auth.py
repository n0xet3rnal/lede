"""Setup check: can THIS machine run BigQuery with the user's own Google account? Free (dry-run only, cost 0).
check_bigquery() -> {ok, project, account_hint, problems:[{code,message,fix}]}. Never returns or prints credentials/tokens.
client_factory(project|None) -> (client, project|None, account_hint) lets tests inject fakes; the default uses
google-auth application-default credentials (`gcloud auth application-default login`)."""
import os
from datetime import datetime, timedelta, timezone

from . import config

NOT_INSTALLED, NO_CREDENTIALS, CREDS_EXPIRED, NO_PROJECT, PERMISSION, DATASET, CONNECT = (
    "not_installed", "no_credentials", "credentials_expired", "no_project", "permission_denied", "dataset_unreachable", "connect_failed")

_FIX_LOGIN = "run: gcloud auth application-default login"


def _problem(code, message, fix):
    return {"code": code, "message": message, "fix": fix}


def default_factory(project=None):
    """Real client from application-default credentials. Imports lazily; raises ImportError / DefaultCredentialsError."""
    import google.auth
    from google.cloud import bigquery

    from .bigquery_source import _RealClient
    creds, adc_project = google.auth.default(scopes=["https://www.googleapis.com/auth/bigquery"])
    project = project or getattr(creds, "quota_project_id", None) or adc_project
    hint = getattr(creds, "service_account_email", None) or "your Google account (application-default login)"
    if hint == "default":
        hint = "a Google Cloud service identity"
    return (_RealClient(bigquery, bigquery.Client(project=project, credentials=creds)) if project else None), project, hint


def _classify(e):
    n, m = type(e).__name__, str(e)
    if isinstance(e, ImportError):
        return _problem(NOT_INSTALLED, "google-cloud-bigquery is not installed.", "run: pip install -r requirements.txt")
    if n == "DefaultCredentialsError":
        return _problem(NO_CREDENTIALS, "No Google application-default credentials found.", _FIX_LOGIN)
    if n == "RefreshError" or "invalid_grant" in m or "Reauthentication" in m:
        return _problem(CREDS_EXPIRED, "Your Google login has expired or was revoked.", _FIX_LOGIN)
    if n in ("Forbidden", "PermissionDenied", "Unauthorized", "Unauthenticated") or "403" in m[:20] or "Access Denied" in m:
        return _problem(PERMISSION, "BigQuery refused the request (API disabled or missing permission).",
                        "enable the BigQuery API for your project in the Cloud console and grant your account roles/bigquery.jobUser")
    if n == "NotFound" or "404" in m[:20]:
        return _problem(DATASET, "The public GDELT table (gdelt-bq.gdeltv2.gkg_partitioned) was not found or is not reachable.",
                        "check your internet connection; the dataset is public and needs no extra access")
    return _problem(CONNECT, f"Could not reach BigQuery ({n}).", "check your internet connection and the project id, then retry")


def _probe_sql():
    d = (datetime.now(timezone.utc) - timedelta(days=3)).date()
    return (f"SELECT DATE FROM `{config.BQ_TABLE}` WHERE _PARTITIONTIME >= TIMESTAMP('{d}') "
            f"AND _PARTITIONTIME < TIMESTAMP('{d + timedelta(days=1)}')")


def check_bigquery(project=None, client_factory=None, environ=None):
    env = os.environ if environ is None else environ
    project = project or env.get("BQ_PROJECT") or None
    st = {"ok": False, "project": project, "account_hint": None, "problems": []}
    try:
        client, found, hint = (client_factory or default_factory)(project)
    except Exception as e:  # classified below; message text of arbitrary errors is never echoed
        st["problems"].append(_classify(e))
        return st
    st["account_hint"], st["project"] = hint, project or found
    if not st["project"] or client is None:
        st["problems"].append(_problem(NO_PROJECT, "No Google Cloud project configured for billing.",
                                       "set BQ_PROJECT=<your-project-id> in .env (copy .env.example)"))
        return st
    try:  # dry run: validates auth, API, permission and table access; scans and bills nothing
        job = client.query(_probe_sql(), job_config={"dry_run": True, "use_query_cache": False, "params": []})
        int(job.total_bytes_processed)
    except Exception as e:
        st["problems"].append(_classify(e))
        return st
    st["ok"] = True
    return st


def format_problems(st):
    """Short numbered fix list for the terminal."""
    return "\n".join(f"  {i}. {p['message']}\n     fix: {p['fix']}" for i, p in enumerate(st["problems"], 1))
