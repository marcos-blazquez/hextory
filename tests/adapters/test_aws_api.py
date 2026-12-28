"""TEST-AWS-01…08 — AWS Lambda / DynamoDB adapter (DES-0005).

BDD-style Given/When/Then in ordinary pytest (not Cucumber).
Default suite uses moto — no real AWS account and no LocalStack required for CI.
"""

from __future__ import annotations

import ast
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]

pytest.importorskip("boto3")
pytest.importorskip("moto")
pytest.importorskip("jwt")

import boto3
from moto import mock_aws

from adapters.aws.auth import mint_token
from adapters.aws.dynamodb_checkpointer import DynamoDbCheckpointer
from adapters.aws.dynamodb_idempotency import DynamoDbIdempotencyStore
from adapters.aws.handlers import build_handler_context, handle_event
from adapters.aws.responses import traveler_summary
from adapters.aws.wiring import build_gateway as build_aws_gateway
from adapters.local.cli import build_gateway as build_local_gateway
from src.domain.statuses import QualityResult, TravelerStatus
from src.domain.traveler import ArtifactRef, DefectReport, DigitalTraveler, QualityReport
from src.ports.eval import EvalResult, artifact_ref_for_eval
from src.ports.idempotency import InMemoryIdempotencyStore
from src.ports.metrics import InMemoryMetrics


class _ResourceNotFound(Exception):
    """Stub ClientError-shaped exception for ensure_table unit tests."""

    def __init__(self) -> None:
        super().__init__("Requested resource not found")
        self.response = {"Error": {"Code": "ResourceNotFoundException", "Message": "not found"}}


