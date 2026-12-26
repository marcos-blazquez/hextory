"""Unit: EvalPort, EvalResult, NoOpEval."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.ports.eval import EvalPort, EvalResult, NoOpEval


def _traveler() -> DigitalTraveler:
    return DigitalTraveler(
        traveler_id="trv_eval",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload={"assembled": True},
    )


def test_eval_result_accepts_unit_interval_and_optional_details():
    result = EvalResult(
        scorer="acceptance_criteria",
        score=1.0,
        threshold=1.0,
        passed=True,
        details={"passed_count": 2, "total": 2},
    )
    assert result.scorer == "acceptance_criteria"
    assert result.score == 1.0
    assert result.threshold == 1.0
    assert result.passed is True
    assert result.details == {"passed_count": 2, "total": 2}


def test_eval_result_details_default_none():
    result = EvalResult(
        scorer="rework_budget",
        score=0.0,
        threshold=0.0,
        passed=True,
    )
    assert result.details is None


@pytest.mark.parametrize("score", [-0.01, 1.01, 2.0])
def test_eval_result_rejects_score_outside_unit_interval(score):
    with pytest.raises(ValidationError):
        EvalResult(
            scorer="acceptance_criteria",
            score=score,
            threshold=1.0,
            passed=False,
        )


@pytest.mark.parametrize(
    ("score", "threshold", "passed"),
    [
        (0.5, 1.0, False),  # score < threshold
        (1.0, 1.0, True),  # score == threshold
        (1.0, 0.5, True),  # score > threshold
        (0.0, 0.0, True),  # boundary equality at 0
    ],
)
def test_eval_result_passed_matches_score_threshold_boundary(score, threshold, passed):
    result = EvalResult(
        scorer="acceptance_criteria",
        score=score,
        threshold=threshold,
        passed=passed,
    )
    assert result.passed is (score >= threshold)
    assert result.passed is passed


def test_eval_result_rejects_passed_inconsistent_with_threshold():
    with pytest.raises(ValidationError):
        EvalResult(
            scorer="acceptance_criteria",
            score=0.4,
            threshold=1.0,
            passed=True,
        )


def test_noop_eval_returns_empty_results():
    """
    Given NoOpEval
    When evaluate is called
    Then no scores are produced
    """
    port: EvalPort = NoOpEval()
    assert port.evaluate(_traveler()) == []
