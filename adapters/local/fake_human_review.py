"""Local fake HumanReviewPort for tests and offline runs (DES-0012).

Scriptable decisions, injectable ``ReviewError``, cancel, and an in-memory
idempotency map. No network, no provider SDK.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from src.ports.human_review import (
    ReviewError,
    ReviewHandle,
    ReviewSpec,
    ReviewStatus,
)

ADAPTER_ID = "fake"


@dataclass
class _ReviewRecord:
    handle: ReviewHandle
    spec: ReviewSpec
    status: ReviewStatus = field(default_factory=lambda: ReviewStatus(state="pending"))


class FakeHumanReview:
    """In-memory HumanReviewPort. Reviews stay pending until decide/cancel."""

    def __init__(self, *, error: Optional[ReviewError] = None) -> None:
        self._error = error
        self._by_key: dict[str, _ReviewRecord] = {}
        self._by_id: dict[str, _ReviewRecord] = {}
        self._seq = 0
        self.request_count = 0
        self.poll_count = 0
        self.cancel_calls = 0
        self.last_spec: Optional[ReviewSpec] = None

    def request(self, spec: ReviewSpec) -> ReviewHandle:
        if self._error is not None:
            raise self._error
        self.last_spec = spec
        existing = self._by_key.get(spec.idempotency_key)
        if existing is not None:
            return existing.handle
        self._seq += 1
        self.request_count += 1
        handle = ReviewHandle(
            adapter=ADAPTER_ID,
            review_id=f"rvw_{self._seq}",
            idempotency_key=spec.idempotency_key,
        )
        record = _ReviewRecord(handle=handle, spec=spec)
        self._by_key[spec.idempotency_key] = record
        self._by_id[handle.review_id] = record
        return handle

    def poll(self, handle: ReviewHandle) -> ReviewStatus:
        if self._error is not None:
            raise self._error
        self.poll_count += 1
        record = self._record(handle)
        return record.status.model_copy()

    def cancel(self, handle: ReviewHandle) -> ReviewStatus:
        self.cancel_calls += 1
        record = self._record(handle)
        if record.status.state in {"decided", "cancelled", "timed_out"}:
            return record.status.model_copy()
        record.status = ReviewStatus(state="cancelled")
        return record.status.model_copy()

    def decide(
        self,
        handle: ReviewHandle,
        decision: str,
        *,
        comment: str = "",
        actor: str = "reviewer",
    ) -> ReviewStatus:
        record = self._record(handle)
        if record.status.state in {"decided", "cancelled", "timed_out"}:
            return record.status.model_copy()
        record.status = ReviewStatus(
            state="decided",
            decision=decision,
            comment=comment,
            actor=actor,
        )
        return record.status.model_copy()

    def _record(self, handle: ReviewHandle) -> _ReviewRecord:
        record = self._by_id.get(handle.review_id)
        if record is None or record.handle.idempotency_key != handle.idempotency_key:
            raise ReviewError("not_found", f"unknown review {handle.review_id}")
        return record
