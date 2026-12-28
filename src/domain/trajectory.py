"""Read-only run trajectory projection (DES-0002 additive inspection).

Combines a DigitalTraveler's routing_history, quality_reports, artifact_refs
(including ``kind="eval_score"``), and optional audit events into one ordered
timeline. Pure domain: pydantic + stdlib only; never imports adapters.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Iterable, Literal, Optional, Sequence

from pydantic import BaseModel, Field

from src.domain.traveler import ArtifactRef, AuditEvent, DigitalTraveler

REDACTED = "***"

TrajectoryKind = Literal["route", "quality", "artifact", "eval_score", "audit"]

# Case-insensitive key patterns. Substring match so ``api_key``, ``API-KEY``,
# ``auth_token``, and ``db_password`` are all masked.
_SECRET_KEY_RE = re.compile(
    r"(secret|token|password|api[_-]?key|authorization|credential)",
    re.IGNORECASE,
)

# Stable kind rank used when timestamps tie. Routing is the timeline spine.
_KIND_RANK: dict[str, int] = {
    "route": 0,
    "quality": 1,
    "eval_score": 2,
    "artifact": 3,
    "audit": 4,
}

_EVAL_KIND = "eval_score"


class TrajectoryEvent(BaseModel):
    """One ordered step on a run trajectory."""

    seq: int
    timestamp: datetime
    kind: TrajectoryKind
    station: Optional[str] = None
    decision: Optional[str] = None
    status: Optional[str] = None
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class RunTrajectory(BaseModel):
    """Deterministic, redacted view of a factory run."""

    traveler_id: str
    workflow_id: str
    sdd_id: str
    status: str
    rework_count: int = 0
    max_rework: int = 0
    payload: dict[str, Any] = Field(default_factory=dict)
    events: list[TrajectoryEvent] = Field(default_factory=list)


def is_secret_key(key: Any) -> bool:
    """True when ``key`` matches secret/token/password/api_key/authorization/credential."""
    if not isinstance(key, str) or not key:
        return False
    return _SECRET_KEY_RE.search(key) is not None


def _collect_secret_values(value: Any, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            if is_secret_key(key):
                _collect_leaf_strings(inner, found)
            else:
                _collect_secret_values(inner, found)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_secret_values(item, found)


def _collect_leaf_strings(value: Any, found: list[str]) -> None:
    if isinstance(value, str):
        if value and value != REDACTED:
            found.append(value)
        return
    if isinstance(value, dict):
        for inner in value.values():
            _collect_leaf_strings(inner, found)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_leaf_strings(item, found)


def redact_secrets(value: Any) -> Any:
    """Return a copy of ``value`` with secret-keyed fields replaced by ``***``."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            if is_secret_key(key):
                out[str(key)] = REDACTED
            else:
                out[str(key)] = redact_secrets(inner)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, tuple):
        return [redact_secrets(item) for item in value]
    return value


def _secret_texts(*blobs: Any) -> list[str]:
    found: list[str] = []
    for blob in blobs:
        _collect_secret_values(blob, found)
    # Longest first so overlapping values redact completely.
    unique = sorted(set(found), key=lambda text: (-len(text), text))
    return unique


def secret_texts(*blobs: Any) -> list[str]:
    """Public alias: unique secret leaf strings found under secret-looking keys."""
    return _secret_texts(*blobs)


def scrub_secret_values(value: Any, secrets: Sequence[str]) -> Any:
    """Replace known secret strings inside ``value`` (keys already redacted or not)."""
    return _scrub_value(value, secrets)


def scrub_text(text: str, secrets: Sequence[str]) -> str:
    if not text:
        return text
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def _scrub_value(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, str):
        return scrub_text(value, secrets)
    if isinstance(value, dict):
        return {str(k): _scrub_value(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item, secrets) for item in value]
    return value


def _decode_eval_digest(digest: Optional[str]) -> Optional[dict[str, Any]]:
    if not digest:
        return None
    try:
        data = json.loads(digest)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _iso(ts: datetime) -> str:
    return ts.isoformat()


class _Draft(BaseModel):
    timestamp: datetime
    kind: TrajectoryKind
    station: Optional[str] = None
    decision: Optional[str] = None
    status: Optional[str] = None
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    source_seq: int = 0
    source_index: int = 0


