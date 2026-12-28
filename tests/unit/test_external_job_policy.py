"""TEST-EXJ-05 / 06 / 08 / 10 / 11 / 17 — driver, timeouts, redaction, metrics, defaults."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from adapters.local.fake_external_jobs import FakeExternalJobs, FakeJobScript
from adapters.local.memory_checkpointer import MemoryCheckpointer
from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.external_job import (
    METRIC_EXTERNAL_JOB_DURATION,
    METRIC_EXTERNAL_JOBS_TOTAL,
    default_idempotency_key,
    map_job_outcome,
    resolve_job_config,
    run_external_job,
    run_external_job_station,
)
from src.policies.redaction import REDACTED, Redactor
from src.ports.external_job import (
    DEFAULT_DEADLINE_S,
    DEFAULT_LOG_TAIL_LINES,
    JobError,
    JobSpec,
    JobState,
    LogMode,
)
from src.ports.metrics import InMemoryMetrics, sanitize_labels


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


class AdvancingSleeper:
    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.waits: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.waits.append(float(seconds))
        self.clock.advance(seconds)


def _traveler(**kwargs) -> DigitalTraveler:
    base = dict(
        traveler_id="trv_exj",
        workflow_id="starter_factory",
        sdd_id="DES-0011",
        status=TravelerStatus.ACCEPTED,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def _run(fake: FakeExternalJobs, spec: JobSpec, **kwargs):
    clock = kwargs.pop("clock", None) or FakeClock()
    sleeper = kwargs.pop("sleeper", None) or AdvancingSleeper(clock)
    redactor = kwargs.pop("redactor", None) or Redactor()
    return run_external_job(
        fake,
        spec,
        clock=clock,
        sleeper=sleeper,
        redactor=redactor,
        poll_interval_s=kwargs.pop("poll_interval_s", 2.0),
        **kwargs,
    ), clock, sleeper


# --- TEST-EXJ-05 ---------------------------------------------------------


def test_exj_05_queue_run_and_deadline_timeouts_without_real_sleep():
    """
    TEST-EXJ-05 / AC-EXJ-05 / DES-0011-C
    Given a job stuck queued (then another stuck running, then a deadline breach)
    and a fake clock
    When the driver runs
    Then state is timed_out (error) for each, and the sleeper recorded waits
    without real time passing
    """
    wall_start = datetime.now(timezone.utc)

    queued = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.QUEUED]))
    outcome_q, _, sleeper_q = _run(
        queued,
        JobSpec(
            kind="q",
            idempotency_key="k-q",
            deadline_s=20,
            queue_timeout_s=10,
            run_timeout_s=20,
        ),
    )
    assert outcome_q.outcome == "error"
    assert outcome_q.state == JobState.TIMED_OUT
    assert sleeper_q.waits
    assert queued.cancel_calls == 1

    running = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.RUNNING]))
    outcome_r, _, sleeper_r = _run(
        running,
        JobSpec(
            kind="r",
            idempotency_key="k-r",
            deadline_s=20,
            queue_timeout_s=20,
            run_timeout_s=10,
        ),
    )
    assert outcome_r.outcome == "error"
    assert outcome_r.state == JobState.TIMED_OUT
    assert sleeper_r.waits
    assert running.cancel_calls == 1

    deadline = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.RUNNING]))
    outcome_d, _, sleeper_d = _run(
        deadline,
        JobSpec(
            kind="d",
            idempotency_key="k-d",
            deadline_s=8,
            queue_timeout_s=8,
            run_timeout_s=8,
        ),
    )
    assert outcome_d.outcome == "error"
    assert outcome_d.state == JobState.TIMED_OUT
    assert sleeper_d.waits

    wall = (datetime.now(timezone.utc) - wall_start).total_seconds()
    assert wall < 2.0


# --- TEST-EXJ-06 ---------------------------------------------------------


def test_exj_06_same_idempotency_key_returns_same_handle_and_resume_repolls():
    """
    TEST-EXJ-06 / AC-EXJ-06 / DES-0011-E / DES-0011-H
    Given a started job
    When start is called again with the same key, and when a run resumes from a
    checkpointed traveler
    Then the same handle is returned and the fake reports one underlying job
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED]
        )
    )
    spec = JobSpec(kind="build", idempotency_key="same-key", traveler_id="trv_exj", station="job")
    first = fake.start(spec)
    second = fake.start(spec)
    assert first == second
    assert fake.underlying_job_count == 1

    station_fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED]
        )
    )
    traveler = _traveler()
    clock = FakeClock()
    sleeper = AdvancingSleeper(clock)
    traveler, outcome = run_external_job_station(
        traveler,
        station_fake,
        JobSpec(kind="build", deadline_s=30, queue_timeout_s=30, run_timeout_s=30),
        station="job",
        clock=clock,
        sleeper=sleeper,
        redactor=Redactor(),
    )
    assert outcome.handle is not None
    assert any(a.kind == "external_job" for a in traveler.artifact_refs)
    starts_after_first_run = station_fake.start_calls

    store = MemoryCheckpointer()
    store.save(traveler.traveler_id, traveler)
    resumed = store.load(traveler.traveler_id)
    assert resumed is not None

    clock2 = FakeClock()
    resumed, outcome2 = run_external_job_station(
        resumed,
        station_fake,
        JobSpec(kind="build", deadline_s=30, queue_timeout_s=30, run_timeout_s=30),
        station="job",
        clock=clock2,
        sleeper=AdvancingSleeper(clock2),
        redactor=Redactor(),
    )
    assert outcome2.handle == outcome.handle
    assert station_fake.underlying_job_count == 1
    # Resume re-polls the persisted handle instead of launching another job.
    assert station_fake.start_calls == starts_after_first_run


