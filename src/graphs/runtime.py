"""Pure graph runtime — walks registry edges; optional checkpointer via port.

Core does not import MemorySaver or LangGraph types (DES-0002-J / AC-11).
DES-0012: pause when ``payload["_human_review"].state == "pending"`` and
resume from the paused node rather than ``entry_node``.
"""

from __future__ import annotations

from typing import Optional

from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.graphs.registry import Edge, WorkflowDefinition
from src.policies.human_review import pending_human_review, pending_human_review_node
from src.policies.station_config import validate_node_config
from src.ports.checkpointer import Checkpointer

BRANCH_OUTCOME_KEY = "_branch_outcome"


def _last_decision(traveler: DigitalTraveler) -> Optional[str]:
    if not traveler.routing_history:
        return None
    return traveler.routing_history[-1].decision.value


def _branch_outcome(traveler: DigitalTraveler, station_id: str) -> Optional[str]:
    raw = traveler.payload.get(BRANCH_OUTCOME_KEY) or {}
    if not isinstance(raw, dict):
        return None
    value = raw.get(station_id)
    return str(value) if value is not None else None


def _is_conditional(edge: Edge) -> bool:
    return bool(edge.on_outcome or edge.on_status or edge.on_decision)


def _match_edge(edge: Edge, traveler: DigitalTraveler) -> bool:
    if edge.on_outcome is not None and _branch_outcome(traveler, edge.source) != edge.on_outcome:
        return False
    if edge.on_status is not None and traveler.status.value != edge.on_status:
        return False
    if edge.on_decision is not None and _last_decision(traveler) != edge.on_decision:
        return False
    return True


def resolve_next_node(
    definition: WorkflowDefinition,
    current: str,
    traveler: DigitalTraveler,
) -> Optional[str]:
    """Pick the next node_id from registry edges (shared by pure + LangGraph adapters)."""
    candidates = [e for e in definition.edges if e.source == current]
    # DES-0014-I: prefer on_outcome, then on_status / on_decision, then unconditional.
    outcome_edges = [e for e in candidates if e.on_outcome]
    conditional = [
        e for e in candidates if not e.on_outcome and (e.on_status or e.on_decision)
    ]
    unconditional = [e for e in candidates if not _is_conditional(e)]

    for edge in outcome_edges:
        if _match_edge(edge, traveler):
            return edge.target
    for edge in conditional:
        if _match_edge(edge, traveler):
            return edge.target
    for edge in unconditional:
        if _match_edge(edge, traveler):
            return edge.target
    return None


def _start_node(definition: WorkflowDefinition, traveler: DigitalTraveler) -> str:
    paused = pending_human_review_node(traveler)
    if paused and paused in definition.nodes:
        return paused
    return definition.entry_node


def _validate_node_meta(definition: WorkflowDefinition, node_id: str) -> None:
    meta = definition.node_meta.get(node_id)
    if meta is None:
        return
    validate_node_config(meta.kind, meta.config)


def run_workflow(
    definition: WorkflowDefinition,
    traveler: DigitalTraveler,
    *,
    checkpointer: Optional[Checkpointer] = None,
    max_steps: int = 64,
) -> DigitalTraveler:
    """Execute from entry_node until terminal status or no next edge."""
    node_id: Optional[str] = _start_node(definition, traveler)
    steps = 0

    while node_id is not None and steps < max_steps:
        if traveler.status.value in definition.terminal_statuses:
            break

        fn = definition.nodes.get(node_id)
        if fn is None:
            raise KeyError(f"unknown node_id={node_id} in workflow {definition.workflow_id}")

        _validate_node_meta(definition, node_id)
        traveler = fn(traveler)
        steps += 1

        if checkpointer is not None:
            ref = checkpointer.save(traveler.traveler_id, traveler)
            traveler.checkpoint_ref = ref

        if traveler.status.value in definition.terminal_statuses:
            break

        # After quality escalated, stop even if somehow not in terminal set yet.
        if traveler.status == TravelerStatus.ESCALATED:
            break

        # DES-0012-K: park — do not follow edges while a human review is pending.
        if pending_human_review(traveler) is not None:
            break

        node_id = resolve_next_node(definition, node_id, traveler)

    return traveler


class PureGraphRunner:
    """GraphRunner that delegates to the pure registry walker (default / stable path)."""

    def run(
        self,
        definition: WorkflowDefinition,
        traveler: DigitalTraveler,
        *,
        checkpointer: Optional[Checkpointer] = None,
        max_steps: int = 64,
    ) -> DigitalTraveler:
        return run_workflow(
            definition,
            traveler,
            checkpointer=checkpointer,
            max_steps=max_steps,
        )
