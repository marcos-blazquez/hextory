"""model_step station: resolve → ModelPort → output_key + usage artifact (DES-0014).

Pure module. Outcome policy (DES-0014-E / Q-MDL-3):
- success → PASS
- empty / JSON-schema mismatch → failure / rework
- timeout / auth / transport / unresolved bind / ModelError → error / escalate
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Optional

from pydantic import BaseModel, Field

from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.traveler import (
    ArtifactRef,
    AuditEvent,
    DefectReport,
    DigitalTraveler,
    QualityReport,
    utc_now,
)
from src.policies.json_schema import matches_schema
from src.policies.redaction import Redactor
from src.policies.rework import next_status_after_fail
from src.ports.id_generator import IdGenerator, UuidGenerator
from src.ports.metrics import MetricsPort, NoOpMetrics, SafeMetrics
from src.ports.model import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT_S,
    ModelError,
    ModelMessage,
    ModelPort,
    ModelRequest,
    ModelResponse,
)
from src.ports.variable_resolver import (
    VARS_PAYLOAD_KEY,
    KernelVariableResolver,
    ResolveError,
    VariableResolverPort,
)

MODEL_USAGE_KIND = "model_usage"
METRIC_MODEL_COMPLETIONS = "hextory_model_completions_total"
METRIC_MODEL_LATENCY = "hextory_model_latency_seconds"
FAILURE_DEFECT_CODE = "MODEL_STEP_FAILED"


class ModelStepConfig(BaseModel):
    model_id: str
    prompt_template: Optional[str] = None
    messages_template: Optional[list[dict[str, str]]] = None
    output_key: str = "model_output"
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float = DEFAULT_TEMPERATURE
    timeout_s: float = DEFAULT_TIMEOUT_S
    json_schema: Optional[dict[str, Any]] = None
    require_non_empty: bool = True
    secret_refs: list[str] = Field(default_factory=list)
    rework_node: Optional[str] = None


def usage_artifact_ref(
    traveler_id: str,
    station: str,
    attempt: int,
    usage_payload: Mapping[str, Any],
) -> ArtifactRef:
    blob = json.dumps(dict(usage_payload), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    return ArtifactRef(
        kind=MODEL_USAGE_KIND,
        uri=f"model-usage://{traveler_id}/{station}/{attempt}",
        digest=digest,
    )


def _vars_of(traveler: DigitalTraveler) -> dict[str, Any]:
    raw = traveler.payload.get(VARS_PAYLOAD_KEY) or {}
    return dict(raw) if isinstance(raw, dict) else {}


def _write_output(traveler: DigitalTraveler, key: str, value: Any) -> None:
    vars_map = _vars_of(traveler)
    vars_map[key] = value
    traveler.payload = {**traveler.payload, key: value, VARS_PAYLOAD_KEY: vars_map}


def _resolve_text(
    template: str,
    vars_map: Mapping[str, Any],
    resolver: VariableResolverPort,
) -> str:
    return resolver.resolve_template(template, vars_map)


def _build_request(
    config: ModelStepConfig,
    vars_map: Mapping[str, Any],
    resolver: VariableResolverPort,
) -> ModelRequest:
    messages: list[ModelMessage] = []
    prompt: Optional[str] = None
    if config.messages_template:
        for item in config.messages_template:
            messages.append(
                ModelMessage(
                    role=str(item.get("role") or "user"),
                    content=_resolve_text(str(item.get("content") or ""), vars_map, resolver),
                )
            )
        prompt = messages[-1].content if messages else ""
    elif config.prompt_template is not None:
        prompt = _resolve_text(config.prompt_template, vars_map, resolver)
        messages = [ModelMessage(role="user", content=prompt)]
    else:
        raise ResolveError("invalid_bind", invalid_binds=["prompt_template"])
    return ModelRequest(
        model_id=config.model_id,
        messages=messages,
        prompt=prompt,
        max_tokens=config.max_tokens,
        temperature=config.temperature,
        timeout_s=config.timeout_s,
        json_schema=config.json_schema,
        secret_refs=list(config.secret_refs),
    )


def _escalate(
    traveler: DigitalTraveler,
    station_id: str,
    note: str,
) -> DigitalTraveler:
    traveler.status = TravelerStatus.ESCALATED
    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.ESCALATE,
        notes=note,
    )
    traveler.touch()
    return traveler


def _fail_rework(
    traveler: DigitalTraveler,
    *,
    station_id: str,
    rework_node: str,
    note: str,
    ids: IdGenerator,
) -> DigitalTraveler:
    defect = DefectReport(
        code=FAILURE_DEFECT_CODE,
        summary="model_step contract not met",
        details=note,
        suggested_rework_node=rework_node,
    )
    report = QualityReport(
        report_id=ids.new_id("qr_"),
        at=traveler.updated_at or utc_now(),
        result=QualityResult.FAIL,
        defect=defect,
    )
    traveler.quality_reports = [*traveler.quality_reports, report]
    traveler.last_defect = defect
    traveler.rework_count += 1
    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.FAIL,
        notes=f"{note} rework_count={traveler.rework_count}/{traveler.max_rework}",
    )
    nxt = next_status_after_fail(traveler)
    if nxt == TravelerStatus.ESCALATED:
        traveler.status = TravelerStatus.ESCALATED
        traveler.append_routing(
            node_id=station_id,
            decision=RoutingDecision.ESCALATE,
            notes=f"max_rework={traveler.max_rework} exceeded",
        )
    else:
        traveler.status = TravelerStatus.REWORK
        traveler.append_routing(
            node_id=station_id,
            decision=RoutingDecision.REWORK,
            notes=f"route to {rework_node}",
        )
    traveler.touch()
    return traveler


def _parsed_body(response: ModelResponse) -> Any:
    if response.json_body is not None:
        return response.json_body
    text = response.text or ""
    try:
        return json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def run_model_step(
    traveler: DigitalTraveler,
    *,
    station_id: str,
    config: ModelStepConfig,
    model: ModelPort,
    resolver: Optional[VariableResolverPort] = None,
    redactor: Optional[Redactor] = None,
    metrics: Optional[MetricsPort] = None,
    secrets: Optional[Mapping[str, str]] = None,
    id_generator: Optional[IdGenerator] = None,
) -> DigitalTraveler:
    """Run one model_step and apply DES-0002 routing."""
    resolver = resolver or KernelVariableResolver()
    redactor = redactor or Redactor()
    if secrets:
        redactor.register(secrets.values())
    metrics_port: MetricsPort = SafeMetrics(metrics or NoOpMetrics())
    ids = id_generator or UuidGenerator()
    rework_node = config.rework_node or station_id

    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.ENTER,
        notes=f"model_step station={station_id} enter",
    )

    vars_map = _vars_of(traveler)
    try:
        request = _build_request(config, vars_map, resolver)
    except ResolveError as err:
        note = redactor.redact(f"model_step outcome=error unresolved bind {err}")
        metrics_port.increment(
            METRIC_MODEL_COMPLETIONS,
            labels={"workflow_id": traveler.workflow_id, "outcome": "error"},
        )
        return _escalate(traveler, station_id, note)

    try:
        response = model.complete(request)
    except ModelError as err:
        note = redactor.redact(
            f"model_step outcome=error model_id={config.model_id} code={err.code}"
        )
        metrics_port.increment(
            METRIC_MODEL_COMPLETIONS,
            labels={"workflow_id": traveler.workflow_id, "outcome": "error"},
        )
        return _escalate(traveler, station_id, note)
    except Exception as err:  # noqa: BLE001 — unknown adapter fault → error
        note = redactor.redact(
            f"model_step outcome=error model_id={config.model_id} code=unknown"
        )
        _ = err
        metrics_port.increment(
            METRIC_MODEL_COMPLETIONS,
            labels={"workflow_id": traveler.workflow_id, "outcome": "error"},
        )
        return _escalate(traveler, station_id, note)

    usage_payload = {
        "model_id": response.model_id,
        "latency_ms": response.latency_ms,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "total_tokens": response.usage.total_tokens,
        "finish_reason": response.finish_reason,
    }
    traveler.artifact_refs = [
        *traveler.artifact_refs,
        usage_artifact_ref(
            traveler.traveler_id,
            station_id,
            traveler.rework_count,
            usage_payload,
        ),
    ]
    usage_note = (
        f"model_usage model_id={response.model_id} latency_ms={response.latency_ms} "
        f"total_tokens={response.usage.total_tokens}"
    )
    traveler.audit = [
        *traveler.audit,
        AuditEvent(
            at=utc_now(),
            actor=station_id,
            action="model_usage",
            detail=redactor.redact(usage_note),
        ),
    ]
    metrics_port.observe(
        METRIC_MODEL_LATENCY,
        float(response.latency_ms) / 1000.0,
        labels={"workflow_id": traveler.workflow_id},
    )

    text = response.text or ""
    output_value: Any = text
    failure_reason = ""
    if config.require_non_empty and text.strip() == "":
        failure_reason = "empty completion"
    elif config.json_schema is not None:
        parsed = _parsed_body(response)
        if parsed is None or not matches_schema(parsed, config.json_schema):
            failure_reason = "json schema mismatch"
        else:
            output_value = parsed

    if failure_reason:
        metrics_port.increment(
            METRIC_MODEL_COMPLETIONS,
            labels={"workflow_id": traveler.workflow_id, "outcome": "failure"},
        )
        note = redactor.redact(
            f"model_step outcome=failure model_id={config.model_id} "
            f"latency_ms={response.latency_ms} reason={failure_reason}"
        )
        return _fail_rework(
            traveler,
            station_id=station_id,
            rework_node=rework_node,
            note=note,
            ids=ids,
        )

    _write_output(traveler, config.output_key, output_value)
    metrics_port.increment(
        METRIC_MODEL_COMPLETIONS,
        labels={"workflow_id": traveler.workflow_id, "outcome": "success"},
    )
    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.PASS,
        notes=redactor.redact(
            f"model_step outcome=success model_id={config.model_id} "
            f"latency_ms={response.latency_ms}"
        ),
    )
    traveler.touch()
    return traveler
