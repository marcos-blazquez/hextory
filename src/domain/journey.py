"""Pure traveler-journey timeline builder (DES-0010-E).

Derived from append-only ``routing_history``. No adapter imports.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from src.domain.statuses import RoutingDecision
from src.domain.traveler import DigitalTraveler
from src.ports.journey import CORRELATION_PAYLOAD_KEY

GATEWAY_STATION = "gateway"


class JourneyTimelineEntry(BaseModel):
    seq: int
    station: str
    decision: str
    entered_at: datetime
    duration_ms: Optional[int] = None


class JourneyTimeline(BaseModel):
    traveler_id: str
    correlation_id: str
    workflow_id: str
    status: str
    entries: list[JourneyTimelineEntry] = Field(default_factory=list)
    total_duration_ms: int = 0
    rework_count: int = 0


def correlation_id_of(traveler: DigitalTraveler) -> str:
    raw = traveler.payload.get(CORRELATION_PAYLOAD_KEY)
    if isinstance(raw, str) and raw:
        return raw
    return traveler.traveler_id


def _delta_ms(later: datetime, earlier: datetime) -> int:
    seconds = (later - earlier).total_seconds()
    if seconds < 0:
        return 0
    return int(round(seconds * 1000.0))


def station_durations(traveler: DigitalTraveler) -> list[tuple[str, float]]:
    """Consecutive routing deltas attributed to ``node_id[i]``.

    Last entry has no duration. Gateway entries are excluded.
    """
    history = list(traveler.routing_history)
    out: list[tuple[str, float]] = []
    for i in range(len(history) - 1):
        current = history[i]
        nxt = history[i + 1]
        if current.node_id == GATEWAY_STATION:
            continue
        seconds = (nxt.at - current.at).total_seconds()
        if seconds < 0:
            seconds = 0.0
        out.append((current.node_id, float(seconds)))
    return out


def build_journey_timeline(traveler: DigitalTraveler) -> JourneyTimeline:
    """Ordered, timed station timeline from ``routing_history``."""
    history = sorted(traveler.routing_history, key=lambda ev: ev.seq)
    entries: list[JourneyTimelineEntry] = []
    for i, event in enumerate(history):
        duration_ms: Optional[int] = None
        if i + 1 < len(history):
            duration_ms = _delta_ms(history[i + 1].at, event.at)
        entries.append(
            JourneyTimelineEntry(
                seq=event.seq,
                station=event.node_id,
                decision=event.decision.value,
                entered_at=event.at,
                duration_ms=duration_ms,
            )
        )
    total_ms = 0
    if len(history) >= 2:
        total_ms = _delta_ms(history[-1].at, history[0].at)
    rework_count = traveler.rework_count
    if rework_count == 0:
        rework_count = sum(
            1 for ev in history if ev.decision == RoutingDecision.REWORK
        )
    return JourneyTimeline(
        traveler_id=traveler.traveler_id,
        correlation_id=correlation_id_of(traveler),
        workflow_id=traveler.workflow_id,
        status=traveler.status.value,
        entries=entries,
        total_duration_ms=total_ms,
        rework_count=rework_count,
    )


def format_journey_text(timeline: JourneyTimeline) -> str:
    """CLI table matching DES-0010 §6."""
    lines = [
        f"{'seq':<4} {'station':<10} {'decision':<9} {'entered_at':<22} duration_ms",
    ]
    for entry in timeline.entries:
        entered = entry.entered_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        duration = "-" if entry.duration_ms is None else str(entry.duration_ms)
        lines.append(
            f"{entry.seq:<4} {entry.station:<10} {entry.decision:<9} "
            f"{entered:<22} {duration}"
        )
    lines.append(
        f"correlation_id={timeline.correlation_id} status={timeline.status} "
        f"rework_count={timeline.rework_count} total_ms={timeline.total_duration_ms}"
    )
    return "\n".join(lines) + "\n"


def journey_timeline_json(timeline: JourneyTimeline) -> dict:
    return timeline.model_dump(mode="json")
