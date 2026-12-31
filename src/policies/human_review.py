"""Human-review driver, outcome policy, and pause helpers (DES-0012).

Pure module: injected ``HumanReviewPort``, ``Clock``, ``Redactor``, and
``MetricsPort``. No adapter, HTTP, or provider imports.

DES-0012-J: approve→pass; rework→rework policy; reject / timeout / error /
unknown → escalate with ``rework_count`` unchanged.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.redaction import Redactor
from src.policies.rework import should_escalate
from src.policies.station_config import validate_node_config
from src.ports.clock import Clock, SystemClock
from src.ports.human_review import (
    DEFAULT_DEADLINE_S,
    HUMAN_REVIEW_PAYLOAD_KEY,
    KNOWN_DECISIONS,
    MAX_DEADLINE_S,
    MIN_DEADLINE_S,
    HumanReviewPort,
    ReviewError,
    ReviewHandle,
    ReviewSpec,
    ReviewStatus,
    artifact_ref_for_handle,
)
from src.ports.metrics import MetricsPort, NoOpMetrics, SafeMetrics

METRIC_HUMAN_REVIEWS_TOTAL = "hextory_human_reviews_total"

__all__ = [
    "HUMAN_REVIEW_PAYLOAD_KEY",
    "METRIC_HUMAN_REVIEWS_TOTAL",
    "apply_review_decision",
    "default_review_idempotency_key",
    "map_review_outcome",
    "pending_human_review",
    "pending_human_review_node",
    "run_human_review",
]


def default_review_idempotency_key(traveler_id: str, station: str, attempt: int) -> str:
    """DES-0012-M: ``sha256(traveler_id, station, attempt)``."""
    raw = f"{traveler_id}\0{station}\0{int(attempt)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def pending_human_review(traveler: DigitalTraveler) -> Optional[dict[str, Any]]:
    raw = traveler.payload.get(HUMAN_REVIEW_PAYLOAD_KEY)
    if isinstance(raw, dict) and raw.get("state") == "pending":
        return raw
    return None


def pending_human_review_node(traveler: DigitalTraveler) -> Optional[str]:
    pending = pending_human_review(traveler)
    if not pending:
        return None
    station = pending.get("station")
    return str(station) if station else None


def map_review_outcome(
    status: ReviewStatus | ReviewError | None,
) -> tuple[Optional[RoutingDecision], str]:
    """Map a poll result onto a RoutingDecision. ``None`` means stay paused."""
    if status is None:
        return RoutingDecision.ESCALATE, "human_review state=error outcome=escalate"
    if isinstance(status, ReviewError):
        return RoutingDecision.ESCALATE, f"human_review state=error outcome=escalate code={status.code}"
    state = str(status.state)
    if state == "pending":
        return None, "human_review pending"
    if state == "decided":
        decision = str(status.decision or "")
        if decision == "approve":
            return RoutingDecision.PASS, "human_review decision=approve outcome=pass"
        if decision == "rework":
            return RoutingDecision.REWORK, "human_review decision=rework outcome=rework"
        if decision == "reject":
            return RoutingDecision.ESCALATE, "human_review decision=reject outcome=escalate"
        return RoutingDecision.ESCALATE, "human_review decision=unknown outcome=escalate"
    if state in {"timed_out", "cancelled"}:
        return RoutingDecision.ESCALATE, f"human_review state={state} outcome=escalate"
    return RoutingDecision.ESCALATE, f"human_review state=unknown outcome=escalate"


def _parse_deadline(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            return raw.replace(tzinfo=timezone.utc)
        return raw
    if not raw:
        return None
    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _deadline_iso(clock: Clock, deadline_s: int) -> str:
    when = clock.now() + timedelta(seconds=int(deadline_s))
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clamp_deadline(value: Any) -> int:
    try:
        deadline = int(value)
    except (TypeError, ValueError):
        deadline = DEFAULT_DEADLINE_S
    return max(MIN_DEADLINE_S, min(deadline, MAX_DEADLINE_S))


def _metric(
    metrics: MetricsPort,
    *,
    workflow_id: str,
    status: str,
) -> None:
    metrics.increment(
        METRIC_HUMAN_REVIEWS_TOTAL,
        labels={"workflow_id": workflow_id, "status": status},
    )


def _store_pause(
    traveler: DigitalTraveler,
    *,
    station: str,
    attempt: int,
    handle: ReviewHandle,
    deadline_at: str,
    state: str,
    applied: bool = False,
) -> None:
    traveler.payload = {
        **traveler.payload,
        HUMAN_REVIEW_PAYLOAD_KEY: {
            "station": station,
            "attempt": attempt,
            "handle": handle.model_dump(),
            "deadline_at": deadline_at,
            "state": state,
            "applied": applied,
        },
    }


def apply_review_decision(
    traveler: DigitalTraveler,
    status: ReviewStatus,
    *,
    node_id: str,
    rework_node: str = "assembly",
    redactor: Optional[Redactor] = None,
) -> DigitalTraveler:
    """Apply a decided review once. Repeat apply does not increment rework_count."""
    redactor = redactor or Redactor()
    pause = traveler.payload.get(HUMAN_REVIEW_PAYLOAD_KEY)
    if isinstance(pause, dict) and pause.get("applied") is True:
        return traveler

    decision, notes = map_review_outcome(status)
    comment = redactor.redact(status.comment)
    if comment:
        notes = f"{notes} comment={comment}"
    notes = redactor.redact(notes)

    if decision is None:
        return traveler

    def _mark_applied(state: str) -> None:
        current = traveler.payload.get(HUMAN_REVIEW_PAYLOAD_KEY)
        base = dict(current) if isinstance(current, dict) else {"station": node_id}
        traveler.payload = {
            **traveler.payload,
            HUMAN_REVIEW_PAYLOAD_KEY: {**base, "state": state, "applied": True},
        }

    if decision == RoutingDecision.PASS:
        traveler.append_routing(node_id=node_id, decision=RoutingDecision.PASS, notes=notes)
        _mark_applied("decided")
        traveler.touch()
        return traveler

    if decision == RoutingDecision.REWORK:
        traveler.rework_count += 1
        if should_escalate(traveler):
            traveler.status = TravelerStatus.ESCALATED
            traveler.append_routing(
                node_id=node_id,
                decision=RoutingDecision.ESCALATE,
                notes=redactor.redact(
                    f"{notes} max_rework={traveler.max_rework} exceeded rework_stop_reason=exhausted"
                ),
            )
        else:
            traveler.status = TravelerStatus.REWORK
            traveler.append_routing(
                node_id=node_id,
                decision=RoutingDecision.REWORK,
                notes=redactor.redact(f"{notes} route to {rework_node}"),
            )
        _mark_applied("applied")
        traveler.touch()
        return traveler

    traveler.status = TravelerStatus.ESCALATED
    traveler.append_routing(node_id=node_id, decision=RoutingDecision.ESCALATE, notes=notes)
    _mark_applied(str(status.state))
    traveler.touch()
    return traveler


def run_human_review(
    traveler: DigitalTraveler,
    port: HumanReviewPort,
    *,
    node_id: str = "human_review",
    config: Optional[dict[str, Any]] = None,
    clock: Optional[Clock] = None,
    redactor: Optional[Redactor] = None,
    metrics: Optional[MetricsPort] = None,
    workflow_id: Optional[str] = None,
) -> DigitalTraveler:
    """First visit requests and parks; resume polls once (DES-0012-K / Q-SKC-6)."""
    clock = clock or SystemClock()
    redactor = redactor or Redactor()
    metrics = SafeMetrics(metrics or NoOpMetrics())
    wf_id = workflow_id or traveler.workflow_id
    resolved = validate_node_config("human_review", config or {})
    rework_node = str(resolved.get("rework_node") or "assembly")
    pause = traveler.payload.get(HUMAN_REVIEW_PAYLOAD_KEY)
    pending_here = (
        isinstance(pause, dict)
        and pause.get("state") == "pending"
        and pause.get("station") == node_id
    )

    if pending_here:
        return _resume_pending(
            traveler,
            port,
            node_id=node_id,
            pause=pause,
            clock=clock,
            redactor=redactor,
            metrics=metrics,
            workflow_id=wf_id,
            rework_node=rework_node,
        )

    traveler.append_routing(
        node_id=node_id,
        decision=RoutingDecision.ENTER,
        notes="human_review entered",
    )
    attempt = int(traveler.rework_count)
    if isinstance(pause, dict) and pause.get("applied"):
        attempt = int(pause.get("attempt") or 0) + 1
    instructions = redactor.redact(str(resolved.get("instructions") or ""))
    assignee = str(resolved.get("assignee") or "") or None
    role = str(resolved.get("role") or "") or None
    deadline_s = _clamp_deadline(resolved.get("deadline_s", DEFAULT_DEADLINE_S))
    spec = ReviewSpec(
        instructions=instructions,
        assignee=assignee,
        role=role,
        deadline_s=deadline_s,
        idempotency_key=default_review_idempotency_key(traveler.traveler_id, node_id, attempt),
        traveler_id=traveler.traveler_id,
        station=node_id,
        attempt=attempt,
        workflow_id=wf_id,
    )
    try:
        handle = port.request(spec)
    except ReviewError as err:
        _metric(metrics, workflow_id=wf_id, status="error")
        traveler.status = TravelerStatus.ESCALATED
        traveler.append_routing(
            node_id=node_id,
            decision=RoutingDecision.ESCALATE,
            notes=redactor.redact(f"human_review state=error outcome=escalate code={err.code}"),
        )
        traveler.touch()
        return traveler

    deadline_at = _deadline_iso(clock, deadline_s)
    _store_pause(
        traveler,
        station=node_id,
        attempt=attempt,
        handle=handle,
        deadline_at=deadline_at,
        state="pending",
    )
    traveler.artifact_refs = [
        *traveler.artifact_refs,
        artifact_ref_for_handle(handle, station=node_id),
    ]
    hint = ""
    if assignee:
        hint += f" assignee={assignee}"
    if role:
        hint += f" role={role}"
    traveler.append_routing(
        node_id=node_id,
        decision=RoutingDecision.ENTER,
        notes=redactor.redact(
            f"human_review pending handle={handle.adapter}:{handle.review_id}{hint}"
        ),
    )
    _metric(metrics, workflow_id=wf_id, status="pending")
    traveler.touch()
    return traveler


def _resume_pending(
    traveler: DigitalTraveler,
    port: HumanReviewPort,
    *,
    node_id: str,
    pause: dict[str, Any],
    clock: Clock,
    redactor: Redactor,
    metrics: MetricsPort,
    workflow_id: str,
    rework_node: str,
) -> DigitalTraveler:
    handle = ReviewHandle.model_validate(pause["handle"])
    deadline = _parse_deadline(pause.get("deadline_at"))
    now = clock.now()
    if deadline is not None and now >= deadline:
        try:
            port.cancel(handle)
        except ReviewError:
            pass
        status = ReviewStatus(state="timed_out")
        _metric(metrics, workflow_id=workflow_id, status="timed_out")
        return apply_review_decision(
            traveler,
            status,
            node_id=node_id,
            rework_node=rework_node,
            redactor=redactor,
        )

    try:
        status = port.poll(handle)
    except ReviewError as err:
        _metric(metrics, workflow_id=workflow_id, status="error")
        return apply_review_decision(
            traveler,
            ReviewStatus(state="unknown", comment=redactor.redact(err.message)),
            node_id=node_id,
            rework_node=rework_node,
            redactor=redactor,
        )

    status = status.model_copy(update={"comment": redactor.redact(status.comment)})
    if str(status.state) == "pending":
        traveler.touch()
        return traveler
    metric_status = str(status.decision or status.state)
    if metric_status not in KNOWN_DECISIONS and metric_status not in {
        "timed_out",
        "cancelled",
        "error",
    }:
        metric_status = "error"
    _metric(metrics, workflow_id=workflow_id, status=metric_status)
    return apply_review_decision(
        traveler,
        status,
        node_id=node_id,
        rework_node=rework_node,
        redactor=redactor,
    )
