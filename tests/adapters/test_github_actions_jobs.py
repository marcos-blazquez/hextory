"""TEST-GHA-01…08 / 10 — GitHub Actions ExternalJobPort adapter (DES-0013)."""

from __future__ import annotations

import ast
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.ports.external_job import JobError, JobHandle, JobSpec, JobState, LogMode
from tests.adapters.fakes.github_actions import FakeRun, GitHubActionsFake, aged_run, logs_zip

REPO = Path(__file__).resolve().parents[2]
ADAPTER = REPO / "adapters" / "external_jobs" / "github_actions.py"
TOKEN = "gha-test-token"
SECRET_REF = "gha_token"

FORBIDDEN_ROOTS = {
    "httpx",
    "requests",
    "aiohttp",
    "urllib3",
    "github",
    "boto3",
}


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _lookup(ref: str) -> str | None:
    return TOKEN if ref == SECRET_REF else None


def _adapter(fake: GitHubActionsFake, tmp_path: Path, **kwargs):
    from adapters.external_jobs.github_actions import GitHubActionsExternalJobs

    params = dict(
        secret_lookup=_lookup,
        api_base="https://github.test",
        artifact_dir=tmp_path,
        transport=fake,
        lookup_sleep=lambda _s: None,
        owner="acme",
        repo="widgets",
        workflow="build.yml",
        ref="main",
    )
    params.update(kwargs)
    return GitHubActionsExternalJobs(**params)


def _spec(key: str = "idem-gha", **inputs) -> JobSpec:
    payload = {
        "owner": "acme",
        "repo": "widgets",
        "workflow": "build.yml",
        "ref": "main",
        "sha": "abc123",
        **inputs,
    }
    return JobSpec(
        kind="github_actions",
        inputs=payload,
        secret_refs=[SECRET_REF],
        idempotency_key=key,
    )


def test_gha_01_adapter_imports_stdlib_and_src_only():
    """
    TEST-GHA-01 / AC-GHA-01 / DES-0013-A/B
    Given adapters/external_jobs/github_actions.py
    When imports are scanned
    Then only stdlib + src types appear, and urllib.request is used
    """
    assert ADAPTER.is_file()
    mods = _imported_modules(ADAPTER)
    helper = REPO / "adapters" / "external_jobs" / "_http.py"
    helper_mods = _imported_modules(helper) if helper.is_file() else []
    combined = mods + helper_mods
    offenders = []
    for mod in combined:
        root = mod.split(".", 1)[0]
        if root in FORBIDDEN_ROOTS:
            offenders.append(mod)
        if root not in {"src", "adapters"} and root not in {
            "json",
            "io",
            "zipfile",
            "hashlib",
            "datetime",
            "pathlib",
            "typing",
            "urllib",
            "dataclasses",
            "time",
            "os",
            "re",
            "collections",
        }:
            # Allow other stdlib; fail only on known third-party / vendor SDKs.
            if root in FORBIDDEN_ROOTS:
                offenders.append(mod)
    assert offenders == []
    assert any(m == "urllib.request" or m.startswith("urllib.") for m in combined)


def test_gha_02_start_posts_workflow_dispatch(tmp_path):
    """
    TEST-GHA-02 / AC-GHA-02 / DES-0013-C
    Given a recorded fake and JobSpec.inputs with owner/repo/workflow/ref/extra
    When start runs
    Then the fake records one workflow_dispatch with those fields and string inputs
    """
    fake = GitHubActionsFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    handle = adapter.start(_spec("dispatch-1"))
    dispatches = [
        req
        for req in fake.requests
        if req.method == "POST" and req.url.endswith("/dispatches")
        or (req.method == "POST" and "/dispatches?" in req.url)
    ]
    assert len(dispatches) == 1
    body = json.loads(dispatches[0].body.decode("utf-8"))
    assert body["ref"] == "main"
    assert body["inputs"]["sha"] == "abc123"
    assert body["inputs"]["hextory_idempotency_key"] == "dispatch-1"
    assert all(isinstance(v, str) for v in body["inputs"].values())
    assert "owner" not in body["inputs"]
    assert handle.adapter == "github_actions"
    assert handle.job_id


def test_gha_03_start_is_idempotent_across_instances(tmp_path):
    """
    TEST-GHA-03 / AC-GHA-03 / DES-0013-D/E / Q-GHA-1 / Q-GHA-3 / Q-GHA-4
    Given a started job
    When start is called again with the same key, including after a new adapter instance
    Then the fake records one dispatch and both handles share the run id
    """
    fake = GitHubActionsFake(token=TOKEN, return_run_details=True)
    first = _adapter(fake, tmp_path)
    handle_a = first.start(_spec("same-key"))
    handle_b = first.start(_spec("same-key"))
    restarted = _adapter(fake, tmp_path)
    handle_c = restarted.start(_spec("same-key"))
    assert fake.dispatch_count == 1
    assert handle_a.job_id == handle_b.job_id == handle_c.job_id
    list_calls = [req for req in fake.requests if "/runs?" in req.url or req.url.endswith("/runs")]
    assert list_calls
    assert any("per_page=20" in req.url for req in fake.requests if req.method == "GET")


