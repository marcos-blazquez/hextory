"""Behavior: opt-in repeated-defect stop and non-retryable escalation."""

from __future__ import annotations

import pytest

from src.domain.statuses import TravelerStatus
from src.domain.trajectory import build_trajectory
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gw(
    *,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: tuple[str, ...] = (),
) -> RequestGateway:
    registry = GraphRegistry()
    register_starter(
        registry,
        sdd_id="DES-0002",
        stop_on_repeated_defect=stop_on_repeated_defect,
        non_retryable_codes=non_retryable_codes,
    )
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=registry,
    )


@pytest.mark.behavior
def test_given_same_defect_twice_when_stop_on_repeated_then_escalates_early():
    """
    Given force_quality=FAIL so every visit emits the same defect.code
    And stop_on_repeated_defect=True with default max_rework=3
    When the starter workflow runs
    Then the second consecutive FAIL escalates early, and audit plus
    DefectReport.details record rework_stop_reason=repeated_defect
    """
    result = _gw(stop_on_repeated_defect=True).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL", "product": "bolt"},
    )
    t = result.traveler
    assert result.denied is False
    assert t.status == TravelerStatus.ESCALATED
    assert t.rework_count == 2
    assert t.rework_count < t.max_rework
    fail_reports = [r for r in t.quality_reports if r.result.value == "FAIL"]
    assert len(fail_reports) == 2
    assert fail_reports[0].defect is not None
    assert fail_reports[1].defect is not None
    assert fail_reports[0].defect.code == fail_reports[1].defect.code
    assert t.last_defect is not None
    assert "rework_stop_reason=repeated_defect" in t.last_defect.details
    assert "repeated_defect_code=" in t.last_defect.details
    assert any(
        e.action == "rework_stop" and "repeated_defect" in e.detail for e in t.audit
    )
    assert any(e.decision.value == "escalate" for e in t.routing_history)
    assert all(e.node_id != "packaging" for e in t.routing_history)

    trajectory = build_trajectory(t)
    last_fail = [
        e for e in trajectory.events if e.kind == "quality" and e.decision == "FAIL"
    ][-1]
    assert "rework_stop_reason=repeated_defect" in last_fail.details["defect"]["details"]


@pytest.mark.behavior
def test_given_same_defect_twice_when_default_flag_off_then_reworks_until_max():
    """
    Given force_quality=FAIL and default stop_on_repeated_defect=False
    When the starter workflow runs
    Then routing stays on the existing max_rework=3 loop and the terminal
    escalation records rework_stop_reason=exhausted
    """
    result = _gw(stop_on_repeated_defect=False).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL", "product": "nail"},
    )
    t = result.traveler
    assert t.rework_count == 3
    assert t.status == TravelerStatus.ESCALATED
    fail_reports = [r for r in t.quality_reports if r.result.value == "FAIL"]
    assert len(fail_reports) == 3
    assert t.last_defect is not None
    assert "rework_stop_reason=exhausted" in t.last_defect.details
    assert "repeated_defect" not in t.last_defect.details
    assert any(
        e.action == "rework_stop" and "exhausted" in e.detail for e in t.audit
    )
    decisions = [e.decision.value for e in t.routing_history]
    assert decisions.count("fail") == 3
    assert decisions.count("rework") == 2
    assert "escalate" in decisions
    assert all(e.node_id != "packaging" for e in t.routing_history)


@pytest.mark.behavior
def test_given_non_retryable_code_when_run_then_escalates_immediately():
    """
    Given a quality FAIL whose defect.code is listed in non_retryable_codes
    When the starter workflow runs
    Then the first FAIL escalates immediately with rework_stop_reason=non_retryable
    """
    result = _gw(non_retryable_codes=("UNRECOVERABLE",)).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={
            "force_quality": "FAIL",
            "quality_defect_code": "UNRECOVERABLE",
            "product": "rivet",
        },
    )
    t = result.traveler
    assert t.status == TravelerStatus.ESCALATED
    assert t.rework_count == 1
    assert t.last_defect is not None
    assert t.last_defect.code == "UNRECOVERABLE"
    assert "rework_stop_reason=non_retryable" in t.last_defect.details
    assert any(
        e.action == "rework_stop" and "non_retryable" in e.detail for e in t.audit
    )
    decisions = [e.decision.value for e in t.routing_history]
    assert decisions.count("fail") == 1
    assert "rework" not in decisions
    assert "escalate" in decisions
    assert all(e.node_id != "packaging" for e in t.routing_history)
