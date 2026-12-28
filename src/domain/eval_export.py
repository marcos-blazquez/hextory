"""Offline eval-dataset projection for persisted factory runs (DES-0002).

Pure domain: pydantic + stdlib only. Reuses trajectory secret redaction,
``eval_score`` artifact digests, ``rework_stop_reason`` tokens, and the
packaging ``manifest_digest``. Never imports adapters.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Literal, Optional, Sequence

from src.domain.trajectory import (
    build_trajectory,
    redact_secrets,
    scrub_secret_values,
    secret_texts,
)
from src.domain.traveler import DigitalTraveler
from src.ports.eval import EVAL_ARTIFACT_KIND, decode_eval_digest

EvalExportPreset = Literal["generic", "langsmith", "langfuse"]
PRESETS: tuple[str, ...] = ("generic", "langsmith", "langfuse")

_STOP_REASON_RE = re.compile(r"rework_stop_reason=([A-Za-z0-9_]+)")


def _normalize_preset(preset: str) -> str:
    key = (preset or "generic").strip().lower()
    if key not in PRESETS:
        raise ValueError(f"unknown eval-export preset {preset!r}; choose {', '.join(PRESETS)}")
    return key


def _parse_stop_reason(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    match = _STOP_REASON_RE.search(text)
    return match.group(1) if match else None


def extract_rework_stop_reason(traveler: DigitalTraveler) -> Optional[str]:
    """Return the recorded rework stop reason, or None when the run did not stop."""
    if traveler.last_defect is not None:
        found = _parse_stop_reason(traveler.last_defect.details)
        if found:
            return found
    for report in reversed(traveler.quality_reports):
        if report.defect is not None:
            found = _parse_stop_reason(report.defect.details)
            if found:
                return found
    for event in reversed(traveler.audit):
        found = _parse_stop_reason(event.detail)
        if found:
            return found
    for routing in reversed(traveler.routing_history):
        found = _parse_stop_reason(routing.notes)
        if found:
            return found
    return None


def extract_eval_scores(traveler: DigitalTraveler) -> list[dict[str, Any]]:
    """Decode ``kind="eval_score"`` artifacts into canonical score objects."""
    scores: list[dict[str, Any]] = []
    for artifact in traveler.artifact_refs:
        if artifact.kind != EVAL_ARTIFACT_KIND:
            continue
        doc = decode_eval_digest(artifact.digest) or {}
        entry: dict[str, Any] = {
            "scorer": doc.get("scorer") or artifact.uri.rsplit("/", 1)[-1],
            "score": doc.get("score"),
            "threshold": doc.get("threshold"),
            "passed": doc.get("passed"),
        }
        if doc.get("schema") is not None:
            entry["schema"] = doc.get("schema")
        if "details" in doc:
            entry["details"] = doc.get("details")
        scores.append(entry)
    return scores


def extract_manifest_digest(traveler: DigitalTraveler) -> Optional[str]:
    """Prefer payload digest, then the packaging ``kind="manifest"`` artifact."""
    payload_digest = traveler.payload.get("artifact_manifest_digest")
    if isinstance(payload_digest, str) and payload_digest:
        return payload_digest
    nested = traveler.payload.get("artifact_manifest")
    if isinstance(nested, dict):
        nested_digest = nested.get("manifest_digest")
        if isinstance(nested_digest, str) and nested_digest:
            return nested_digest
    for artifact in traveler.artifact_refs:
        if artifact.kind == "manifest" and artifact.digest:
            return artifact.digest
    return None


def _traveler_secret_blobs(traveler: DigitalTraveler) -> list[Any]:
    blobs: list[Any] = [
        dict(traveler.payload),
        [report.model_dump(mode="json") for report in traveler.quality_reports],
        [artifact.model_dump(mode="json") for artifact in traveler.artifact_refs],
        [event.model_dump(mode="json") for event in traveler.audit],
        [event.model_dump(mode="json") for event in traveler.routing_history],
    ]
    if traveler.last_defect is not None:
        blobs.append(traveler.last_defect.model_dump(mode="json"))
    return blobs


def _redact_tree(value: Any, secrets: Sequence[str]) -> Any:
    return scrub_secret_values(redact_secrets(value), secrets)


def _run_input(traveler: DigitalTraveler) -> dict[str, Any]:
    return dict(traveler.payload)


def _run_output(
    traveler: DigitalTraveler,
    *,
    eval_scores: list[dict[str, Any]],
    rework_stop_reason: Optional[str],
    manifest_digest: Optional[str],
) -> dict[str, Any]:
    last_quality = None
    if traveler.quality_reports:
        last_quality = traveler.quality_reports[-1].result.value
    last_defect = (
        traveler.last_defect.model_dump(mode="json") if traveler.last_defect else None
    )
    return {
        "status": traveler.status.value,
        "rework_count": traveler.rework_count,
        "max_rework": traveler.max_rework,
        "rework_stop_reason": rework_stop_reason,
        "last_quality_result": last_quality,
        "last_defect": last_defect,
        "eval_scores": eval_scores,
        "manifest_digest": manifest_digest,
        "artifact_kinds": [artifact.kind for artifact in traveler.artifact_refs],
    }


def _langfuse_scores(eval_scores: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    mapped: list[dict[str, Any]] = []
    for score in eval_scores:
        mapped.append(
            {
                "name": score.get("scorer"),
                "value": score.get("score"),
                "threshold": score.get("threshold"),
                "passed": score.get("passed"),
            }
        )
    return mapped


def _canonical_fields(traveler: DigitalTraveler) -> dict[str, Any]:
    eval_scores = extract_eval_scores(traveler)
    reason = extract_rework_stop_reason(traveler)
    digest = extract_manifest_digest(traveler)
    trajectory = build_trajectory(traveler, audit_events=traveler.audit)
    return {
        "traveler_id": traveler.traveler_id,
        "workflow_id": traveler.workflow_id,
        "sdd_id": traveler.sdd_id,
        "status": traveler.status.value,
        "rework_count": traveler.rework_count,
        "max_rework": traveler.max_rework,
        "rework_stop_reason": reason,
        "eval_scores": eval_scores,
        "manifest_digest": digest,
        "trajectory_event_count": len(trajectory.events),
        "input": _run_input(traveler),
        "output": _run_output(
            traveler,
            eval_scores=eval_scores,
            rework_stop_reason=reason,
            manifest_digest=digest,
        ),
    }


def build_eval_dataset_record(
    traveler: DigitalTraveler,
    *,
    preset: str = "generic",
) -> dict[str, Any]:
    """Project one traveler into a redacted dataset record for ``preset``."""
    key = _normalize_preset(preset)
    fields = _canonical_fields(traveler)
    secrets = secret_texts(*_traveler_secret_blobs(traveler), fields)

    if key == "generic":
        record: dict[str, Any] = fields
    elif key == "langsmith":
        record = {
            "inputs": fields["input"],
            "outputs": fields["output"],
            "metadata": {
                "traveler_id": fields["traveler_id"],
                "workflow_id": fields["workflow_id"],
                "sdd_id": fields["sdd_id"],
                "status": fields["status"],
                "rework_stop_reason": fields["rework_stop_reason"],
                "eval_scores": fields["eval_scores"],
                "manifest_digest": fields["manifest_digest"],
            },
        }
    else:
        record = {
            "input": fields["input"],
            "expectedOutput": fields["output"],
            "metadata": {
                "traveler_id": fields["traveler_id"],
                "workflow_id": fields["workflow_id"],
                "sdd_id": fields["sdd_id"],
                "status": fields["status"],
                "rework_stop_reason": fields["rework_stop_reason"],
                "manifest_digest": fields["manifest_digest"],
            },
            "scores": _langfuse_scores(fields["eval_scores"]),
        }

    redacted = _redact_tree(record, secrets)
    return redacted if isinstance(redacted, dict) else {}


def canonical_json_line(record: dict[str, Any]) -> str:
    """One compact JSON object with sorted keys (JSONL line body)."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def export_eval_jsonl(
    travelers: Iterable[DigitalTraveler],
    *,
    preset: str = "generic",
) -> str:
    """Serialize travelers as deterministic newline-delimited JSON."""
    key = _normalize_preset(preset)
    lines = [
        canonical_json_line(build_eval_dataset_record(traveler, preset=key))
        for traveler in travelers
    ]
    if not lines:
        return ""
    return "\n".join(lines) + "\n"
