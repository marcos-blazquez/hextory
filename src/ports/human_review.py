"""HumanReviewPort — request / poll / cancel for human-in-the-loop decisions (DES-0012).

Provider-agnostic protocol and value types. Concrete review providers live
under ``adapters/``; this module never imports them.

Handle persistence uses reserved ``payload["_human_review"]`` plus
``ArtifactRef(kind="human_review")`` so the traveler contract stays
``hextory.digital_traveler@0.1``.
"""

from __future__ import annotations

from typing import Literal, Optional, Protocol
from urllib.parse import parse_qs, quote, unquote, urlparse

from pydantic import BaseModel, Field

from src.domain.traveler import ArtifactRef

HUMAN_REVIEW_ARTIFACT_KIND = "human_review"
HUMAN_REVIEW_PAYLOAD_KEY = "_human_review"

DEFAULT_DEADLINE_S = 86400
MIN_DEADLINE_S = 1
MAX_DEADLINE_S = 604800

ReviewState = Literal["pending", "decided", "cancelled", "timed_out"]
ReviewDecision = Literal["approve", "rework", "reject"]
ReviewErrorCode = Literal[
    "start_failed",
    "poll_failed",
    "transport",
    "auth",
    "not_found",
    "unknown",
]

REVIEW_ERROR_CODES: frozenset[str] = frozenset(
    {
        "start_failed",
        "poll_failed",
        "transport",
        "auth",
        "not_found",
        "unknown",
    }
)
TERMINAL_REVIEW_STATES: frozenset[str] = frozenset({"decided", "cancelled", "timed_out"})
KNOWN_DECISIONS: frozenset[str] = frozenset({"approve", "rework", "reject"})


class ReviewSpec(BaseModel):
    """Serializable review request. Contains secret *refs* only, never values."""

    instructions: str = ""
    assignee: Optional[str] = None
    role: Optional[str] = None
    deadline_s: int = DEFAULT_DEADLINE_S
    idempotency_key: str
    secret_refs: list[str] = Field(default_factory=list)
    traveler_id: str
    station: str
    attempt: int = 0
    workflow_id: Optional[str] = None


class ReviewHandle(BaseModel):
    """Opaque, serializable reference to one review. Safe to persist and log."""

    adapter: str
    review_id: str
    idempotency_key: str

    def uri(self, *, station: str = "") -> str:
        query = f"key={quote(self.idempotency_key, safe='')}"
        if station:
            query = f"{query}&station={quote(station, safe='')}"
        return (
            f"human-review://{quote(self.adapter, safe='')}/"
            f"{quote(self.review_id, safe='')}?{query}"
        )


def artifact_ref_for_handle(handle: ReviewHandle, *, station: str = "") -> ArtifactRef:
    return ArtifactRef(
        kind=HUMAN_REVIEW_ARTIFACT_KIND,
        uri=handle.uri(station=station),
        digest=handle.idempotency_key,
    )


def handle_from_artifact(ref: ArtifactRef) -> Optional[ReviewHandle]:
    if ref.kind != HUMAN_REVIEW_ARTIFACT_KIND:
        return None
    parsed = urlparse(ref.uri)
    if parsed.scheme != "human-review":
        return None
    adapter = unquote(parsed.netloc)
    review_id = unquote(parsed.path.lstrip("/"))
    query = parse_qs(parsed.query)
    key = (query.get("key") or [ref.digest or ""])[0]
    if not adapter or not review_id or not key:
        return None
    return ReviewHandle(adapter=adapter, review_id=review_id, idempotency_key=key)


class ReviewStatus(BaseModel):
    """Current review snapshot returned by ``poll`` / ``cancel``."""

    state: ReviewState | str
    decision: Optional[ReviewDecision | str] = None
    comment: str = ""
    actor: Optional[str] = None


class ReviewError(Exception):
    """Adapter / transport failure. ``message`` must never contain secrets."""

    def __init__(
        self,
        code: ReviewErrorCode | str,
        message: str = "",
        *,
        retryable: bool = False,
    ) -> None:
        normalized = str(code) if str(code) in REVIEW_ERROR_CODES else "unknown"
        self.code = normalized
        self.message = message
        self.retryable = bool(retryable)
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)


class HumanReviewPort(Protocol):
    """Three-operation port (DES-0012-I). Adapters implement this; core never does I/O."""

    def request(self, spec: ReviewSpec) -> ReviewHandle:
        ...

    def poll(self, handle: ReviewHandle) -> ReviewStatus:
        ...

    def cancel(self, handle: ReviewHandle) -> ReviewStatus:
        ...
