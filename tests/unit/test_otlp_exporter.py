"""Unit tests for the adapter-only stdlib OTLP/HTTP trace exporter."""

from __future__ import annotations

import ast
import json
import struct
from pathlib import Path

import pytest

from adapters.observability.otlp_exporter import (
    CONTENT_TYPE_JSON,
    CONTENT_TYPE_PROTOBUF,
    LANGSMITH_DEFAULT_ENDPOINT,
    OtlpExportError,
    encode_otlp_json,
    encode_otlp_protobuf,
    export_trajectory,
    resolve_export_config,
    span_id_for,
    trace_id_for,
    trajectory_to_otlp_request,
)
from src.domain.statuses import TravelerStatus
from src.domain.trajectory import REDACTED, build_trajectory
from src.domain.traveler import DigitalTraveler
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.policies.gate import PolicyGatekeeper
from src.ports.eval import EvalResult, artifact_ref_for_eval
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader

REPO = Path(__file__).resolve().parents[2]
EXPORTER = REPO / "adapters" / "observability" / "otlp_exporter.py"

_STDLIB_OK = {
    "__future__",
    "base64",
    "hashlib",
    "json",
    "logging",
    "os",
    "re",
    "struct",
    "urllib",
    "urllib.error",
    "urllib.request",
    "dataclasses",
    "datetime",
    "typing",
    "urllib.parse",
}


def _gw(*, eval_port=None) -> RequestGateway:
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002", eval_port=eval_port)
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=registry,
    )


def _shipped_traveler():
    result = _gw(eval_port=DeterministicEval(default_scorers())).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={
            "product": "otlp-export",
            "acceptance_criteria": [{"ac_id": "AC-1", "passed": True}],
        },
    )
    assert result.traveler.status == TravelerStatus.SHIPPED
    return result.traveler


