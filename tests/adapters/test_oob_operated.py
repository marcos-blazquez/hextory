"""TEST-OOB-04/06/08/11/12/13 — on-prem journey, scrape hygiene, EMF, AWS wiring."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def jwt_env(monkeypatch: pytest.MonkeyPatch) -> str:
    secret = "test-oob-secret-32bytes-minimum!!"
    monkeypatch.setenv("HEXTORY_JWT_SECRET", secret)
    monkeypatch.delenv("HEXTORY_JWT_ISSUER", raising=False)
    monkeypatch.delenv("HEXTORY_JWT_AUDIENCE", raising=False)
    return secret


def test_oob_04_onprem_echoes_correlation_header(jwt_env):
    """
    TEST-OOB-04 / AC-OOB-04
    Given inbound id req-7f3a / none / invalid
    When POST /runs
    Then X-Correlation-Id echoes the effective id
    """
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from adapters.onprem.app import create_app
    from adapters.onprem.auth import mint_token
    from adapters.onprem.prometheus_metrics import PrometheusMetrics
    from adapters.onprem.wiring import build_gateway as build_onprem_gateway

    prom = PrometheusMetrics()
    gateway, _ = build_onprem_gateway(root=REPO, use_memory=True, metrics=prom)
    client = TestClient(create_app(gateway=gateway, metrics=prom))
    token = mint_token()
    headers = {"Authorization": f"Bearer {token}", "X-Correlation-Id": "req-7f3a"}
    resp = client.post(
        "/runs",
        headers=headers,
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("X-Correlation-Id") == "req-7f3a"
    traveler_id = resp.json()["traveler_id"]
    journey = client.get(
        f"/runs/{traveler_id}/journey",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert journey.status_code == 200
    assert journey.json()["correlation_id"] == "req-7f3a"

    resp2 = client.post(
        "/runs",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    assert resp2.status_code == 200
    assert resp2.headers.get("X-Correlation-Id") == resp2.json()["traveler_id"]

    resp3 = client.post(
        "/runs",
        headers={"Authorization": f"Bearer {token}", "X-Correlation-Id": "bad id\n"},
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    assert resp3.status_code == 200
    assert resp3.headers.get("X-Correlation-Id") == resp3.json()["traveler_id"]
    assert "bad id" not in (resp3.headers.get("X-Correlation-Id") or "")


def test_oob_06_journey_endpoint_auth_and_404(jwt_env):
    """
    TEST-OOB-06 / AC-OOB-06
    Given an on-prem app with a completed run
    When GET /runs/{id}/journey with / without JWT / unknown id
    Then 200 timeline / 401 / 404
    """
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from adapters.onprem.app import create_app
    from adapters.onprem.auth import mint_token
    from adapters.onprem.prometheus_metrics import PrometheusMetrics
    from adapters.onprem.wiring import build_gateway as build_onprem_gateway

    prom = PrometheusMetrics()
    gateway, _ = build_onprem_gateway(root=REPO, use_memory=True, metrics=prom)
    client = TestClient(create_app(gateway=gateway, metrics=prom))
    token = mint_token()
    created = client.post(
        "/runs",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS"},
        },
    )
    assert created.status_code == 200
    traveler_id = created.json()["traveler_id"]

    ok = client.get(
        f"/runs/{traveler_id}/journey",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["traveler_id"] == traveler_id
    assert body["entries"]
    assert body["status"] == "shipped"

    unauth = client.get(f"/runs/{traveler_id}/journey")
    assert unauth.status_code == 401

    missing = client.get(
        "/runs/trv_does_not_exist/journey",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 404


def test_oob_08_metrics_scrape_has_no_traveler_or_correlation_or_payload(jwt_env):
    """
    TEST-OOB-08 / AC-OOB-08
    Given runs with correlation ids and payloads
    When /metrics is scraped
    Then no traveler_id, correlation_id, or payload value appears
    """
    pytest.importorskip("fastapi")
    pytest.importorskip("prometheus_client")
    from fastapi.testclient import TestClient

    from adapters.onprem.app import create_app
    from adapters.onprem.auth import mint_token
    from adapters.onprem.prometheus_metrics import PrometheusMetrics
    from adapters.onprem.wiring import build_gateway as build_onprem_gateway

    prom = PrometheusMetrics()
    gateway, _ = build_onprem_gateway(root=REPO, use_memory=True, metrics=prom)
    client = TestClient(create_app(gateway=gateway, metrics=prom))
    token = mint_token()
    secret_payload = "payload-secret-xyz"
    corr = "req-card-9"
    resp = client.post(
        "/runs",
        headers={"Authorization": f"Bearer {token}", "X-Correlation-Id": corr},
        json={
            "sdd_id": "DES-0002",
            "workflow_id": "starter_factory",
            "payload": {"force_quality": "PASS", "product": secret_payload},
        },
    )
    assert resp.status_code == 200
    traveler_id = resp.json()["traveler_id"]
    scrape = client.get("/metrics")
    assert scrape.status_code == 200
    text = scrape.text
    assert traveler_id not in text
    assert corr not in text
    assert secret_payload not in text
    assert "traveler_id=" not in text
    assert "correlation_id=" not in text


def test_oob_11_prometheus_config_and_compose_profile():
    """
    TEST-OOB-11 / AC-OOB-11
    Given observability/prometheus.yml and the Compose profile
    When validated
    Then a hextory job targets api:8080/metrics and rule files are loaded
    """
    prom_path = REPO / "adapters" / "onprem" / "observability" / "prometheus.yml"
    data = yaml.safe_load(prom_path.read_text(encoding="utf-8"))
    jobs = {job["job_name"]: job for job in data["scrape_configs"]}
    assert "hextory" in jobs
    job = jobs["hextory"]
    assert job.get("metrics_path", "/metrics") == "/metrics"
    targets = job["static_configs"][0]["targets"]
    assert "api:8080" in targets
    rule_files = data.get("rule_files") or []
    assert any("alerts" in str(item) for item in rule_files)

    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    prom = compose["services"]["prometheus"]
    assert "observability" in prom.get("profiles", [])
    grafana = compose["services"]["grafana"]
    assert "observability" in grafana.get("profiles", [])
    assert "prom/prometheus:v" in prom["image"]
    assert "grafana/grafana:" in grafana["image"]


def test_oob_12_emf_metrics_emit_valid_namespace_and_sanitized_dimensions():
    """
    TEST-OOB-12 / AC-OOB-12
    Given EmfMetrics
    When counters/histograms are recorded
    Then stdout lines are valid EMF (_aws.CloudWatchMetrics, namespace Hextory, sanitized dimensions)
    """
    from adapters.aws.emf_metrics import EmfMetrics
    from src.ports.metrics import METRIC_RUN_DURATION, METRIC_RUNS_ACCEPTED

    buf = io.StringIO()
    emf = EmfMetrics(stream=buf)
    emf.increment(
        METRIC_RUNS_ACCEPTED,
        labels={
            "workflow_id": "starter_factory",
            "traveler_id": "trv_secret",
            "correlation_id": "req-secret",
        },
    )
    emf.observe(
        METRIC_RUN_DURATION,
        1.25,
        labels={"workflow_id": "starter_factory", "traveler_id": "trv_secret"},
    )
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    assert lines
    for line in lines:
        doc = json.loads(line)
        assert "_aws" in doc
        cw = doc["_aws"]["CloudWatchMetrics"][0]
        assert cw["Namespace"] == "Hextory"
        assert "Metrics" in cw
        dims = cw["Dimensions"][0]
        assert "traveler_id" not in dims
        assert "correlation_id" not in dims
        assert "trv_secret" not in line
        assert "req-secret" not in line
        metric_name = cw["Metrics"][0]["Name"]
        assert metric_name in doc


def test_oob_13_aws_wiring_emf_opt_in(monkeypatch, jwt_env):
    """
    TEST-OOB-13 / AC-OOB-13
    Given HEXTORY_METRICS unset / emf
    When the Lambda handler runs
    Then no EMF output / EMF + journey JSON lines carrying the correlation id
    """
    pytest.importorskip("boto3")
    pytest.importorskip("moto")
    from moto import mock_aws

    from adapters.aws.auth import mint_token
    from adapters.aws.handlers import build_handler_context, handle_event

    def _event(token: str) -> dict:
        return {
            "version": "2.0",
            "rawPath": "/runs",
            "headers": {
                "authorization": f"Bearer {token}",
                "x-correlation-id": "req-aws-1",
            },
            "requestContext": {"http": {"method": "POST"}},
            "body": json.dumps(
                {
                    "sdd_id": "DES-0002",
                    "workflow_id": "starter_factory",
                    "payload": {"force_quality": "PASS"},
                }
            ),
        }

    monkeypatch.delenv("HEXTORY_METRICS", raising=False)
    captured = io.StringIO()
    monkeypatch.setattr("sys.stdout", captured)
    with mock_aws():
        ctx = build_handler_context(use_memory=True)
        token = mint_token()
        resp = handle_event(_event(token), handler_context=ctx)
    assert resp["statusCode"] == 200
    assert "CloudWatchMetrics" not in captured.getvalue()

    monkeypatch.setenv("HEXTORY_METRICS", "emf")
    captured_emf = io.StringIO()
    monkeypatch.setattr("sys.stdout", captured_emf)
    # EmfMetrics / JsonJourneyLog default to sys.stdout at construction.
    with mock_aws():
        ctx = build_handler_context(use_memory=True)
        token = mint_token()
        resp = handle_event(_event(token), handler_context=ctx)
    assert resp["statusCode"] == 200
    out = captured_emf.getvalue()
    assert "CloudWatchMetrics" in out
    assert "Hextory" in out
    assert "req-aws-1" in out
    assert "hextory.journey_event@0.1" in out
    headers = {k.lower(): v for k, v in (resp.get("headers") or {}).items()}
    assert headers.get("x-correlation-id") == "req-aws-1"


def test_oob_cli_journey_command(tmp_path, capsys, monkeypatch):
    """CLI `hextory journey` prints a timeline for a persisted run."""
    from adapters.local.cli import main

    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory"
    code = main(
        [
            "run",
            "--sdd",
            "DES-0002",
            "--force-quality",
            "PASS",
            "--correlation-id",
            "req-cli-1",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    traveler_id = None
    for line in out.splitlines():
        if line.startswith("traveler_id="):
            traveler_id = line.split("=", 1)[1].strip()
    assert traveler_id
    code = main(["journey", traveler_id, "--store-dir", str(store)])
    text = capsys.readouterr().out
    assert code == 0
    assert "correlation_id=req-cli-1" in text
    assert "assembly" in text
