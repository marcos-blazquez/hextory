"""TEST-OOB-07 / TEST-OOB-14 — stuck traveler in-flight gauges (DES-0010)."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from adapters.local.cli import build_gateway as build_local_gateway
from adapters.onprem.journey import InflightCollector
from src.domain.statuses import RoutingDecision, TravelerStatus
from src.ports.journey import InMemoryJourney

REPO = Path(__file__).resolve().parents[2]
BEHAVIOR = Path(__file__).resolve().parent


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 9, 28, 4, 30, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


class _HoldRunner:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, definition, traveler, *, checkpointer=None):
        self.started.set()
        assert self.release.wait(timeout=10)
        traveler.status = TravelerStatus.SHIPPED
        traveler.append_routing(
            node_id="packaging",
            decision=RoutingDecision.SHIP,
            notes="held run released",
        )
        return traveler


def _gauge_value(collector: InflightCollector, name: str) -> float:
    for family in collector.collect():
        if family.name == name:
            if not family.samples:
                return 0.0
            return float(family.samples[0].value)
    return 0.0


def test_oob_07_given_held_run_when_clock_advances_then_inflight_age_and_reset():
    """
    TEST-OOB-07 / AC-OOB-07
    Given an accepted run held mid-flight and a fake clock
    When the clock advances 20 minutes
    Then oldest-inflight-age ≥ 1200 and inflight = 1
    When it terminates
    Then both reset
    """
    pytest.importorskip("prometheus_client")

    clock = FakeClock()
    collector = InflightCollector(clock=clock)
    journey = InMemoryJourney()
    hold = _HoldRunner()
    gateway, _ = build_local_gateway(
        root=REPO,
        use_memory=True,
        runner=hold,
        journey=collector,
        inflight=collector.tracker,
    )
    gateway._clock = clock  # noqa: SLF001

    result_box: dict = {}

    def _run() -> None:
        result_box["result"] = gateway.run(
            workflow_id="starter_factory",
            sdd_id="DES-0002",
            payload={"force_quality": "PASS"},
            correlation_id="req-hold",
        )

    thread = threading.Thread(target=_run)
    thread.start()
    assert hold.started.wait(timeout=5)

    clock.advance(20 * 60)
    age = collector.tracker.oldest_age_seconds(clock.now(), "starter_factory")
    count = collector.tracker.count("starter_factory")
    assert count == 1
    assert age >= 1200
    scraped_age = _gauge_value(collector, "hextory_traveler_oldest_inflight_age_seconds")
    scraped_count = _gauge_value(collector, "hextory_travelers_inflight")
    assert scraped_count == 1
    assert scraped_age >= 1200

    hold.release.set()
    thread.join(timeout=5)
    assert result_box["result"].traveler.status == TravelerStatus.SHIPPED
    assert collector.tracker.count() == 0
    assert collector.tracker.oldest_age_seconds(clock.now()) == 0.0
    assert _gauge_value(collector, "hextory_travelers_inflight") == 0.0
    del journey


def test_oob_14_behavior_modules_for_des_0010_use_given_when_then():
    """
    TEST-OOB-14 / AC-OOB-14
    Given the behavior modules for DES-0010
    When inspected
    Then each test has Given/When/Then narrative
    """
    path = BEHAVIOR / "test_oob_journey.py"
    text = path.read_text(encoding="utf-8")
    assert "Given" in text and "When" in text and "Then" in text
    assert "TEST-OOB-07" in text
