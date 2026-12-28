"""Stdlib OTLP/HTTP trace exporter for persisted factory runs.

Adapter-only: Python stdlib (``urllib.request``, ``json``, ``struct``,
``hashlib``, ``base64``) plus pure domain helpers. Never imported from ``src/``.
Converts a redacted ``RunTrajectory`` into an OTLP ``ExportTraceServiceRequest``
with a root run span and child station spans. Secrets and PII are stripped
before encode. Vendor presets cover LangSmith, Langfuse, and a generic collector.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import struct
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlparse

from src.domain.eval_export import extract_eval_scores, extract_rework_stop_reason
from src.domain.trajectory import (
    REDACTED,
    RunTrajectory,
    TrajectoryEvent,
    build_trajectory,
    redact_secrets,
    scrub_secret_values,
    secret_texts,
)
from src.domain.traveler import DigitalTraveler

logger = logging.getLogger(__name__)

PRESETS: tuple[str, ...] = ("generic", "langsmith", "langfuse")
FORMATS: tuple[str, ...] = ("json", "protobuf")

CONTENT_TYPE_JSON = "application/json"
CONTENT_TYPE_PROTOBUF = "application/x-protobuf"

LANGSMITH_DEFAULT_ENDPOINT = "https://api.smith.langchain.com/otel/v1/traces"
LANGFUSE_DEFAULT_BASE = "https://cloud.langfuse.com"
LANGFUSE_TRACES_PATH = "/api/public/otel/v1/traces"

SERVICE_NAME = "hextory"
SCOPE_NAME = "hextory.otlp"
SCOPE_VERSION = "0.1"

SPAN_KIND_INTERNAL = 1
STATUS_UNSET = 0
STATUS_OK = 1
STATUS_ERROR = 2

_EMAIL_RE = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
_PII_KEY_RE = re.compile(
    r"(^|[_\-.])(email|e[_-]?mail|phone|mobile|ssn|social[_-]?security)([_\-.]|$)",
    re.IGNORECASE,
)

_DEFAULT_TIMEOUT_SECONDS = 10.0


class OtlpExportError(Exception):
    """Raised when an OTLP export cannot be built or delivered."""


@dataclass(frozen=True)
class OtlpExportConfig:
    """Resolved vendor preset, wire format, endpoint, and request headers."""

    preset: str
    format: str
    endpoint: str
    headers: dict[str, str] = field(default_factory=dict)
    content_type: str = CONTENT_TYPE_JSON


@dataclass(frozen=True)
class OtlpExportResult:
    """Outcome of a dry-run or live OTLP export."""

    ok: bool
    dry_run: bool
    preset: str
    format: str
    endpoint: str
    content_type: str
    payload: bytes
    request: dict[str, Any]
    status_code: Optional[int] = None
    error: Optional[str] = None


def _normalize_preset(preset: str) -> str:
    key = (preset or "generic").strip().lower()
    if key not in PRESETS:
        raise OtlpExportError(
            f"unknown otlp-export preset {preset!r}; choose {', '.join(PRESETS)}"
        )
    return key


def _normalize_format(fmt: Optional[str], *, preset: str) -> str:
    if fmt:
        key = fmt.strip().lower()
        if key in ("proto", "pb", "x-protobuf"):
            key = "protobuf"
        if key not in FORMATS:
            raise OtlpExportError(
                f"unknown otlp-export format {fmt!r}; choose {', '.join(FORMATS)}"
            )
        return key
    if preset == "langsmith":
        return "protobuf"
    return "json"


def _env(environ: Optional[Mapping[str, str]], name: str, default: str = "") -> str:
    source = os.environ if environ is None else environ
    value = source.get(name)
    if value is None:
        return default
    return str(value)


def _langfuse_endpoint(environ: Optional[Mapping[str, str]]) -> str:
    explicit = _env(environ, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT").strip()
    if explicit:
        return explicit
    base = _env(environ, "LANGFUSE_BASE_URL", LANGFUSE_DEFAULT_BASE).strip() or LANGFUSE_DEFAULT_BASE
    return base.rstrip("/") + LANGFUSE_TRACES_PATH


def _basic_auth(public_key: str, secret_key: str) -> str:
    token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def resolve_export_config(
    *,
    preset: str = "generic",
    format: Optional[str] = None,
    endpoint: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    require_endpoint: bool = True,
) -> OtlpExportConfig:
    """Resolve preset defaults, env overrides, and vendor auth headers."""
    key = _normalize_preset(preset)
    wire = _normalize_format(format, preset=key)
    content_type = CONTENT_TYPE_PROTOBUF if wire == "protobuf" else CONTENT_TYPE_JSON

    resolved_endpoint = (endpoint or "").strip()
    if not resolved_endpoint:
        if key == "langsmith":
            resolved_endpoint = (
                _env(environ, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT").strip()
                or LANGSMITH_DEFAULT_ENDPOINT
            )
        elif key == "langfuse":
            resolved_endpoint = _langfuse_endpoint(environ)
        else:
            resolved_endpoint = _env(environ, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT").strip()

    if require_endpoint and not resolved_endpoint:
        raise OtlpExportError(
            "otlp-export endpoint required: pass --endpoint or set "
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
        )

    headers: dict[str, str] = {"Content-Type": content_type}
    if key == "langsmith":
        api_key = _env(environ, "LANGSMITH_API_KEY").strip()
        if api_key:
            headers["x-api-key"] = api_key
        project = _env(environ, "LANGSMITH_PROJECT").strip()
        if project:
            headers["Langsmith-Project"] = project
    elif key == "langfuse":
        public_key = _env(environ, "LANGFUSE_PUBLIC_KEY").strip()
        secret_key = _env(environ, "LANGFUSE_SECRET_KEY").strip()
        if public_key or secret_key:
            headers["Authorization"] = _basic_auth(public_key, secret_key)
        headers["x-langfuse-ingestion-version"] = "4"

    return OtlpExportConfig(
        preset=key,
        format=wire,
        endpoint=resolved_endpoint,
        headers=headers,
        content_type=content_type,
    )


def _nonzero_digest(seed: str, size: int) -> bytes:
    digest = hashlib.sha256(seed.encode("utf-8")).digest()[:size]
    if digest == b"\x00" * size:
        digest = digest[:-1] + b"\x01"
    return digest


def trace_id_for(traveler_id: str) -> bytes:
    """Deterministic 16-byte trace id derived from ``traveler_id``."""
    return _nonzero_digest(f"hextory.trace:{traveler_id}", 16)


def span_id_for(traveler_id: str, name: str) -> bytes:
    """Deterministic 8-byte span id derived from traveler id + span name."""
    return _nonzero_digest(f"hextory.span:{traveler_id}:{name}", 8)


def _hex(raw: bytes) -> str:
    return raw.hex()


def _unix_nano(ts: datetime) -> int:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return int(ts.timestamp() * 1_000_000_000)


def _is_pii_key(key: Any) -> bool:
    if not isinstance(key, str) or not key:
        return False
    return _PII_KEY_RE.search(key) is not None


def _scrub_pii(value: Any) -> Any:
    if isinstance(value, str):
        return _EMAIL_RE.sub(REDACTED, value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, inner in value.items():
            if _is_pii_key(key):
                out[str(key)] = REDACTED
            else:
                out[str(key)] = _scrub_pii(inner)
        return out
    if isinstance(value, list):
        return [_scrub_pii(item) for item in value]
    return value


def _redact_tree(value: Any, secrets: Sequence[str]) -> Any:
    return _scrub_pii(scrub_secret_values(redact_secrets(value), secrets))


def _json_attr(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _otlp_any(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int) and not isinstance(value, bool):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if value is None:
        return {"stringValue": ""}
    if isinstance(value, (dict, list)):
        return {"stringValue": _json_attr(value)}
    return {"stringValue": str(value)}


def _attr(key: str, value: Any) -> dict[str, Any]:
    return {"key": key, "value": _otlp_any(value)}


def _status_code(status: str) -> int:
    key = (status or "").strip().lower()
    if key == "shipped":
        return STATUS_OK
    if key in {"escalated", "denied"}:
        return STATUS_ERROR
    return STATUS_UNSET


def _event_end(events: Sequence[TrajectoryEvent], index: int, fallback: datetime) -> datetime:
    if index + 1 < len(events):
        nxt = events[index + 1].timestamp
        if nxt >= events[index].timestamp:
            return nxt
    return fallback if fallback >= events[index].timestamp else events[index].timestamp


def _station_events(trajectory: RunTrajectory) -> list[TrajectoryEvent]:
    """Station-like children: routing visits, quality defects, eval scores."""
    selected: list[TrajectoryEvent] = []
    for event in trajectory.events:
        if event.kind in {"route", "quality", "eval_score"}:
            selected.append(event)
    return selected


def _span_name(event: TrajectoryEvent) -> str:
    station = event.station or event.kind
    if event.kind == "route":
        return f"hextory.station.{station}"
    if event.kind == "quality":
        return "hextory.station.quality"
    if event.kind == "eval_score":
        scorer = ""
        raw = (event.details or {}).get("scorer")
        if raw:
            scorer = str(raw)
        return f"hextory.eval.{scorer or 'score'}"
    return f"hextory.{event.kind}.{station}"


def _collect_secrets(trajectory: RunTrajectory, traveler: Optional[DigitalTraveler]) -> list[str]:
    blobs: list[Any] = [trajectory.payload, [e.details for e in trajectory.events]]
    if traveler is not None:
        blobs.extend(
            [
                dict(traveler.payload),
                [report.model_dump(mode="json") for report in traveler.quality_reports],
                [artifact.model_dump(mode="json") for artifact in traveler.artifact_refs],
                [event.model_dump(mode="json") for event in traveler.audit],
                [event.model_dump(mode="json") for event in traveler.routing_history],
            ]
        )
        if traveler.last_defect is not None:
            blobs.append(traveler.last_defect.model_dump(mode="json"))
    return secret_texts(*blobs)


def _root_attributes(
    trajectory: RunTrajectory,
    *,
    traveler: Optional[DigitalTraveler],
    secrets: Sequence[str],
) -> list[dict[str, Any]]:
    attrs = [
        _attr("hextory.traveler_id", trajectory.traveler_id),
        _attr("hextory.workflow_id", trajectory.workflow_id),
        _attr("hextory.sdd_id", trajectory.sdd_id),
        _attr("hextory.status", trajectory.status),
        _attr("hextory.rework_count", int(trajectory.rework_count)),
        _attr("hextory.max_rework", int(trajectory.max_rework)),
        _attr("service.name", SERVICE_NAME),
    ]
    payload = _redact_tree(trajectory.payload, secrets)
    if isinstance(payload, dict) and payload:
        attrs.append(_attr("hextory.payload", payload))
    if traveler is not None:
        scores = _redact_tree(extract_eval_scores(traveler), secrets)
        if scores:
            attrs.append(_attr("hextory.eval_scores", scores))
        reason = extract_rework_stop_reason(traveler)
        if reason:
            attrs.append(_attr("hextory.rework_stop_reason", reason))
        if traveler.last_defect is not None:
            defect = _redact_tree(traveler.last_defect.model_dump(mode="json"), secrets)
            attrs.append(_attr("hextory.last_defect", defect))
    else:
        eval_events = [e for e in trajectory.events if e.kind == "eval_score"]
        if eval_events:
            scores = [
                {
                    "scorer": (e.details or {}).get("scorer"),
                    "score": (e.details or {}).get("score"),
                    "threshold": (e.details or {}).get("threshold"),
                    "passed": (e.details or {}).get("passed"),
                }
                for e in eval_events
            ]
            attrs.append(_attr("hextory.eval_scores", _redact_tree(scores, secrets)))
        quality_fails = [
            e for e in trajectory.events if e.kind == "quality" and e.status == "fail"
        ]
        if quality_fails:
            last = quality_fails[-1]
            defect = (last.details or {}).get("defect")
            if defect:
                attrs.append(_attr("hextory.last_defect", _redact_tree(defect, secrets)))
    return attrs


def _child_attributes(event: TrajectoryEvent, secrets: Sequence[str]) -> list[dict[str, Any]]:
    details = _redact_tree(event.details or {}, secrets)
    summary = _scrub_pii(event.summary or "")
    if isinstance(summary, str):
        for secret in secrets:
            if secret:
                summary = summary.replace(secret, REDACTED)
    attrs = [
        _attr("hextory.event.seq", int(event.seq)),
        _attr("hextory.event.kind", event.kind),
        _attr("hextory.station", event.station or ""),
        _attr("hextory.decision", event.decision or ""),
        _attr("hextory.status", event.status or ""),
        _attr("hextory.summary", summary if isinstance(summary, str) else ""),
    ]
    if isinstance(details, dict) and details:
        attrs.append(_attr("hextory.details", details))
        defect = details.get("defect")
        if isinstance(defect, dict):
            code = defect.get("code")
            if code:
                attrs.append(_attr("hextory.defect.code", str(code)))
            suggested = defect.get("suggested_rework_node")
            if suggested:
                attrs.append(_attr("hextory.defect.rework_node", str(suggested)))
        if event.kind == "eval_score":
            for key in ("scorer", "score", "threshold", "passed"):
                if key in details and details[key] is not None:
                    attrs.append(_attr(f"hextory.eval.{key}", details[key]))
    return attrs


def _span_dict(
    *,
    trace_id: bytes,
    span_id: bytes,
    parent_span_id: Optional[bytes],
    name: str,
    start: datetime,
    end: datetime,
    attributes: list[dict[str, Any]],
    status_code: int,
    status_message: str = "",
) -> dict[str, Any]:
    start_ns = _unix_nano(start)
    end_ns = _unix_nano(end)
    if end_ns < start_ns:
        end_ns = start_ns
    span: dict[str, Any] = {
        "traceId": _hex(trace_id),
        "spanId": _hex(span_id),
        "name": name,
        "kind": SPAN_KIND_INTERNAL,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attributes,
        "status": {"code": status_code},
    }
    if parent_span_id:
        span["parentSpanId"] = _hex(parent_span_id)
    if status_message:
        span["status"]["message"] = status_message
    return span


def trajectory_to_otlp_request(
    trajectory: RunTrajectory,
    *,
    traveler: Optional[DigitalTraveler] = None,
) -> dict[str, Any]:
    """Build a redacted OTLP ``ExportTraceServiceRequest`` JSON object."""
    secrets = _collect_secrets(trajectory, traveler)
    # Re-project through trajectory redaction if a traveler is supplied so
    # routing notes / defects stay consistent with the read-only timeline.
    if traveler is not None:
        trajectory = build_trajectory(traveler, audit_events=traveler.audit)
        secrets = _collect_secrets(trajectory, traveler)

    trace_id = trace_id_for(trajectory.traveler_id)
    root_span_id = span_id_for(trajectory.traveler_id, "run")
    children_src = _station_events(trajectory)
    if trajectory.events:
        start = trajectory.events[0].timestamp
        end = trajectory.events[-1].timestamp
    else:
        start = datetime.now(timezone.utc)
        end = start

    root = _span_dict(
        trace_id=trace_id,
        span_id=root_span_id,
        parent_span_id=None,
        name="hextory.run",
        start=start,
        end=end,
        attributes=_root_attributes(trajectory, traveler=traveler, secrets=secrets),
        status_code=_status_code(trajectory.status),
        status_message=trajectory.status,
    )

    spans = [root]
    for index, event in enumerate(children_src):
        child_end = _event_end(children_src, index, end)
        child_status = STATUS_UNSET
        if event.kind == "quality":
            child_status = STATUS_OK if event.status == "pass" else STATUS_ERROR
        elif event.kind == "eval_score":
            passed = (event.details or {}).get("passed")
            if passed is True:
                child_status = STATUS_OK
            elif passed is False:
                child_status = STATUS_ERROR
        elif event.decision in {"deny", "escalate", "fail"}:
            child_status = STATUS_ERROR
        elif event.decision in {"pass", "ship", "accept"}:
            child_status = STATUS_OK
        spans.append(
            _span_dict(
                trace_id=trace_id,
                span_id=span_id_for(
                    trajectory.traveler_id,
                    f"{event.kind}:{event.seq}:{event.station or ''}:{event.decision or ''}",
                ),
                parent_span_id=root_span_id,
                name=_span_name(event),
                start=event.timestamp,
                end=child_end,
                attributes=_child_attributes(event, secrets),
                status_code=child_status,
            )
        )

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", SERVICE_NAME),
                        _attr("hextory.workflow_id", trajectory.workflow_id),
                        _attr("hextory.sdd_id", trajectory.sdd_id),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": SCOPE_NAME, "version": SCOPE_VERSION},
                        "spans": spans,
                    }
                ],
            }
        ]
    }


def encode_otlp_json(request: Mapping[str, Any]) -> bytes:
    """Serialize an ExportTraceServiceRequest as OTLP/HTTP JSON."""
    return json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value & 0x7F)
    return bytes(out)


def _key(field: int, wire: int) -> bytes:
    return _varint((field << 3) | wire)


def _ld(field: int, payload: bytes) -> bytes:
    return _key(field, 2) + _varint(len(payload)) + payload


def _vf(field: int, value: int) -> bytes:
    return _key(field, 0) + _varint(value)


def _fixed64(field: int, value: int) -> bytes:
    return _key(field, 1) + struct.pack("<Q", value & ((1 << 64) - 1))


def _encode_any(value: Mapping[str, Any]) -> bytes:
    if "stringValue" in value:
        return _ld(1, str(value["stringValue"]).encode("utf-8"))
    if "boolValue" in value:
        return _vf(2, 1 if value["boolValue"] else 0)
    if "intValue" in value:
        return _vf(3, int(value["intValue"]))
    if "doubleValue" in value:
        packed = struct.pack("<d", float(value["doubleValue"]))
        return _key(4, 1) + packed
    return _ld(1, b"")


def _encode_kv(attr: Mapping[str, Any]) -> bytes:
    key = str(attr.get("key") or "").encode("utf-8")
    raw_value = attr.get("value") or {}
    if not isinstance(raw_value, Mapping):
        raw_value = {"stringValue": str(raw_value)}
    return _ld(1, key) + _ld(2, _encode_any(raw_value))


def _encode_status(status: Mapping[str, Any]) -> bytes:
    out = b""
    message = status.get("message")
    if message:
        out += _ld(2, str(message).encode("utf-8"))
    code = int(status.get("code") or 0)
    if code:
        out += _vf(3, code)
    return out


def _encode_span(span: Mapping[str, Any]) -> bytes:
    out = b""
    out += _ld(1, bytes.fromhex(str(span["traceId"])))
    out += _ld(2, bytes.fromhex(str(span["spanId"])))
    parent = span.get("parentSpanId")
    if parent:
        out += _ld(4, bytes.fromhex(str(parent)))
    out += _ld(5, str(span.get("name") or "").encode("utf-8"))
    out += _vf(6, int(span.get("kind") or SPAN_KIND_INTERNAL))
    out += _fixed64(7, int(span.get("startTimeUnixNano") or 0))
    out += _fixed64(8, int(span.get("endTimeUnixNano") or 0))
    for attr in span.get("attributes") or []:
        if isinstance(attr, Mapping):
            out += _ld(9, _encode_kv(attr))
    status = span.get("status") or {}
    if isinstance(status, Mapping) and status:
        encoded_status = _encode_status(status)
        if encoded_status:
            out += _ld(15, encoded_status)
    return out


def _encode_scope(scope: Mapping[str, Any]) -> bytes:
    out = b""
    name = scope.get("name")
    if name:
        out += _ld(1, str(name).encode("utf-8"))
    version = scope.get("version")
    if version:
        out += _ld(2, str(version).encode("utf-8"))
    return out


def encode_otlp_protobuf(request: Mapping[str, Any]) -> bytes:
    """Hand-encode an ExportTraceServiceRequest as OTLP/HTTP protobuf."""
    resource_spans_out = b""
    for resource_spans in request.get("resourceSpans") or []:
        if not isinstance(resource_spans, Mapping):
            continue
        rs = b""
        resource = resource_spans.get("resource") or {}
        if isinstance(resource, Mapping):
            resource_msg = b""
            for attr in resource.get("attributes") or []:
                if isinstance(attr, Mapping):
                    resource_msg += _ld(1, _encode_kv(attr))
            if resource_msg:
                rs += _ld(1, resource_msg)
        for scope_spans in resource_spans.get("scopeSpans") or []:
            if not isinstance(scope_spans, Mapping):
                continue
            ss = b""
            scope = scope_spans.get("scope") or {}
            if isinstance(scope, Mapping):
                encoded_scope = _encode_scope(scope)
                if encoded_scope:
                    ss += _ld(1, encoded_scope)
            for span in scope_spans.get("spans") or []:
                if isinstance(span, Mapping):
                    ss += _ld(2, _encode_span(span))
            rs += _ld(2, ss)
        resource_spans_out += _ld(1, rs)
    return resource_spans_out


def encode_request(request: Mapping[str, Any], *, format: str) -> bytes:
    wire = _normalize_format(format, preset="generic")
    if wire == "protobuf":
        return encode_otlp_protobuf(request)
    return encode_otlp_json(request)


def _validate_endpoint(endpoint: str) -> None:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise OtlpExportError(f"invalid OTLP endpoint: {endpoint!r}")


def _post(endpoint: str, payload: bytes, headers: Mapping[str, str], timeout: float) -> int:
    _validate_endpoint(endpoint)
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers=dict(headers),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            if status >= 400:
                raise OtlpExportError(f"OTLP export HTTP {status} from {endpoint}")
            return status
    except urllib.error.HTTPError as exc:
        raise OtlpExportError(f"OTLP export HTTP {exc.code} from {endpoint}") from exc
    except urllib.error.URLError as exc:
        raise OtlpExportError(f"OTLP export unreachable endpoint {endpoint}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise OtlpExportError(f"OTLP export timed out contacting {endpoint}") from exc


def export_trajectory(
    trajectory: RunTrajectory,
    *,
    traveler: Optional[DigitalTraveler] = None,
    preset: str = "generic",
    format: Optional[str] = None,
    endpoint: Optional[str] = None,
    dry_run: bool = False,
    environ: Optional[Mapping[str, str]] = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> OtlpExportResult:
    """Encode ``trajectory`` and optionally POST it to an OTLP/HTTP collector."""
    config = resolve_export_config(
        preset=preset,
        format=format,
        endpoint=endpoint,
        environ=environ,
        require_endpoint=not dry_run,
    )
    request = trajectory_to_otlp_request(trajectory, traveler=traveler)
    payload = encode_request(request, format=config.format)
    if dry_run:
        return OtlpExportResult(
            ok=True,
            dry_run=True,
            preset=config.preset,
            format=config.format,
            endpoint=config.endpoint,
            content_type=config.content_type,
            payload=payload,
            request=request,
        )

    if config.preset == "langsmith" and "x-api-key" not in config.headers:
        raise OtlpExportError("LANGSMITH_API_KEY is required for live langsmith export")
    if config.preset == "langfuse" and "Authorization" not in config.headers:
        raise OtlpExportError(
            "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are required for live langfuse export"
        )

    status = _post(config.endpoint, payload, config.headers, timeout)
    return OtlpExportResult(
        ok=True,
        dry_run=False,
        preset=config.preset,
        format=config.format,
        endpoint=config.endpoint,
        content_type=config.content_type,
        payload=payload,
        request=request,
        status_code=status,
    )


def export_traveler(
    traveler: DigitalTraveler,
    **kwargs: Any,
) -> OtlpExportResult:
    """Build a trajectory from ``traveler`` and export it."""
    trajectory = build_trajectory(traveler, audit_events=traveler.audit)
    return export_trajectory(trajectory, traveler=traveler, **kwargs)


def safe_export_trajectory(
    trajectory: RunTrajectory,
    **kwargs: Any,
) -> Optional[OtlpExportResult]:
    """Best-effort export: failures are logged and never raised (SafeMetrics)."""
    try:
        return export_trajectory(trajectory, **kwargs)
    except Exception as exc:  # noqa: BLE001 — observability must not fail runs
        logger.exception("otlp export failed: %s", exc)
        return None


def safe_export_traveler(
    traveler: DigitalTraveler,
    **kwargs: Any,
) -> Optional[OtlpExportResult]:
    """Best-effort traveler export for the opt-in post-run hook."""
    try:
        return export_traveler(traveler, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.exception("otlp export failed: %s", exc)
        return None


def public_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Copy headers with credential values replaced so dry-run output stays safe."""
    redacted: dict[str, str] = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in {"authorization", "x-api-key"} or "key" in lowered or "token" in lowered:
            redacted[key] = REDACTED
        else:
            redacted[key] = value
    return redacted
