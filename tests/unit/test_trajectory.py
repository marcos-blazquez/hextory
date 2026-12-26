"""Unit / snapshot-style tests for the read-only run trajectory projection."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.trajectory import (
    REDACTED,
    build_trajectory,
    format_trajectory_text,
    trajectory_json,
)
from src.domain.traveler import (
    ArtifactRef,
    AuditEvent,
    CriteriaResult,
    DigitalTraveler,
    QualityReport,
)
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.policies.gate import PolicyGatekeeper
from src.ports.eval import artifact_ref_for_eval, EvalResult
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader

T0 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


def _gw(*, eval_port=None) -> RequestGateway:
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002", eval_port=eval_port)
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=registry,
    )


def _kinds(trajectory) -> list[str]:
    return [event.kind for event in trajectory.events]


def _decisions(trajectory) -> list[str]:
    return [
        event.decision or ""
        for event in trajectory.events
        if event.kind == "route"
    ]


def test_happy_pass_path_without_eval_score():
    result = _gw().run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS", "product": "bolt"},
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    assert not any(a.kind == "eval_score" for a in traveler.artifact_refs)

    trajectory = build_trajectory(traveler)
    assert trajectory.traveler_id == traveler.traveler_id
    assert trajectory.status == "shipped"
    assert "eval_score" not in _kinds(trajectory)
    assert "route" in _kinds(trajectory)
    assert "quality" in _kinds(trajectory)
    assert "artifact" in _kinds(trajectory)
    assert any(e.kind == "quality" and e.decision == "PASS" for e in trajectory.events)
    assert any(
        e.kind == "artifact" and e.details.get("kind") == "ship_manifest"
        for e in trajectory.events
    )
    assert [e.seq for e in trajectory.events] == list(range(1, len(trajectory.events) + 1))

    text = format_trajectory_text(trajectory)
    dumped = trajectory_json(trajectory)
    assert "status=shipped" in text
    assert "quality" in text
    assert json.loads(dumped)["status"] == "shipped"
    # Snapshot-style: repeated projection is byte-identical.
    assert trajectory_json(build_trajectory(traveler)) == dumped
    assert format_trajectory_text(build_trajectory(traveler)) == text


def test_happy_pass_path_with_eval_score():
    result = _gw(eval_port=DeterministicEval(default_scorers())).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={
            "product": "eval-pass",
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": True},
            ],
        },
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    eval_refs = [a for a in traveler.artifact_refs if a.kind == "eval_score"]
    assert eval_refs

    trajectory = build_trajectory(traveler)
    eval_events = [e for e in trajectory.events if e.kind == "eval_score"]
    assert len(eval_events) == len(eval_refs)
    for event in eval_events:
        assert event.station == "quality"
        assert "score" in event.details
        assert "threshold" in event.details
        assert "passed" in event.details
        assert event.details.get("kind") == "eval_score"
        assert event.details.get("uri")
    text = format_trajectory_text(trajectory)
    dumped = trajectory_json(trajectory)
    assert "eval_score" in text
    assert "score=" in text
    assert '"kind": "eval_score"' in dumped
    assert trajectory_json(build_trajectory(traveler)) == dumped


def test_rework_loop_fail_then_pass():
    result = _gw().run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"fail_until_rework": 1, "product": "bolt"},
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    assert traveler.rework_count == 1

    trajectory = build_trajectory(traveler)
    route_decisions = _decisions(trajectory)
    assert "fail" in route_decisions
    assert "rework" in route_decisions
    assert "pass" in route_decisions
    quality_results = [e.decision for e in trajectory.events if e.kind == "quality"]
    assert quality_results[0] == "FAIL"
    assert quality_results[-1] == "PASS"
    fail_event = next(e for e in trajectory.events if e.kind == "quality" and e.decision == "FAIL")
    assert fail_event.details.get("defect")
    assert fail_event.details["defect"]["code"] == "QUALITY_FAIL"
    text = format_trajectory_text(trajectory)
    assert "FAIL" in text
    assert "rework" in text
    assert trajectory.status == "shipped"


def test_escalation_path_rework_exhausted():
    result = _gw().run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL", "product": "nail"},
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 3

    trajectory = build_trajectory(traveler)
    assert trajectory.status == "escalated"
    route_decisions = _decisions(trajectory)
    assert route_decisions.count("fail") == 3
    assert "escalate" in route_decisions
    assert "ship" not in route_decisions
    quality_fails = [e for e in trajectory.events if e.kind == "quality" and e.decision == "FAIL"]
    assert len(quality_fails) == 3
    assert all(e.details.get("defect") for e in quality_fails)
    text = format_trajectory_text(trajectory)
    assert "status=escalated" in text
    assert "escalate" in text


def test_deterministic_ordering_by_seq():
    traveler = DigitalTraveler(
        traveler_id="trv_order",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
        created_at=T0,
        updated_at=T0 + timedelta(seconds=5),
    )
    # Append routing out of chronological insertion vs later quality/audit so
    # the projector must sort, not trust input list order alone.
    traveler.append_routing(
        node_id="gateway",
        decision=RoutingDecision.ACCEPT,
        notes="run accepted",
        at=T0,
    )
    traveler.append_routing(
        node_id="assembly",
        decision=RoutingDecision.ENTER,
        notes="assembly entered",
        at=T0 + timedelta(seconds=1),
    )
    traveler.quality_reports = [
        QualityReport(
            report_id="qr_late",
            at=T0 + timedelta(seconds=3),
            result=QualityResult.PASS,
            criteria_results=[CriteriaResult(ac_id="AC-1", passed=True)],
        )
    ]
    traveler.artifact_refs = [
        ArtifactRef(
            kind="eval_score",
            uri="memory://eval/trv_order/acceptance_criteria",
            digest=json.dumps(
                {
                    "schema": "hextory.eval_score@0.1",
                    "scorer": "acceptance_criteria",
                    "score": 1.0,
                    "threshold": 1.0,
                    "passed": True,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
        )
    ]
    traveler.audit = [
        AuditEvent(
            at=T0 + timedelta(seconds=3),
            actor="quality",
            action="eval_score",
            detail="acceptance_criteria score=1.0 threshold=1.0 passed=True",
        )
    ]
    traveler.append_routing(
        node_id="quality",
        decision=RoutingDecision.PASS,
        notes="quality PASS",
        at=T0 + timedelta(seconds=3),
    )

    first = build_trajectory(traveler)
    second = build_trajectory(traveler)
    seqs = [e.seq for e in first.events]
    assert seqs == list(range(1, len(first.events) + 1))
    timestamps = [e.timestamp for e in first.events]
    assert timestamps == sorted(timestamps)
    # Same timestamp: route before quality before eval_score before audit.
    same_ts = [e for e in first.events if e.timestamp == T0 + timedelta(seconds=3)]
    kinds_at_ts = [e.kind for e in same_ts]
    assert kinds_at_ts == sorted(kinds_at_ts, key=lambda k: ["route", "quality", "eval_score", "artifact", "audit"].index(k))
    assert trajectory_json(first) == trajectory_json(second)
    assert format_trajectory_text(first) == format_trajectory_text(second)


def test_secret_redaction_masks_payload_and_details():
    secret_api = "live-api-key-VALUE-999"
    secret_token = "tok-secret-VALUE-888"
    secret_password = "pw-secret-VALUE-777"
    secret_generic = "generic-secret-VALUE-666"
    traveler = DigitalTraveler(
        traveler_id="trv_secret",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload={
            "product": "widget",
            "api_key": secret_api,
            "nested": {"password": secret_password, "ok": "visible"},
            "token": secret_token,
            "secret": secret_generic,
            "Authorization": "Bearer leak-me-please",
            "db_credential": "cred-VALUE-555",
        },
        created_at=T0,
        updated_at=T0,
    )
    traveler.append_routing(
        node_id="gateway",
        decision=RoutingDecision.ACCEPT,
        notes=f"accepted with {secret_api}",
        at=T0,
    )
    traveler.audit = [
        AuditEvent(
            at=T0,
            actor="gateway",
            action="note",
            detail=f"token={secret_token} password={secret_password}",
        )
    ]
    traveler.artifact_refs = [
        artifact_ref_for_eval(
            traveler.traveler_id,
            EvalResult(
                scorer="acceptance_criteria",
                score=1.0,
                threshold=1.0,
                passed=True,
                details={"api_key": secret_api, "note": "ok"},
            ),
        )
    ]

    trajectory = build_trajectory(
        traveler,
        audit_events=[
            {
                "at": T0.isoformat(),
                "actor": "cli",
                "action": "inspect",
                "detail": f"saw {secret_generic}",
                "api_key": secret_api,
            }
        ],
    )
    dumped = trajectory_json(trajectory)
    text = format_trajectory_text(trajectory)
    blob = dumped + "\n" + text + "\n" + json.dumps(trajectory.model_dump(mode="json"))

    for leaked in (
        secret_api,
        secret_token,
        secret_password,
        secret_generic,
        "Bearer leak-me-please",
        "cred-VALUE-555",
    ):
        assert leaked not in blob, f"secret leaked: {leaked}"

    assert trajectory.payload["api_key"] == REDACTED
    assert trajectory.payload["token"] == REDACTED
    assert trajectory.payload["secret"] == REDACTED
    assert trajectory.payload["Authorization"] == REDACTED
    assert trajectory.payload["db_credential"] == REDACTED
    assert trajectory.payload["nested"]["password"] == REDACTED
    assert trajectory.payload["nested"]["ok"] == "visible"
    assert trajectory.payload["product"] == "widget"
    assert REDACTED in dumped
    # Caller-supplied audit_events replace traveler.audit for this projection.
    assert any(e.kind == "audit" and e.details.get("action") == "inspect" for e in trajectory.events)
