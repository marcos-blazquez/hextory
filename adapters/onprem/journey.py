"""On-prem journey sinks + in-flight collector (DES-0010).

``InflightCollector`` implements ``JourneyPort`` and exposes the two in-flight
gauges from live tracker state plus an injected Clock so age advances between
scrapes. Traveler / correlation ids never become metric labels.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from src.ports.clock import Clock, SystemClock
from src.ports.journey import InflightTracker, JourneyEvent
from src.ports.metrics import METRIC_OLDEST_INFLIGHT_AGE, METRIC_TRAVELERS_INFLIGHT

logger = logging.getLogger(__name__)


class JsonLogJourneySink:
    """Write one JSON journey event line per record (no payload content)."""

    def __init__(self, log: Optional[logging.Logger] = None) -> None:
        self._log = log or logger

    def record(self, event: JourneyEvent) -> None:
        self._log.info("%s", json.dumps(event.to_json_dict(), sort_keys=True))


class InflightCollector(Collector):
    """JourneyPort + Prometheus collector for in-flight gauges."""

    def __init__(
        self,
        tracker: Optional[InflightTracker] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        self.tracker = tracker or InflightTracker()
        self._clock: Clock = clock or SystemClock()

    def record(self, event: JourneyEvent) -> None:
        if event.kind in {"accepted", "resumed"}:
            self.tracker.start(event.traveler_id, event.workflow_id, event.at)
            return
        if event.kind in {"terminal", "denied"}:
            self.tracker.end(event.traveler_id)

    def collect(self):
        now = self._clock.now()
        inflight = GaugeMetricFamily(
            METRIC_TRAVELERS_INFLIGHT,
            "Travelers accepted and not yet terminal",
            labels=["workflow_id"],
        )
        oldest = GaugeMetricFamily(
            METRIC_OLDEST_INFLIGHT_AGE,
            "Age in seconds of the oldest in-flight traveler",
            labels=["workflow_id"],
        )
        for workflow_id in self.tracker.workflow_ids():
            inflight.add_metric(
                [workflow_id], float(self.tracker.count(workflow_id))
            )
            oldest.add_metric(
                [workflow_id],
                float(self.tracker.oldest_age_seconds(now, workflow_id)),
            )
        yield inflight
        yield oldest
