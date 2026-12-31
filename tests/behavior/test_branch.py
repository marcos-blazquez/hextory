"""Behavior: DES-0014 branch station (TEST-BRN-02/04/05).

Ordinary pytest with Given/When/Then narratives — not Cucumber.
"""

from __future__ import annotations

import pytest

from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.graphs.registry import Edge, WorkflowDefinition
from src.graphs.runtime import run_workflow
from src.policies.branch import BranchConfigError, run_branch


def _traveler(**payload) -> DigitalTraveler:
    return DigitalTraveler(
        traveler_id="trv_brn_b",
        workflow_id="branch_demo",
        sdd_id="DES-0014",
        status=TravelerStatus.ACCEPTED,
        payload=dict(payload),
    )


def test_brn_02_first_match_then_default_missing_default_rejected():
    """
    TEST-BRN-02 / AC-BRN-02
    Given two branches plus default
    When the first is false and the second true
    Then the second outcome is taken; when none match then default;
    when default is missing then config is rejected
    """
    branches = [
        {"outcome_id": "low", "label": "Low", "expr": "score lt 3"},
        {"outcome_id": "high", "label": "High", "expr": "score gt 3"},
    ]
    # Given first false, second true
    traveler = _traveler(vars={"score": 5})
    # When
    out = run_branch(
        traveler,
        station_id="branch_a",
        branches=branches,
        default_outcome="mid",
    )
    # Then
    assert out.payload["_branch_outcome"]["branch_a"] == "high"
    assert out.routing_history[-1].decision == RoutingDecision.PASS
    assert "branch outcome=high" in out.routing_history[-1].notes

    # Given none match
    mid = run_branch(
        _traveler(vars={"score": 3}),
        station_id="branch_a",
        branches=branches,
        default_outcome="mid",
    )
    # Then
    assert mid.payload["_branch_outcome"]["branch_a"] == "mid"

    # Given missing default
    # When / Then
    with pytest.raises(BranchConfigError):
        run_branch(
            _traveler(vars={"score": 3}),
            station_id="branch_a",
            branches=branches,
            default_outcome="",
        )


def test_brn_04_missing_var_on_compare_escalates_not_default():
    """
    TEST-BRN-04 / AC-BRN-04 / Q-BRN-3
    Given score gt 3 and score missing
    When branch runs
    Then outcome is error / escalate, not default
    """
    # Given
    traveler = _traveler(vars={})
    # When
    out = run_branch(
        traveler,
        station_id="branch_a",
        branches=[{"outcome_id": "high", "label": "High", "expr": "score gt 3"}],
        default_outcome="low",
    )
    # Then
    assert out.status == TravelerStatus.ESCALATED
    assert out.payload.get("_branch_outcome", {}).get("branch_a") != "low"
    assert any(event.decision == RoutingDecision.ESCALATE for event in out.routing_history)


def test_brn_05_on_outcome_selects_next_node():
    """
    TEST-BRN-05 / AC-BRN-05 / Q-BRN-2
    Given edges with on_outcome
    When branch emits needs_agent
    Then the matching target node runs
    """
    # Given
    visited: list[str] = []

    def branch_node(traveler: DigitalTraveler) -> DigitalTraveler:
        visited.append("branch_a")
        return run_branch(
            traveler,
            station_id="branch_a",
            branches=[
                {
                    "outcome_id": "needs_agent",
                    "label": "Needs agent",
                    "expr": "exists summary",
                }
            ],
            default_outcome="skip_agent",
        )

    def needs_agent(traveler: DigitalTraveler) -> DigitalTraveler:
        visited.append("needs_agent")
        traveler.status = TravelerStatus.SHIPPED
        traveler.append_routing(
            node_id="needs_agent",
            decision=RoutingDecision.SHIP,
            notes="agent path",
        )
        return traveler

    def skip_agent(traveler: DigitalTraveler) -> DigitalTraveler:
        visited.append("skip_agent")
        traveler.status = TravelerStatus.SHIPPED
        traveler.append_routing(
            node_id="skip_agent",
            decision=RoutingDecision.SHIP,
            notes="skip path",
        )
        return traveler

    wf = WorkflowDefinition(
        workflow_id="branch_demo",
        sdd_id="DES-0014",
        entry_node="branch_a",
    )
    wf.register_node("branch_a", branch_node)
    wf.register_node("needs_agent", needs_agent)
    wf.register_node("skip_agent", skip_agent)
    wf.register_edge(
        Edge(source="branch_a", target="needs_agent", on_outcome="needs_agent")
    )
    wf.register_edge(
        Edge(source="branch_a", target="skip_agent", on_outcome="skip_agent")
    )
    traveler = _traveler(vars={"summary": "ready"})
    # When
    out = run_workflow(wf, traveler)
    # Then
    assert visited == ["branch_a", "needs_agent"]
    assert out.status == TravelerStatus.SHIPPED