class _StubDynamoClient:
    """Minimal DynamoDB client stub — tracks describe/create; list_tables must not run."""

    def __init__(self, *, table_exists: bool = False) -> None:
        self.table_exists = table_exists
        self.calls: list[str] = []
        self.created: list[str] = []

    def list_tables(self) -> dict[str, Any]:
        self.calls.append("list_tables")
        raise AssertionError("ensure_table must not call list_tables")

    def describe_table(self, *, TableName: str) -> dict[str, Any]:
        self.calls.append(f"describe_table:{TableName}")
        if not self.table_exists:
            raise _ResourceNotFound()
        return {"Table": {"TableName": TableName, "TableStatus": "ACTIVE"}}

    def create_table(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["TableName"]
        self.calls.append(f"create_table:{name}")
        self.created.append(name)
        self.table_exists = True
        return {"TableDescription": {"TableName": name}}

    def get_waiter(self, name: str) -> Any:
        self.calls.append(f"get_waiter:{name}")

        class _Waiter:
            def wait(self, **_kwargs: Any) -> None:
                return None

        return _Waiter()

    def put_item(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("put_item")
        return {}

    def get_item(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("get_item")
        return {}

    def delete_item(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("delete_item")
        return {}


@pytest.fixture
def jwt_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    secret = "test-aws-secret-32bytes-minimum!!"
    monkeypatch.setenv("HEXTORY_JWT_SECRET", secret)
    monkeypatch.delenv("HEXTORY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("HEXTORY_JWT_AUDIENCE", raising=False)
    return secret


@pytest.fixture
def dynamodb_client():
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        yield client


@pytest.fixture
def handler_ctx(jwt_secret: str, dynamodb_client: Any):
    metrics = InMemoryMetrics()
    return build_handler_context(
        root=REPO,
        dynamodb_client=dynamodb_client,
        table_name="hextory-test",
        metrics=metrics,
    )


def _auth_header(secret: str) -> dict[str, str]:
    return {"authorization": f"Bearer {mint_token(secret=secret)}"}


def _event(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    path_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "version": "2.0",
        "rawPath": path,
        "headers": headers or {},
        "requestContext": {"http": {"method": method}},
        "pathParameters": path_params or {},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


def _json(resp: dict[str, Any]) -> dict[str, Any]:
    return json.loads(resp["body"])


# ---------------------------------------------------------------------------
# TEST-AWS-01 — Lambda route semantics
# ---------------------------------------------------------------------------


def test_aws_01_given_handlers_when_routes_hit_then_run_status_resume_exist(
    handler_ctx, jwt_secret: str
):
    """
    TEST-AWS-01 / AC-01
    Given AWS Lambda handlers wired to RequestGateway
    When POST /runs, GET /runs/{id}, POST /runs/{id}/resume are invoked with JWT
    Then each route responds (create → status → resume)
    """
    headers = _auth_header(jwt_secret)
    create = handle_event(
        _event(
            "POST",
            "/runs",
            headers=headers,
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": {"force_quality": "PASS"},
            },
        ),
        handler_context=handler_ctx,
    )
    assert create["statusCode"] == 200, create["body"]
    body = _json(create)
    assert body["status"] == "shipped"
    tid = body["traveler_id"]

    status_resp = handle_event(
        _event("GET", f"/runs/{tid}", headers=headers, path_params={"id": tid}),
        handler_context=handler_ctx,
    )
    assert status_resp["statusCode"] == 200
    assert _json(status_resp)["traveler_id"] == tid
    assert _json(status_resp)["status"] == "shipped"

    resume = handle_event(
        _event(
            "POST",
            f"/runs/{tid}/resume",
            headers=headers,
            path_params={"id": tid},
        ),
        handler_context=handler_ctx,
    )
    assert resume["statusCode"] == 200
    assert _json(resume)["status"] == "shipped"

    health = handle_event(_event("GET", "/health"), handler_context=handler_ctx)
    assert health["statusCode"] == 200
    assert _json(health)["status"] == "ok"


# ---------------------------------------------------------------------------
# TEST-AWS-02 — Gatekeeper denial
# ---------------------------------------------------------------------------


def test_aws_02_given_draft_sdd_when_post_runs_then_403_without_assembly(
    handler_ctx, jwt_secret: str
):
    """
    TEST-AWS-02 / AC-02
    Given a non-Approved sdd_id
    When POST /runs
    Then HTTP 403 structured denial and routing_history has no assembly entry
    """
    resp = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={"sdd_id": "DES-9999", "workflow_id": "starter_factory", "payload": {}},
        ),
        handler_context=handler_ctx,
    )
    assert resp["statusCode"] == 403
    body = _json(resp)
    assert body["denied"] is True
    assert body["status"] == "denied"
    nodes = [e["node_id"] for e in body["routing_history"]]
    assert "assembly" not in nodes


def test_aws_02_given_missing_sdd_when_post_runs_then_403(
    handler_ctx, jwt_secret: str
):
    """
    TEST-AWS-02
    Given missing sdd_id
    When POST /runs
    Then Gatekeeper denial (403), no assembly
    """
    resp = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={"workflow_id": "starter_factory", "payload": {}},
        ),
        handler_context=handler_ctx,
    )
    assert resp["statusCode"] == 403
    body = _json(resp)
    assert body["denied"] is True
    assert all(e["node_id"] != "assembly" for e in body["routing_history"])


# ---------------------------------------------------------------------------
# TEST-AWS-03 — Parity vs local CLI fixtures
# ---------------------------------------------------------------------------


def test_aws_03_given_pass_fixture_when_aws_and_local_then_same_terminal_status(
    jwt_secret: str, dynamodb_client: Any
):
    """
    TEST-AWS-03 / AC-03 / AC-08
    Given equivalent PASS fixtures
    When local gateway and AWS handler both run starter_factory
    Then both reach status=shipped with assembly in routing_history
    """
    local_gw, _ = build_local_gateway(root=REPO, use_memory=True)
    ctx = build_handler_context(
        root=REPO, dynamodb_client=dynamodb_client, table_name="hextory-parity"
    )
    payload = {"force_quality": "PASS"}

    local = local_gw.run(
        workflow_id="starter_factory", sdd_id="DES-0002", payload=payload
    )
    http = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": payload,
            },
        ),
        handler_context=ctx,
    )

    assert local.traveler.status == TravelerStatus.SHIPPED
    assert http["statusCode"] == 200
    assert _json(http)["status"] == "shipped"
    local_nodes = [e.node_id for e in local.traveler.routing_history]
    http_nodes = [e["node_id"] for e in _json(http)["routing_history"]]
    assert "assembly" in local_nodes and "assembly" in http_nodes
    assert "quality" in local_nodes and "quality" in http_nodes
    assert "packaging" in local_nodes and "packaging" in http_nodes


