"""Journey / correlation event port (DES-0010-F).

Core records station-transition facts. Log sinks, files, and CloudWatch live
only in adapters — never import them here. Observability never fails a run.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Optional, Protocol

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

JOURNEY_EVENT_SCHEMA = "hextory.journey_event@0.1"

JourneyKind = Literal["accepted", "station", "terminal", "resumed", "denied"]

CORRELATION_PAYLOAD_KEY = "_correlation_id"
CORRELATION_REJECTED_NOTE = "correlation_id_rejected"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class JourneyEvent(BaseModel):
    """One station-transition fact. No payload content."""

    schema_id: str = Field(default=JOURNEY_EVENT_SCHEMA, alias="schema")
    correlation_id: str
    traveler_id: str
    workflow_id: str
    seq: int
    at: datetime
    station: str
    decision: str
    kind: JourneyKind
    note: Optional[str] = None

    model_config = {"populate_by_name": True}

    def to_json_dict(self) -> dict:
        data = self.model_dump(mode="json", by_alias=True)
        if data.get("note") is None:
            data.pop("note", None)
        return data


class JourneyPort(Protocol):
    """Record journey facts without exporter I/O libraries."""

    def record(self, event: JourneyEvent) -> None:
        ...


class NoOpJourney:
    """Default journey sink — swallows all facts."""

    def record(self, event: JourneyEvent) -> None:
        return None


class InMemoryJourney:
    """Test / local-CLI sink: retains events for assertions and dumps."""

    def __init__(self) -> None:
        self.events: list[JourneyEvent] = []

    def record(self, event: JourneyEvent) -> None:
        self.events.append(event)

    def dump_jsonl(self) -> str:
        import json

        lines = [
            json.dumps(ev.to_json_dict(), sort_keys=True, ensure_ascii=False)
            for ev in self.events
        ]
        return "\n".join(lines) + ("\n" if lines else "")


class SafeJourney:
    """Best-effort wrapper: journey sink failures never raise into the run path."""

    def __init__(self, inner: JourneyPort) -> None:
        self._inner = inner

    def record(self, event: JourneyEvent) -> None:
        try:
            self._inner.record(event)
        except Exception:  # noqa: BLE001 — observability must not fail runs
            logger.exception(
                "journey record failed kind=%s station=%s",
                event.kind,
                event.station,
            )


class FanoutJourney:
    """Record the same event to several sinks; each sink is independently safe."""

    def __init__(self, *sinks: JourneyPort) -> None:
        self._sinks = sinks

    def record(self, event: JourneyEvent) -> None:
        for sink in self._sinks:
            SafeJourney(sink).record(event)


class InflightTracker:
    """In-process in-flight traveler set (DES-0010-H). Ids never become labels."""

    def __init__(self) -> None:
        # traveler_id -> (workflow_id, started_at)
        self._active: dict[str, tuple[str, datetime]] = {}

    def start(
        self,
        traveler_id: str,
        workflow_id: str,
        started_at: datetime,
    ) -> None:
        self._active[traveler_id] = (workflow_id, started_at)

    def end(self, traveler_id: str) -> None:
        self._active.pop(traveler_id, None)

    def count(self, workflow_id: Optional[str] = None) -> int:
        if workflow_id is None:
            return len(self._active)
        return sum(1 for wf, _ in self._active.values() if wf == workflow_id)

    def oldest_age_seconds(
        self,
        now: datetime,
        workflow_id: Optional[str] = None,
    ) -> float:
        starts = [
            started
            for wf, started in self._active.values()
            if workflow_id is None or wf == workflow_id
        ]
        if not starts:
            return 0.0
        oldest = min(starts)
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return max(0.0, (now - oldest).total_seconds())

    def workflow_ids(self) -> list[str]:
        return sorted({wf for wf, _ in self._active.values()})

    def snapshot(self) -> dict[str, tuple[str, datetime]]:
        return dict(self._active)
