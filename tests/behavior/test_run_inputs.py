"""Behavior: DES-0014 declared run inputs (TEST-RIN-01/02/04/05).

Ordinary pytest with Given/When/Then narratives — not Cucumber.
"""

from __future__ import annotations

from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry, WorkflowDefinition
from src.policies.gate import PolicyGatekeeper
from src.policies.run_inputs import RunInputSpec
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _capture_station(traveler: DigitalTraveler) -> DigitalTraveler:
    vars_map = traveler.payload.get("vars") or {}
    traveler.payload = {
        **traveler.payload,
        "seen_title": vars_map.get("ticket_title"),
        "seen_count": vars_map.get("count"),
    }
    traveler.status = TravelerStatus.SHIPPED
    traveler.append_routing(
        node_id="capture",
        decision=RoutingDecision.SHIP,
        notes="captured run inputs",
    )
    return traveler


def _registry(*, sdd_id: str = "DES-0014") -> GraphRegistry:
    wf = WorkflowDefinition(
        workflow_id="run_input_demo",
        sdd_id=sdd_id,
        entry_node="capture",
        run_inputs=[
            RunInputSpec(name="ticket_title", type="string", required=True),
            RunInputSpec(name="count", type="number", required=False, default=1),
        ],
    )
    wf.register_node("capture", _capture_station)
    registry = GraphRegistry()
    registry.register(wf)
    return registry


def _gateway(registry: GraphRegistry, statuses: dict[str, SddStatus]) -> RequestGateway:
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader(statuses)),
        registry=registry,
    )


def test_rin_01_declared_inputs_seed_flow_vars_before_first_station():
    """
    TEST-RIN-01 / AC-RIN-01
    Given run input ticket_title:string required
    When a manual / webhook payload includes ticket_title
    Then payload.vars.ticket_title is set before the first station
    """
    # Given
    gw = _gateway(_registry(), {"DES-0014": SddStatus.APPROVED})
    # When
    result = gw.run(
        workflow_id="run_input_demo",
        sdd_id="DES-0014",
        payload={"ticket_title": "Login fails", "trigger_kind": "manual"},
    )
    # Then
    assert result.denied is False
    assert result.traveler.payload["vars"]["ticket_title"] == "Login fails"
    assert result.traveler.payload["seen_title"] == "Login fails"


def test_rin_02_missing_required_or_type_mismatch_denies_without_station():
    """
    TEST-RIN-02 / AC-RIN-02
    Given required ticket_title missing, or count:number set to "x"
    When run create is attempted
    Then traveler is denied, _run_input_error is set, and no station runs
    """
    gw = _gateway(_registry(), {"DES-0014": SddStatus.APPROVED})
    # Given missing required
    # When
    missing = gw.run(
        workflow_id="run_input_demo",
        sdd_id="DES-0014",
        payload={"trigger_kind": "webhook"},
    )
    # Then
    assert missing.denied is True
    assert missing.traveler.status == TravelerStatus.DENIED
    assert "_run_input_error" in missing.traveler.payload
    assert "seen_title" not in missing.traveler.payload

    # Given type mismatch
    bad = gw.run(
        workflow_id="run_input_demo",
        sdd_id="DES-0014",
        payload={"ticket_title": "Login fails", "count": "x"},
    )
    # Then
    assert bad.denied is True
    assert bad.traveler.status == TravelerStatus.DENIED
    assert "_run_input_error" in bad.traveler.payload
    assert "seen_count" not in bad.traveler.payload


def test_rin_04_manual_webhook_and_github_event_bind_the_same_top_level_names():
    """
    TEST-RIN-04 / AC-RIN-04 / Q-RIN-2
    Given the same declared schema
    When payloads arrive as manual, webhook, and GitHub event with the same top-level names
    Then bound flow vars are identical
    """
    gw = _gateway(_registry(), {"DES-0014": SddStatus.APPROVED})
    payloads = [
        {"ticket_title": "Login fails", "count": 2, "trigger_kind": "manual"},
        {
            "ticket_title": "Login fails",
            "count": 2,
            "trigger_kind": "webhook",
            "delivery": "xyz",
        },
        {
            "ticket_title": "Login fails",
            "count": 2,
            "trigger_kind": "github_event",
            "issue": {"title": "nested-should-not-bind"},
        },
    ]
    bound = []
    for payload in payloads:
        # When
        result = gw.run(
            workflow_id="run_input_demo",
            sdd_id="DES-0014",
            payload=payload,
        )
        # Then
        assert result.denied is False
        bound.append(
            (
                result.traveler.payload["vars"]["ticket_title"],
                result.traveler.payload["vars"]["count"],
            )
        )
    assert bound == [("Login fails", 2), ("Login fails", 2), ("Login fails", 2)]


def test_rin_05_gatekeeper_still_denies_draft_workflow_sdd():
    """
    TEST-RIN-05 / AC-RIN-05
    Given a Draft workflow SDD
    When run create includes valid run inputs
    Then Gatekeeper still denies
    """
    # Given
    gw = _gateway(
        _registry(sdd_id="DES-9999"),
        {"DES-9999": SddStatus.DRAFT, "DES-0014": SddStatus.APPROVED},
    )
    # When
    result = gw.run(
        workflow_id="run_input_demo",
        sdd_id="DES-9999",
        payload={"ticket_title": "Login fails"},
    )
    # Then
    assert result.denied is True
    assert result.traveler.status == TravelerStatus.DENIED
    assert "seen_title" not in result.traveler.payload
