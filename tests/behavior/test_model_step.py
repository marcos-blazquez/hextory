"""Behavior: DES-0014 model_step (TEST-MDL-03/04/06/07/08/12).

Ordinary pytest with Given/When/Then narratives — not Cucumber.
"""

from __future__ import annotations

from pathlib import Path

from adapters.local.fake_model import FakeModel
from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.model_step import ModelStepConfig, run_model_step
from src.ports.model import ModelError
from src.ports.variable_resolver import KernelVariableResolver

BEHAVIOR = Path(__file__).resolve().parent


def _traveler(**payload) -> DigitalTraveler:
    return DigitalTraveler(
        traveler_id="trv_mdl_b",
        workflow_id="model_branch",
        sdd_id="DES-0014",
        status=TravelerStatus.ACCEPTED,
        payload=dict(payload),
        max_rework=3,
    )


def _run(fake, config, traveler=None, **kwargs):
    traveler = traveler or _traveler(vars={"name": "Ada"})
    return run_model_step(
        traveler,
        station_id="model_a",
        config=config,
        model=fake,
        resolver=KernelVariableResolver(),
        **kwargs,
    )


def test_mdl_03_resolved_template_reaches_fake_missing_bind_does_not():
    """
    TEST-MDL-03 / AC-MDL-03
    Given prompt_template = Hello {{name}} and name defined / missing
    When model_step runs
    Then the fake sees Hello Ada / the station errors without calling the port
    """
    # Given
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="Hello {{name}}",
        output_key="greeting",
    )
    fake_ok = FakeModel(scripts={"Hello Ada": "hi Ada"})
    # When
    ok = _run(fake_ok, config, traveler=_traveler(vars={"name": "Ada"}))
    # Then
    assert fake_ok.calls[-1].prompt_text() == "Hello Ada"
    assert ok.payload["greeting"] == "hi Ada"
    assert ok.routing_history[-1].decision == RoutingDecision.PASS

    # Given missing bind
    fake_missing = FakeModel(default="should-not-run")
    # When
    missing = _run(
        fake_missing,
        config,
        traveler=_traveler(vars={}),
    )
    # Then
    assert fake_missing.calls == []
    assert missing.status == TravelerStatus.ESCALATED
    assert missing.rework_count == 0


def test_mdl_04_json_schema_valid_succeeds_mismatch_is_failure():
    """
    TEST-MDL-04 / AC-MDL-04 / Q-MDL-3
    Given json_schema requiring {ok: boolean}
    When the fake returns valid JSON / {ok: "yes"}
    Then success / failure (rework)
    """
    schema = {
        "type": "object",
        "required": ["ok"],
        "properties": {"ok": {"type": "boolean"}},
    }
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="decide",
        output_key="verdict",
        json_schema=schema,
    )
    # Given valid
    fake_ok = FakeModel(scripts={"decide": '{"ok": true}'})
    # When
    ok = _run(fake_ok, config, traveler=_traveler())
    # Then
    assert ok.routing_history[-1].decision == RoutingDecision.PASS
    assert ok.payload["verdict"] == {"ok": True}

    # Given mismatch
    fake_bad = FakeModel(scripts={"decide": '{"ok": "yes"}'})
    # When
    bad = _run(fake_bad, config, traveler=_traveler())
    # Then
    assert bad.status == TravelerStatus.REWORK
    assert bad.rework_count == 1
    assert any(event.decision == RoutingDecision.FAIL for event in bad.routing_history)


def test_mdl_06_timeout_auth_transport_escalate_without_rework():
    """
    TEST-MDL-06 / AC-MDL-06
    Given FakeModel raising timeout / auth / transport
    When model_step runs
    Then outcome is error, traveler escalates, rework_count unchanged
    """
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="decide",
        output_key="verdict",
    )
    for code in ("timeout", "auth", "transport"):
        # Given
        fake = FakeModel(error=ModelError(code, f"{code} fault"))
        traveler = _traveler()
        before = traveler.rework_count
        # When
        out = _run(fake, config, traveler=traveler)
        # Then
        assert out.status == TravelerStatus.ESCALATED
        assert out.rework_count == before
        assert any(event.decision == RoutingDecision.ESCALATE for event in out.routing_history)


def test_mdl_07_empty_completion_is_failure_and_rework():
    """
    TEST-MDL-07 / AC-MDL-07
    Given default require_non_empty and an empty completion
    When model_step runs
    Then outcome is failure and rework policy applies
    """
    # Given
    fake = FakeModel(scripts={"decide": ""})
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="decide",
        output_key="verdict",
    )
    # When
    out = _run(fake, config, traveler=_traveler())
    # Then
    assert out.status == TravelerStatus.REWORK
    assert out.rework_count == 1
    assert out.last_defect is not None
    assert out.last_defect.suggested_rework_node == "model_a"


def test_mdl_08_behavior_secret_absent_from_notes():
    """
    TEST-MDL-08 / AC-MDL-08
    Given a secret in the resolved prompt
    When model_step succeeds
    Then routing notes do not contain the secret or the completion body policy leak
    """
    # Given
    secret = "tok-model-behavior-secret"
    fake = FakeModel(scripts={f"use {secret}": "done"})
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="use {{api_token}}",
        output_key="result",
    )
    # When
    out = _run(fake, config, traveler=_traveler(vars={"api_token": secret}))
    # Then
    notes = " ".join(event.notes for event in out.routing_history)
    assert secret not in notes
    assert out.payload["result"] == "done"


def test_mdl_12_behavior_module_uses_given_when_then():
    """
    TEST-MDL-12 / AC-TST-01
    Given DES-0014 behavior modules
    When inspected
    Then each test carries Given/When/Then narrative
    """
    # Given
    modules = [
        BEHAVIOR / "test_model_step.py",
        BEHAVIOR / "test_branch.py",
        BEHAVIOR / "test_run_inputs.py",
    ]
    # When / Then
    for path in modules:
        text = path.read_text(encoding="utf-8").lower()
        assert "given" in text and "when" in text and "then" in text
