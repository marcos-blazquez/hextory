"""Behavior: linear_quality_gate PASS / FAIL / Gatekeeper (TEST-LQG-01…05)."""

from __future__ import annotations

import pytest

from src.domain.statuses import QualityResult, TravelerStatus
from src.gateway.request_gateway import RequestGateway
from src.graphs.linear_quality_gate import register_linear_quality_gate
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _registry() -> GraphRegistry:
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002")
    register_linear_quality_gate(registry, sdd_id="DES-0007")
    return registry


def _gw(mapping: dict[str, SddStatus]) -> RequestGateway:
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader(mapping)),
        registry=_registry(),
    )


@pytest.mark.behavior
def test_test_lqg_01_given_default_registry_when_listed_then_both_workflows_present():
    """
    TEST-LQG-01
    Given a registry with starter_factory and linear_quality_gate
    When workflow ids are listed
    Then linear_quality_gate is registered and distinct from starter_factory
    """
    # Given
    registry = _registry()

    # When
    ids = registry.workflow_ids()

    # Then
    assert "linear_quality_gate" in ids
    assert "starter_factory" in ids
    linear = registry.get("linear_quality_gate")
    starter = registry.get("starter_factory")
    assert linear is not None and starter is not None
    assert linear.workflow_id != starter.workflow_id
    assert linear.sdd_id == "DES-0007"


@pytest.mark.behavior
@pytest.mark.parametrize(
    "status",
    [SddStatus.DRAFT, SddStatus.UNKNOWN, SddStatus.ERROR],
)
def test_test_lqg_02_given_non_approved_des_0007_when_run_then_gatekeeper_denies(status):
    """
    TEST-LQG-02
    Given DES-0007 is Draft, missing, or ERROR
    When linear_quality_gate is requested
    Then Gatekeeper denies and assembly never runs
    """
    # Given
    mapping = {"DES-0002": SddStatus.APPROVED}
    if status != SddStatus.UNKNOWN:
        mapping["DES-0007"] = status
    gw = _gw(mapping)

    # When
    result = gw.run(
        workflow_id="linear_quality_gate",
        sdd_id="DES-0007",
        payload={"force_quality": "PASS"},
    )

    # Then
    assert result.denied is True
    assert result.traveler.status == TravelerStatus.DENIED
    nodes = [e.node_id for e in result.traveler.routing_history]
    assert "assembly" not in nodes
    assert "quality" not in nodes
    assert "packaging" not in nodes
    assert any(e.decision.value == "deny" for e in result.traveler.routing_history)


@pytest.mark.behavior
def test_test_lqg_03_given_approved_pass_when_run_then_shipped_with_packaging():
    """
    TEST-LQG-03
    Given Approved DES-0007 and linear_quality_gate
    When quality is forced to PASS
    Then status=shipped and packaging appears in routing_history
    """
    # Given
    gw = _gw({"DES-0007": SddStatus.APPROVED, "DES-0002": SddStatus.APPROVED})

    # When
    result = gw.run(
        workflow_id="linear_quality_gate",
        sdd_id="DES-0007",
        payload={"product": "widget", "force_quality": "PASS"},
    )

    # Then
    assert result.denied is False
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    assert traveler.workflow_id == "linear_quality_gate"
    assert traveler.sdd_id == "DES-0007"
    assert traveler.max_rework == 0
    node_seq = [e.node_id for e in traveler.routing_history]
    assert "assembly" in node_seq
    assert "quality" in node_seq
    assert "packaging" in node_seq
    assert any(a.kind == "ship_manifest" for a in traveler.artifact_refs)
    assert any(a.kind == "manifest" for a in traveler.artifact_refs)


@pytest.mark.behavior
def test_test_lqg_04_given_approved_fail_when_run_then_escalated_without_rework():
    """
    TEST-LQG-04
    Given Approved DES-0007 and linear_quality_gate with max_rework=0
    When quality is forced to FAIL
    Then status=escalated, rework_count records the FAIL, and routing never
    returns to intake
    """
    # Given
    gw = _gw({"DES-0007": SddStatus.APPROVED, "DES-0002": SddStatus.APPROVED})

    # When
    result = gw.run(
        workflow_id="linear_quality_gate",
        sdd_id="DES-0007",
        payload={"product": "bolt", "force_quality": "FAIL"},
    )

    # Then
    assert result.denied is False
    traveler = result.traveler
    assert traveler.max_rework == 0
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 1
    assert traveler.last_defect is not None
    assert traveler.quality_reports
    assert traveler.quality_reports[-1].result == QualityResult.FAIL
    assert traveler.quality_reports[-1].defect is not None
    decisions = [e.decision.value for e in traveler.routing_history]
    assert "fail" in decisions
    assert "escalate" in decisions
    assert "rework" not in decisions
    assert "ship" not in decisions
    assembly_enters = [
        e
        for e in traveler.routing_history
        if e.node_id == "assembly" and e.decision.value == "enter"
    ]
    assert len(assembly_enters) == 1
    assert all(e.node_id != "packaging" for e in traveler.routing_history)
    assert not any(a.kind == "ship_manifest" for a in traveler.artifact_refs)


@pytest.mark.behavior
def test_test_lqg_04_given_fail_until_rework_when_run_then_still_escalates_immediately():
    """
    TEST-LQG-04
    Given fail_until_rework=1 (would PASS after one starter rework)
    When linear_quality_gate runs
    Then the first FAIL escalates; there is no rework loop back to PASS
    """
    # Given
    gw = _gw({"DES-0007": SddStatus.APPROVED})

    # When
    result = gw.run(
        workflow_id="linear_quality_gate",
        sdd_id="DES-0007",
        payload={"fail_until_rework": 1, "product": "nail"},
    )

    # Then
    traveler = result.traveler
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.max_rework == 0
    assert "rework" not in {e.decision.value for e in traveler.routing_history}


@pytest.mark.behavior
def test_starter_factory_still_reworks_after_linear_quality_gate_registered():
    """
    Given both workflows are registered
    When starter_factory runs with fail_until_rework=1
    Then starter still reworks and ships (NG5)
    """
    # Given
    gw = _gw({"DES-0007": SddStatus.APPROVED, "DES-0002": SddStatus.APPROVED})

    # When
    result = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"fail_until_rework": 1, "product": "bolt"},
    )

    # Then
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    assert traveler.max_rework == 3
    assert traveler.rework_count == 1
    assert any(e.decision.value == "rework" for e in traveler.routing_history)
