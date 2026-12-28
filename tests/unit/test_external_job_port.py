"""TEST-EXJ-01 / 02 / 07 / 09 — ExternalJobPort types, state machine, logs, cancel."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from adapters.local.fake_external_jobs import FakeExternalJobs, FakeJobScript
from src.ports.clock import Sleeper, SystemSleeper
from src.ports.external_job import (
    TERMINAL_STATES,
    ExternalJobPort,
    JobError,
    JobHandle,
    JobSpec,
    JobState,
    LogMode,
    apply_transition,
    is_terminal,
    transition_allowed,
)

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
PORT_FILE = SRC / "ports" / "external_job.py"

FORBIDDEN_IMPORT_ROOTS = {
    "adapters",
    "httpx",
    "requests",
    "aiohttp",
    "urllib3",
    "boto3",
    "botocore",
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


def _spec(**kwargs) -> JobSpec:
    base = dict(kind="build", idempotency_key="k-port", traveler_id="trv", station="job")
    base.update(kwargs)
    return JobSpec(**base)


# --- TEST-EXJ-01 ---------------------------------------------------------


def test_exj_01_port_exists_with_four_operations():
    """
    TEST-EXJ-01 / AC-EXJ-01 / DES-0011-A
    Given src/ports/external_job.py
    When the port protocol is inspected
    Then start, poll, fetch_logs, and cancel exist and Sleeper is injectable
    """
    # Given / When
    assert PORT_FILE.is_file()
    impl: ExternalJobPort = FakeExternalJobs()
    # Then
    for name in ("start", "poll", "fetch_logs", "cancel"):
        assert callable(getattr(impl, name))
    sleeper: Sleeper = SystemSleeper()
    assert callable(sleeper.sleep)


def test_exj_01_src_has_no_provider_or_http_client_imports():
    """
    TEST-EXJ-01 / AC-EXJ-01 (+ TEST-0010 family)
    Given all Python modules under src/
    When imports are scanned
    Then no provider SDK, HTTP client, or adapters package is imported
    """
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        for mod in _imported_modules(path):
            root = mod.split(".", 1)[0]
            if root in FORBIDDEN_IMPORT_ROOTS or mod == "urllib.request":
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
            if mod == "adapters" or mod.startswith("adapters."):
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == [], "src purity violated:\n" + "\n".join(offenders)


# --- TEST-EXJ-02 ---------------------------------------------------------


@pytest.mark.parametrize(
    "current,nxt,allowed",
    [
        (JobState.QUEUED, JobState.RUNNING, True),
        (JobState.QUEUED, JobState.CANCELLED, True),
        (JobState.QUEUED, JobState.TIMED_OUT, True),
        (JobState.RUNNING, JobState.SUCCEEDED, True),
        (JobState.RUNNING, JobState.FAILED, True),
        (JobState.RUNNING, JobState.CANCELLED, True),
        (JobState.RUNNING, JobState.TIMED_OUT, True),
        (JobState.SUCCEEDED, JobState.FAILED, False),
        (JobState.FAILED, JobState.RUNNING, False),
        (JobState.CANCELLED, JobState.QUEUED, False),
        (JobState.TIMED_OUT, JobState.SUCCEEDED, False),
        (JobState.RUNNING, JobState.QUEUED, False),
    ],
)
def test_exj_02_only_allowed_transitions(current, nxt, allowed):
    """
    TEST-EXJ-02 / AC-EXJ-02 / DES-0011-B
    Given each JobState
    When transitions are applied
    Then only §3.2 transitions are allowed and terminal states are absorbing
    """
    assert transition_allowed(current, nxt) is allowed
    if allowed:
        assert apply_transition(current, nxt) == nxt
    elif is_terminal(current):
        assert apply_transition(current, nxt) == current
    else:
        with pytest.raises(ValueError):
            apply_transition(current, nxt)


def test_exj_02_terminal_states_are_absorbing():
    """
    TEST-EXJ-02 / AC-EXJ-02
    Given a terminal job state
    When any further transition is requested
    Then the state stays the same
    """
    for state in TERMINAL_STATES:
        assert is_terminal(state)
        for nxt in JobState:
            assert apply_transition(state, nxt) == state


def test_exj_02_poll_on_terminal_handle_returns_same_state():
    """
    TEST-EXJ-02 / AC-EXJ-02
    Given a fake job that has succeeded
    When poll is called again
    Then the terminal state is unchanged
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.SUCCEEDED]),
    )
    handle = fake.start(_spec())
    first = fake.poll(handle)
    second = fake.poll(handle)
    assert first.state == JobState.SUCCEEDED
    assert second.state == JobState.SUCCEEDED


# --- TEST-EXJ-07 ---------------------------------------------------------


def test_exj_07_fetch_logs_none_tail_cap_and_full():
    """
    TEST-EXJ-07 / AC-EXJ-07 / DES-0011-G
    Given a 1,000-line log
    When fetch_logs is called with none / tail(10) / tail(10_000) / full
    Then empty / 10 lines / capped lines + truncated / ArtifactRef only
    """
    lines = [f"line-{i}" for i in range(1000)]
    fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.SUCCEEDED],
            logs=lines,
        )
    )
    handle = fake.start(_spec(idempotency_key="k-logs"))

    none = fake.fetch_logs(handle, LogMode.none())
    assert none.lines == []
    assert none.artifact is None

    tail10 = fake.fetch_logs(handle, LogMode.tail(10))
    assert len(tail10.lines) == 10
    assert tail10.lines == lines[-10:]
    assert tail10.truncated is True

    capped = fake.fetch_logs(handle, LogMode.tail(10_000))
    assert len(capped.lines) <= 2000
    assert capped.truncated is True

    full = fake.fetch_logs(handle, LogMode.full())
    assert full.lines == []
    assert full.artifact is not None
    assert full.artifact.uri
    assert full.artifact.digest


# --- TEST-EXJ-09 ---------------------------------------------------------


def test_exj_09_cancel_is_idempotent_and_terminal_unchanged():
    """
    TEST-EXJ-09 / AC-EXJ-09
    Given a running job
    When cancel is called twice, and on a terminal job
    Then results are consistent and terminal status is unchanged
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.RUNNING]),
    )
    handle = fake.start(_spec(idempotency_key="k-cancel"))
    first = fake.cancel(handle)
    second = fake.cancel(handle)
    assert first.state == JobState.CANCELLED
    assert second.state == JobState.CANCELLED

    done = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.SUCCEEDED]),
    )
    done_handle = done.start(_spec(idempotency_key="k-done"))
    assert done.poll(done_handle).state == JobState.SUCCEEDED
    after = done.cancel(done_handle)
    assert after.state == JobState.SUCCEEDED
    assert done.poll(done_handle).state == JobState.SUCCEEDED


def test_exj_09_unknown_handle_raises_not_found():
    fake = FakeExternalJobs()
    missing = JobHandle(adapter="fake", job_id="missing", idempotency_key="nope")
    with pytest.raises(JobError) as exc:
        fake.poll(missing)
    assert exc.value.code == "not_found"