def test_aws_03_given_fail_fixture_when_aws_then_escalated_like_local(
    jwt_secret: str, dynamodb_client: Any
):
    """
    TEST-AWS-03 parity — force_quality FAIL → escalated on both paths
    """
    local_gw, _ = build_local_gateway(root=REPO, use_memory=True)
    ctx = build_handler_context(
        root=REPO, dynamodb_client=dynamodb_client, table_name="hextory-fail"
    )
    payload = {"force_quality": "FAIL"}

    local = local_gw.run(
        workflow_id="starter_factory", sdd_id="DES-0002", payload=payload
    )
    http = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": payload,
            },
        ),
        handler_context=ctx,
    )
    assert local.traveler.status == TravelerStatus.ESCALATED
    assert http["statusCode"] == 200
    assert _json(http)["status"] == "escalated"


# ---------------------------------------------------------------------------
# TEST-AWS-04 — DynamoDB checkpointer restart + resume (moto)
# ---------------------------------------------------------------------------


def test_aws_04_ensure_table_uses_describe_not_list_when_missing():
    """
    ensure_table must use describe_table + create on ResourceNotFoundException.
    list_tables is not covered by SAM DynamoDBCrudPolicy and must not be called.
    """
    stub = _StubDynamoClient(table_exists=False)
    cp = DynamoDbCheckpointer(table_name="hextory-cp", client=stub)
    cp.ensure_table()
    assert "list_tables" not in stub.calls
    assert stub.calls[0] == "describe_table:hextory-cp"
    assert "create_table:hextory-cp" in stub.calls
    assert stub.created == ["hextory-cp"]
    # Second call is a no-op (cached).
    before = list(stub.calls)
    cp.ensure_table()
    assert stub.calls == before


def test_aws_04_ensure_table_describe_only_when_table_exists():
    """When the table already exists (live SAM stack), only describe_table runs."""
    stub = _StubDynamoClient(table_exists=True)
    cp = DynamoDbCheckpointer(table_name="hextory-cp", client=stub)
    cp.ensure_table()
    assert stub.calls == ["describe_table:hextory-cp"]
    assert stub.created == []


def test_aws_04_idempotency_ensure_table_uses_describe_not_list():
    """Standalone idempotency store must also avoid list_tables."""
    stub = _StubDynamoClient(table_exists=False)
    store = DynamoDbIdempotencyStore(table_name="hextory-idem", client=stub)
    store.ensure_table()
    assert "list_tables" not in stub.calls
    assert stub.calls[0] == "describe_table:hextory-idem"
    assert "create_table:hextory-idem" in stub.calls


def test_aws_04_given_moto_dynamodb_when_new_instance_loads_then_resume_works(
    dynamodb_client: Any, jwt_secret: str
):
    """
    TEST-AWS-04 / AC-04
    Given a DynamoDbCheckpointer backed by moto
    When a traveler is saved and a fresh checkpointer instance loads it
    Then resume via gateway returns the same terminal traveler
    """
    cp1 = DynamoDbCheckpointer(table_name="hextory-cp", client=dynamodb_client)
    traveler = DigitalTraveler(
        traveler_id="trv_aws04",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
    )
    ref = cp1.save("trv_aws04", traveler)
    assert ref.startswith("dynamodb://")

    # When — "handler restart": new checkpointer, same moto table
    cp2 = DynamoDbCheckpointer(table_name="hextory-cp", client=dynamodb_client)
    loaded = cp2.load("trv_aws04")
    assert loaded is not None
    assert loaded.status == TravelerStatus.SHIPPED

    gw, _ = build_aws_gateway(
        root=REPO,
        checkpointer=cp2,
        idempotency_store=InMemoryIdempotencyStore(),
    )
    result = gw.resume("trv_aws04")

    assert result is not None
    assert result.traveler.status == TravelerStatus.SHIPPED
    assert result.traveler.traveler_id == "trv_aws04"


# ---------------------------------------------------------------------------
# TEST-AWS-05 — LocalStack compose docs + moto harness
# ---------------------------------------------------------------------------


def test_aws_05_given_repo_when_inspect_then_localstack_docs_and_moto_harness_exist():
    """
    TEST-AWS-05 / AC-05
    Given the repo tree
    When operator artifacts are inspected
    Then LocalStack compose (or docs) exist and moto is the unit harness
    """
    compose = REPO / "adapters" / "aws" / "docker-compose.localstack.yml"
    assert compose.is_file()
    text = compose.read_text(encoding="utf-8")
    assert "localstack" in text.lower()
    assert "dynamodb" in text.lower()

    readme = (REPO / "adapters" / "aws" / "README.md").read_text(encoding="utf-8")
    assert "moto" in readme.lower()
    assert "localstack" in readme.lower()
    assert "HEXTORY_JWT_SECRET" in readme
    assert "real AWS" in readme or "real account" in readme.lower()
    assert "describe_table" in readme.lower()
    assert "DynamoDBCrudPolicy" in readme or "CRUD" in readme

    # moto import used by this module proves the unit harness path.
    assert mock_aws is not None


