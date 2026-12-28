"""Unit tests for offline eval-dataset projection and JSONL export."""

from __future__ import annotations

import json

import pytest

from src.domain.eval_export import (
    build_eval_dataset_record,
    export_eval_jsonl,
)
from src.domain.statuses import TravelerStatus
from src.domain.trajectory import REDACTED
from src.domain.traveler import DigitalTraveler
from src.gateway.request_gateway import RequestGateway
from src.graphs.linear_quality_gate import register_linear_quality_gate
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.eval_scorers import DeterministicEval, default_scorers
from src.policies.gate import PolicyGatekeeper
from src.ports.eval import artifact_ref_for_eval, EvalResult
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gw(*, eval_port=None, linear: bool = False) -> RequestGateway:
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002", eval_port=eval_port)
    if linear:
        register_linear_quality_gate(registry, sdd_id="DES-0007", eval_port=eval_port)
    reader = FakeSddStatusReader(
        {"DES-0002": SddStatus.APPROVED, "DES-0007": SddStatus.APPROVED}
    )
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(reader),
        registry=registry,
    )


def _eval_pass_traveler():
    result = _gw(eval_port=DeterministicEval(default_scorers())).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={
            "product": "eval-export",
            "acceptance_criteria": [
                {"ac_id": "AC-1", "passed": True},
                {"ac_id": "AC-2", "passed": True},
            ],
        },
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.SHIPPED
    assert any(a.kind == "eval_score" for a in traveler.artifact_refs)
    assert traveler.payload.get("artifact_manifest_digest")
    return traveler


def _escalated_traveler():
    result = _gw().run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL", "product": "nail"},
    )
    traveler = result.traveler
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.last_defect is not None
    assert "rework_stop_reason=exhausted" in traveler.last_defect.details
    return traveler


def test_generic_preset_includes_eval_scores_stop_reason_and_manifest():
    shipped = _eval_pass_traveler()
    generic = build_eval_dataset_record(shipped, preset="generic")
    assert generic["traveler_id"] == shipped.traveler_id
    assert generic["workflow_id"] == "starter_factory"
    assert generic["sdd_id"] == "DES-0002"
    assert generic["status"] == "shipped"
    assert generic["rework_count"] == shipped.rework_count
    assert generic["max_rework"] == shipped.max_rework
    assert generic["rework_stop_reason"] is None
    assert generic["eval_scores"]
    assert generic["eval_scores"][0]["scorer"]
    assert generic["eval_scores"][0]["score"] is not None
    assert "threshold" in generic["eval_scores"][0]
    assert "passed" in generic["eval_scores"][0]
    assert generic["manifest_digest"] == shipped.payload["artifact_manifest_digest"]
    assert generic["manifest_digest"].startswith("sha256:")
    assert generic["trajectory_event_count"] > 0
    assert generic["input"]["product"] == "eval-export"
    assert generic["output"]["status"] == "shipped"
    assert generic["output"]["manifest_digest"] == generic["manifest_digest"]

    escalated = _escalated_traveler()
    failed = build_eval_dataset_record(escalated, preset="generic")
    assert failed["status"] == "escalated"
    assert failed["rework_stop_reason"] == "exhausted"
    assert failed["output"]["rework_stop_reason"] == "exhausted"


