"""Unit: opt-in eval hook on quality — default path unchanged; score < threshold → FAIL."""

from __future__ import annotations

import json

from src.departments.quality import run_quality
from src.domain.statuses import QualityResult, TravelerStatus
from src.domain.traveler import ArtifactRef, DigitalTraveler
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.ports.eval import EvalResult, NoOpEval


def _traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {"assembled": True})
    artifact_refs = kwargs.pop("artifact_refs", [])
    base = dict(
        traveler_id="trv_hook",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload=payload,
        artifact_refs=artifact_refs,
        max_rework=3,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def _eval_refs(traveler: DigitalTraveler):
    return [a for a in traveler.artifact_refs if a.kind == "eval_score"]


def test_quality_without_eval_port_records_no_eval_score():
    out = run_quality(_traveler())
    assert out.quality_reports[-1].result == QualityResult.PASS
    assert _eval_refs(out) == []


def test_quality_with_noop_eval_matches_default_pass():
    out = run_quality(_traveler(), eval_port=NoOpEval())
    assert out.quality_reports[-1].result == QualityResult.PASS
    assert out.routing_history[-1].decision.value == "pass"
    assert _eval_refs(out) == []
    assert not any(e.action == "eval_score" for e in out.audit)


def test_quality_eval_pass_records_artifact_and_audit():
    t = _traveler(
        payload={
            "assembled": True,
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": True},
            ],
        },
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    out = run_quality(t, eval_port=DeterministicEval(default_scorers()))
    assert out.quality_reports[-1].result == QualityResult.PASS
    refs = _eval_refs(out)
    assert len(refs) == 3
    assert all(a.kind == "eval_score" for a in refs)
    decoded = [json.loads(a.digest) for a in refs]
    assert {d["scorer"] for d in decoded} == {
        "acceptance_criteria",
        "artifact_refs",
        "rework_budget",
    }
    assert all(d["schema"] == "hextory.eval_score@0.1" for d in decoded)
    assert all(d["passed"] is True for d in decoded)
    assert sum(1 for e in out.audit if e.action == "eval_score") == 3


def test_quality_eval_score_below_threshold_forces_fail_and_rework():
    t = _traveler(
        payload={
            "assembled": True,
            "force_quality": "PASS",
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": False},
            ],
        }
    )
    out = run_quality(t, eval_port=DeterministicEval(default_scorers()))
    assert out.quality_reports[-1].result == QualityResult.FAIL
    assert out.rework_count == 1
    assert out.status == TravelerStatus.REWORK
    refs = _eval_refs(out)
    criteria = next(json.loads(a.digest) for a in refs if "acceptance_criteria" in a.uri)
    assert criteria["score"] == 0.5
    assert criteria["passed"] is False
    assert criteria["score"] < criteria["threshold"]


def test_quality_eval_score_equal_threshold_still_passes():
    t = _traveler(
        payload={
            "assembled": True,
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": False},
            ],
            "eval_thresholds": {"acceptance_criteria": 0.5},
        },
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    out = run_quality(
        t,
        eval_port=DeterministicEval(
            default_scorers(thresholds={"acceptance_criteria": 0.5})
        ),
    )
    criteria = next(
        json.loads(a.digest)
        for a in _eval_refs(out)
        if "acceptance_criteria" in a.uri
    )
    assert criteria["score"] == 0.5
    assert criteria["threshold"] == 0.5
    assert criteria["passed"] is True
    assert out.quality_reports[-1].result == QualityResult.PASS


class _FixedEval:
    def __init__(self, results: list[EvalResult]) -> None:
        self._results = results

    def evaluate(self, traveler: DigitalTraveler) -> list[EvalResult]:
        return list(self._results)


def test_quality_any_eval_score_below_threshold_fails_even_if_others_pass():
    port = _FixedEval(
        [
            EvalResult(
                scorer="acceptance_criteria",
                score=1.0,
                threshold=1.0,
                passed=True,
            ),
            EvalResult(
                scorer="artifact_refs",
                score=0.0,
                threshold=1.0,
                passed=False,
            ),
        ]
    )
    out = run_quality(_traveler(payload={"assembled": True, "force_quality": "PASS"}), eval_port=port)
    assert out.quality_reports[-1].result == QualityResult.FAIL
    assert len(_eval_refs(out)) == 2