# ---------------------------------------------------------------------------
# TEST-AWS-06 — JWT 401 ≠ Gatekeeper denial
# ---------------------------------------------------------------------------


def test_aws_06_given_no_token_when_post_runs_then_401(handler_ctx):
    """
    TEST-AWS-06 / AC-06
    Given no Authorization header
    When POST /runs
    Then 401 (not gate denial)
    """
    resp = handle_event(
        _event(
            "POST",
            "/runs",
            body={"sdd_id": "DES-0002", "workflow_id": "starter_factory", "payload": {}},
        ),
        handler_context=handler_ctx,
    )
    assert resp["statusCode"] == 401


def test_aws_06_given_invalid_token_when_get_runs_then_401(handler_ctx):
    """
    TEST-AWS-06
    Given an invalid bearer token
    When GET /runs/{id}
    Then 401
    """
    resp = handle_event(
        _event(
            "GET",
            "/runs/trv_missing",
            headers={"authorization": "Bearer not-a-valid-jwt"},
            path_params={"id": "trv_missing"},
        ),
        handler_context=handler_ctx,
    )
    assert resp["statusCode"] == 401


def test_aws_06_health_does_not_require_jwt(handler_ctx):
    resp = handle_event(_event("GET", "/health"), handler_context=handler_ctx)
    assert resp["statusCode"] == 200


# ---------------------------------------------------------------------------
# TEST-AWS-07 — no src leaks of boto3 / moto / localstack / adapters
# ---------------------------------------------------------------------------


def test_aws_07_src_does_not_import_boto_moto_localstack_or_adapters():
    """
    TEST-AWS-07 / AC-07 (+ TEST-0010)
    Given all Python files under src/
    When imports are scanned statically
    Then none reference boto3, botocore, moto, localstack, adapters
    """
    banned_prefixes = (
        "boto3",
        "botocore",
        "moto",
        "localstack",
        "adapters",
        "jwt",
    )
    offenders: list[str] = []
    src = REPO / "src"
    for path in src.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.append(node.module)
        for mod in names:
            for banned in banned_prefixes:
                if mod == banned or mod.startswith(banned + "."):
                    offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == [], "src leak:\n" + "\n".join(offenders)


# ---------------------------------------------------------------------------
# TEST-AWS-08 — uneployed IaC + CI must not deploy
# ---------------------------------------------------------------------------


def test_aws_08_given_iac_stub_when_inspect_ci_then_no_real_account_deploy():
    """
    TEST-AWS-08 / AC-09
    Given optional SAM/CDK/CFN stubs
    When CI workflows are inspected
    Then stubs exist as uneployed artifacts and CI has no real-account deploy steps
    """
    template = REPO / "adapters" / "aws" / "template.yaml"
    assert template.is_file()
    tpl = template.read_text(encoding="utf-8")
    assert "UNEPLOYED" in tpl or "Do not" in tpl or "DO NOT" in tpl or "must not" in tpl.lower()
    assert "AWS::Serverless" in tpl or "AWS::DynamoDB" in tpl
    # CRUD on the single table is enough; do not grant account-wide ListTables.
    assert "DynamoDBCrudPolicy" in tpl
    assert "ListTables" not in tpl
    assert "dynamodb:ListTables" not in tpl

    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    banned = (
        "sam deploy",
        "cdk deploy",
        "cloudformation deploy",
        "aws deploy",
        "terraform apply",
    )
    lowered = ci.lower()
    for token in banned:
        assert token not in lowered, f"CI must not deploy: found {token!r}"

    readme = (REPO / "adapters" / "aws" / "README.md").read_text(encoding="utf-8")
    assert "sam deploy" in readme.lower() or "do not" in readme.lower()


def test_aws_traveler_summary_shape_stable():
    """Helper shape used by Lambda responses stays walkable."""
    t = DigitalTraveler(
        traveler_id="trv_shape",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
    )
    summary = traveler_summary(t)
    assert set(summary) >= {
        "traveler_id",
        "status",
        "sdd_id",
        "workflow_id",
        "rework_count",
        "max_rework",
        "checkpoint_ref",
        "routing_history",
        "denied",
        "reason",
        "payload",
        "artifact_refs",
        "quality_reports",
    }
    assert summary["artifact_refs"] == []
    assert summary["quality_reports"] == []


