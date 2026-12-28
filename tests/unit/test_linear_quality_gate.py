"""Unit: linear_quality_gate definition (DES-0007 / TEST-LQG-01)."""

from __future__ import annotations

from src.graphs.linear_quality_gate import (
    LINEAR_QUALITY_GATE_MAX_REWORK,
    LINEAR_QUALITY_GATE_WORKFLOW_ID,
    build_linear_quality_gate_definition,
    register_linear_quality_gate,
)
from src.graphs.registry import GraphRegistry
from src.graphs.starter import STARTER_WORKFLOW_ID, register_starter


def test_test_lqg_01_definition_is_distinct_linear_topology():
    """TEST-LQG-01: workflow_id, sdd_id, intake alias, no rework edge, max_rework=0."""
    definition = build_linear_quality_gate_definition()
    assert definition.workflow_id == LINEAR_QUALITY_GATE_WORKFLOW_ID
    assert definition.workflow_id == "linear_quality_gate"
    assert definition.workflow_id != STARTER_WORKFLOW_ID
    assert definition.sdd_id == "DES-0007"
    assert definition.entry_node == "assembly"
    assert definition.max_rework == LINEAR_QUALITY_GATE_MAX_REWORK == 0
    assert set(definition.nodes) == {"assembly", "quality", "packaging"}

    labels = {(e.source, e.target, e.on_decision, e.label) for e in definition.edges}
    assert ("assembly", "quality", None, "to_quality") in labels
    assert ("quality", "packaging", "pass", "pass_to_packaging") in labels
    assert not any(e.on_decision == "rework" for e in definition.edges)
    assert not any(e.target == "assembly" and e.source == "quality" for e in definition.edges)


def test_test_lqg_01_registry_holds_both_workflows():
    """TEST-LQG-01: registry contains linear_quality_gate distinct from starter_factory."""
    registry = GraphRegistry()
    register_starter(registry)
    register_linear_quality_gate(registry)
    assert registry.has("starter_factory")
    assert registry.has("linear_quality_gate")
    ids = registry.workflow_ids()
    assert "starter_factory" in ids
    assert "linear_quality_gate" in ids
    starter = registry.get("starter_factory")
    linear = registry.get("linear_quality_gate")
    assert starter is not None and linear is not None
    assert starter.workflow_id != linear.workflow_id
    assert starter.sdd_id == "DES-0002"
    assert linear.sdd_id == "DES-0007"
    assert any(e.on_decision == "rework" for e in starter.edges)
    assert not any(e.on_decision == "rework" for e in linear.edges)
