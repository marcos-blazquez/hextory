"""Shared HTTP traveler JSON projection (DES-0004 / DES-0005 parity).

On-prem FastAPI and AWS Lambda both return this read-only summary. Existing
fields stay unchanged; ``artifact_refs`` and ``quality_reports`` are additive.
Secret-looking keys in artifact metadata / eval digest JSON and quality-report
details are replaced with ``***`` via the domain trajectory redaction helper.
"""

from __future__ import annotations

import json
from typing import Any

from src.domain.trajectory import redact_secrets
from src.domain.traveler import DigitalTraveler


def _redact_json_text(text: str) -> str:
    """Redact secret-named keys inside a JSON object/array string.

    Non-JSON text is returned unchanged so SHA-256 digests and free-text
    defect details keep their original encoding.
    """
    if not text:
        return text
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(data, (dict, list)):
        return text
    redacted = redact_secrets(data)
    if redacted == data:
        return text
    return json.dumps(
        redacted,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def serialize_artifact_refs(traveler: DigitalTraveler) -> list[dict[str, Any]]:
    """Serialize ``traveler.artifact_refs`` with secret-key redaction."""
    out: list[dict[str, Any]] = []
    for ref in traveler.artifact_refs:
        dumped = ref.model_dump(mode="json")
        redacted = redact_secrets(dumped)
        if not isinstance(redacted, dict):
            redacted = dumped
        digest = redacted.get("digest")
        if isinstance(digest, str):
            redacted["digest"] = _redact_json_text(digest)
        metadata = redacted.get("metadata")
        if isinstance(metadata, (dict, list)):
            redacted["metadata"] = redact_secrets(metadata)
        elif isinstance(metadata, str):
            redacted["metadata"] = _redact_json_text(metadata)
        out.append(redacted)
    return out


def serialize_quality_reports(traveler: DigitalTraveler) -> list[dict[str, Any]]:
    """Serialize ``traveler.quality_reports`` with secret-key redaction."""
    out: list[dict[str, Any]] = []
    for report in traveler.quality_reports:
        dumped = report.model_dump(mode="json")
        redacted = redact_secrets(dumped)
        if not isinstance(redacted, dict):
            redacted = dumped
        defect = redacted.get("defect")
        if isinstance(defect, dict):
            details = defect.get("details")
            if isinstance(details, str):
                defect["details"] = _redact_json_text(details)
            elif isinstance(details, (dict, list)):
                defect["details"] = redact_secrets(details)
        out.append(redacted)
    return out


def traveler_summary(
    traveler: DigitalTraveler, *, denied: bool = False, reason: str = ""
) -> dict[str, Any]:
    """JSON shape aligned with local CLI / HTTP traveler fields (parity)."""
    deny_reason = reason
    if not deny_reason and traveler.status.value == "denied":
        for ev in reversed(traveler.routing_history):
            if ev.decision.value == "deny":
                deny_reason = ev.notes
                break
    return {
        "traveler_id": traveler.traveler_id,
        "status": traveler.status.value,
        "sdd_id": traveler.sdd_id,
        "workflow_id": traveler.workflow_id,
        "rework_count": traveler.rework_count,
        "max_rework": traveler.max_rework,
        "checkpoint_ref": traveler.checkpoint_ref,
        "denied": denied or traveler.status.value == "denied",
        "reason": deny_reason,
        "routing_history": [
            {
                "seq": e.seq,
                "node_id": e.node_id,
                "decision": e.decision.value,
                "notes": e.notes,
            }
            for e in traveler.routing_history
        ],
        "payload": traveler.payload,
        "artifact_refs": serialize_artifact_refs(traveler),
        "quality_reports": serialize_quality_reports(traveler),
    }