_EXISTING_SUMMARY_KEYS = {
    "traveler_id",
    "status",
    "sdd_id",
    "workflow_id",
    "rework_count",
    "max_rework",
    "checkpoint_ref",
    "denied",
    "reason",
    "routing_history",
    "payload",
}


def _assert_existing_summary_keys(body: dict[str, Any]) -> None:
    assert _EXISTING_SUMMARY_KEYS <= set(body)
    assert isinstance(body["routing_history"], list)
    assert isinstance(body["payload"], dict)
    assert "artifact_refs" in body
    assert "quality_reports" in body
    assert isinstance(body["artifact_refs"], list)
    assert isinstance(body["quality_reports"], list)


def test_aws_handler_pass_run_exposes_manifest_and_quality_reports(
    handler_ctx, jwt_secret: str
):
    """Lambda POST /runs and GET /runs/{id} include artifact_refs and quality_reports."""
    headers = _auth_header(jwt_secret)
    create = handle_event(
        _event(
            "POST",
            "/runs",
            headers=headers,
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": {"force_quality": "PASS"},
            },
        ),
        handler_context=handler_ctx,
    )
    assert create["statusCode"] == 200, create["body"]
    body = _json(create)
    _assert_existing_summary_keys(body)
    kinds = [a["kind"] for a in body["artifact_refs"]]
    assert "manifest" in kinds
    assert body["quality_reports"]
    assert body["quality_reports"][-1]["result"] == "PASS"

    status_resp = handle_event(
        _event(
            "GET",
            f"/runs/{body['traveler_id']}",
            headers=headers,
            path_params={"id": body["traveler_id"]},
        ),
        handler_context=handler_ctx,
    )
    assert status_resp["statusCode"] == 200
    got = _json(status_resp)
    _assert_existing_summary_keys(got)
    assert [a["kind"] for a in got["artifact_refs"]] == kinds
    assert got["quality_reports"] == body["quality_reports"]


def test_aws_handler_fail_run_exposes_rework_stop_reason(handler_ctx, jwt_secret: str):
    """FAIL/ESCALATED Lambda summaries include rework_stop_reason in defect details."""
    headers = _auth_header(jwt_secret)
    create = handle_event(
        _event(
            "POST",
            "/runs",
            headers=headers,
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": {"force_quality": "FAIL"},
            },
        ),
        handler_context=handler_ctx,
    )
    assert create["statusCode"] == 200, create["body"]
    body = _json(create)
    _assert_existing_summary_keys(body)
    assert body["status"] == "escalated"
    fail_reports = [r for r in body["quality_reports"] if r["result"] == "FAIL"]
    assert fail_reports
    details = fail_reports[-1]["defect"]["details"]
    assert "rework_stop_reason=" in details

    status_resp = handle_event(
        _event(
            "GET",
            f"/runs/{body['traveler_id']}",
            headers=headers,
            path_params={"id": body["traveler_id"]},
        ),
        handler_context=handler_ctx,
    )
    assert status_resp["statusCode"] == 200
    got = _json(status_resp)
    got_fail = [r for r in got["quality_reports"] if r["result"] == "FAIL"]
    assert "rework_stop_reason=" in got_fail[-1]["defect"]["details"]


def test_aws_handler_denied_run_returns_empty_artifact_and_quality_lists(
    handler_ctx, jwt_secret: str
):
    resp = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={"sdd_id": "DES-9999", "workflow_id": "starter_factory", "payload": {}},
        ),
        handler_context=handler_ctx,
    )
    assert resp["statusCode"] == 403
    body = _json(resp)
    _assert_existing_summary_keys(body)
    assert body["artifact_refs"] == []
    assert body["quality_reports"] == []


