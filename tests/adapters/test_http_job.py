"""TEST-HJP-01…08 / 10 — generic HTTP ExternalJobPort adapter (DES-0013)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.ports.external_job import JobError, JobHandle, JobSpec, JobState, LogMode
from tests.adapters.fakes.http_job import HttpJobFake

REPO = Path(__file__).resolve().parents[2]
ADAPTER = REPO / "adapters" / "external_jobs" / "http_job.py"
TOKEN = "http-test-token"
SECRET_REF = "http_token"

FORBIDDEN_ROOTS = {
    "httpx",
    "requests",
    "aiohttp",
    "urllib3",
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


def _adapter(fake: HttpJobFake, tmp_path: Path, **kwargs):
    from adapters.external_jobs.http_job import HttpJobExternalJobs

    params = dict(
        secret_lookup=_lookup,
        start_url="https://jobs.test/jobs",
        poll_url="https://jobs.test/jobs/{job_id}",
        logs_url="https://jobs.test/jobs/{job_id}/logs",
        cancel_url="https://jobs.test/jobs/{job_id}/cancel",
        artifact_dir=tmp_path,
        transport=fake,
        secret_ref=SECRET_REF,
    )
    params.update(kwargs)
    return HttpJobExternalJobs(**params)


def _spec(key: str = "idem-http") -> JobSpec:
    return JobSpec(
        kind="http_job",
        inputs={"task": "build"},
        secret_refs=[SECRET_REF],
        idempotency_key=key,
    )


def test_hjp_01_adapter_imports_stdlib_and_src_only():
    """
    TEST-HJP-01 / AC-HJP-01 / DES-0013-A/B
    Given adapters/external_jobs/http_job.py
    When imports are scanned
    Then only stdlib + src types appear
    """
    assert ADAPTER.is_file()
    mods = _imported_modules(ADAPTER)
    offenders = [mod for mod in mods if mod.split(".", 1)[0] in FORBIDDEN_ROOTS]
    assert offenders == []
    helper = REPO / "adapters" / "external_jobs" / "_http.py"
    assert helper.is_file()
    helper_mods = _imported_modules(helper)
    assert any(m == "urllib.request" or m.startswith("urllib.") for m in helper_mods + mods)


def test_hjp_02_templates_and_default_methods(tmp_path):
    """
    TEST-HJP-02 / AC-HJP-02 / DES-0013-J / Q-HJP-2
    Given templates containing {job_id} and {idempotency_key}
    When the four methods run
    Then the fake sees the rendered URLs and default methods
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(
        fake,
        tmp_path,
        start_url="https://jobs.test/jobs?key={idempotency_key}",
    )
    handle = adapter.start(_spec("render-1"))
    fake.jobs[handle.job_id].advance_on_poll = False
    adapter.poll(handle)
    adapter.fetch_logs(handle, LogMode.tail(3))
    adapter.cancel(handle)
    methods = [(req.method, req.url) for req in fake.requests]
    assert ("POST", "https://jobs.test/jobs?key=render-1") in methods
    assert ("GET", f"https://jobs.test/jobs/{handle.job_id}") in methods
    assert ("GET", f"https://jobs.test/jobs/{handle.job_id}/logs") in methods
    assert ("POST", f"https://jobs.test/jobs/{handle.job_id}/cancel") in methods


def test_hjp_03_auth_header_and_missing_secret(tmp_path):
    """
    TEST-HJP-03 / AC-HJP-03 / DES-0013-H / Q-HJP-3
    Given a resolved secret and a missing secret
    When start runs
    Then the configured auth header is sent, missing secret raises JobError(auth),
    and the secret is absent from errors
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    adapter.start(_spec("auth-ok"))
    assert any(
        (req.headers.get("Authorization") or "") == f"Bearer {TOKEN}"
        for req in fake.requests
    )
    missing = _adapter(fake, tmp_path, secret_lookup=lambda _ref: None)
    with pytest.raises(JobError) as exc:
        missing.start(_spec("auth-missing"))
    assert exc.value.code == "auth"
    assert TOKEN not in str(exc.value)
    assert TOKEN not in exc.value.message


def test_hjp_04_json_path_lite_and_state_map(tmp_path):
    """
    TEST-HJP-04 / AC-HJP-04 / DES-0013-J / Q-HJP-1
    Given JSON {"data":{"id":"j1","state":"ok"}} and paths data.id / data.state
    When start+poll run
    Then handle id is j1 and state maps to the configured JobState
    """
    fake = HttpJobFake(token=TOKEN, nested=True)
    fake.state_token = "ok"
    adapter = _adapter(
        fake,
        tmp_path,
        job_id_path="data.id",
        state_path="data.state",
        state_map={"ok": JobState.SUCCEEDED, "queued": JobState.QUEUED},
    )
    handle = adapter.start(_spec("path-1"))
    assert handle.job_id == "j1"
    status = adapter.poll(handle)
    assert status.state == JobState.SUCCEEDED


def test_hjp_04_missing_state_path_is_non_retryable_poll_failed(tmp_path):
    """
    TEST-HJP-04 / Q-HJP-4
    Given a poll payload with no state path
    When poll runs
    Then JobError(poll_failed, retryable=False) is raised
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    handle = adapter.start(_spec("missing-state"))
    fake.omit_state = True
    with pytest.raises(JobError) as exc:
        adapter.poll(handle)
    assert exc.value.code == "poll_failed"
    assert exc.value.retryable is False


