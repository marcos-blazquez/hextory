"""Eval port — optional deterministic gate scoring (opt-in).

``NoOpEval`` is the default sink: it produces no scores. Concrete scorer sets
live in ``src.policies.eval_scorers``. Core never imports adapters.

Published artifact contract: ``docs/contracts/eval-score-0.1.schema.json``
(``hextory.eval_score@0.1``).
"""

from __future__ import annotations

import json
from typing import Any, Optional, Protocol

from pydantic import BaseModel, Field, model_validator

from src.domain.traveler import ArtifactRef, DigitalTraveler

SCHEMA_ID = "hextory.eval_score@0.1"
EVAL_ARTIFACT_KIND = "eval_score"


class EvalResult(BaseModel):
    """One scorer outcome. ``passed`` is true iff ``score >= threshold``."""

    scorer: str
    score: float = Field(ge=0.0, le=1.0)
    threshold: float = Field(ge=0.0, le=1.0)
    passed: bool
    details: Optional[dict[str, Any]] = None

    @model_validator(mode="after")
    def _passed_matches_threshold(self) -> EvalResult:
        expected = self.score >= self.threshold
        if self.passed is not expected:
            raise ValueError(
                "passed must be true iff score >= threshold "
                f"(score={self.score}, threshold={self.threshold}, passed={self.passed})"
            )
        return self


class EvalPort(Protocol):
    """Evaluate a traveler and return zero or more deterministic scores."""

    def evaluate(self, traveler: DigitalTraveler) -> list[EvalResult]:
        ...


class NoOpEval:
    """Default eval sink — produces no scores and never fails a gate."""

    def evaluate(self, traveler: DigitalTraveler) -> list[EvalResult]:
        return []


def eval_score_document(result: EvalResult) -> dict[str, Any]:
    """JSON object stored in ``ArtifactRef.digest`` for ``kind="eval_score"``."""
    doc: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "scorer": result.scorer,
        "score": result.score,
        "threshold": result.threshold,
        "passed": result.passed,
    }
    if result.details is not None:
        doc["details"] = result.details
    return doc


def encode_eval_digest(result: EvalResult) -> str:
    """Canonical compact JSON (sorted keys) for the artifact digest."""
    return json.dumps(
        eval_score_document(result),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def decode_eval_digest(digest: Optional[str]) -> Optional[dict[str, Any]]:
    """Parse a digest produced by :func:`encode_eval_digest`; None if unreadable."""
    if not digest:
        return None
    try:
        data = json.loads(digest)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def artifact_ref_for_eval(traveler_id: str, result: EvalResult) -> ArtifactRef:
    """Self-contained ``ArtifactRef(kind="eval_score")`` for downstream tools."""
    return ArtifactRef(
        kind=EVAL_ARTIFACT_KIND,
        uri=f"memory://eval/{traveler_id}/{result.scorer}",
        digest=encode_eval_digest(result),
    )
