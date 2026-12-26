"""quality_manager — evaluate acceptance; PASS/FAIL + defect report.

Pure department. Controlled via payload flags for first-slice tests:
  payload["force_quality"] = "PASS" | "FAIL"
  payload["fail_until_rework"] = N  → FAIL while rework_count < N, else PASS
  payload["quality_defect_code"] / payload["quality_defect_codes"] → defect code
  payload["quality_non_retryable"] → mark the defect non-retryable
  payload["llm_assist"] + injected LlmPort → optional short note (does not
    override force_quality / fail_until decisions).

Optional ``eval_port``: when configured, scores the traveler, records each
result as ``ArtifactRef(kind="eval_score")`` plus an audit event, and turns
any ``score < threshold`` into FAIL so existing rework/escalation applies.
When ``eval_port`` is omitted, behavior is unchanged.

Optional rework-stop flags (defaults preserve existing routing):
  ``stop_on_repeated_defect=False``
  ``non_retryable_codes=()``
When escalation happens, audit + ``DefectReport.details`` record
``rework_stop_reason``.
"""

from __future__ import annotations

from typing import Iterable, Optional

from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.traveler import (
    AuditEvent,
    CriteriaResult,
    DefectReport,
    DigitalTraveler,
    QualityReport,
    utc_now,
)
from src.ports.eval import EvalPort, artifact_ref_for_eval
from src.ports.id_generator import IdGenerator, UuidGenerator
from src.ports.llm import LlmPort
from src.policies.rework import (
    ReworkStopReason,
    classify_rework_stop,
    repeated_defect_code,
)


NODE_ID = "quality"
DEFAULT_REWORK_NODE = "assembly"


def _decide_result(traveler: DigitalTraveler) -> QualityResult:
    force = traveler.payload.get("force_quality")
    if force == "PASS":
        return QualityResult.PASS
    if force == "FAIL":
        return QualityResult.FAIL
    fail_until = traveler.payload.get("fail_until_rework")
    if fail_until is not None:
        # FAIL while rework_count < fail_until (before increment on this FAIL).
        if traveler.rework_count < int(fail_until):
            return QualityResult.FAIL
        return QualityResult.PASS
    # Default: PASS when assembled.
    if traveler.payload.get("assembled"):
        return QualityResult.PASS
    return QualityResult.FAIL


def _defect_code(traveler: DigitalTraveler) -> str:
    codes = traveler.payload.get("quality_defect_codes")
    if isinstance(codes, (list, tuple)) and codes:
        idx = min(traveler.rework_count, len(codes) - 1)
        return str(codes[idx])
    override = traveler.payload.get("quality_defect_code")
    if override:
        return str(override)
    return "QUALITY_FAIL"


def _defect_details(traveler: DigitalTraveler) -> str:
    details = (
        f"force={traveler.payload.get('force_quality')} "
        f"fail_until={traveler.payload.get('fail_until_rework')} "
        f"rework_count={traveler.rework_count}"
    )
    if traveler.payload.get("quality_non_retryable"):
        details = f"{details} non_retryable=true"
    return details


def _record_eval(traveler: DigitalTraveler, eval_port: EvalPort) -> bool:
    """Score ``traveler``, append eval artifacts + audit. True if any score < threshold."""
    failed = False
    for result in eval_port.evaluate(traveler):
        traveler.artifact_refs = [
            *traveler.artifact_refs,
            artifact_ref_for_eval(traveler.traveler_id, result),
        ]
        traveler.audit = [
            *traveler.audit,
            AuditEvent(
                at=utc_now(),
                actor="quality",
                action="eval_score",
                detail=(
                    f"{result.scorer} score={result.score} "
                    f"threshold={result.threshold} passed={result.passed}"
                ),
            ),
        ]
        if result.score < result.threshold:
            failed = True
    return failed


def _replace_latest_defect(traveler: DigitalTraveler, defect: DefectReport) -> None:
    traveler.last_defect = defect
    if not traveler.quality_reports:
        return
    latest = traveler.quality_reports[-1]
    traveler.quality_reports = [
        *traveler.quality_reports[:-1],
        latest.model_copy(update={"defect": defect}),
    ]


