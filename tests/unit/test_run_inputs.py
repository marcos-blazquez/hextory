"""TEST-RIN-03 — declared run-input defaults."""

from __future__ import annotations

from src.policies.run_inputs import RunInputSpec, bind_run_inputs


def test_rin_03_optional_default_applies_when_trigger_omits_input():
    """
    TEST-RIN-03 / AC-RIN-03
    Given optional priority with default normal
    When the trigger omits it
    Then flow var priority=normal
    """
    # Given
    specs = [
        RunInputSpec(name="priority", type="string", required=False, default="normal"),
    ]
    payload = {"force_quality": "PASS"}
    # When
    bound = bind_run_inputs(payload, specs)
    # Then
    assert bound["vars"]["priority"] == "normal"


def test_rin_unknown_keys_are_ignored():
    """
    Q-RIN-1
    Given a declared ticket_title and an extra webhook field
    When bind runs
    Then the extra key is ignored and ticket_title is seeded
    """
    specs = [RunInputSpec(name="ticket_title", type="string", required=True)]
    bound = bind_run_inputs(
        {"ticket_title": "Login fails", "webhook_delivery_id": "abc"},
        specs,
    )
    assert bound["vars"]["ticket_title"] == "Login fails"
    assert "webhook_delivery_id" not in bound["vars"]
