"""Behavior: DES-0011 external jobs at a station (TEST-EXJ-03/04/08/13/14/15/16).

Ordinary pytest with Given/When/Then narratives — not Cucumber.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters.local.fake_external_jobs import FakeExternalJobs, FakeJobScript
from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.external_job import run_external_job_station
from src.policies.redaction import Redactor
from src.ports.external_job import JobError, JobSpec, JobState

BEHAVIOR = Path(__file__).resolve().parent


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
        traveler_id="trv_exj_b",
        workflow_id="starter_factory",
        sdd_id="DES-0011",
        status=TravelerStatus.ACCEPTED,
        max_rework=3,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def _station(fake, spec, traveler=None, **kwargs):
    traveler = traveler or _traveler()
    clock = FakeClock()
    sleeper = AdvancingSleeper(clock)
    traveler, outcome = run_external_job_station(
        traveler,
        fake,
        spec,
        station=kwargs.pop("station", "external_job"),
        clock=clock,
        sleeper=sleeper,
        redactor=kwargs.pop("redactor", Redactor()),
        **kwargs,
    )
    return traveler, outcome, sleeper


def _decisions(traveler: DigitalTraveler) -> list[str]:
    return [e.decision.value for e in traveler.routing_history]


# --- TEST-EXJ-03 ---------------------------------------------------------


def test_exj_03_given_succeeded_job_when_station_runs_then_pass():
    """
    TEST-EXJ-03 / AC-EXJ-03 / DES-0011-F
    Given a fake job scripted to succeeded
    When a station runs it
    Then outcome is success → PASS
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.QUEUED, JobState.RUNNING, JobState.SUCCEEDED]
        )
    )
    traveler, outcome, _ = _station(
        fake,
        JobSpec(kind="build", deadline_s=60, queue_timeout_s=60, run_timeout_s=60),
    )
    assert outcome.outcome == "success"
    assert outcome.state == JobState.SUCCEEDED
    assert RoutingDecision.PASS.value in _decisions(traveler)
    assert traveler.rework_count == 0
    assert traveler.status != TravelerStatus.ESCALATED


