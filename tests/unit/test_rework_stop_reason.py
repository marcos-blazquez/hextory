"""Unit: pure rework stop-reason classification (exhausted / repeated / non-retryable)."""

from __future__ import annotations

from datetime import datetime, timezone

from src.departments.quality import run_quality
from src.domain.statuses import QualityResult, TravelerStatus
from src.domain.trajectory import build_trajectory, format_trajectory_text
from src.domain.traveler import (
    CriteriaResult,
    DefectReport,
    DigitalTraveler,
    QualityReport,
)
from src.policies.rework import ReworkStopReason, classify_rework_stop

T0 = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


def _traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {"assembled": True, "force_quality": "FAIL"})
    base = dict(
        traveler_id="trv_stop",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.QUALITY_CHECK,
        payload=payload,
        max_rework=3,
        created_at=T0,
        updated_at=T0,
    )
    base.update(kwargs)
    return DigitalTraveler(**base)


def _fail_report(report_id: str, code: str | None, *, details: str = "") -> QualityReport:
    defect = None
    if code is not None:
        defect = DefectReport(code=code, summary="failed", details=details)
    return QualityReport(
        report_id=report_id,
        at=T0,
        result=QualityResult.FAIL,
        criteria_results=[CriteriaResult(ac_id="AC-default", passed=False)],
        defect=defect,
    )


def test_classify_exhausted_when_rework_budget_reached():
    t = _traveler(
        rework_count=3,
        max_rework=3,
        quality_reports=[_fail_report("qr_1", "QUALITY_FAIL")],
    )
    assert classify_rework_stop(t) == ReworkStopReason.EXHAUSTED
    assert classify_rework_stop(t, stop_on_repeated_defect=False) == ReworkStopReason.EXHAUSTED


def test_classify_continue_when_budget_remains():
    t = _traveler(
        rework_count=1,
        max_rework=3,
        quality_reports=[_fail_report("qr_1", "QUALITY_FAIL")],
    )
    assert classify_rework_stop(t) is None
    assert classify_rework_stop(t, stop_on_repeated_defect=True) is None


def test_classify_repeated_defect_when_same_code_twice_and_opt_in():
    t = _traveler(
        rework_count=2,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", "QUALITY_FAIL"),
            _fail_report("qr_2", "QUALITY_FAIL"),
        ],
    )
    assert (
        classify_rework_stop(t, stop_on_repeated_defect=True)
        == ReworkStopReason.REPEATED_DEFECT
    )
    # Default flag off: same consecutive code still continues until budget ends.
    assert classify_rework_stop(t, stop_on_repeated_defect=False) is None


def test_classify_distinct_consecutive_codes_do_not_early_stop():
    t = _traveler(
        rework_count=2,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", "QUALITY_FAIL"),
            _fail_report("qr_2", "DIMENSION_FAIL"),
        ],
    )
    assert classify_rework_stop(t, stop_on_repeated_defect=True) is None


def test_classify_non_retryable_code_stops_immediately():
    t = _traveler(
        rework_count=1,
        max_rework=3,
        quality_reports=[_fail_report("qr_1", "UNRECOVERABLE")],
        last_defect=DefectReport(code="UNRECOVERABLE", summary="failed"),
    )
    assert (
        classify_rework_stop(t, non_retryable_codes={"UNRECOVERABLE"})
        == ReworkStopReason.NON_RETRYABLE
    )
    assert (
        classify_rework_stop(t, non_retryable_codes=("UNRECOVERABLE",))
        == ReworkStopReason.NON_RETRYABLE
    )


def test_classify_explicit_non_retryable_mark_on_defect():
    t = _traveler(
        rework_count=1,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", "QUALITY_FAIL", details="non_retryable=true"),
        ],
    )
    assert classify_rework_stop(t) == ReworkStopReason.NON_RETRYABLE


def test_classify_empty_or_missing_defects_do_not_repeat():
    empty = _traveler(rework_count=1, max_rework=3, quality_reports=[])
    assert classify_rework_stop(empty, stop_on_repeated_defect=True) is None

    missing = _traveler(
        rework_count=2,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", None),
            _fail_report("qr_2", None),
        ],
    )
    assert classify_rework_stop(missing, stop_on_repeated_defect=True) is None

    mixed = _traveler(
        rework_count=2,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", "QUALITY_FAIL"),
            _fail_report("qr_2", None),
        ],
    )
    assert classify_rework_stop(mixed, stop_on_repeated_defect=True) is None


