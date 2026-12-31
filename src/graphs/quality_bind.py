"""Bind quality node kwargs from additive node_meta (DES-0012-Q / Q-SKC-7)."""

from __future__ import annotations

from typing import Iterable, Optional

from src.departments.quality import run_quality
from src.domain.traveler import DigitalTraveler
from src.graphs.registry import NodeInstance, WorkflowDefinition
from src.policies.station_config import validate_node_config
from src.ports.eval import EvalPort
from src.ports.llm import LlmPort


def fill_seed_node_meta(
    wf: WorkflowDefinition,
    *,
    quality_config: Optional[dict] = None,
) -> None:
    """Fill starter / linear_quality_gate node_meta so export and runtime agree (Q-SKC-8)."""
    wf.node_meta.setdefault(
        "assembly",
        NodeInstance(
            kind="assembly",
            description="Produce or transform artifacts for the traveler.",
        ),
    )
    wf.node_meta.setdefault(
        "quality",
        NodeInstance(
            kind="quality",
            description="Evaluate acceptance; PASS continues, FAIL reworks or escalates.",
            config=dict(quality_config or {}),
        ),
    )
    wf.node_meta.setdefault(
        "packaging",
        NodeInstance(
            kind="packaging",
            description="Emit the shippable bundle and manifest after quality PASS.",
        ),
    )


def run_quality_with_meta(
    traveler: DigitalTraveler,
    wf: WorkflowDefinition,
    *,
    llm: Optional[LlmPort] = None,
    eval_port: Optional[EvalPort] = None,
    stop_on_repeated_defect: bool = False,
    non_retryable_codes: Iterable[str] = (),
) -> DigitalTraveler:
    """Read quality knobs from node_meta when present; else keep builder kwargs."""
    meta = wf.node_meta.get("quality")
    stop = stop_on_repeated_defect
    codes = tuple(non_retryable_codes)
    port = eval_port
    if meta is not None:
        raw = dict(meta.config or {})
        resolved = validate_node_config(meta.kind or "quality", raw)
        if "max_rework" in raw:
            traveler.max_rework = int(resolved["max_rework"])
        if "stop_on_repeated_defect" in raw:
            stop = bool(resolved["stop_on_repeated_defect"])
        if "non_retryable_codes" in raw:
            codes = tuple(resolved["non_retryable_codes"])
        if "eval_port" in raw:
            port = eval_port if resolved.get("eval_port") else None
    return run_quality(
        traveler,
        llm=llm,
        eval_port=port,
        stop_on_repeated_defect=stop,
        non_retryable_codes=codes,
    )
