"""Behavior: eval score below threshold follows FAIL → REWORK → ESCALATED."""

from __future__ import annotations

import json

import pytest

from src.domain.statuses import TravelerStatus
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gw(*, max_rework_eval: bool = True) -> RequestGateway:
    registry = GraphRegistry()
    eval_port = DeterministicEval(default_scorers()) if max_rework_eval else None
    register_starter(registry, sdd_id="DES-0002", eval_port=eval_port)
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=registry,
    )


def _failing_criteria_payload() -> dict:
    return {
        "product": "eval-widget",
        "force_quality": "PASS",
        "acceptance_criteria": [
            {"ac_id": "AC-1", "passed": True},
            {"ac_id": "AC-2", "passed": False},
        ],
    }


@pytest.mark.behavior
def test_given_criteria_score_below_threshold_when_run_then_fail_reworks_then_escalates():
    """
    Given eval scoring is configured and acceptance-criteria pass ratio is 0.5 < 1.0
    When the starter workflow runs with default max_rework=3
    Then each quality visit records ArtifactRef(kind="eval_score"),
    FAIL routes to REWORK while budget remains, and the run ends ESCALATED
    """
    # Given / When
    result = _gw().run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload=_failing_criteria_payload(),
    )

    # Then
    t = result.traveler
    assert result.denied is False
    eval_refs = [a for a in t.artifact_refs if a.kind == "eval_score"]
    assert eval_refs, "expected ArtifactRef(kind='eval_score') on the traveler"
    decoded = [json.loads(a.digest) for a in eval_refs]
    criteria_scores = [d for d in decoded if d["scorer"] == "acceptance_criteria"]
    assert criteria_scores
    assert all(d["score"] < d["threshold"] for d in criteria_scores)
    assert all(d["passed"] is False for d in criteria_scores)

    decisions = [e.decision.value for e in t.routing_history]
    assert "fail" in decisions
    assert "rework" in decisions
    fail_at = decisions.index("fail")
    rework_at = decisions.index("rework")
    assert fail_at < rework_at

    assert t.rework_count == 3
    assert t.status == TravelerStatus.ESCALATED
    assert "escalate" in decisions
    assert all(e.node_id != "packaging" for e in t.routing_history)
    assert not any(a.kind == "ship_manifest" for a in t.artifact_refs)


@pytest.mark.behavior
def test_given_eval_not_configured_when_same_criteria_payload_then_force_pass_still_ships():
    """
    Given eval scoring is not configured
    When a traveler carries failing acceptance_criteria but force_quality=PASS
    Then default quality behavior is unchanged and the run ships
    """
    result = _gw(max_rework_eval=False).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload=_failing_criteria_payload(),
    )
    t = result.traveler
    assert t.status == TravelerStatus.SHIPPED
    assert not any(a.kind == "eval_score" for a in t.artifact_refs)