def _route_drafts(traveler: DigitalTraveler) -> list[_Draft]:
    drafts: list[_Draft] = []
    for index, event in enumerate(traveler.routing_history):
        drafts.append(
            _Draft(
                timestamp=event.at,
                kind="route",
                station=event.node_id,
                decision=event.decision.value,
                status=event.decision.value,
                summary=event.notes or f"{event.node_id} {event.decision.value}",
                details={
                    "actor": event.actor,
                    "notes": event.notes,
                    "routing_seq": event.seq,
                    "node_id": event.node_id,
                    "decision": event.decision.value,
                },
                source_seq=event.seq,
                source_index=index,
            )
        )
    return drafts


def _quality_drafts(traveler: DigitalTraveler) -> list[_Draft]:
    drafts: list[_Draft] = []
    for index, report in enumerate(traveler.quality_reports):
        defect = report.defect.model_dump(mode="json") if report.defect else None
        summary = f"quality {report.result.value}"
        if report.defect is not None:
            summary = f"{summary}: {report.defect.summary}"
        drafts.append(
            _Draft(
                timestamp=report.at,
                kind="quality",
                station="quality",
                decision=report.result.value,
                status=report.result.value,
                summary=summary,
                details={
                    "report_id": report.report_id,
                    "result": report.result.value,
                    "criteria_results": [
                        c.model_dump(mode="json") for c in report.criteria_results
                    ],
                    "defect": defect,
                },
                source_seq=index + 1,
                source_index=index,
            )
        )
    return drafts


def _nth_audit_for_scorer(
    audits: Sequence[AuditEvent], scorer: Optional[str], occurrence: int
) -> Optional[AuditEvent]:
    seen = 0
    for event in audits:
        if event.action != "eval_score":
            continue
        if scorer and scorer not in (event.detail or ""):
            continue
        if seen == occurrence:
            return event
        seen += 1
    return None


def _quality_fail_timestamp(
    traveler: DigitalTraveler, artifact: ArtifactRef
) -> Optional[datetime]:
    report_id = artifact.digest
    if not report_id and "quality_fail_" in artifact.uri:
        report_id = artifact.uri.rsplit("quality_fail_", 1)[-1].removesuffix(".json")
    if not report_id:
        return None
    for report in traveler.quality_reports:
        if report.report_id == report_id:
            return report.at
    return None


def _assembly_timestamp(traveler: DigitalTraveler, artifact: ArtifactRef) -> Optional[datetime]:
    attempt: Optional[int] = None
    marker = "/assembly-"
    if marker in artifact.uri:
        tail = artifact.uri.rsplit(marker, 1)[-1]
        if tail.isdigit():
            attempt = int(tail)
    passes = [
        event
        for event in traveler.routing_history
        if event.node_id == "assembly" and event.decision.value == "pass"
    ]
    if attempt is not None and 0 <= attempt < len(passes):
        return passes[attempt].at
    if passes:
        return passes[-1].at
    return None


def _ship_timestamp(traveler: DigitalTraveler) -> Optional[datetime]:
    for event in reversed(traveler.routing_history):
        if event.node_id == "packaging" and event.decision.value == "ship":
            return event.at
    return None


def _artifact_timestamp(
    traveler: DigitalTraveler,
    artifact: ArtifactRef,
    *,
    audits: Sequence[AuditEvent],
    eval_occurrence: int,
    eval_doc: Optional[dict[str, Any]],
) -> datetime:
    if artifact.kind == _EVAL_KIND:
        scorer = None
        if eval_doc:
            raw = eval_doc.get("scorer")
            scorer = str(raw) if raw is not None else None
        matched = _nth_audit_for_scorer(audits, scorer, eval_occurrence)
        if matched is not None:
            return matched.at
        # Fall back to the quality report from the same visit when possible.
        if traveler.quality_reports:
            idx = min(eval_occurrence, len(traveler.quality_reports) - 1)
            return traveler.quality_reports[idx].at
    if artifact.kind in ("quality_fail", "defect"):
        ts = _quality_fail_timestamp(traveler, artifact)
        if ts is not None:
            return ts
    if artifact.kind == "assembly_output":
        ts = _assembly_timestamp(traveler, artifact)
        if ts is not None:
            return ts
    if artifact.kind == "ship_manifest":
        ts = _ship_timestamp(traveler)
        if ts is not None:
            return ts
    return traveler.updated_at


def _artifact_station(kind: str) -> Optional[str]:
    if kind == "assembly_output":
        return "assembly"
    if kind in ("quality_fail", "defect", _EVAL_KIND):
        return "quality"
    if kind == "ship_manifest":
        return "packaging"
    return None


