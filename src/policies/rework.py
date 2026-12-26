"""Rework policy defaults (DES-0002-H): max_rework=3 then escalate.

Stop-reason classification is pure and deterministic. Callers inspect the
traveler after a quality FAIL has been recorded and ``rework_count``
incremented.
"""

from __future__ import annotations

from enum import Enum
from typing import Iterable, Optional, Union

from src.domain.statuses import QualityResult, TravelerStatus
from src.domain.traveler import DEFAULT_MAX_REWORK, DefectReport, DigitalTraveler

NonRetryableCodes = Union[Iterable[str], None]


class ReworkStopReason(str, Enum):
    """Why rework should stop after a quality FAIL."""

    EXHAUSTED = "exhausted"
    REPEATED_DEFECT = "repeated_defect"
    NON_RETRYABLE = "non_retryable"
    CONTINUE_REWORK = "continue_rework"


def should_escalate(traveler: DigitalTraveler) -> bool:
    """True when rework_count has reached/exceeded max_rework after a FAIL."""
    return traveler.rework_count >= traveler.max_rework


def next_status_after_fail(traveler: DigitalTraveler) -> TravelerStatus:
    if should_escalate(traveler):
        return TravelerStatus.ESCALATED
    return TravelerStatus.REWORK


def default_max_rework() -> int:
    return DEFAULT_MAX_REWORK


def _code_set(non_retryable_codes: NonRetryableCodes) -> frozenset[str]:
    if not non_retryable_codes:
        return frozenset()
    return frozenset(str(code) for code in non_retryable_codes if code)


def defect_marked_non_retryable(defect: Optional[DefectReport]) -> bool:
    """True when a defect is explicitly marked non-retryable in details."""
    if defect is None:
        return False
    details = (defect.details or "").lower().replace(" ", "")
    return "non_retryable=true" in details or "retryable=false" in details


def _fail_defects(traveler: DigitalTraveler) -> list[Optional[DefectReport]]:
    found: list[Optional[DefectReport]] = []
    for report in traveler.quality_reports:
        if report.result == QualityResult.FAIL:
            found.append(report.defect)
    return found


def latest_fail_defect(traveler: DigitalTraveler) -> Optional[DefectReport]:
    """Latest FAIL defect, falling back to ``last_defect`` when reports are empty."""
    fails = _fail_defects(traveler)
    if fails:
        return fails[-1]
    return traveler.last_defect


def repeated_defect_code(traveler: DigitalTraveler) -> Optional[str]:
    """Return the code when the latest two quality FAILs share the same defect.code."""
    fails = _fail_defects(traveler)
    if len(fails) < 2:
        return None
    latest = fails[-1]
    previous = fails[-2]
    if latest is None or previous is None:
        return None
    if not latest.code or not previous.code:
        return None
    if latest.code == previous.code:
        return latest.code
    return None


def classify_rework_stop(
    traveler: DigitalTraveler,
    *,
    non_retryable_codes: NonRetryableCodes = None,
    stop_on_repeated_defect: bool = False,
) -> Optional[ReworkStopReason]:
    """Classify whether rework should stop after the latest quality FAIL.

    Returns ``None`` (continue rework) when the run should keep looping.
    Priority: ``non_retryable``, then opt-in ``repeated_defect``, then
    ``exhausted``. Completely pure: no I/O and no traveler mutation.
    """
    codes = _code_set(non_retryable_codes)
    latest = latest_fail_defect(traveler)
    if latest is not None and (latest.code in codes or defect_marked_non_retryable(latest)):
        return ReworkStopReason.NON_RETRYABLE
    if stop_on_repeated_defect and repeated_defect_code(traveler) is not None:
        return ReworkStopReason.REPEATED_DEFECT
    if should_escalate(traveler):
        return ReworkStopReason.EXHAUSTED
    return None