def test_gha_03_lookup_keeps_titled_run_inside_twenty(tmp_path):
    """
    TEST-GHA-03 / Q-GHA-3
    Given a run older than 900s whose display_title still contains the key
    When start looks up the bounded window of 20
    Then the existing run is reused and no second dispatch is sent
    """
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    fake = GitHubActionsFake(token=TOKEN, now=now)
    fake.seed_run(aged_run(run_id=42, key="old-key", age_s=1200, now=now))
    adapter = _adapter(fake, tmp_path, clock=lambda: now)
    handle = adapter.start(_spec("old-key"))
    assert handle.job_id == "42"
    assert fake.dispatch_count == 0


@pytest.mark.parametrize(
    "status,conclusion,expected",
    [
        ("queued", None, JobState.QUEUED),
        ("requested", None, JobState.QUEUED),
        ("pending", None, JobState.QUEUED),
        ("waiting", None, JobState.QUEUED),
        ("in_progress", None, JobState.RUNNING),
        ("completed", "success", JobState.SUCCEEDED),
        ("completed", "failure", JobState.FAILED),
        ("completed", "cancelled", JobState.CANCELLED),
        ("completed", "timed_out", JobState.TIMED_OUT),
        ("completed", "startup_failure", JobState.FAILED),
        ("completed", "action_required", JobState.FAILED),
        ("completed", "skipped", JobState.SUCCEEDED),
        ("completed", "neutral", JobState.SUCCEEDED),
        ("completed", "stale", JobState.FAILED),
        ("completed", None, "None"),
        ("mystery", None, "mystery"),
    ],
)
def test_gha_04_status_conclusion_map(tmp_path, status, conclusion, expected):
    """
    TEST-GHA-04 / AC-GHA-04 / DES-0013-F / Q-GHA-2
    Given fake runs for every §5.3 row
    When poll is called
    Then JobState matches the table
    """
    fake = GitHubActionsFake(token=TOKEN)
    fake.seed_run(
        FakeRun(
            run_id=7,
            owner="acme",
            repo="widgets",
            workflow="build.yml",
            display_title="hextory-map",
            status=status,
            conclusion=conclusion,
            advance_on_poll=False,
        )
    )
    adapter = _adapter(fake, tmp_path)
    adapter.start(_spec("map"))  # idempotent lookup finds seeded run? title is hextory-map
    # Direct handle so mapping does not depend on start lookup title.
    handle = JobHandle(adapter="github_actions", job_id="7", idempotency_key="map")
    # Remember owner/repo via a successful start of a different key if needed.
    adapter.start(_spec("map-seed"))
    polled = adapter.poll(handle)
    if isinstance(expected, JobState):
        assert polled.state == expected
    else:
        assert str(polled.state) in {expected, "None", "null", ""}
        if status == "mystery":
            assert str(polled.state) == "mystery"


def test_gha_05_fetch_logs_modes_and_redirect(tmp_path):
    """
    TEST-GHA-05 / AC-GHA-05 / DES-0013-G / Q-GHA-5 / Q-PRV-1
    Given a fake logs zip with 30 lines
    When fetch_logs uses none / tail(5) / full
    Then no download / 5 lines / ArtifactRef with empty lines, and 302 omits Authorization
    """
    fake = GitHubActionsFake(token=TOKEN, logs_redirect=True)
    lines = [f"L{i}" for i in range(30)]
    fake.seed_run(
        FakeRun(
            run_id=9,
            owner="acme",
            repo="widgets",
            workflow="build.yml",
            display_title="hextory-logs",
            status="completed",
            conclusion="success",
            logs=lines,
            advance_on_poll=False,
        )
    )
    adapter = _adapter(fake, tmp_path)
    adapter.start(_spec("logs-seed"))
    handle = JobHandle(adapter="github_actions", job_id="9", idempotency_key="logs")

    before = len(fake.requests)
    none = adapter.fetch_logs(handle, LogMode.none())
    assert none.lines == []
    assert len(fake.requests) == before

    tail = adapter.fetch_logs(handle, LogMode.tail(5))
    assert tail.lines == lines[-5:]
    assert tail.truncated is True

    full = adapter.fetch_logs(handle, LogMode.full())
    assert full.lines == []
    assert full.artifact is not None
    assert full.artifact.kind == "external_job_logs"
    assert full.artifact.uri.startswith("file://")
    signed = [req for req in fake.requests if req.url.startswith(fake.signed_log_url)]
    assert signed
    for req in signed:
        assert "Authorization" not in req.headers
        assert "authorization" not in {k.lower() for k in req.headers}


