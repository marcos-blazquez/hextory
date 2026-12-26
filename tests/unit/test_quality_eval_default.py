"""Pin existing quality-gate behavior before the opt-in eval hook.

These assertions describe today's default path: no eval_score artifacts,
assembled travelers PASS, force_quality FAIL follows rework policy.
"""

from __future__ import annotations

from src.departments.quality import run_quality
from src.domain.statuses import QualityResult, TravelerStatus
from src.domain.traveler import DigitalTraveler


def _traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {"assembled": True})
    base = dict(
        traveler_id="trv_pin",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload=payload,
        max_rework=3,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def test_pin_assembled_quality_passes_without_eval_artifacts():
    """
    Given an assembled traveler and no eval configuration
    When quality runs
    Then the visit PASSes and no eval_score ArtifactRef is recorded
    """
    out = run_quality(_traveler())
    assert out.quality_reports[-1].result == QualityResult.PASS
    assert out.routing_history[-1].decision.value == "pass"
    assert not any(a.kind == "eval_score" for a in out.artifact_refs)
    assert not any(e.action == "eval_score" for e in out.audit)


def test_pin_force_fail_increments_rework_without_eval_artifacts():
    """
    Given force_quality=FAIL and no eval configuration
    When quality runs
    Then FAIL routes to REWORK, rework_count becomes 1, and no eval_score is recorded
    """
    out = run_quality(_traveler(payload={"assembled": True, "force_quality": "FAIL"}))
    assert out.quality_reports[-1].result == QualityResult.FAIL
    assert out.rework_count == 1
    assert out.status == TravelerStatus.REWORK
    assert any(e.decision.value == "fail" for e in out.routing_history)
    assert any(e.decision.value == "rework" for e in out.routing_history)
    assert not any(a.kind == "eval_score" for a in out.artifact_refs)
