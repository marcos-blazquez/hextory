"""human_review station — pause until a reviewer decides (DES-0012).

Pure department. First visit requests a review and parks; resume polls once.
"""

from __future__ import annotations

from typing import Any, Optional

from src.domain.traveler import DigitalTraveler
from src.policies.human_review import run_human_review as _run_human_review
from src.policies.redaction import Redactor
from src.ports.clock import Clock
from src.ports.human_review import HumanReviewPort
from src.ports.metrics import MetricsPort

NODE_ID = "human_review"


def run_human_review(
    traveler: DigitalTraveler,
    port: HumanReviewPort,
    *,
    node_id: str = NODE_ID,
    config: Optional[dict[str, Any]] = None,
    clock: Optional[Clock] = None,
    redactor: Optional[Redactor] = None,
    metrics: Optional[MetricsPort] = None,
    workflow_id: Optional[str] = None,
) -> DigitalTraveler:
    return _run_human_review(
        traveler,
        port,
        node_id=node_id,
        config=config,
        clock=clock,
        redactor=redactor,
        metrics=metrics,
        workflow_id=workflow_id,
    )