def test_exj_06_default_idempotency_key_is_sha256_of_traveler_station_attempt():
    key = default_idempotency_key("trv_exj", "job", 0)
    assert key == default_idempotency_key("trv_exj", "job", 0)
    assert key != default_idempotency_key("trv_exj", "job", 1)
    assert len(key) == 64


# --- TEST-EXJ-08 ---------------------------------------------------------


def test_exj_08_seeded_secrets_and_patterns_never_leave_the_boundary():
    """
    TEST-EXJ-08 / AC-EXJ-08 / DES-0011-D
    Given a secret seeded into logs, error messages, and status detail
    (plain, URL-encoded, base64) plus a bearer token pattern
    When the job runs and fails
    Then none appear in JobLogs, StationOutcome.reason, routing notes, or metric labels
    """
    secret = "s3cr3t-value"
    encoded = quote(secret, safe="")
    b64 = base64.b64encode(secret.encode("utf-8")).decode("ascii")
    bearer = "Bearer tok_live_abc123"
    fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.FAILED],
            logs=[
                f"auth {secret}",
                f"url {encoded}",
                f"b64 {b64}",
                bearer,
                "password=hunter2",
            ],
            detail=f"failed with {secret} and {bearer}",
        ),
        secret_values={"API_TOKEN": secret},
    )
    metrics = InMemoryMetrics()
    traveler = _traveler()
    clock = FakeClock()
    traveler, outcome = run_external_job_station(
        traveler,
        fake,
        JobSpec(
            kind="build",
            deadline_s=30,
            queue_timeout_s=30,
            run_timeout_s=30,
            secret_refs=["API_TOKEN"],
        ),
        station="job",
        clock=clock,
        sleeper=AdvancingSleeper(clock),
        redactor=Redactor([secret]),
        metrics=metrics,
        secrets={"API_TOKEN": secret},
    )
    blobs = [
        outcome.reason,
        outcome.routing_note,
        " ".join(outcome.logs.lines if outcome.logs else []),
        traveler.last_defect.details if traveler.last_defect else "",
        " ".join(e.notes for e in traveler.routing_history),
    ]
    for blob in blobs:
        assert secret not in blob
        assert encoded not in blob
        assert b64 not in blob
        assert "tok_live_abc123" not in blob
        assert "hunter2" not in blob
    for _name, _value, labels in metrics.events:
        joined = " ".join(f"{k}={v}" for k, v in labels.items())
        assert secret not in joined
        assert "tok_live_abc123" not in joined
        assert set(labels) <= {"workflow_id", "status"}
    assert REDACTED in (outcome.logs.lines[0] if outcome.logs and outcome.logs.lines else REDACTED)


def test_exj_08_redactor_masks_builtin_private_key_block():
    redactor = Redactor()
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "abc\n"
        "-----END RSA PRIVATE KEY-----"
    )
    assert "abc" not in redactor.redact(pem)
    assert REDACTED in redactor.redact(pem)


# --- TEST-EXJ-10 ---------------------------------------------------------


def test_exj_10_retryable_poll_error_retried_then_success():
    """
    TEST-EXJ-10 / AC-EXJ-10
    Given poll raising a retryable error twice then succeeding
    When the driver runs
    Then the outcome is success
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.SUCCEEDED]),
        poll_errors=[
            JobError("transport", "temporary", retryable=True),
            JobError("transport", "temporary", retryable=True),
            None,
        ],
    )
    outcome, _, sleeper = _run(
        fake,
        JobSpec(kind="build", idempotency_key="k-retry", deadline_s=60),
    )
    assert outcome.outcome == "success"
    assert outcome.state == JobState.SUCCEEDED
    assert len(sleeper.waits) >= 2


def test_exj_10_retryable_poll_error_exhausted_deadline_is_error():
    """
    TEST-EXJ-10 / AC-EXJ-10
    Given poll raising a retryable error past the deadline
    When the driver runs
    Then the outcome is error
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.RUNNING]),
        poll_errors=[JobError("transport", "down", retryable=True)] * 50,
    )
    outcome, _, sleeper = _run(
        fake,
        JobSpec(kind="build", idempotency_key="k-exhaust", deadline_s=6),
        poll_interval_s=2.0,
    )
    assert outcome.outcome == "error"
    assert sleeper.waits