def test_exj_03_given_failed_job_when_station_runs_then_fail_and_rework():
    """
    TEST-EXJ-03 / AC-EXJ-03 / DES-0011-F
    Given a fake job scripted to failed
    When a station runs it
    Then outcome is failure → FAIL and rework policy applies
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.FAILED], logs=["boom"])
    )
    traveler, outcome, _ = _station(
        fake,
        JobSpec(kind="build", deadline_s=60, queue_timeout_s=60, run_timeout_s=60),
    )
    assert outcome.outcome == "failure"
    assert outcome.state == JobState.FAILED
    assert traveler.rework_count == 1
    assert traveler.status == TravelerStatus.REWORK
    assert RoutingDecision.FAIL.value in _decisions(traveler)
    assert RoutingDecision.REWORK.value in _decisions(traveler)
    assert traveler.last_defect is not None
    assert "boom" in traveler.last_defect.details


# --- TEST-EXJ-04 ---------------------------------------------------------


def test_exj_04_given_cancelled_timed_out_error_unknown_when_run_then_escalate():
    """
    TEST-EXJ-04 / AC-EXJ-04 / DES-0011-F
    Given jobs ending cancelled / timed_out / non-retryable error / unknown state
    When run
    Then outcome is error → escalated and rework_count is unchanged
    """
    cases = []

    cancelled = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.CANCELLED])
    )
    cases.append(
        (
            cancelled,
            JobSpec(kind="c", deadline_s=30, queue_timeout_s=30, run_timeout_s=30),
        )
    )

    timed = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.RUNNING]))
    cases.append(
        (
            timed,
            JobSpec(kind="t", deadline_s=6, queue_timeout_s=6, run_timeout_s=6),
        )
    )

    errored = FakeExternalJobs(
        start_error=JobError("start_failed", "nope", retryable=False)
    )
    cases.append(
        (
            errored,
            JobSpec(kind="e", deadline_s=30, queue_timeout_s=30, run_timeout_s=30),
        )
    )

    unknown = FakeExternalJobs(default_script=FakeJobScript(timeline=["weird-provider"]))
    cases.append(
        (
            unknown,
            JobSpec(kind="u", deadline_s=30, queue_timeout_s=30, run_timeout_s=30),
        )
    )

    for fake, spec in cases:
        traveler, outcome, _ = _station(fake, spec)
        assert outcome.outcome == "error"
        assert traveler.rework_count == 0
        assert traveler.status == TravelerStatus.ESCALATED
        assert RoutingDecision.ESCALATE.value in _decisions(traveler)


# --- TEST-EXJ-08 (behavior) ---------------------------------------------


def test_exj_08_given_secret_in_logs_when_station_runs_then_secret_absent():
    """
    TEST-EXJ-08 / AC-EXJ-08
    Given a fake job scripted queued→running→failed with a secret in its logs
    When the station runs it with log mode tail
    Then the outcome is failure and no log line contains the secret
    """
    secret = "plain-secret-xyz"
    fake = FakeExternalJobs(
        default_script=FakeJobScript(
            timeline=[JobState.QUEUED, JobState.RUNNING, JobState.FAILED],
            logs=[f"using {secret}", "password=hunter2"],
            detail=f"exit {secret}",
        )
    )
    traveler, outcome, _ = _station(
        fake,
        JobSpec(
            kind="build",
            deadline_s=60,
            queue_timeout_s=60,
            run_timeout_s=60,
            log_mode=LogMode_tail(),
        ),
        redactor=Redactor([secret]),
        secrets={"TOKEN": secret},
    )
    assert outcome.outcome == "failure"
    assert outcome.logs is not None
    for line in outcome.logs.lines:
        assert secret not in line
        assert "hunter2" not in line
    assert traveler.last_defect is not None
    assert secret not in traveler.last_defect.details
    assert secret not in outcome.reason
    for event in traveler.routing_history:
        assert secret not in event.notes


def LogMode_tail():
    from src.ports.external_job import LogMode

    return LogMode.tail(50)


# --- TEST-EXJ-13 ---------------------------------------------------------


def test_exj_13_behavior_modules_carry_given_when_then():
    """
    TEST-EXJ-13 / AC-EXJ-13
    Given DES-0011 behavior modules
    When inspected
    Then each test carries Given/When/Then narrative
    """
    path = BEHAVIOR / "test_external_job.py"
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    missing = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            doc = ast.get_docstring(node) or ""
            lowered = doc.lower()
            if "given" not in lowered or "when" not in lowered or "then" not in lowered:
                missing.append(node.name)
    assert missing == [], f"DES-0011 behavior tests missing Given/When/Then: {missing}"
    lowered = text.lower()
    assert "given" in lowered and "when" in lowered and "then" in lowered


# --- TEST-EXJ-14 ---------------------------------------------------------


def test_exj_14_given_default_cancel_on_timeout_when_deadline_then_cancel_once():
    """
    TEST-EXJ-14 / AC-EXJ-14 / DES-0011-J
    Given a station with default cancel_on_timeout=true and a fake job stuck running
    When the deadline passes
    Then cancel is called exactly once, the fake job ends cancelled, and the
    outcome is error / timed_out → escalated
    """
    fake = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.RUNNING]))
    traveler, outcome, _ = _station(
        fake,
        JobSpec(
            kind="build",
            deadline_s=8,
            queue_timeout_s=8,
            run_timeout_s=8,
            cancel_on_timeout=True,
        ),
    )
    assert fake.cancel_calls == 1
    handle = outcome.handle
    assert handle is not None
    assert fake.job_state(handle) == JobState.CANCELLED.value
    assert outcome.outcome == "error"
    assert outcome.state == JobState.TIMED_OUT
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 0


# --- TEST-EXJ-15 ---------------------------------------------------------


def test_exj_15_given_cancel_on_timeout_false_when_deadline_then_job_left_running():
    """
    TEST-EXJ-15 / AC-EXJ-15 / DES-0011-J
    Given a station with cancel_on_timeout=false and a fake job stuck running
    When the deadline passes
    Then cancel is never called, the fake job is still running, the outcome is
    error / timed_out, and the traveler keeps an ArtifactRef(kind="external_job")
    for the handle
    """
    fake = FakeExternalJobs(default_script=FakeJobScript(timeline=[JobState.RUNNING]))
    traveler, outcome, _ = _station(
        fake,
        JobSpec(
            kind="build",
            deadline_s=8,
            queue_timeout_s=8,
            run_timeout_s=8,
            cancel_on_timeout=False,
        ),
    )
    assert fake.cancel_calls == 0
    handle = outcome.handle
    assert handle is not None
    assert fake.job_state(handle) == JobState.RUNNING.value
    assert outcome.outcome == "error"
    assert outcome.state == JobState.TIMED_OUT
    refs = [a for a in traveler.artifact_refs if a.kind == "external_job"]
    assert refs, "handle ArtifactRef must remain on the traveler"
    assert traveler.status == TravelerStatus.ESCALATED
    notes = " ".join(e.notes for e in traveler.routing_history)
    assert "cancel_on_timeout=false" in notes


# --- TEST-EXJ-16 ---------------------------------------------------------


def test_exj_16_given_start_only_when_start_accepted_then_success_without_poll():
    """
    TEST-EXJ-16 / AC-EXJ-16 / DES-0011-K
    Given a station in start_only mode
    When start is accepted
    Then the outcome is success (PASS), the handle ArtifactRef is on the traveler,
    and poll / fetch_logs were called zero times
    """
    fake = FakeExternalJobs(
        default_script=FakeJobScript(timeline=[JobState.RUNNING])
    )
    traveler, outcome, _ = _station(
        fake,
        JobSpec(
            kind="build",
            mode="start_only",
            deadline_s=60,
        ),
    )
    assert outcome.outcome == "success"
    assert fake.poll_calls == 0
    assert fake.fetch_logs_calls == 0
    assert outcome.poll_calls == 0
    refs = [a for a in traveler.artifact_refs if a.kind == "external_job"]
    assert refs
    assert RoutingDecision.PASS.value in _decisions(traveler)


def test_exj_16_given_start_only_when_start_rejected_then_error():
    """
    TEST-EXJ-16 / AC-EXJ-16 / DES-0011-K
    Given a station in start_only mode
    When start raises JobError
    Then the outcome is error
    """
    fake = FakeExternalJobs(
        start_error=JobError("auth", "denied", retryable=False)
    )
    traveler, outcome, _ = _station(
        fake,
        JobSpec(kind="build", mode="start_only"),
    )
    assert outcome.outcome == "error"
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 0
    assert fake.poll_calls == 0
