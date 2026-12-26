"""Pure, deterministic eval scorers for the quality gate.

Each scorer maps a traveler to an :class:`~src.ports.eval.EvalResult` with
``score`` in ``[0.0, 1.0]``. ``passed`` is ``score >= threshold``. No I/O.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Sequence

from src.domain.traveler import DigitalTraveler
from src.ports.eval import EvalResult

SCORER_ACCEPTANCE_CRITERIA = "acceptance_criteria"
SCORER_ARTIFACT_REFS = "artifact_refs"
SCORER_REWORK_BUDGET = "rework_budget"

DEFAULT_THRESHOLDS: dict[str, float] = {
    SCORER_ACCEPTANCE_CRITERIA: 1.0,
    SCORER_ARTIFACT_REFS: 1.0,
    # Informational at 0.0: exhausted budget still "passes" this scorer;
    # existing max_rework policy owns FAIL → ESCALATED.
    SCORER_REWORK_BUDGET: 0.0,
}

DEFAULT_REQUIRED_ARTIFACT_KINDS: tuple[str, ...] = ("assembly_output",)

Scorer = Callable[[DigitalTraveler], EvalResult]


def _result(
    *,
    scorer: str,
    score: float,
    threshold: float,
    details: Optional[dict[str, Any]] = None,
) -> EvalResult:
    clamped = min(1.0, max(0.0, float(score)))
    return EvalResult(
        scorer=scorer,
        score=clamped,
        threshold=threshold,
        passed=clamped >= threshold,
        details=details,
    )


def _criterion_passed(item: Any) -> bool:
    if isinstance(item, dict):
        return bool(item.get("passed"))
    return bool(getattr(item, "passed", False))


def score_acceptance_criteria(
    traveler: DigitalTraveler,
    *,
    threshold: float = DEFAULT_THRESHOLDS[SCORER_ACCEPTANCE_CRITERIA],
) -> EvalResult:
    """Pass ratio of ``payload["acceptance_criteria"]``.

    Missing key → 1.0 (not configured, does not gate). Empty list or non-list
    → 0.0 (fail closed). Items without a truthy ``passed`` count as failed.
    """
    if "acceptance_criteria" not in traveler.payload:
        return _result(
            scorer=SCORER_ACCEPTANCE_CRITERIA,
            score=1.0,
            threshold=threshold,
            details={"reason": "not_configured"},
        )
    raw = traveler.payload.get("acceptance_criteria")
    if not isinstance(raw, list):
        return _result(
            scorer=SCORER_ACCEPTANCE_CRITERIA,
            score=0.0,
            threshold=threshold,
            details={"reason": "invalid"},
        )
    if len(raw) == 0:
        return _result(
            scorer=SCORER_ACCEPTANCE_CRITERIA,
            score=0.0,
            threshold=threshold,
            details={"reason": "empty", "passed_count": 0, "total": 0},
        )
    passed_count = sum(1 for item in raw if _criterion_passed(item))
    total = len(raw)
    return _result(
        scorer=SCORER_ACCEPTANCE_CRITERIA,
        score=passed_count / total,
        threshold=threshold,
        details={"passed_count": passed_count, "total": total},
    )


def score_artifact_refs(
    traveler: DigitalTraveler,
    *,
    threshold: float = DEFAULT_THRESHOLDS[SCORER_ARTIFACT_REFS],
    required_kinds: Optional[Sequence[str]] = None,
) -> EvalResult:
    """Presence ratio of required artifact kinds on ``traveler.artifact_refs``.

    ``required_kinds`` argument wins; otherwise ``payload["required_artifact_kinds"]``.
    Missing configuration → 1.0. Empty required list → 1.0 (vacuous).
    """
    if required_kinds is None:
        if "required_artifact_kinds" not in traveler.payload:
            return _result(
                scorer=SCORER_ARTIFACT_REFS,
                score=1.0,
                threshold=threshold,
                details={"reason": "not_configured"},
            )
        raw = traveler.payload.get("required_artifact_kinds")
        if not isinstance(raw, list):
            return _result(
                scorer=SCORER_ARTIFACT_REFS,
                score=0.0,
                threshold=threshold,
                details={"reason": "invalid"},
            )
        required = [str(k) for k in raw]
    else:
        required = [str(k) for k in required_kinds]

    if len(required) == 0:
        return _result(
            scorer=SCORER_ARTIFACT_REFS,
            score=1.0,
            threshold=threshold,
            details={"reason": "empty", "present": [], "missing": []},
        )

    present_kinds = {a.kind for a in traveler.artifact_refs}
    present = [k for k in required if k in present_kinds]
    missing = [k for k in required if k not in present_kinds]
    return _result(
        scorer=SCORER_ARTIFACT_REFS,
        score=len(present) / len(required),
        threshold=threshold,
        details={"present": present, "missing": missing, "required": required},
    )


def score_rework_budget(
    traveler: DigitalTraveler,
    *,
    threshold: float = DEFAULT_THRESHOLDS[SCORER_REWORK_BUDGET],
) -> EvalResult:
    """Remaining rework budget: ``max(0, max_rework - rework_count) / max_rework``.

    ``max_rework <= 0`` → 0.0.
    """
    max_rework = int(traveler.max_rework)
    rework_count = int(traveler.rework_count)
    if max_rework <= 0:
        return _result(
            scorer=SCORER_REWORK_BUDGET,
            score=0.0,
            threshold=threshold,
            details={
                "reason": "empty",
                "remaining": 0,
                "max_rework": max_rework,
                "rework_count": rework_count,
            },
        )
    remaining = max(0, max_rework - rework_count)
    return _result(
        scorer=SCORER_REWORK_BUDGET,
        score=remaining / max_rework,
        threshold=threshold,
        details={
            "remaining": remaining,
            "max_rework": max_rework,
            "rework_count": rework_count,
        },
    )


def run_scorers(
    traveler: DigitalTraveler,
    scorers: Sequence[Scorer],
) -> list[EvalResult]:
    """Run ``scorers`` in order and return one EvalResult per scorer."""
    return [scorer(traveler) for scorer in scorers]


def default_scorers(
    *,
    thresholds: Optional[Mapping[str, float]] = None,
) -> list[Scorer]:
    """Default deterministic gate set used by CLI ``--eval``."""
    merged = {**DEFAULT_THRESHOLDS, **dict(thresholds or {})}

    def _criteria(traveler: DigitalTraveler) -> EvalResult:
        return score_acceptance_criteria(
            traveler, threshold=float(merged[SCORER_ACCEPTANCE_CRITERIA])
        )

    def _artifacts(traveler: DigitalTraveler) -> EvalResult:
        return score_artifact_refs(
            traveler,
            threshold=float(merged[SCORER_ARTIFACT_REFS]),
            required_kinds=DEFAULT_REQUIRED_ARTIFACT_KINDS,
        )

    def _budget(traveler: DigitalTraveler) -> EvalResult:
        return score_rework_budget(
            traveler, threshold=float(merged[SCORER_REWORK_BUDGET])
        )

    return [_criteria, _artifacts, _budget]


class DeterministicEval:
    """EvalPort that runs a fixed list of pure scorers."""

    def __init__(self, scorers: Optional[Sequence[Scorer]] = None) -> None:
        self._scorers = list(scorers) if scorers is not None else default_scorers()

    def evaluate(self, traveler: DigitalTraveler) -> list[EvalResult]:
        return run_scorers(traveler, self._scorers)
