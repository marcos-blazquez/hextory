"""TEST-EXJ-12 — ExternalJobPort contract suite (DES-0011 §4.1).

Parametrized over adapters. ``FakeExternalJobs`` is the first subject; future
provider adapters add a factory to ``ADAPTERS`` and must pass every case.
"""

from __future__ import annotations

from typing import Callable

import pytest

from adapters.local.fake_external_jobs import FakeExternalJobs, FakeJobScript
from src.ports.external_job import (
    ExternalJobPort,
    JobError,
    JobHandle,
    JobSpec,
    JobState,
    LogMode,
)
from tests.adapters.fakes.github_actions import GitHubActionsFake
from tests.adapters.fakes.http_job import HttpJobFake

AdapterFactory = Callable[[], ExternalJobPort]


def _fake() -> FakeExternalJobs:
    return FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED],
            logs=[f"line-{i}" for i in range(20)],
        )
    )


def _github_actions() -> ExternalJobPort:
    from adapters.external_jobs.github_actions import GitHubActionsExternalJobs

    fake = GitHubActionsFake(token="gha-test-token")
    return GitHubActionsExternalJobs(
        secret_lookup=lambda ref: "gha-test-token" if ref == "gha_token" else None,
        api_base="https://github.test",
        artifact_dir="/tmp/hextory-gha-contract",
        transport=fake,
        lookup_sleep=lambda _s: None,
        owner="acme",
        repo="widgets",
        workflow="build.yml",
        ref="main",
        default_secret_refs=["gha_token"],
    )


def _http_job() -> ExternalJobPort:
    from adapters.external_jobs.http_job import HttpJobExternalJobs

    fake = HttpJobFake(token="http-test-token")
    return HttpJobExternalJobs(
        secret_lookup=lambda ref: "http-test-token" if ref == "http_token" else None,
        start_url="https://jobs.test/jobs",
        poll_url="https://jobs.test/jobs/{job_id}",
        logs_url="https://jobs.test/jobs/{job_id}/logs",
        cancel_url="https://jobs.test/jobs/{job_id}/cancel",
        artifact_dir="/tmp/hextory-http-contract",
        transport=fake,
        secret_ref="http_token",
        default_secret_refs=["http_token"],
    )


# Future adapters append here. Each factory must return a fresh port.
ADAPTERS: list[tuple[str, AdapterFactory]] = [
    ("fake", _fake),
    ("github_actions", _github_actions),
    ("http_job", _http_job),
]


@pytest.fixture(params=[name for name, _ in ADAPTERS])
def adapter(request) -> ExternalJobPort:
    factories = dict(ADAPTERS)
    return factories[request.param]()


def _spec(key: str = "contract-key") -> JobSpec:
    return JobSpec(kind="build", idempotency_key=key, traveler_id="trv", station="job")


def test_exj_12_start_returns_handle_and_is_idempotent(adapter: ExternalJobPort):
    """
    TEST-EXJ-12 / AC-EXJ-12 / DES-0011 §4.1 start
    Given an ExternalJobPort adapter
    When start is called twice with the same idempotency key
    Then the same handle is returned
    """
    spec = _spec("idem-1")
    first = adapter.start(spec)
    second = adapter.start(spec)
    assert first.job_id == second.job_id
    assert first.idempotency_key == second.idempotency_key
    assert first.adapter == second.adapter


def test_exj_12_poll_unknown_handle_raises_not_found(adapter: ExternalJobPort):
    """
    TEST-EXJ-12 / AC-EXJ-12 / DES-0011 §4.1 poll
    Given an unknown handle
    When poll is called
    Then JobError(not_found) is raised
    """
    missing = JobHandle(adapter="none", job_id="missing", idempotency_key="x")
    with pytest.raises(JobError) as exc:
        adapter.poll(missing)
    assert exc.value.code == "not_found"


def test_exj_12_poll_reaches_terminal_and_is_absorbing(adapter: ExternalJobPort):
    """
    TEST-EXJ-12 / AC-EXJ-12 / DES-0011 §4.1 poll
    Given a started job
    When poll is called until a terminal state, then again
    Then the terminal state is absorbing
    """
    handle = adapter.start(_spec("poll-1"))
    status = adapter.poll(handle)
    for _ in range(16):
        if status.state in {
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }:
            break
        status = adapter.poll(handle)
    assert status.state in {
        JobState.SUCCEEDED,
        JobState.FAILED,
        JobState.CANCELLED,
        JobState.TIMED_OUT,
        "succeeded",
        "failed",
        "cancelled",
        "timed_out",
    }
    again = adapter.poll(handle)
    assert again.state == status.state


def test_exj_12_fetch_logs_modes(adapter: ExternalJobPort):
    """
    TEST-EXJ-12 / AC-EXJ-12 / DES-0011 §4.1 fetch_logs
    Given a started job
    When fetch_logs is called with none / tail / full
    Then none is empty, tail is bounded, and full returns an ArtifactRef only
    """
    handle = adapter.start(_spec("logs-1"))
    none = adapter.fetch_logs(handle, LogMode.none())
    assert none.lines == []

    tail = adapter.fetch_logs(handle, LogMode.tail(5))
    assert len(tail.lines) <= 5

    full = adapter.fetch_logs(handle, LogMode.full())
    assert full.lines == []
    assert full.artifact is not None


def test_exj_12_cancel_idempotent_and_terminal_unchanged(adapter: ExternalJobPort):
    """
    TEST-EXJ-12 / AC-EXJ-12 / DES-0011 §4.1 cancel
    Given a running job
    When cancel is called twice
    Then the second call is consistent; cancel on a terminal job keeps that state
    """
    handle = adapter.start(_spec("cancel-1"))
    first = adapter.cancel(handle)
    second = adapter.cancel(handle)
    assert first.state == second.state

    finished = adapter.start(_spec("cancel-2"))
    status = adapter.poll(finished)
    for _ in range(16):
        if str(getattr(status.state, "value", status.state)) in {
            "succeeded",
            "failed",
            "cancelled",
            "timed_out",
        }:
            break
        status = adapter.poll(finished)
    terminal = status.state
    after = adapter.cancel(finished)
    assert after.state == terminal