def _artifact_drafts(
    traveler: DigitalTraveler, audits: Sequence[AuditEvent]
) -> list[_Draft]:
    drafts: list[_Draft] = []
    eval_seen: dict[str, int] = {}
    for index, artifact in enumerate(traveler.artifact_refs):
        eval_doc = (
            _decode_eval_digest(artifact.digest) if artifact.kind == _EVAL_KIND else None
        )
        occurrence = 0
        if artifact.kind == _EVAL_KIND:
            scorer_key = ""
            if eval_doc and eval_doc.get("scorer") is not None:
                scorer_key = str(eval_doc.get("scorer"))
            occurrence = eval_seen.get(scorer_key, 0)
            eval_seen[scorer_key] = occurrence + 1
        timestamp = _artifact_timestamp(
            traveler,
            artifact,
            audits=audits,
            eval_occurrence=occurrence,
            eval_doc=eval_doc,
        )
        if artifact.kind == _EVAL_KIND:
            details: dict[str, Any] = {
                "kind": artifact.kind,
                "uri": artifact.uri,
            }
            if eval_doc:
                details.update(
                    {
                        "scorer": eval_doc.get("scorer"),
                        "score": eval_doc.get("score"),
                        "threshold": eval_doc.get("threshold"),
                        "passed": eval_doc.get("passed"),
                        "schema": eval_doc.get("schema"),
                    }
                )
                if "details" in eval_doc:
                    details["eval_details"] = eval_doc.get("details")
            elif artifact.digest:
                details["digest"] = artifact.digest
            passed = details.get("passed")
            status = (
                "pass" if passed is True else "fail" if passed is False else None
            )
            scorer = details.get("scorer") or artifact.uri.rsplit("/", 1)[-1]
            score = details.get("score")
            threshold = details.get("threshold")
            passed_txt = (
                "true" if passed is True else "false" if passed is False else "?"
            )
            summary = (
                f"{scorer} score={score} threshold={threshold} passed={passed_txt}"
            )
            drafts.append(
                _Draft(
                    timestamp=timestamp,
                    kind="eval_score",
                    station="quality",
                    decision=status,
                    status=status,
                    summary=summary,
                    details=details,
                    source_seq=index + 1,
                    source_index=index,
                )
            )
            continue

        digest_value: Any = artifact.digest
        if artifact.digest:
            parsed = _decode_eval_digest(artifact.digest)
            if parsed is not None:
                digest_value = parsed
        drafts.append(
            _Draft(
                timestamp=timestamp,
                kind="artifact",
                station=_artifact_station(artifact.kind),
                decision=artifact.kind,
                status=artifact.kind,
                summary=f"{artifact.kind} {artifact.uri}",
                details={
                    "kind": artifact.kind,
                    "uri": artifact.uri,
                    "digest": digest_value,
                },
                source_seq=index + 1,
                source_index=index,
            )
        )
    return drafts


def _audit_drafts(audits: Sequence[AuditEvent]) -> list[_Draft]:
    drafts: list[_Draft] = []
    for index, event in enumerate(audits):
        drafts.append(
            _Draft(
                timestamp=event.at,
                kind="audit",
                station=event.actor,
                decision=event.action,
                status=event.action,
                summary=event.detail or event.action,
                details={
                    "actor": event.actor,
                    "action": event.action,
                    "detail": event.detail,
                },
                source_seq=index + 1,
                source_index=index,
            )
        )
    return drafts


def _sort_key(draft: _Draft) -> tuple:
    return (
        draft.timestamp,
        _KIND_RANK.get(draft.kind, 99),
        draft.source_seq,
        draft.source_index,
        draft.kind,
        draft.station or "",
        draft.summary,
    )


def _resolve_audits(
    traveler: DigitalTraveler, audit_events: Optional[Iterable[Any]]
) -> list[AuditEvent]:
    if audit_events is None:
        return list(traveler.audit)
    resolved: list[AuditEvent] = []
    for item in audit_events:
        if isinstance(item, AuditEvent):
            resolved.append(item)
        else:
            resolved.append(AuditEvent.model_validate(item))
    return resolved


