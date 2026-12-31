"""TEST-RUN-02/03/04 — HTTP run bind parity on on-prem + AWS (DES-0009).

BDD-style Given/When/Then in ordinary pytest (not Cucumber).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _onprem_client(monkeypatch: pytest.MonkeyPatch, gateway=None):
    pytest.importorskip("fastapi")
    pytest.importorskip("jwt")
    from fastapi.testclient import TestClient

    from adapters.onprem.app import create_app
    from adapters.onprem.auth import mint_token
    from adapters.onprem.wiring import build_gateway as build_onprem_gateway

    secret = "test-onprem-secret-32bytes-min!!"
    monkeypatch.setenv("HEXTORY_JWT_SECRET", secret)
    monkeypatch.delenv("HEXTORY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("HEXTORY_JWT_AUDIENCE", raising=False)
    if gateway is None:
        gateway, _ = build_onprem_gateway(root=REPO, use_memory=True)
    app = create_app(gateway=gateway)
    token = mint_token(secret=secret)
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def _aws_invoke(monkeypatch: pytest.MonkeyPatch, event: dict, handler_context=None):
    pytest.importorskip("boto3")
    pytest.importorskip("moto")
    pytest.importorskip("jwt")
    from moto import mock_aws

    from adapters.aws.auth import mint_token
    from adapters.aws.handlers import build_handler_context, handle_event

    secret = "test-aws-secret-32bytes-minimum!!"
    monkeypatch.setenv("HEXTORY_JWT_SECRET", secret)
    monkeypatch.delenv("HEXTORY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("HEXTORY_JWT_AUDIENCE", raising=False)
    token = mint_token(secret=secret)
    headers = dict(event.get("headers") or {})
    if "authorization" not in {k.lower() for k in headers}:
        headers["authorization"] = f"Bearer {token}"
    event = {**event, "headers": headers}
    with mock_aws():
        ctx = handler_context or build_handler_context(root=REPO, use_memory=True)
        return handle_event(event, handler_context=ctx), ctx


def test_run_02_given_onprem_post_runs_when_vars_supplied_then_accepted(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-02 / AC-RUN-02
    Given an on-prem bind with JWT
    When POST /runs includes sdd_id, workflow_id, payload.vars, idempotency_key
    Then the run is accepted and payload.vars is present on the traveler summary
    """
    client, auth = _onprem_client(monkeypatch)
    resp = client.post(
        "/runs",
        headers=auth,
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS", "vars": {"flow_greeting": "hi"}},
            "idempotency_key": "run-bind-onprem-1",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["denied"] is False
    assert body["traveler_id"]
    assert body["payload"]["vars"]["flow_greeting"] == "hi"


def test_run_02_given_aws_post_runs_when_vars_supplied_then_accepted(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-02 / AC-RUN-02
    Given an AWS harness with JWT
    When POST /runs includes sdd_id, workflow_id, payload.vars, idempotency_key
    Then the run is accepted and payload.vars is present on the traveler summary
    """
    resp, _ = _aws_invoke(
        monkeypatch,
        {
            "rawPath": "/runs",
            "requestContext": {"http": {"method": "POST"}},
            "body": json.dumps(
                {
                    "sdd_id": "DES-0002",
                    "workflow_id": "starter_factory",
                    "payload": {
                        "force_quality": "PASS",
                        "vars": {"flow_greeting": "hi"},
                    },
                    "idempotency_key": "run-bind-aws-1",
                }
            ),
        },
    )
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["denied"] is False
    assert body["payload"]["vars"]["flow_greeting"] == "hi"


def test_run_03_given_onprem_when_missing_jwt_or_draft_sdd_then_401_vs_403(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-03 / AC-RUN-03
    Given an on-prem bind
    When POST /runs is called without JWT, then with JWT and a Draft sdd_id
    Then auth failure is 401 and Gatekeeper denial is 403 with denied traveler
    """
    client, auth = _onprem_client(monkeypatch)
    unauth = client.post(
        "/runs",
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    denied = client.post(
        "/runs",
        headers=auth,
        json={
            "sdd_id": "DES-9999",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    assert unauth.status_code == 401
    assert denied.status_code == 403
    body = denied.json()
    assert body["denied"] is True
    assert body["status"] == "denied"
    assert body["traveler_id"]


def test_run_03_given_aws_when_missing_jwt_or_draft_sdd_then_401_vs_403(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-03 / AC-RUN-03
    Given an AWS harness
    When POST /runs is called without JWT, then with JWT and a Draft sdd_id
    Then auth failure is 401 and Gatekeeper denial is 403 with denied traveler
    """
    pytest.importorskip("boto3")
    pytest.importorskip("moto")
    pytest.importorskip("jwt")
    from moto import mock_aws

    from adapters.aws.handlers import build_handler_context, handle_event

    from adapters.aws.auth import mint_token

    secret = "test-aws-secret-32bytes-minimum!!"
    monkeypatch.setenv("HEXTORY_JWT_SECRET", secret)
    token = mint_token(secret=secret)
    with mock_aws():
        ctx = build_handler_context(root=REPO, use_memory=True)
        unauth = handle_event(
            {
                "rawPath": "/runs",
                "requestContext": {"http": {"method": "POST"}},
                "body": json.dumps(
                    {
                        "sdd_id": "DES-0002",
                        "workflow_id": "starter_factory",
                        "payload": {"force_quality": "PASS"},
                    }
                ),
            },
            handler_context=ctx,
        )
        denied = handle_event(
            {
                "rawPath": "/runs",
                "headers": {"authorization": f"Bearer {token}"},
                "requestContext": {"http": {"method": "POST"}},
                "body": json.dumps(
                    {
                        "sdd_id": "DES-9999",
                        "workflow_id": "starter_factory",
                        "payload": {"force_quality": "PASS"},
                    }
                ),
            },
            handler_context=ctx,
        )
    assert unauth["statusCode"] == 401
    assert denied["statusCode"] == 403
    denied_body = json.loads(denied["body"])
    assert denied_body["denied"] is True
    assert denied_body["status"] == "denied"


def test_run_04_given_onprem_when_unknown_traveler_then_404_on_get_and_resume(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-04 / AC-RUN-04
    Given an on-prem bind with JWT
    When GET and resume target an unknown traveler_id
    Then both responses are 404
    """
    client, auth = _onprem_client(monkeypatch)
    missing = "trv_does_not_exist"
    got = client.get(f"/runs/{missing}", headers=auth)
    resumed = client.post(f"/runs/{missing}/resume", headers=auth)
    assert got.status_code == 404
    assert resumed.status_code == 404
    assert "traveler not found" in got.json()["detail"]
    assert "traveler not found" in resumed.json()["detail"]


def test_run_04_given_aws_when_unknown_traveler_then_404_on_get_and_resume(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-04 / AC-RUN-04
    Given an AWS harness with JWT
    When GET and resume target an unknown traveler_id
    Then both responses are 404
    """
    missing = "trv_does_not_exist"
    got, ctx = _aws_invoke(
        monkeypatch,
        {
            "rawPath": f"/runs/{missing}",
            "requestContext": {"http": {"method": "GET"}},
            "pathParameters": {"id": missing},
        },
    )
    resumed, _ = _aws_invoke(
        monkeypatch,
        {
            "rawPath": f"/runs/{missing}/resume",
            "requestContext": {"http": {"method": "POST"}},
            "pathParameters": {"id": missing},
        },
        handler_context=ctx,
    )
    assert got["statusCode"] == 404
    assert resumed["statusCode"] == 404
    assert "traveler not found" in json.loads(got["body"])["detail"]
    assert "traveler not found" in json.loads(resumed["body"])["detail"]


def test_run_02_given_onprem_env_profile_when_create_then_merge_and_redact_secret(
    monkeypatch: pytest.MonkeyPatch,
):
    """
    TEST-RUN-02 / TEST-RUN-05 / DES-0009-G
    Given an on-prem gateway wired with a staging Environment that holds a secret
    When POST /runs sends consumer vars plus a template field
    Then client vars survive, env fills region, and the secret snapshot is redacted
    """
    pytest.importorskip("fastapi")
    from adapters.local.variable_source import InMemoryEnvironmentSource
    from adapters.onprem.wiring import build_gateway as build_onprem_gateway
    from src.ports.variable_resolver import REDACTED

    secret = "tok-http-secret-999"
    env = InMemoryEnvironmentSource(
        {"staging": {"region": "eu-west", "api_token": secret}},
        secret_names={"api_token"},
    )
    gateway, _ = build_onprem_gateway(
        root=REPO, use_memory=True, environment_source=env
    )
    client, auth = _onprem_client(monkeypatch, gateway=gateway)
    resp = client.post(
        "/runs",
        headers=auth,
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "env_profile": "staging",
            "payload": {
                "force_quality": "PASS",
                "vars": {"flow_greeting": "hi"},
                "prompt": "Say {{flow_greeting}} to {{region}}",
                "auth_header": "Bearer {{api_token}}",
            },
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["payload"]["prompt"] == "Say hi to eu-west"
    assert body["payload"]["vars"]["flow_greeting"] == "hi"
    assert body["payload"]["vars"]["region"] == "eu-west"
    assert body["payload"]["vars"]["api_token"] == REDACTED
    assert secret not in json.dumps(body["payload"]["vars"])
    assert secret not in (body.get("reason") or "")