def test_exj_10_non_retryable_poll_error_is_immediate_error():
    fake = FakeExternalJobs(
        poll_errors=[JobError("auth", "denied", retryable=False)],
    )
    outcome, _, sleeper = _run(
        fake,
        JobSpec(kind="build", idempotency_key="k-auth", deadline_s=60),
    )
    assert outcome.outcome == "error"
    assert sleeper.waits == []


# --- TEST-EXJ-11 ---------------------------------------------------------


def test_exj_11_metrics_use_only_workflow_id_and_status_labels():
    """
    TEST-EXJ-11 / AC-EXJ-11
    Given InMemoryMetrics
    When jobs finish in each state
    Then hextory_external_jobs_total{status} and duration are recorded with only
    allowed labels
    """
    metrics = InMemoryMetrics()
    cases = [
        (JobState.SUCCEEDED, "success"),
        (JobState.FAILED, "failure"),
        (JobState.CANCELLED, "error"),
    ]
    for state, _expected in cases:
        fake = FakeExternalJobs(default_script=FakeJobScript(timeline=[state]))
        clock = FakeClock()
        run_external_job(
            fake,
            JobSpec(
                kind="build",
                idempotency_key=f"k-{state.value}",
                workflow_id="starter_factory",
                deadline_s=30,
            ),
            clock=clock,
            sleeper=AdvancingSleeper(clock),
            redactor=Redactor(),
            metrics=metrics,
        )

    names = {event[0] for event in metrics.events}
    assert METRIC_EXTERNAL_JOBS_TOTAL in names
    assert METRIC_EXTERNAL_JOB_DURATION in names
    for _name, _value, labels in metrics.events:
        assert set(labels) <= {"workflow_id", "status"}
        assert "job_id" not in labels
        assert labels.get("workflow_id") == "starter_factory"
        assert labels.get("status") in {s.value for s in JobState}
    dirty = sanitize_labels(
        {
            "workflow_id": "starter_factory",
            "status": "succeeded",
            "job_id": "job-1",
            "traveler_id": "trv",
        }
    )
    assert dirty == {"workflow_id": "starter_factory", "status": "succeeded"}


# --- TEST-EXJ-17 ---------------------------------------------------------


def test_exj_17_defaults_deadline_and_shared_tail_n():
    """
    TEST-EXJ-17 / AC-EXJ-17
    Given a station with no timeout/tail settings
    When config is resolved and a job fails
    Then deadline_s=1800, log_tail_lines=200, and the traveler failure tail has
    ≤ 200 masked lines — the same N fetch_logs tail used
    """
    cfg = resolve_job_config(JobSpec(kind="build"))
    assert cfg.deadline_s == DEFAULT_DEADLINE_S == 1800
    assert cfg.log_tail_lines == DEFAULT_LOG_TAIL_LINES == 200
    assert cfg.cancel_on_timeout is True
    assert cfg.mode == "await"

    lines = [f"log-{i} token=leak-{i}" for i in range(350)]
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.FAILED], logs=lines)
    )
    traveler = _traveler()
    clock = FakeClock()
    traveler, outcome = run_external_job_station(
        traveler,
        fake,
        JobSpec(kind="build"),
        station="job",
        clock=clock,
        sleeper=AdvancingSleeper(clock),
        redactor=Redactor(),
    )
    assert outcome.outcome == "failure"
    assert outcome.logs is not None
    assert len(outcome.logs.lines) <= 200
    assert traveler.last_defect is not None
    tail = [ln for ln in traveler.last_defect.details.splitlines() if ln]
    assert len(tail) <= 200
    assert len(tail) == len(outcome.logs.lines)
    assert all("token=***" in ln or "token=" not in ln for ln in tail)


def test_exj_outcome_mapping_table():
    assert map_job_outcome(JobState.SUCCEEDED) == "success"
    assert map_job_outcome(JobState.FAILED) == "failure"
    assert map_job_outcome(JobState.CANCELLED) == "error"
    assert map_job_outcome(JobState.TIMED_OUT) == "error"
    assert map_job_outcome("not-a-state") == "error"
    assert map_job_outcome(JobState.SUCCEEDED, JobError("unknown")) == "error"