def test_classify_max_rework_zero_is_exhausted():
    t = _traveler(rework_count=0, max_rework=0, quality_reports=[])
    assert classify_rework_stop(t) == ReworkStopReason.EXHAUSTED
    after_fail = _traveler(
        rework_count=1,
        max_rework=0,
        quality_reports=[_fail_report("qr_1", "QUALITY_FAIL")],
    )
    assert classify_rework_stop(after_fail) == ReworkStopReason.EXHAUSTED


def test_classify_is_deterministic_and_does_not_mutate():
    t = _traveler(
        rework_count=2,
        max_rework=3,
        quality_reports=[
            _fail_report("qr_1", "QUALITY_FAIL"),
            _fail_report("qr_2", "QUALITY_FAIL"),
        ],
    )
    snapshot = t.model_dump()
    first = classify_rework_stop(t, stop_on_repeated_defect=True)
    second = classify_rework_stop(t, stop_on_repeated_defect=True)
    assert first == second == ReworkStopReason.REPEATED_DEFECT
    assert t.model_dump() == snapshot


def test_quality_default_exhaustion_records_exhausted_reason():
    t = _traveler(rework_count=2, max_rework=3)
    t.quality_reports = [
        _fail_report("qr_prev_1", "QUALITY_FAIL"),
        _fail_report("qr_prev_2", "QUALITY_FAIL"),
    ]
    out = run_quality(t)
    assert out.status == TravelerStatus.ESCALATED
    assert out.rework_count == 3
    assert out.last_defect is not None
    assert "rework_stop_reason=exhausted" in out.last_defect.details
    assert any(
        e.action == "rework_stop" and "rework_stop_reason=exhausted" in e.detail
        for e in out.audit
    )


def test_quality_opt_in_repeated_defect_escalates_early_and_records_reason():
    first = run_quality(
        _traveler(),
        stop_on_repeated_defect=True,
    )
    assert first.status == TravelerStatus.REWORK
    assert first.rework_count == 1
    second = run_quality(first, stop_on_repeated_defect=True)
    assert second.status == TravelerStatus.ESCALATED
    assert second.rework_count == 2
    assert second.rework_count < second.max_rework
    assert second.last_defect is not None
    assert "rework_stop_reason=repeated_defect" in second.last_defect.details
    assert "repeated_defect_code=QUALITY_FAIL" in second.last_defect.details
    assert any(
        e.action == "rework_stop" and "repeated_defect" in e.detail for e in second.audit
    )


def test_quality_default_same_code_keeps_reworking_until_max():
    t = _traveler()
    t = run_quality(t)
    assert t.status == TravelerStatus.REWORK
    t = run_quality(t)
    assert t.status == TravelerStatus.REWORK
    t = run_quality(t)
    assert t.status == TravelerStatus.ESCALATED
    assert t.rework_count == 3
    assert t.last_defect is not None
    assert "rework_stop_reason=exhausted" in t.last_defect.details


def test_quality_non_retryable_escalates_on_first_fail():
    out = run_quality(
        _traveler(payload={"assembled": True, "force_quality": "FAIL", "quality_defect_code": "UNRECOVERABLE"}),
        non_retryable_codes=("UNRECOVERABLE",),
    )
    assert out.status == TravelerStatus.ESCALATED
    assert out.rework_count == 1
    assert out.last_defect is not None
    assert out.last_defect.code == "UNRECOVERABLE"
    assert "rework_stop_reason=non_retryable" in out.last_defect.details


def test_trajectory_surfaces_recorded_stop_reason():
    t = _traveler()
    t = run_quality(t)
    t = run_quality(t)
    t = run_quality(t)
    assert t.status == TravelerStatus.ESCALATED
    trajectory = build_trajectory(t)
    fail_events = [e for e in trajectory.events if e.kind == "quality" and e.decision == "FAIL"]
    assert fail_events
    last_details = fail_events[-1].details["defect"]["details"]
    assert "rework_stop_reason=exhausted" in last_details
    audit_events = [e for e in trajectory.events if e.kind == "audit"]
    assert any("rework_stop_reason=exhausted" in (e.summary or "") for e in audit_events)
    text = format_trajectory_text(trajectory)
    assert "rework_stop_reason=exhausted" in text
