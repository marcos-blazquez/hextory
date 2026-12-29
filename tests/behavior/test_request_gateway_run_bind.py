"""Behavior: RequestGateway run bind (DES-0009 / TEST-RUN-05/06/07).

Given/When/Then scenarios in ordinary pytest (NG6: no Cucumber / Gherkin).
Traceability: REQ-0021 (proposed), REQ-0013, REQ-0020 → DES-0009-C/G/H.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Optional

from adapters.local.memory_checkpointer import MemoryCheckpointer
from adapters.local.variable_source import InMemoryEnvironmentSource
from src.domain.statuses import TravelerStatus
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.starter import register_starter
from src.policies.gate import PolicyGatekeeper
from src.ports.metrics import METRIC_GATE_DENIALS, InMemoryMetrics
from src.ports.sdd_status import SddStatus
from src.ports.variable_resolver import REDACTED, KernelVariableResolver
from tests.conftest import FakeSddStatusReader

SECRET = "tok-run-bind-secret-xyz"


def _gateway(
    *,
    statuses: Optional[dict[str, SddStatus]] = None,
    metrics: Optional[InMemoryMetrics] = None,
    env: Optional[InMemoryEnvironmentSource] = None,
    checkpointer: Optional[MemoryCheckpointer] = None,
) -> RequestGateway:
    registry = GraphRegistry()
    register_starter(registry)
    source = env or InMemoryEnvironmentSource(
        {
            "staging": {
                "region": "eu-west",
                "api_token": SECRET,
                "flow_greeting": "env-hi",
            }
        },
        secret_names={"api_token"},
    )
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(
            FakeSddStatusReader(statuses or {"DES-0002": SddStatus.APPROVED})
        ),
        registry=registry,
        metrics=metrics,
        checkpointer=checkpointer,
        variable_resolver=KernelVariableResolver(),
        environment_source=source,
    )


def test_given_consumer_vars_and_adapter_env_when_create_then_merge_without_wiping_client_vars():
    """
    TEST-RUN-05 / AC-RUN-05 / DES-0009-C + DES-0009-G (Q-RUN-1)
    Given adapter Environment region=eu-west and consumer payload.vars flow_greeting=hi
    When RequestGateway.run creates a starter run with prompt templates
    Then station inputs resolve from the merged map and client vars are kept
    """
    # Given
    gw = _gateway()
    payload = {
        "vars": {"flow_greeting": "hi"},
        "prompt": "Say {{flow_greeting}} to {{region}}",
        "force_quality": "PASS",
    }

    # When
    result = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload=payload,
        env_profile="staging",
    )

    # Then
    assert result.denied is False
    assert result.traveler.status == TravelerStatus.SHIPPED
    assert result.traveler.payload["prompt"] == "Say hi to eu-west"
    assert result.traveler.payload["vars"]["flow_greeting"] == "hi"
    assert result.traveler.payload["vars"]["region"] == "eu-west"
    assert result.traveler.payload["vars"]["api_token"] == REDACTED
    assert payload["vars"] == {"flow_greeting": "hi"}


def test_given_undefined_bind_when_create_then_fail_closed_before_stations():
    """
    TEST-RUN-05 / DES-0008-D / DES-0009 §10
    Given an Approved workflow and a station field binding {{missing}}
    When the run is created
    Then resolve fails closed before assembly and the error snapshot is structured
    """
    # Given
    gw = _gateway()

    # When
    result = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"prompt": "hello {{missing}}", "force_quality": "PASS"},
        env_profile="staging",
    )

    # Then
    assert result.denied is True
    assert result.traveler.status == TravelerStatus.DENIED
    assert all(e.node_id != "assembly" for e in result.traveler.routing_history)
    assert result.traveler.payload["_resolve_error"]["code"] == "undefined_variable"
    assert "missing" in result.traveler.payload["_resolve_error"]["missing_names"]


def test_given_secret_env_when_create_succeeds_or_fails_then_snapshots_and_errors_redact():
    """
    TEST-RUN-05 / DES-0008 §3.3
    Given a secret-backed api_token in the Environment profile
    When one create binds it and another fails with the secret text in the template
    Then payload.vars, reason, and resolve error never hold the raw secret
    """
    # Given
    gw = _gateway()

    # When
    ok = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"auth_header": "Bearer {{api_token}}", "force_quality": "PASS"},
        env_profile="staging",
    )
    bad = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"note": f"leaked {SECRET} {{{{nope}}}}", "force_quality": "PASS"},
        env_profile="staging",
    )

    # Then
    assert ok.denied is False
    assert ok.traveler.payload["auth_header"] == f"Bearer {SECRET}"
    assert ok.traveler.payload["vars"]["api_token"] == REDACTED
    assert SECRET not in repr(ok.traveler.payload["vars"])
    assert SECRET not in bad.reason
    assert SECRET not in repr(bad.traveler.payload.get("_resolve_error"))
    assert SECRET not in repr(bad.traveler.payload.get("vars"))


def test_given_checkpointed_run_when_resume_then_payload_vars_are_not_re_resolved():
    """
    TEST-RUN-05 / DES-0009-H (Q-RUN-2)
    Given a completed create that checkpointed payload.vars from staging
    When the Environment source is replaced and the traveler is resumed
    Then resume returns the checkpointed vars and does not re-resolve
    """
    # Given
    store = MemoryCheckpointer()
    env = InMemoryEnvironmentSource(
        {"staging": {"region": "eu-west", "flow_greeting": "env-hi"}},
    )
    gw = _gateway(env=env, checkpointer=store)
    created = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={
            "vars": {"flow_greeting": "hi"},
            "prompt": "Say {{flow_greeting}} to {{region}}",
            "force_quality": "PASS",
        },
        env_profile="staging",
    )
    env._profiles["staging"] = {"region": "us-east-1", "flow_greeting": "changed"}

    # When
    resumed = gw.resume(created.traveler.traveler_id)

    # Then
    assert created.traveler.payload["vars"]["region"] == "eu-west"
    assert created.traveler.payload["prompt"] == "Say hi to eu-west"
    assert resumed is not None
    assert resumed.traveler.payload["vars"]["region"] == "eu-west"
    assert resumed.traveler.payload["prompt"] == "Say hi to eu-west"
    loaded = store.load(created.traveler.traveler_id)
    assert loaded is not None
    assert loaded.payload["vars"]["region"] == "eu-west"


def test_given_draft_workflow_sdd_when_create_then_gatekeeper_still_denies():
    """
    TEST-RUN-06 / AC-RUN-06
    Given a Draft workflow SDD and a payload that would otherwise resolve
    When the run is created with the resolver wired
    Then Gatekeeper denies and variables are not resolved
    """
    # Given
    metrics = InMemoryMetrics()
    gw = _gateway(
        statuses={"DES-9999": SddStatus.DRAFT, "DES-0002": SddStatus.APPROVED},
        metrics=metrics,
    )

    # When
    result = gw.run(
        workflow_id="starter_factory",
        sdd_id="DES-9999",
        payload={"prompt": "{{region}}", "force_quality": "PASS"},
        env_profile="staging",
    )

    # Then
    assert result.denied is True
    assert "_resolve_error" not in result.traveler.payload
    assert result.traveler.payload["prompt"] == "{{region}}"
    assert metrics.total(METRIC_GATE_DENIALS) == 1


def test_run_07_this_module_uses_given_when_then_docstrings():
    """
    TEST-RUN-07 / AC-RUN-07
    Given this behavior module
    When each scenario docstring is inspected
    Then every scenario states Given, When and Then
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    tests = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    assert tests
    for fn in tests:
        doc = ast.get_docstring(fn) or ""
        for word in ("Given", "When", "Then"):
            assert word in doc, f"{fn.name} missing {word}"
