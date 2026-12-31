"""Behavior: DES-0013 GitHub Actions and HTTP providers (AC-PRV-03)."""

from __future__ import annotations

from src.ports.external_job import JobSpec, JobState, LogMode
from tests.adapters.fakes.github_actions import GitHubActionsFake
from tests.adapters.fakes.http_job import HttpJobFake

TOKEN_GHA = "gha-test-token"
TOKEN_HTTP = "http-test-token"


def test_behavior_gha_idempotent_dispatch(tmp_path):
    """
    Given a recorded GitHub fake and a JobSpec with owner/repo/workflow/ref
    When start is called twice with the same idempotency key
    Then one dispatch is recorded and both calls return the same run id
    """
    from adapters.external_jobs.github_actions import GitHubActionsExternalJobs

    fake = GitHubActionsFake(token=TOKEN_GHA)
    adapter = GitHubActionsExternalJobs(
        secret_lookup=lambda ref: TOKEN_GHA if ref == "gha_token" else None,
        api_base="https://github.test",
        artifact_dir=tmp_path,
        transport=fake,
        lookup_sleep=lambda _s: None,
    )
    spec = JobSpec(
        kind="github_actions",
        inputs={
            "owner": "acme",
            "repo": "widgets",
            "workflow": "build.yml",
            "ref": "main",
        },
        secret_refs=["gha_token"],
        idempotency_key="beh-gha",
    )
    first = adapter.start(spec)
    second = adapter.start(spec)
    assert fake.dispatch_count == 1
    assert first.job_id == second.job_id
    status = adapter.poll(first)
    assert status.state in {JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED}


def test_behavior_http_logs_full_artifact(tmp_path):
    """
    Given a recorded HTTP job fake
    When fetch_logs is called with full
    Then the adapter stores logs under artifact_dir and returns a file URI
    """
    from adapters.external_jobs.http_job import HttpJobExternalJobs

    fake = HttpJobFake(token=TOKEN_HTTP)
    adapter = HttpJobExternalJobs(
        secret_lookup=lambda ref: TOKEN_HTTP if ref == "http_token" else None,
        start_url="https://jobs.test/jobs",
        poll_url="https://jobs.test/jobs/{job_id}",
        logs_url="https://jobs.test/jobs/{job_id}/logs",
        cancel_url="https://jobs.test/jobs/{job_id}/cancel",
        artifact_dir=tmp_path,
        transport=fake,
        secret_ref="http_token",
    )
    spec = JobSpec(
        kind="http_job",
        secret_refs=["http_token"],
        idempotency_key="beh-http",
    )
    handle = adapter.start(spec)
    logs = adapter.fetch_logs(handle, LogMode.full())
    assert logs.lines == []
    assert logs.artifact is not None
    assert logs.artifact.uri.startswith("file://")
