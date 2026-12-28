"""Linear quality gate: intake → quality → packaging; FAIL escalates (DES-0007).

Intake reuses the assembly node id/callable (Q-LQG-1). There is no FAIL→rework
edge; max_rework is 0 so the first quality FAIL escalates (DES-0007-D).
"""

from __future__ import annotations

from typing import Iterable, Optional

from src.departments.assembly import NODE_ID as ASSEMBLY
from src.departments.assembly import run_assembly
from src.departments.packaging import NODE_ID as PACKAGING
from src.departments.packaging import run_packaging
from src.departments.quality import NODE_ID as QUALITY
from src.departments.quality import run_quality
from src.domain.traveler import AuditEvent, DigitalTraveler, utc_now
from src.graphs.registry import Edge, GraphRegistry, WorkflowDefinition
from src.ports.eval import EvalPort
from src.ports.llm import LlmPort

LINEAR_QUALITY_GATE_WORKFLOW_ID = "linear_quality_gate"
LINEAR_QUALITY_GATE_SDD_ID = "DES-0007"
LINEAR_QUALITY_GATE_MAX_REWORK = 0


def _mark_intake(traveler: DigitalTraveler) -> DigitalTraveler:
    """Record the intake alias without changing the assembly node id (Q-LQG-1)."""
    traveler.audit = [
        *traveler.audit,
        AuditEvent(
            at=utc_now(),
            actor="assembly",
            action="intake",
            detail="linear_quality_gate intake (assembly reuse)",
        ),
    ]
    return traveler


def build_linear_quality_gate_definition(
    sdd_id: str = LINEAR_QUALITY_GATE_SDD_ID,
    *,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> WorkflowDefinition:
    wf = WorkflowDefinition(
        workflow_id=LINEAR_QUALITY_GATE_WORKFLOW_ID,
        sdd_id=sdd_id,
        entry_node=ASSEMBLY,
        max_rework=LINEAR_QUALITY_GATE_MAX_REWORK,
    )
    retry_codes = tuple(non_retryable_codes)
    inject_quality = (
        llm is not None
        or eval_port is not None
        or stop_on_repeated_defect
        or bool(retry_codes)
    )

    if llm is None:

        def _intake(traveler: DigitalTraveler) -> DigitalTraveler:
            return _mark_intake(run_assembly(traveler))

        wf.register_node(ASSEMBLY, _intake)
    else:

        def _intake_llm(traveler: DigitalTraveler) -> DigitalTraveler:
            return _mark_intake(run_assembly(traveler, llm=llm))

        wf.register_node(ASSEMBLY, _intake_llm)

    if not inject_quality:
        wf.register_node(QUALITY, run_quality)
    else:

        def _quality(traveler: DigitalTraveler) -> DigitalTraveler:
            return run_quality(
                traveler,
                llm=llm,
                eval_port=eval_port,
                stop_on_repeated_defect=stop_on_repeated_defect,
                non_retryable_codes=retry_codes,
            )

        wf.register_node(QUALITY, _quality)

    wf.register_node(PACKAGING, run_packaging)

    # intake (assembly) → quality
    wf.register_edge(Edge(source=ASSEMBLY, target=QUALITY, label="to_quality"))
    # quality PASS → packaging
    wf.register_edge(
        Edge(
            source=QUALITY,
            target=PACKAGING,
            on_decision="pass",
            label="pass_to_packaging",
        )
    )
    # quality FAIL → no rework edge; runner stops at escalated (DES-0007-B/D)
    return wf


def register_linear_quality_gate(
    registry: GraphRegistry,
    sdd_id: str = LINEAR_QUALITY_GATE_SDD_ID,
    *,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> WorkflowDefinition:
    definition = build_linear_quality_gate_definition(
        sdd_id=sdd_id,
        llm=llm,
        eval_port=eval_port,
        stop_on_repeated_defect=stop_on_repeated_defect,
        non_retryable_codes=non_retryable_codes,
    )
    registry.register(definition)
    return definition