def _record_stop_reason(
    traveler: DigitalTraveler,
    defect: DefectReport,
    reason: ReworkStopReason,
) -> DefectReport:
    extra = f"rework_stop_reason={reason.value}"
    if reason == ReworkStopReason.REPEATED_DEFECT:
        code = repeated_defect_code(traveler) or defect.code
        extra = f"{extra} repeated_defect_code={code}"
    details = f"{defect.details} {extra}".strip()
    updated = defect.model_copy(update={"details": details})
    _replace_latest_defect(traveler, updated)
    traveler.audit = [
        *traveler.audit,
        AuditEvent(
            at=utc_now(),
            actor="quality",
            action="rework_stop",
            detail=extra,
        ),
    ]
    return updated


def run_quality(
    traveler: DigitalTraveler,
    *,
    id_generator: IdGenerator | None = None,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> DigitalTraveler:
    ids = id_generator or UuidGenerator()
    traveler.status = TravelerStatus.QUALITY_CHECK
    traveler.append_routing(
        node_id=NODE_ID,
        decision=RoutingDecision.ENTER,
        notes="quality entered",
    )

    if llm is not None and traveler.payload.get("llm_assist"):
        prompt = (
            f"Quality review traveler={traveler.traveler_id} "
            f"product={traveler.payload.get('product', 'widget')} "
            f"assembled={traveler.payload.get('assembled')}"
        )
        note = llm.complete(prompt)
        traveler.payload = {**traveler.payload, "quality_llm_note": note}
        traveler.audit = [
            *traveler.audit,
            AuditEvent(
                at=utc_now(),
                actor="quality",
                action="llm_assist",
                detail=(note[:200] if note else "(empty)"),
            ),
        ]

    result = _decide_result(traveler)
    if eval_port is not None and _record_eval(traveler, eval_port):
        result = QualityResult.FAIL
    report_id = ids.new_id("qr_")

    if result == QualityResult.PASS:
        report = QualityReport(
            report_id=report_id,
            at=traveler.updated_at,
            result=QualityResult.PASS,
            criteria_results=[
                CriteriaResult(ac_id="AC-default", passed=True, detail="assembled ok"),
            ],
        )
        traveler.quality_reports = [*traveler.quality_reports, report]
        traveler.last_defect = None
        traveler.append_routing(
            node_id=NODE_ID,
            decision=RoutingDecision.PASS,
            notes="quality PASS",
        )
        return traveler

    # FAIL path
    defect = DefectReport(
        code=_defect_code(traveler),
        summary="Quality criteria not met",
        details=_defect_details(traveler),
        suggested_rework_node=DEFAULT_REWORK_NODE,
    )
    report = QualityReport(
        report_id=report_id,
        at=traveler.updated_at,
        result=QualityResult.FAIL,
        criteria_results=[
            CriteriaResult(ac_id="AC-default", passed=False, detail="failed"),
        ],
        defect=defect,
    )
    traveler.quality_reports = [*traveler.quality_reports, report]
    traveler.last_defect = defect
    traveler.rework_count += 1
    traveler.append_routing(
        node_id=NODE_ID,
        decision=RoutingDecision.FAIL,
        notes=f"quality FAIL rework_count={traveler.rework_count}/{traveler.max_rework}",
    )

    stop_reason = classify_rework_stop(
        traveler,
        non_retryable_codes=non_retryable_codes,
        stop_on_repeated_defect=stop_on_repeated_defect,
    )
    if stop_reason is not None:
        defect = _record_stop_reason(traveler, defect, stop_reason)
        traveler.status = TravelerStatus.ESCALATED
        notes = (
            f"max_rework={traveler.max_rework} exceeded"
            if stop_reason == ReworkStopReason.EXHAUSTED
            else f"rework_stop_reason={stop_reason.value}"
        )
        traveler.append_routing(
            node_id=NODE_ID,
            decision=RoutingDecision.ESCALATE,
            notes=notes,
        )
    else:
        traveler.status = TravelerStatus.REWORK
        traveler.append_routing(
            node_id=NODE_ID,
            decision=RoutingDecision.REWORK,
            notes=f"route to {defect.suggested_rework_node or DEFAULT_REWORK_NODE}",
        )
    traveler.touch()
    return traveler
