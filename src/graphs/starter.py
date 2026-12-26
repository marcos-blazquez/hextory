"""Starter topology: assembly → quality → packaging (not a closed catalog)."""

from __future__ import annotations

from typing import Iterable, Optional

from src.departments.assembly import NODE_ID as ASSEMBLY
from src.departments.assembly import run_assembly
from src.departments.packaging import NODE_ID as PACKAGING
from src.departments.packaging import run_packaging
from src.departments.quality import NODE_ID as QUALITY
from src.departments.quality import run_quality
from src.graphs.registry import Edge, GraphRegistry, WorkflowDefinition
from src.ports.eval import EvalPort
from src.ports.llm import LlmPort

STARTER_WORKFLOW_ID = "starter_factory"


def build_starter_definition(
    sdd_id: str = "DES-0002",
    *,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> WorkflowDefinition:
    wf = WorkflowDefinition(
        workflow_id=STARTER_WORKFLOW_ID,
        sdd_id=sdd_id,
        entry_node=ASSEMBLY,
    )
    retry_codes = tuple(non_retryable_codes)
    inject_quality = (
        llm is not None
        or eval_port is not None
        or stop_on_repeated_defect
        or bool(retry_codes)
    )

    if llm is None:
        wf.register_node(ASSEMBLY, run_assembly)
    else:

        def _assembly(traveler):
            return run_assembly(traveler, llm=llm)

        wf.register_node(ASSEMBLY, _assembly)

    if not inject_quality:
        wf.register_node(QUALITY, run_quality)
    else:
        # Closures keep GraphRunner's unary call signature while injecting ports.
        def _quality(traveler):
            return run_quality(
                traveler,
                llm=llm,
                eval_port=eval_port,
                stop_on_repeated_defect=stop_on_repeated_defect,
                non_retryable_codes=retry_codes,
            )

        wf.register_node(QUALITY, _quality)

    wf.register_node(PACKAGING, run_packaging)

    # assembly → quality (unconditional after assembly)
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
    # quality FAIL → rework → assembly (while not escalated)
    wf.register_edge(
        Edge(
            source=QUALITY,
            target=ASSEMBLY,
            on_decision="rework",
            label="fail_rework",
        )
    )
    # escalated is terminal (no edge)
    return wf


def register_starter(
    registry: GraphRegistry,
    sdd_id: str = "DES-0002",
    *,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> WorkflowDefinition:
    definition = build_starter_definition(
        sdd_id=sdd_id,
        llm=llm,
        eval_port=eval_port,
        stop_on_repeated_defect=stop_on_repeated_defect,
        non_retryable_codes=non_retryable_codes,
    )
    registry.register(definition)
    return definition
