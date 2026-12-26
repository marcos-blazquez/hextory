"""Unit: deterministic eval scorers and run_scorers helper."""

from __future__ import annotations

import pytest

from src.domain.statuses import TravelerStatus
from src.domain.traveler import ArtifactRef, DigitalTraveler
from src.policies.eval_scorers import (
    SCORER_ACCEPTANCE_CRITERIA,
    SCORER_ARTIFACT_REFS,
    SCORER_REWORK_BUDGET,
    default_scorers,
    run_scorers,
    score_acceptance_criteria,
    score_artifact_refs,
    score_rework_budget,
)
from src.ports.eval import EvalResult


def _traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {})
    artifact_refs = kwargs.pop("artifact_refs", [])
    base = dict(
        traveler_id="trv_score",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.QUALITY_CHECK,
        payload=payload,
        artifact_refs=artifact_refs,
        max_rework=3,
        rework_count=0,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


# --- acceptance-criteria pass ratio ---------------------------------------


def test_acceptance_criteria_all_passed_scores_one():
    t = _traveler(
        payload={
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": True},
            ]
        }
    )
    result = score_acceptance_criteria(t, threshold=1.0)
    assert result.scorer == SCORER_ACCEPTANCE_CRITERIA
    assert result.score == 1.0
    assert result.passed is True


def test_acceptance_criteria_partial_pass_ratio():
    t = _traveler(
        payload={
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": False},
            ]
        }
    )
    result = score_acceptance_criteria(t, threshold=1.0)
    assert result.score == 0.5
    assert result.passed is False
    assert result.details["passed_count"] == 1
    assert result.details["total"] == 2


@pytest.mark.parametrize(
    ("passed_flags", "threshold", "expect_passed"),
    [
        ([True, False], 0.5, True),  # score == threshold
        ([True, True], 0.5, True),  # score > threshold
        ([True, False], 0.51, False),  # score < threshold
    ],
)
def test_acceptance_criteria_threshold_boundaries(passed_flags, threshold, expect_passed):
    t = _traveler(
        payload={
            "acceptance_criteria": [
                {"ac_id": f"AC-{i}", "passed": flag} for i, flag in enumerate(passed_flags)
            ]
        }
    )
    result = score_acceptance_criteria(t, threshold=threshold)
    assert result.passed is expect_passed
    assert result.passed is (result.score >= threshold)


def test_acceptance_criteria_empty_list_scores_zero():
    result = score_acceptance_criteria(
        _traveler(payload={"acceptance_criteria": []}),
        threshold=1.0,
    )
    assert result.score == 0.0
    assert result.passed is False
    assert result.details["reason"] == "empty"


def test_acceptance_criteria_missing_key_is_not_configured():
    result = score_acceptance_criteria(_traveler(payload={}), threshold=1.0)
    assert result.score == 1.0
    assert result.passed is True
    assert result.details["reason"] == "not_configured"


def test_acceptance_criteria_non_list_scores_zero():
    result = score_acceptance_criteria(
        _traveler(payload={"acceptance_criteria": "nope"}),
        threshold=1.0,
    )
    assert result.score == 0.0
    assert result.passed is False
    assert result.details["reason"] == "invalid"


def test_acceptance_criteria_item_without_passed_counts_as_fail():
    t = _traveler(payload={"acceptance_criteria": [{"ac_id": "AC-1"}]})
    result = score_acceptance_criteria(t, threshold=1.0)
    assert result.score == 0.0
    assert result.passed is False


# --- required artifact_refs presence ratio --------------------------------


def test_artifact_refs_all_required_kinds_present():
    t = _traveler(
        payload={"required_artifact_kinds": ["assembly_output", "spec"]},
        artifact_refs=[
            ArtifactRef(kind="assembly_output", uri="memory://a"),
            ArtifactRef(kind="spec", uri="memory://s"),
        ],
    )
    result = score_artifact_refs(t, threshold=1.0)
    assert result.scorer == SCORER_ARTIFACT_REFS
    assert result.score == 1.0
    assert result.passed is True


