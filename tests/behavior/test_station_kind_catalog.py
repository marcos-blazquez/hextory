"""TEST-SKC-08 / TEST-SKC-10 — node_meta and quality config behavior."""

from __future__ import annotations

from src.domain.statuses import TravelerStatus
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry, NodeInstance
from src.graphs.runtime import run_workflow
from src.graphs.starter import build_starter_definition
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gateway(registry: GraphRegistry) -> RequestGateway:
    gate = PolicyGatekeeper(
        FakeSddStatusReader({"DES-0002": SddStatus.APPROVED, "DES-0012": SddStatus.APPROVED})
    )
    return RequestGateway(gatekeeper=gate, registry=registry)


def test_skc_08_given_empty_node_meta_when_starter_pass_then_shipped():
    """
    TEST-SKC-08 / AC-SKC-08 / DES-0012-G
    Given starter_factory with empty node_meta
    When a PASS run executes
    Then status is shipped
    """
    definition = build_starter_definition()
    definition.node_meta = {}
    registry = GraphRegistry()
    registry.register(definition)
    result = _gateway(registry).run(
        sdd_id="DES-0002",
        workflow_id="starter_factory",
        payload={"force_quality": "PASS"},
    )
    assert result.denied is False
    assert result.traveler.status == TravelerStatus.SHIPPED


def test_skc_08_given_node_description_when_definition_inspected_then_stored_on_meta():
    """
    TEST-SKC-08 / AC-SKC-08 / DES-0012-H
    Given a node with description
    When the definition is inspected
    Then the description is stored on node_meta
    """
    definition = build_starter_definition()
    definition.node_meta["quality"] = NodeInstance(
        kind="quality",
        description="Gate assembled work against the Approved SDD acceptance criteria.",
        config={},
    )
    assert definition.node_meta["quality"].description.startswith("Gate assembled")
    # Seed graphs fill meta in the first slice (Q-SKC-8).
    filled = build_starter_definition()
    assert filled.node_meta["assembly"].kind == "assembly"
    assert filled.node_meta["quality"].kind == "quality"
    assert filled.node_meta["packaging"].kind == "packaging"


def test_skc_10_given_quality_max_rework_zero_when_fail_then_escalate():
    """
    TEST-SKC-10 / AC-SKC-10 / Q-SKC-7
    Given a quality node config max_rework=0
    When quality FAILs
    Then the traveler escalates on the first FAIL
    """
    definition = build_starter_definition()
    definition.node_meta["quality"] = NodeInstance(
        kind="quality",
        config={"max_rework": 0},
    )
    traveler_status = run_workflow(
        definition,
        _accepted_traveler(force_quality="FAIL"),
    )
    assert traveler_status.status == TravelerStatus.ESCALATED
    assert traveler_status.rework_count == 1


def test_skc_10_given_omitted_quality_config_when_fail_then_default_max_rework_applies():
    """
    TEST-SKC-10 / AC-SKC-10
    Given omitted config
    When quality FAILs
    Then default max_rework 3 still applies
    """
    definition = build_starter_definition()
    definition.node_meta = {}
    traveler = run_workflow(
        definition,
        _accepted_traveler(force_quality="FAIL"),
    )
    # Default max_rework 3: FAIL always eventually escalates at count 3, not on the first FAIL.
    assert traveler.max_rework == 3
    assert traveler.rework_count == 3
    assert traveler.status == TravelerStatus.ESCALATED


def test_skc_09_given_invalid_node_config_when_run_then_node_not_invoked():
    """
    TEST-SKC-09 / AC-SKC-09
    Given a quality node with an unknown config key
    When the workflow runs
    Then validation fails closed and the node is not invoked
    """
    definition = build_starter_definition()
    invoked = {"quality": 0}
    original = definition.nodes["quality"]

    def wrapped(traveler):
        invoked["quality"] += 1
        return original(traveler)

    definition.nodes["quality"] = wrapped
    definition.node_meta["quality"] = NodeInstance(
        kind="quality",
        config={"not_a_field": True},
    )
    traveler = _accepted_traveler(force_quality="PASS")
    try:
        run_workflow(definition, traveler)
        raised = False
    except Exception:
        raised = True
    assert raised is True
    assert invoked["quality"] == 0


def _accepted_traveler(*, force_quality: str):
    from src.domain.traveler import DigitalTraveler

    return DigitalTraveler(
        traveler_id="trv_skc_beh",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload={"force_quality": force_quality, "product": "widget"},
        max_rework=3,
    )