def test_langsmith_and_langfuse_presets_shape():
    traveler = _eval_pass_traveler()
    langsmith = build_eval_dataset_record(traveler, preset="langsmith")
    assert set(langsmith) == {"inputs", "outputs", "metadata"}
    assert langsmith["inputs"]["product"] == "eval-export"
    assert langsmith["outputs"]["status"] == "shipped"
    meta = langsmith["metadata"]
    assert meta["traveler_id"] == traveler.traveler_id
    assert meta["workflow_id"] == "starter_factory"
    assert meta["sdd_id"] == "DES-0002"
    assert meta["status"] == "shipped"
    assert meta["rework_stop_reason"] is None
    assert meta["eval_scores"]
    assert meta["manifest_digest"] == traveler.payload["artifact_manifest_digest"]

    langfuse = build_eval_dataset_record(traveler, preset="langfuse")
    assert set(langfuse) == {"input", "expectedOutput", "metadata", "scores"}
    assert langfuse["input"]["product"] == "eval-export"
    assert langfuse["expectedOutput"]["status"] == "shipped"
    lf_meta = langfuse["metadata"]
    assert lf_meta["traveler_id"] == traveler.traveler_id
    assert lf_meta["workflow_id"] == "starter_factory"
    assert lf_meta["sdd_id"] == "DES-0002"
    assert lf_meta["status"] == "shipped"
    assert "eval_scores" not in lf_meta
    assert lf_meta["manifest_digest"] == traveler.payload["artifact_manifest_digest"]
    assert langfuse["scores"]
    score = langfuse["scores"][0]
    assert set(score) == {"name", "value", "threshold", "passed"}
    assert score["name"]
    assert score["value"] is not None


def test_jsonl_is_deterministic_across_repeated_calls():
    shipped = _eval_pass_traveler()
    escalated = _escalated_traveler()
    travelers = [shipped, escalated]
    for preset in ("generic", "langsmith", "langfuse"):
        first = export_eval_jsonl(travelers, preset=preset)
        second = export_eval_jsonl(travelers, preset=preset)
        third = export_eval_jsonl(list(travelers), preset=preset)
        assert first == second == third
        lines = [line for line in first.splitlines() if line]
        assert len(lines) == 2
        for line in lines:
            parsed = json.loads(line)
            assert json.dumps(parsed, sort_keys=True, separators=(",", ":")) == line
        assert first.endswith("\n")


def test_secret_redaction_masks_payload_across_all_presets():
    secret_api = "live-api-key-VALUE-999"
    secret_token = "tok-secret-VALUE-888"
    secret_password = "pw-secret-VALUE-777"
    secret_generic = "generic-secret-VALUE-666"
    traveler = DigitalTraveler(
        traveler_id="trv_secret_export",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
        payload={
            "product": "widget",
            "api_key": secret_api,
            "nested": {"password": secret_password, "ok": "visible"},
            "token": secret_token,
            "secret": secret_generic,
            "Authorization": "Bearer leak-me-please",
            "db_credential": "cred-VALUE-555",
            "note": f"copied {secret_api}",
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

    leaked = (
        secret_api,
        secret_token,
        secret_password,
        secret_generic,
        "Bearer leak-me-please",
        "cred-VALUE-555",
    )
    for preset in ("generic", "langsmith", "langfuse"):
        record = build_eval_dataset_record(traveler, preset=preset)
        blob = json.dumps(record, sort_keys=True)
        for value in leaked:
            assert value not in blob, f"{preset} leaked {value}"
        jsonl = export_eval_jsonl([traveler], preset=preset)
        for value in leaked:
            assert value not in jsonl, f"{preset} jsonl leaked {value}"
        assert REDACTED in blob

        if preset == "generic":
            assert record["input"]["api_key"] == REDACTED
            assert record["input"]["token"] == REDACTED
            assert record["input"]["secret"] == REDACTED
            assert record["input"]["Authorization"] == REDACTED
            assert record["input"]["db_credential"] == REDACTED
            assert record["input"]["nested"]["password"] == REDACTED
            assert record["input"]["nested"]["ok"] == "visible"
            assert record["input"]["product"] == "widget"
        elif preset == "langsmith":
            assert record["inputs"]["api_key"] == REDACTED
            assert record["inputs"]["nested"]["password"] == REDACTED
        else:
            assert record["input"]["api_key"] == REDACTED
            assert record["input"]["Authorization"] == REDACTED


def test_unknown_preset_raises():
    traveler = DigitalTraveler(
        traveler_id="trv_bad_preset",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
    )
    with pytest.raises(ValueError, match="unknown eval-export preset"):
        build_eval_dataset_record(traveler, preset="csv")