def build_trajectory(
    traveler: DigitalTraveler,
    audit_events: Optional[Iterable[Any]] = None,
) -> RunTrajectory:
    """Project ``traveler`` (+ optional audit events) into a stable timeline.

    When ``audit_events`` is omitted, ``traveler.audit`` is used. Secret-looking
    keys in payload and event details are replaced with ``***``; matching secret
    values are also scrubbed from summaries and free-text details.
    """
    audits = _resolve_audits(traveler, audit_events)
    drafts = [
        *_route_drafts(traveler),
        *_quality_drafts(traveler),
        *_artifact_drafts(traveler, audits),
        *_audit_drafts(audits),
    ]
    drafts.sort(key=_sort_key)

    raw_payload = dict(traveler.payload)
    raw_details = [draft.details for draft in drafts]
    secrets = _secret_texts(raw_payload, raw_details, [a.model_dump(mode="json") for a in audits])

    events: list[TrajectoryEvent] = []
    for seq, draft in enumerate(drafts, start=1):
        details = _scrub_value(redact_secrets(draft.details), secrets)
        events.append(
            TrajectoryEvent(
                seq=seq,
                timestamp=draft.timestamp,
                kind=draft.kind,
                station=draft.station,
                decision=draft.decision,
                status=draft.status,
                summary=scrub_text(draft.summary, secrets),
                details=details if isinstance(details, dict) else {},
            )
        )

    payload = _scrub_value(redact_secrets(raw_payload), secrets)
    return RunTrajectory(
        traveler_id=traveler.traveler_id,
        workflow_id=traveler.workflow_id,
        sdd_id=traveler.sdd_id,
        status=traveler.status.value,
        rework_count=traveler.rework_count,
        max_rework=traveler.max_rework,
        payload=payload if isinstance(payload, dict) else {},
        events=events,
    )


def format_trajectory_text(trajectory: RunTrajectory) -> str:
    """Human-readable terminal rendering. Same traveler → same text."""
    lines = [
        f"traveler_id={trajectory.traveler_id}",
        f"workflow_id={trajectory.workflow_id}",
        f"sdd_id={trajectory.sdd_id}",
        f"status={trajectory.status}",
        f"rework_count={trajectory.rework_count}/{trajectory.max_rework}",
        "events:",
    ]
    for event in trajectory.events:
        station = event.station or "-"
        decision = event.decision or event.status or "-"
        lines.append(
            f"  [{event.seq}] {_iso(event.timestamp)} {event.kind} "
            f"{station}/{decision} — {event.summary}"
        )
        extras = _text_extras(event)
        if extras:
            lines.append(f"      {extras}")
    return "\n".join(lines) + "\n"


def _text_extras(event: TrajectoryEvent) -> str:
    details = event.details or {}
    parts: list[str] = []
    if event.kind == "quality":
        defect = details.get("defect")
        if isinstance(defect, dict):
            code = defect.get("code")
            if code:
                parts.append(f"defect={code}")
            suggested = defect.get("suggested_rework_node")
            if suggested:
                parts.append(f"rework_node={suggested}")
            details_text = defect.get("details") or ""
            if isinstance(details_text, str):
                for token in details_text.split():
                    if token.startswith("rework_stop_reason=") or token.startswith(
                        "repeated_defect_code="
                    ):
                        parts.append(token)
        report_id = details.get("report_id")
        if report_id:
            parts.append(f"report_id={report_id}")
    elif event.kind == "eval_score":
        for key in ("scorer", "score", "threshold", "passed", "uri"):
            if key in details and details[key] is not None:
                parts.append(f"{key}={details[key]}")
    elif event.kind == "artifact":
        kind = details.get("kind")
        uri = details.get("uri")
        if kind:
            parts.append(f"kind={kind}")
        if uri:
            parts.append(f"uri={uri}")
    elif event.kind == "audit":
        action = details.get("action")
        if action:
            parts.append(f"action={action}")
        detail = details.get("detail") or ""
        if isinstance(detail, str):
            for token in detail.split():
                if token.startswith("rework_stop_reason=") or token.startswith(
                    "repeated_defect_code="
                ):
                    parts.append(token)
    elif event.kind == "route":
        actor = details.get("actor")
        if actor:
            parts.append(f"actor={actor}")
    return " ".join(parts)


def trajectory_json(trajectory: RunTrajectory) -> str:
    """Canonical JSON (sorted keys) for byte-identical dumps."""
    return json.dumps(
        trajectory.model_dump(mode="json"),
        indent=2,
        sort_keys=True,
        ensure_ascii=False,
    ) + "\n"