def test_artifact_refs_partial_presence_ratio():
    t = _traveler(
        payload={"required_artifact_kinds": ["assembly_output", "spec"]},
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    result = score_artifact_refs(t, threshold=1.0)
    assert result.score == 0.5
    assert result.passed is False
    assert result.details["present"] == ["assembly_output"]
    assert result.details["missing"] == ["spec"]


@pytest.mark.parametrize(
    ("present_kinds", "threshold", "expect_passed"),
    [
        (["assembly_output"], 0.5, True),  # 0.5 == 0.5
        (["assembly_output", "spec"], 0.5, True),  # 1.0 > 0.5
        (["assembly_output"], 0.51, False),  # 0.5 < 0.51
    ],
)
def test_artifact_refs_threshold_boundaries(present_kinds, threshold, expect_passed):
    t = _traveler(
        payload={"required_artifact_kinds": ["assembly_output", "spec"]},
        artifact_refs=[ArtifactRef(kind=k, uri=f"memory://{k}") for k in present_kinds],
    )
    result = score_artifact_refs(t, threshold=threshold)
    assert result.passed is expect_passed


def test_artifact_refs_empty_required_list_is_vacuous_one():
    result = score_artifact_refs(
        _traveler(payload={"required_artifact_kinds": []}),
        threshold=1.0,
    )
    assert result.score == 1.0
    assert result.passed is True
    assert result.details["reason"] == "empty"


def test_artifact_refs_missing_required_key_is_not_configured():
    result = score_artifact_refs(_traveler(payload={}), threshold=1.0)
    assert result.score == 1.0
    assert result.passed is True
    assert result.details["reason"] == "not_configured"


def test_artifact_refs_explicit_required_kinds_override_payload():
    t = _traveler(
        payload={},
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    result = score_artifact_refs(
        t, threshold=1.0, required_kinds=["assembly_output"]
    )
    assert result.score == 1.0
    assert result.passed is True


def test_artifact_refs_missing_traveler_refs_scores_zero_when_required():
    t = _traveler(payload={"required_artifact_kinds": ["assembly_output"]})
    result = score_artifact_refs(t, threshold=1.0)
    assert result.score == 0.0
    assert result.passed is False


# --- rework budget remaining ratio ----------------------------------------


def test_rework_budget_full_at_start():
    result = score_rework_budget(_traveler(rework_count=0, max_rework=3), threshold=0.0)
    assert result.scorer == SCORER_REWORK_BUDGET
    assert result.score == 1.0
    assert result.passed is True


def test_rework_budget_remaining_ratio():
    result = score_rework_budget(_traveler(rework_count=1, max_rework=3), threshold=0.0)
    assert result.score == pytest.approx(2 / 3)
    assert result.details["remaining"] == 2
    assert result.details["max_rework"] == 3


def test_rework_budget_exhausted_scores_zero():
    result = score_rework_budget(_traveler(rework_count=3, max_rework=3), threshold=0.0)
    assert result.score == 0.0
    # threshold 0.0: score == threshold still passes; escalate policy owns the stop.
    assert result.passed is True


@pytest.mark.parametrize(
    ("rework_count", "threshold", "expect_passed"),
    [
        (1, 2 / 3, True),  # remaining 2/3 == threshold
        (0, 2 / 3, True),  # remaining 1.0 > threshold
        (2, 2 / 3, False),  # remaining 1/3 < threshold
    ],
)
def test_rework_budget_threshold_boundaries(rework_count, threshold, expect_passed):
    result = score_rework_budget(
        _traveler(rework_count=rework_count, max_rework=3),
        threshold=threshold,
    )
    assert result.passed is expect_passed


def test_rework_budget_zero_max_rework_scores_zero():
    result = score_rework_budget(_traveler(rework_count=0, max_rework=0), threshold=0.0)
    assert result.score == 0.0
    assert result.details["reason"] == "empty"


def test_rework_budget_over_count_clamps_remaining_to_zero():
    result = score_rework_budget(_traveler(rework_count=5, max_rework=3), threshold=0.0)
    assert result.score == 0.0
    assert result.details["remaining"] == 0


# --- helper ---------------------------------------------------------------


def test_run_scorers_returns_eval_results_in_order():
    t = _traveler(
        payload={
            "acceptance_criteria": [{"ac_id": "AC-1", "passed": True}],
            "required_artifact_kinds": ["assembly_output"],
        },
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    results = run_scorers(
        t,
        [
            lambda traveler: score_acceptance_criteria(traveler),
            lambda traveler: score_artifact_refs(traveler),
            lambda traveler: score_rework_budget(traveler),
        ],
    )
    assert [r.scorer for r in results] == [
        SCORER_ACCEPTANCE_CRITERIA,
        SCORER_ARTIFACT_REFS,
        SCORER_REWORK_BUDGET,
    ]
    assert all(isinstance(r, EvalResult) for r in results)
    assert all(r.passed for r in results)


def test_run_scorers_empty_list_returns_empty():
    assert run_scorers(_traveler(), []) == []


def test_default_scorers_cover_the_three_deterministic_gates():
    t = _traveler(
        payload={"acceptance_criteria": [{"ac_id": "AC-1", "passed": True}]},
        artifact_refs=[ArtifactRef(kind="assembly_output", uri="memory://a")],
    )
    results = run_scorers(t, default_scorers())
    assert [r.scorer for r in results] == [
        SCORER_ACCEPTANCE_CRITERIA,
        SCORER_ARTIFACT_REFS,
        SCORER_REWORK_BUDGET,
    ]