def _spans(request: dict) -> list[dict]:
    return request["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _attr_map(span: dict) -> dict:
    out = {}
    for item in span.get("attributes") or []:
        value = item["value"]
        if "stringValue" in value:
            out[item["key"]] = value["stringValue"]
        elif "intValue" in value:
            out[item["key"]] = int(value["intValue"])
        elif "boolValue" in value:
            out[item["key"]] = value["boolValue"]
        elif "doubleValue" in value:
            out[item["key"]] = value["doubleValue"]
    return out


def _read_varint(buf: bytes, index: int) -> tuple[int, int]:
    shift = 0
    value = 0
    while True:
        byte = buf[index]
        index += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, index
        shift += 7


def _parse_fields(buf: bytes) -> list[tuple[int, int, object]]:
    index = 0
    fields: list[tuple[int, int, object]] = []
    while index < len(buf):
        key, index = _read_varint(buf, index)
        field, wire = key >> 3, key & 0x07
        if wire == 0:
            value, index = _read_varint(buf, index)
            fields.append((field, wire, value))
        elif wire == 1:
            fields.append((field, wire, buf[index : index + 8]))
            index += 8
        elif wire == 2:
            length, index = _read_varint(buf, index)
            fields.append((field, wire, buf[index : index + length]))
            index += length
        elif wire == 5:
            fields.append((field, wire, buf[index : index + 4]))
            index += 4
        else:
            raise AssertionError(f"unsupported protobuf wire type {wire}")
    return fields


def _decode_any(buf: bytes) -> object:
    for field, wire, value in _parse_fields(buf):
        if field == 1 and wire == 2:
            return bytes(value).decode("utf-8")
        if field == 2 and wire == 0:
            return bool(value)
        if field == 3 and wire == 0:
            return int(value)
        if field == 4 and wire == 1:
            return struct.unpack("<d", bytes(value))[0]
    return None


def _decode_span(buf: bytes) -> dict:
    span: dict = {"attributes": {}}
    for field, wire, value in _parse_fields(buf):
        if field == 1 and wire == 2:
            span["traceId"] = bytes(value).hex()
        elif field == 2 and wire == 2:
            span["spanId"] = bytes(value).hex()
        elif field == 4 and wire == 2:
            span["parentSpanId"] = bytes(value).hex()
        elif field == 5 and wire == 2:
            span["name"] = bytes(value).decode("utf-8")
        elif field == 9 and wire == 2:
            key = None
            decoded = None
            for inner_f, inner_w, inner_v in _parse_fields(bytes(value)):
                if inner_f == 1 and inner_w == 2:
                    key = bytes(inner_v).decode("utf-8")
                elif inner_f == 2 and inner_w == 2:
                    decoded = _decode_any(bytes(inner_v))
            if key is not None:
                span["attributes"][key] = decoded
    return span


def decode_otlp_protobuf(payload: bytes) -> list[dict]:
    spans: list[dict] = []
    for field, wire, value in _parse_fields(payload):
        if field != 1 or wire != 2:
            continue
        for rs_f, rs_w, rs_v in _parse_fields(bytes(value)):
            if rs_f != 2 or rs_w != 2:
                continue
            for ss_f, ss_w, ss_v in _parse_fields(bytes(rs_v)):
                if ss_f == 2 and ss_w == 2:
                    spans.append(_decode_span(bytes(ss_v)))
    return spans


def test_exporter_module_is_stdlib_plus_domain_only():
    tree = ast.parse(EXPORTER.read_text(encoding="utf-8"), filename=str(EXPORTER))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for mod in imported:
        root = mod.split(".", 1)[0]
        if mod in _STDLIB_OK or root in _STDLIB_OK:
            continue
        assert mod.startswith("src.domain."), f"unexpected import {mod}"
        assert not mod.startswith("adapters.")


def test_src_does_not_import_observability_adapter():
    src = REPO / "src"
    offenders: list[str] = []
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for mod in names:
                if mod == "adapters" or mod.startswith("adapters."):
                    offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == []


def test_json_request_has_root_and_station_spans_with_deterministic_ids():
    traveler = _shipped_traveler()
    trajectory = build_trajectory(traveler, audit_events=traveler.audit)
    request = trajectory_to_otlp_request(trajectory, traveler=traveler)
    spans = _spans(request)
    assert spans[0]["name"] == "hextory.run"
    assert "parentSpanId" not in spans[0]
    assert spans[0]["traceId"] == trace_id_for(traveler.traveler_id).hex()
    assert spans[0]["spanId"] == span_id_for(traveler.traveler_id, "run").hex()
    assert len(spans[0]["traceId"]) == 32
    assert len(spans[0]["spanId"]) == 16
    child_names = [span["name"] for span in spans[1:]]
    assert any(name.startswith("hextory.station.") for name in child_names)
    assert any(name.startswith("hextory.eval.") for name in child_names)
    for span in spans[1:]:
        assert span["parentSpanId"] == spans[0]["spanId"]
        assert span["traceId"] == spans[0]["traceId"]
        assert len(span["spanId"]) == 16
    again = trajectory_to_otlp_request(trajectory, traveler=traveler)
    assert encode_otlp_json(request) == encode_otlp_json(again)
    root_attrs = _attr_map(spans[0])
    assert root_attrs["hextory.traveler_id"] == traveler.traveler_id
    assert root_attrs["hextory.status"] == "shipped"
    assert "hextory.eval_scores" in root_attrs


def test_protobuf_roundtrip_matches_json_span_identity():
    traveler = _shipped_traveler()
    trajectory = build_trajectory(traveler)
    request = trajectory_to_otlp_request(trajectory, traveler=traveler)
    payload = encode_otlp_protobuf(request)
    decoded = decode_otlp_protobuf(payload)
    json_spans = _spans(request)
    assert len(decoded) == len(json_spans)
    for raw, encoded in zip(json_spans, decoded):
        assert encoded["traceId"] == raw["traceId"]
        assert encoded["spanId"] == raw["spanId"]
        assert encoded["name"] == raw["name"]
        if "parentSpanId" in raw:
            assert encoded["parentSpanId"] == raw["parentSpanId"]
    assert decoded[0]["attributes"]["hextory.traveler_id"] == traveler.traveler_id


def test_secret_and_pii_redaction_never_emits_raw_values():
    secret_api = "live-api-key-VALUE-999"
    secret_token = "tok-secret-VALUE-888"
    email = "operator@example.com"
    traveler = DigitalTraveler(
        traveler_id="trv_secret_otlp",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
        payload={
            "product": "widget",
            "api_key": secret_api,
            "token": secret_token,
            "email": email,
            "note": f"contact {email} with {secret_api}",
        },
    )
    traveler.artifact_refs = [
        artifact_ref_for_eval(
            traveler.traveler_id,
            EvalResult(
                scorer="acceptance_criteria",
                score=1.0,
                threshold=1.0,
                passed=True,
                details={"api_key": secret_api, "note": "ok"},
            ),
        )
    ]
    trajectory = build_trajectory(traveler)
    request = trajectory_to_otlp_request(trajectory, traveler=traveler)
    blob = json.dumps(request)
    proto = encode_otlp_protobuf(request)
    for leaked in (secret_api, secret_token, email):
        assert leaked not in blob
        assert leaked.encode("utf-8") not in proto
    assert REDACTED in blob


def test_langsmith_preset_defaults_to_protobuf_and_vendor_headers():
    env = {
        "LANGSMITH_API_KEY": "ls-test-key",
        "LANGSMITH_PROJECT": "factory-traces",
    }
    config = resolve_export_config(preset="langsmith", environ=env)
    assert config.format == "protobuf"
    assert config.content_type == CONTENT_TYPE_PROTOBUF
    assert config.endpoint == LANGSMITH_DEFAULT_ENDPOINT
    assert config.headers["x-api-key"] == "ls-test-key"
    assert config.headers["Langsmith-Project"] == "factory-traces"
    override = resolve_export_config(
        preset="langsmith",
        format="json",
        endpoint="http://127.0.0.1:4318/v1/traces",
        environ=env,
    )
    assert override.format == "json"
    assert override.content_type == CONTENT_TYPE_JSON
    assert override.endpoint == "http://127.0.0.1:4318/v1/traces"


def test_langfuse_preset_defaults_to_json_and_basic_auth():
    env = {
        "LANGFUSE_PUBLIC_KEY": "pk-test",
        "LANGFUSE_SECRET_KEY": "sk-test",
        "LANGFUSE_BASE_URL": "https://langfuse.example",
    }
    config = resolve_export_config(preset="langfuse", environ=env)
    assert config.format == "json"
    assert config.content_type == CONTENT_TYPE_JSON
    assert config.endpoint == "https://langfuse.example/api/public/otel/v1/traces"
    assert config.headers["Authorization"].startswith("Basic ")
    import base64

    decoded = base64.b64decode(config.headers["Authorization"].split(" ", 1)[1]).decode()
    assert decoded == "pk-test:sk-test"


def test_generic_preset_requires_endpoint_unless_dry_run():
    with pytest.raises(OtlpExportError, match="endpoint required"):
        resolve_export_config(preset="generic", environ={})
    config = resolve_export_config(
        preset="generic",
        environ={"OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://collector.local/v1/traces"},
    )
    assert config.format == "json"
    assert config.endpoint == "http://collector.local/v1/traces"


def test_dry_run_does_not_require_network_or_live_keys():
    traveler = _shipped_traveler()
    trajectory = build_trajectory(traveler)
    result = export_trajectory(
        trajectory,
        traveler=traveler,
        preset="langsmith",
        dry_run=True,
        environ={},
    )
    assert result.ok is True
    assert result.dry_run is True
    assert result.format == "protobuf"
    assert result.payload
    decoded = decode_otlp_protobuf(result.payload)
    assert decoded[0]["name"] == "hextory.run"


def test_unknown_preset_and_format_raise():
    with pytest.raises(OtlpExportError, match="unknown otlp-export preset"):
        resolve_export_config(preset="csv", endpoint="http://x")
    with pytest.raises(OtlpExportError, match="unknown otlp-export format"):
        resolve_export_config(preset="generic", format="yaml", endpoint="http://x")