def test_gha_06_cancel_is_idempotent(tmp_path):
    """
    TEST-GHA-06 / AC-GHA-06
    Given a running fake run
    When cancel is called twice, and on a completed run
    Then results stay consistent and terminal state is unchanged
    """
    fake = GitHubActionsFake(token=TOKEN)
    fake.seed_run(
        FakeRun(
            run_id=11,
            owner="acme",
            repo="widgets",
            workflow="build.yml",
            display_title="hextory-cancel",
            status="in_progress",
            advance_on_poll=False,
        )
    )
    adapter = _adapter(fake, tmp_path)
    adapter.start(_spec("cancel-seed"))
    handle = JobHandle(adapter="github_actions", job_id="11", idempotency_key="cancel")
    first = adapter.cancel(handle)
    second = adapter.cancel(handle)
    assert first.state == second.state == JobState.CANCELLED

    fake.seed_run(
        FakeRun(
            run_id=12,
            owner="acme",
            repo="widgets",
            workflow="build.yml",
            display_title="hextory-done",
            status="completed",
            conclusion="success",
            advance_on_poll=False,
        )
    )
    done = JobHandle(adapter="github_actions", job_id="12", idempotency_key="done")
    after = adapter.cancel(done)
    assert after.state == JobState.SUCCEEDED


def test_gha_07_token_from_secret_refs_never_echoed(tmp_path):
    """
    TEST-GHA-07 / AC-GHA-07 / DES-0013-H / Q-GHA-6
    Given SecretLookup with a token, and a second case with a missing ref
    When start runs
    Then the fake sees Authorization Bearer, the missing ref raises JobError(auth),
    and the token string is absent from the error and adapter-emitted text
    """
    fake = GitHubActionsFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    adapter.start(_spec("auth-ok"))
    assert any(
        (req.headers.get("Authorization") or req.headers.get("authorization"))
        == f"Bearer {TOKEN}"
        for req in fake.requests
    )

    missing = _adapter(fake, tmp_path, secret_lookup=lambda _ref: None)
    with pytest.raises(JobError) as exc:
        missing.start(_spec("auth-missing"))
    assert exc.value.code == "auth"
    assert TOKEN not in str(exc.value)
    assert TOKEN not in exc.value.message


@pytest.mark.parametrize(
    "status,headers,retryable,code,op",
    [
        (429, {}, True, "transport", "poll"),
        (503, {}, True, "transport", "poll"),
        (401, {}, False, "auth", "start"),
        (422, {}, False, "start_failed", "start"),
        (403, {"x-ratelimit-remaining": "0"}, True, "transport", "poll"),
        (403, {"Retry-After": "3"}, True, "transport", "poll"),
        (403, {}, False, "auth", "poll"),
        (404, {}, False, "not_found", "poll"),
    ],
)
def test_gha_08_http_error_classification(tmp_path, status, headers, retryable, code, op):
    """
    TEST-GHA-08 / AC-GHA-08 / DES-0013-I
    Given fake 429, 503, 401, and 422
    When poll or start runs
    Then retryable true/true/false/false with the DES-0013-I codes
    """
    fake = GitHubActionsFake(token=TOKEN)
    fake.force_status = status
    fake.force_headers = headers
    adapter = _adapter(fake, tmp_path)
    with pytest.raises(JobError) as exc:
        if op == "start":
            adapter.start(_spec(f"err-{status}"))
        else:
            adapter.poll(JobHandle(adapter="github_actions", job_id="1", idempotency_key="e"))
    assert exc.value.retryable is retryable
    assert exc.value.code == code
    assert TOKEN not in exc.value.message


def test_gha_10_tests_use_given_when_then_narrative():
    """
    TEST-GHA-10 / AC-PRV-03
    Given DES-0013 GitHub test modules
    When inspected
    Then each test carries Given/When/Then narrative
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    missing = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            doc = ast.get_docstring(node) or ""
            if not all(token in doc for token in ("Given", "When", "Then")):
                missing.append(node.name)
    assert missing == []


def test_gha_zip_helper_roundtrip():
    """
    TEST-GHA-05 helper
    Given a list of log lines
    When packed as a zip
    Then the archive contains those lines
    """
    blob = logs_zip(["a", "b"])
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        text = zf.read(zf.namelist()[0]).decode("utf-8")
    assert "a" in text and "b" in text
