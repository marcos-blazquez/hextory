"""TEST-HRV-01 / 05 / 07 / 08 / 09 / 12 — HumanReviewPort unit coverage."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from adapters.local.fake_human_review import FakeHumanReview
from src.departments.human_review import run_human_review
from src.domain.station_kind import export_station_kind_catalog
from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.human_review import (
    HUMAN_REVIEW_PAYLOAD_KEY,
    apply_review_decision,
    default_review_idempotency_key,
    map_review_outcome,
)
from src.policies.redaction import REDACTED, Redactor
from src.ports.human_review import (
    HumanReviewPort,
    ReviewHandle,
    ReviewSpec,
    ReviewStatus,
)
from src.ports.metrics import InMemoryMetrics


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 30, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


def _traveler(**kwargs) -> DigitalTraveler:
    base = dict(
        traveler_id="trv_hrv",
        workflow_id="human_review_flow",
        sdd_id="DES-0012",
        status=TravelerStatus.ASSEMBLING,
        payload={"assembled": True},
        max_rework=3,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def test_hrv_01_port_and_value_types_exist():
    """
    TEST-HRV-01 / AC-HRV-01 / DES-0012-I
    Given src/ports/human_review.py
    When imported
    Then HumanReviewPort, ReviewSpec, ReviewHandle, ReviewStatus exist
    """
    assert HumanReviewPort is not None
    spec = ReviewSpec(
        instructions="review",
        deadline_s=86400,
        idempotency_key="k",
        traveler_id="trv",
        station="human_review",
        attempt=0,
    )
    handle = ReviewHandle(adapter="fake", review_id="rvw_1", idempotency_key="k")
    status = ReviewStatus(state="pending")
    assert spec.deadline_s == 86400
    assert handle.review_id == "rvw_1"
    assert status.state == "pending"


def test_hrv_05_given_deadline_passed_when_resume_then_cancel_timeout_escalate():
    """
    TEST-HRV-05 / AC-HRV-05 / DES-0012-J
    Given a pending review and a fake clock past deadline_at
    When resume runs
    Then cancel is called, state is timed_out, the traveler is escalated, and no real time passed
    """
    clock = FakeClock()
    fake = FakeHumanReview()
    traveler = _traveler()
    traveler = run_human_review(
        traveler,
        fake,
        node_id="human_review",
        config={"deadline_s": 10, "instructions": "please review"},
        clock=clock,
    )
    assert traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["state"] == "pending"
    clock.advance(11)
    traveler = run_human_review(
        traveler,
        fake,
        node_id="human_review",
        config={"deadline_s": 10, "instructions": "please review"},
        clock=clock,
    )
    assert fake.cancel_calls == 1
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 0
    notes = " ".join(e.notes for e in traveler.routing_history)
    assert "timed_out" in notes


def test_hrv_07_same_idempotency_key_and_decision_applied_once():
    """
    TEST-HRV-07 / AC-HRV-07 / DES-0012-M
    Given a requested review
    When request repeats with the same key and a decision is applied twice
    Then the handle is unchanged and rework_count increments at most once
    """
    fake = FakeHumanReview()
    key = default_review_idempotency_key("trv_hrv", "human_review", 0)
    spec = ReviewSpec(
        instructions="review",
        deadline_s=86400,
        idempotency_key=key,
        traveler_id="trv_hrv",
        station="human_review",
        attempt=0,
    )
    first = fake.request(spec)
    second = fake.request(spec)
    assert first.review_id == second.review_id
    assert fake.request_count == 1

    traveler = _traveler()
    fake.decide(first, "rework", comment="needs changes")
    status = fake.poll(first)
    traveler = apply_review_decision(traveler, status, node_id="human_review")
    count_after_first = traveler.rework_count
    traveler = apply_review_decision(traveler, status, node_id="human_review")
    assert traveler.rework_count == count_after_first
    assert count_after_first == 1


def test_hrv_08_assignee_and_role_copied_onto_spec():
    """
    TEST-HRV-08 / AC-HRV-08 / DES-0012-O / Q-SKC-9
    Given node config assignee=reviewer-1 and role=release_approver
    When the station requests
    Then ReviewSpec carries both; Given both empty Then request still succeeds
    """
    fake = FakeHumanReview()
    clock = FakeClock()
    traveler = run_human_review(
        _traveler(),
        fake,
        node_id="legal_review",
        config={"assignee": "reviewer-1", "role": "release_approver"},
        clock=clock,
    )
    spec = fake.last_spec
    assert spec is not None
    assert spec.assignee == "reviewer-1"
    assert spec.role == "release_approver"
    assert traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["state"] == "pending"

    fake2 = FakeHumanReview()
    run_human_review(
        _traveler(traveler_id="trv_hrv_empty"),
        fake2,
        node_id="human_review",
        config={"assignee": "", "role": ""},
        clock=clock,
    )
    assert fake2.last_spec is not None
    assert not fake2.last_spec.assignee
    assert not fake2.last_spec.role


def test_hrv_09_secrets_never_appear_in_comments_notes_or_catalog():
    """
    TEST-HRV-09 / AC-HRV-09 / DES-0012-N
    Given a secret seeded into instructions and the reviewer comment
    When the review completes
    Then the secret appears in no comment, routing note, error, catalog export, or metric label
    """
    secret = "s3cr3t-token-value"
    redactor = Redactor([secret])
    fake = FakeHumanReview()
    clock = FakeClock()
    metrics = InMemoryMetrics()
    traveler = run_human_review(
        _traveler(),
        fake,
        node_id="human_review",
        config={"instructions": f"use token {secret}"},
        clock=clock,
        redactor=redactor,
        metrics=metrics,
        workflow_id="human_review_flow",
    )
    handle = ReviewHandle.model_validate(traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"])
    fake.decide(handle, "approve", comment=f"ok {secret}")
    traveler = run_human_review(
        traveler,
        fake,
        node_id="human_review",
        config={"instructions": f"use token {secret}"},
        clock=clock,
        redactor=redactor,
        metrics=metrics,
        workflow_id="human_review_flow",
    )
    blob = traveler.model_dump_json()
    assert secret not in blob
    catalog = str(export_station_kind_catalog())
    assert secret not in catalog
    for _name, _value, labels in metrics.events:
        assert secret not in str(labels)
        assert "traveler_id" not in labels
    assert REDACTED in blob or secret not in blob


def test_hrv_12_metrics_use_only_workflow_id_and_status_labels():
    """
    TEST-HRV-12 / AC-HRV-12
    Given InMemoryMetrics
    When reviews pause, decide, and time out
    Then counters use only workflow_id and status labels
    """
    metrics = InMemoryMetrics()
    clock = FakeClock()
    fake = FakeHumanReview()
    traveler = run_human_review(
        _traveler(),
        fake,
        node_id="human_review",
        config={"deadline_s": 5},
        clock=clock,
        metrics=metrics,
        workflow_id="human_review_flow",
    )
    handle = ReviewHandle.model_validate(traveler.payload[HUMAN_REVIEW_PAYLOAD_KEY]["handle"])
    fake.decide(handle, "approve")
    run_human_review(
        traveler,
        fake,
        node_id="human_review",
        config={"deadline_s": 5},
        clock=clock,
        metrics=metrics,
        workflow_id="human_review_flow",
    )

    fake2 = FakeHumanReview()
    paused = run_human_review(
        _traveler(traveler_id="trv_hrv_to"),
        fake2,
        node_id="human_review",
        config={"deadline_s": 5},
        clock=clock,
        metrics=metrics,
        workflow_id="human_review_flow",
    )
    clock.advance(6)
    run_human_review(
        paused,
        fake2,
        node_id="human_review",
        config={"deadline_s": 5},
        clock=clock,
        metrics=metrics,
        workflow_id="human_review_flow",
    )

    allowed = {"workflow_id", "status"}
    assert metrics.events, "expected human-review metric facts"
    for _name, _value, labels in metrics.events:
        assert set(labels).issubset(allowed)
        assert "traveler_id" not in labels


def test_hrv_map_review_outcome_des_0012_j():
    pending = ReviewStatus(state="pending")
    decision, _notes = map_review_outcome(pending)
    assert decision is None
    approve, _ = map_review_outcome(ReviewStatus(state="decided", decision="approve"))
    assert approve.value == "pass"
    rework, _ = map_review_outcome(ReviewStatus(state="decided", decision="rework"))
    assert rework.value == "rework"
    reject, _ = map_review_outcome(ReviewStatus(state="decided", decision="reject"))
    assert reject.value == "escalate"
    timed, _ = map_review_outcome(ReviewStatus(state="timed_out"))
    assert timed.value == "escalate"