def test_aws_get_run_exposes_eval_score_and_manifest(
    jwt_secret: str, dynamodb_client: Any
):
    """GET /runs/{id} returns eval_score and manifest artifact refs when present."""
    gateway, cp = build_aws_gateway(
        root=REPO,
        dynamodb_client=dynamodb_client,
        table_name="hextory-eval-get",
    )
    traveler = DigitalTraveler(
        traveler_id="trv_aws_eval",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
        artifact_refs=[
            artifact_ref_for_eval(
                "trv_aws_eval",
                EvalResult(
                    scorer="acceptance_criteria",
                    score=1.0,
                    threshold=1.0,
                    passed=True,
                    details={"note": "ok"},
                ),
            ),
            ArtifactRef(
                kind="manifest",
                uri="memory://manifests/trv_aws_eval/artifact-manifest.json",
                digest="abc123",
            ),
            ArtifactRef(kind="handoff", uri="memory://handoff/trv_aws_eval"),
        ],
        quality_reports=[
            QualityReport(
                report_id="qr_pass",
                at=datetime.now(timezone.utc),
                result=QualityResult.PASS,
            )
        ],
    )
    cp.save(traveler.traveler_id, traveler)
    ctx = build_handler_context(gateway=gateway)
    resp = handle_event(
        _event(
            "GET",
            f"/runs/{traveler.traveler_id}",
            headers=_auth_header(jwt_secret),
            path_params={"id": traveler.traveler_id},
        ),
        handler_context=ctx,
    )
    assert resp["statusCode"] == 200, resp["body"]
    body = _json(resp)
    _assert_existing_summary_keys(body)
    kinds = [a["kind"] for a in body["artifact_refs"]]
    assert "eval_score" in kinds
    assert "manifest" in kinds
    assert "handoff" in kinds
    eval_ref = next(a for a in body["artifact_refs"] if a["kind"] == "eval_score")
    digest = json.loads(eval_ref["digest"])
    assert digest["scorer"] == "acceptance_criteria"
    assert digest["passed"] is True


def test_aws_traveler_summary_redacts_secret_keys_in_artifacts_and_quality():
    secret_api = "live-api-key-VALUE-999"
    secret_password = "pw-secret-VALUE-777"
    traveler = DigitalTraveler(
        traveler_id="trv_aws_secret",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ESCALATED,
        artifact_refs=[
            artifact_ref_for_eval(
                "trv_aws_secret",
                EvalResult(
                    scorer="acceptance_criteria",
                    score=0.0,
                    threshold=1.0,
                    passed=False,
                    details={"api_key": secret_api, "note": "visible"},
                ),
            )
        ],
        quality_reports=[
            QualityReport(
                report_id="qr_fail",
                at=datetime.now(timezone.utc),
                result=QualityResult.FAIL,
                defect=DefectReport(
                    code="QUALITY_FAIL",
                    summary="forced fail",
                    details=json.dumps(
                        {
                            "password": secret_password,
                            "rework_stop_reason": "exhausted",
                            "note": "visible",
                        }
                    ),
                ),
            )
        ],
    )
    summary = traveler_summary(traveler)
    blob = json.dumps(summary)
    assert secret_api not in blob
    assert secret_password not in blob
    digest = json.loads(summary["artifact_refs"][0]["digest"])
    assert digest["details"]["api_key"] == "***"
    assert digest["details"]["note"] == "visible"
    details = json.loads(summary["quality_reports"][0]["defect"]["details"])
    assert details["password"] == "***"
    assert details["note"] == "visible"
    assert details["rework_stop_reason"] == "exhausted"


def test_aws_and_onprem_traveler_summary_parity():
    """On-prem and AWS helpers emit the same additive summary shape."""
    pytest.importorskip("fastapi")
    from adapters.onprem.app import traveler_summary as onprem_summary

    traveler = DigitalTraveler(
        traveler_id="trv_parity_summary",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.SHIPPED,
        artifact_refs=[
            ArtifactRef(kind="manifest", uri="memory://manifests/trv_parity_summary")
        ],
    )
    assert onprem_summary(traveler) == traveler_summary(traveler)


def test_aws_optional_metrics_port_injection(jwt_secret: str, dynamodb_client: Any):
    """Optional DES-0006 MetricsPort can be injected on the AWS path."""
    metrics = InMemoryMetrics()
    ctx = build_handler_context(
        root=REPO,
        dynamodb_client=dynamodb_client,
        table_name="hextory-metrics",
        metrics=metrics,
    )
    resp = handle_event(
        _event(
            "POST",
            "/runs",
            headers=_auth_header(jwt_secret),
            body={
                "sdd_id": "DES-0002",
                "workflow_id": "starter_factory",
                "payload": {"force_quality": "PASS"},
            },
        ),
        handler_context=ctx,
    )
    assert resp["statusCode"] == 200
    # Best-effort counters should have moved (accepted / terminal).
    assert metrics.events  # non-empty after a successful run