def test_hjp_05_idempotent_start(tmp_path):
    """
    TEST-HJP-05 / AC-HJP-05 / DES-0011-E
    Given two start calls with the same key
    When the fake honors Idempotency-Key
    Then one remote job exists and both handles match
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    first = adapter.start(_spec("same-http"))
    second = adapter.start(_spec("same-http"))
    restarted = _adapter(fake, tmp_path)
    third = restarted.start(_spec("same-http"))
    assert first.job_id == second.job_id == third.job_id
    assert fake.start_count == 1
    assert any(
        (req.headers.get("Idempotency-Key") or req.headers.get("idempotency-key"))
        == "same-http"
        for req in fake.requests
        if req.method == "POST"
    )


def test_hjp_06_fetch_logs_modes(tmp_path):
    """
    TEST-HJP-06 / AC-HJP-06 / Q-PRV-1
    Given a fake log body of 12 lines
    When fetch_logs uses none / tail(3) / full
    Then empty / 3 lines / ArtifactRef only
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    handle = adapter.start(_spec("logs-http"))
    before = len([req for req in fake.requests if req.url.endswith("/logs")])
    none = adapter.fetch_logs(handle, LogMode.none())
    assert none.lines == []
    after_none = len([req for req in fake.requests if req.url.endswith("/logs")])
    assert after_none == before

    tail = adapter.fetch_logs(handle, LogMode.tail(3))
    assert len(tail.lines) == 3
    full = adapter.fetch_logs(handle, LogMode.full())
    assert full.lines == []
    assert full.artifact is not None
    assert full.artifact.uri.startswith("file://")
    assert full.artifact.kind == "external_job_logs"


def test_hjp_07_cancel_idempotent(tmp_path):
    """
    TEST-HJP-07 / AC-HJP-07
    Given a running fake job
    When cancel is called twice and on a terminal job
    Then cancel is idempotent
    """
    fake = HttpJobFake(token=TOKEN)
    adapter = _adapter(fake, tmp_path)
    handle = adapter.start(_spec("cancel-http"))
    first = adapter.cancel(handle)
    second = adapter.cancel(handle)
    assert first.state == second.state

    done = adapter.start(_spec("done-http"))
    job = fake.jobs[done.job_id]
    job.state = "succeeded"
    job.advance_on_poll = False
    terminal = adapter.poll(done)
    after = adapter.cancel(done)
    assert after.state == terminal.state


@pytest.mark.parametrize(
    "status,headers,retryable,code,op",
    [
        (429, {}, True, "transport", "poll"),
        (503, {}, True, "transport", "poll"),
        (401, {}, False, "auth", "start"),
        (422, {}, False, "start_failed", "start"),
        (403, {"Retry-After": "2"}, True, "transport", "poll"),
        (404, {}, False, "not_found", "poll"),
    ],
)
def test_hjp_08_http_error_classification(tmp_path, status, headers, retryable, code, op):
    """
    TEST-HJP-08 / AC-HJP-08 / DES-0013-I
    Given the same HTTP error cases as TEST-GHA-08
    When the HTTP adapter calls the fake
    Then classification matches DES-0013-I
    """
    fake = HttpJobFake(token=TOKEN)
    fake.force_status = status
    fake.force_headers = headers
    adapter = _adapter(fake, tmp_path)
    with pytest.raises(JobError) as exc:
        if op == "start":
            adapter.start(_spec(f"err-{status}"))
        else:
            adapter.poll(JobHandle(adapter="http_job", job_id="j1", idempotency_key="e"))
    assert exc.value.retryable is retryable
    assert exc.value.code == code
    assert TOKEN not in exc.value.message


def test_hjp_10_tests_use_given_when_then_narrative():
    """
    TEST-HJP-10 / AC-PRV-03
    Given DES-0013 HTTP test modules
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
