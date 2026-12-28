"""TEST-OOB-01…05 / 09 — DES-0010 core ports, correlation, timeline, rule lint."""

from __future__ import annotations

import ast
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from adapters.local.cli import build_gateway as build_local_gateway
from src.domain.journey import build_journey_timeline, station_durations
from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.gateway.request_gateway import RequestGateway
from src.graphs.registry import GraphRegistry
from src.graphs.runtime import PureGraphRunner
from src.graphs.starter import register_starter
from src.policies.correlation import resolve_correlation_id
from src.policies.gate import PolicyGatekeeper
from src.ports.journey import (
    CORRELATION_PAYLOAD_KEY,
    CORRELATION_REJECTED_NOTE,
    InMemoryJourney,
    InflightTracker,
    JourneyEvent,
    NoOpJourney,
    SafeJourney,
)
from src.ports.metrics import (
    FROZEN_METRIC_NAMES,
    METRIC_RUN_DURATION,
    METRIC_RUN_ERRORS,
    METRIC_STATION_DURATION,
    InMemoryMetrics,
    NoOpMetrics,
    SafeMetrics,
)
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
RULES = (
    REPO
    / "adapters"
    / "onprem"
    / "observability"
    / "alerts"
    / "hextory.rules.yml"
)
RULE_TESTS = (
    REPO
    / "adapters"
    / "onprem"
    / "observability"
    / "alerts"
    / "hextory.rules.test.yml"
)

FORBIDDEN_SRC_IMPORTS = (
    "prometheus_client",
    "prometheus",
    "opentelemetry",
    "otel",
    "grafana_client",
    "boto3",
)


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 9, 28, 4, 30, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_oob_01_set_gauge_noop_memory_safe_and_src_pure():
    """
    TEST-OOB-01 / AC-OOB-01
    Given NoOpMetrics, InMemoryMetrics, SafeMetrics
    When set_gauge is called
    Then no error, in-memory value is last-write-wins, and src/ imports no exporter library
    """
    NoOpMetrics().set_gauge("hextory_travelers_inflight", 1.0, labels={"workflow_id": "w"})

    mem = InMemoryMetrics()
    mem.set_gauge("hextory_travelers_inflight", 1.0, labels={"workflow_id": "w"})
    mem.set_gauge("hextory_travelers_inflight", 3.0, labels={"workflow_id": "w"})
    assert mem.get("hextory_travelers_inflight", {"workflow_id": "w"}) == 3.0

    class Boom:
        def increment(self, *a, **k):
            raise RuntimeError("sink down")

        def observe(self, *a, **k):
            raise RuntimeError("sink down")

        def set_gauge(self, *a, **k):
            raise RuntimeError("sink down")

    SafeMetrics(Boom()).set_gauge("hextory_travelers_inflight", 1.0)  # type: ignore[arg-type]

    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        for mod in _imported_modules(path):
            root = mod.split(".", 1)[0]
            if root in FORBIDDEN_SRC_IMPORTS or mod in FORBIDDEN_SRC_IMPORTS:
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
            if mod == "adapters" or mod.startswith("adapters."):
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == [], "src purity violated:\n" + "\n".join(offenders)


def test_oob_02_shipped_run_observes_run_and_station_durations():
    """
    TEST-OOB-02 / AC-OOB-02
    Given an Approved starter run forced PASS with a fake clock
    When it ships
    Then run-duration is observed once and station-duration once per station entry with station label
    """
    metrics = InMemoryMetrics()
    clock = FakeClock()
    gateway, _ = build_local_gateway(root=REPO, use_memory=True, metrics=metrics)
    gateway._clock = clock  # noqa: SLF001 — inject fake clock for duration facts

    result = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
    )

    assert result.traveler.status == TravelerStatus.SHIPPED
    assert metrics.observation_count(METRIC_RUN_DURATION) == 1
    expected = station_durations(result.traveler)
    assert metrics.observation_count(METRIC_STATION_DURATION) == len(expected)
    station_obs = [obs for obs in metrics.observations if obs[0] == METRIC_STATION_DURATION]
    assert station_obs, "expected station duration samples"
    for _name, _value, labels in station_obs:
        assert "station" in labels
        assert "traveler_id" not in labels
        assert "correlation_id" not in labels


class _BoomRunner:
    def run(self, definition, traveler, *, checkpointer=None):
        raise RuntimeError("runner exploded")


def test_oob_03_runner_exception_counts_error_reraises_and_clears_inflight():
    """
    TEST-OOB-03 / AC-OOB-03
    Given a runner that raises
    When the gateway runs
    Then hextory_run_errors_total{kind="runner"} = 1, the exception propagates, and in-flight is 0
    """
    metrics = InMemoryMetrics()
    inflight = InflightTracker()
    registry = GraphRegistry()
    register_starter(registry, sdd_id="DES-0002")
    gateway = RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=registry,
        runner=_BoomRunner(),
        metrics=metrics,
        inflight=inflight,
    )

    with pytest.raises(RuntimeError, match="runner exploded"):
        gateway.run(
            workflow_id="starter_factory",
            sdd_id="DES-0002",
            payload={"force_quality": "PASS"},
        )

    assert metrics.get(
        METRIC_RUN_ERRORS, {"workflow_id": "starter_factory", "kind": "runner"}
    ) == 1.0
    assert inflight.count() == 0


def test_oob_04_correlation_id_valid_absent_invalid():
    """
    TEST-OOB-04 / AC-OOB-04
    Given inbound id req-7f3a / none / "bad id\\n"
    When a run is accepted
    Then effective id is req-7f3a / traveler_id / traveler_id + rejection note
    """
    journey = InMemoryJourney()
    gateway, _ = build_local_gateway(root=REPO, use_memory=True, journey=journey)

    valid = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
        correlation_id="req-7f3a",
    )
    assert valid.correlation_id == "req-7f3a"
    assert valid.traveler.payload[CORRELATION_PAYLOAD_KEY] == "req-7f3a"
    assert any(ev.correlation_id == "req-7f3a" for ev in journey.events)

    journey.events.clear()
    absent = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
    )
    assert absent.correlation_id == absent.traveler.traveler_id
    assert absent.traveler.payload[CORRELATION_PAYLOAD_KEY] == absent.traveler.traveler_id

    journey.events.clear()
    invalid = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
        correlation_id="bad id\n",
    )
    assert invalid.correlation_id == invalid.traveler.traveler_id
    assert invalid.correlation_id_rejected is True
    assert any(ev.note == CORRELATION_REJECTED_NOTE for ev in journey.events)
    blob = " ".join(ev.correlation_id + (ev.note or "") for ev in journey.events)
    assert "bad id" not in blob

    effective, rejected = resolve_correlation_id("req-7f3a", "trv_x")
    assert (effective, rejected) == ("req-7f3a", False)


def _escalate_traveler(runtime: str) -> DigitalTraveler:
    runner = PureGraphRunner()
    if runtime == "langgraph":
        pytest.importorskip("langgraph")
        from adapters.local.langgraph_runtime import LangGraphRunner

        runner = LangGraphRunner()
    gateway, _ = build_local_gateway(
        root=REPO, use_memory=True, runtime=runtime, runner=runner
    )
    result = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL"},
        correlation_id="req-esc",
    )
    assert result.traveler.status == TravelerStatus.ESCALATED
    return result.traveler


@pytest.mark.parametrize("runtime", ["pure", "langgraph"])
def test_oob_05_timeline_ordered_for_pass_and_rework_escalate(runtime):
    """
    TEST-OOB-05 / AC-OOB-05
    Given a rework→escalate traveler from pure and LangGraph runtimes
    When build_journey_timeline runs
    Then entries are ordered by seq, durations are non-negative, and rework_count matches
    """
    if runtime == "langgraph":
        pytest.importorskip("langgraph")

    gateway, _ = build_local_gateway(root=REPO, use_memory=True, runtime=runtime)
    shipped = gateway.run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
        correlation_id="req-pass",
    )
    pass_tl = build_journey_timeline(shipped.traveler)
    seqs = [e.seq for e in pass_tl.entries]
    assert seqs == sorted(seqs)
    assert all(e.duration_ms is None or e.duration_ms >= 0 for e in pass_tl.entries)
    assert pass_tl.correlation_id == "req-pass"
    assert pass_tl.status == "shipped"

    traveler = _escalate_traveler(runtime)
    timeline = build_journey_timeline(traveler)
    seqs = [e.seq for e in timeline.entries]
    assert seqs == sorted(seqs)
    assert all(e.duration_ms is None or e.duration_ms >= 0 for e in timeline.entries)
    assert timeline.rework_count == traveler.rework_count
    assert timeline.status == "escalated"
    assert timeline.entries[-1].duration_ms is None


def test_oob_09_rule_yaml_has_severity_summary_runbook_and_frozen_metrics():
    """
    TEST-OOB-09 / AC-OOB-09
    Given the rule YAML
    When parsed
    Then every rule has severity/summary/runbook and references only frozen metric names or up
    """
    data = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    allowed = set(FROZEN_METRIC_NAMES) | {"up"}
    metric_re = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\b")
    alerts = []
    for group in data["groups"]:
        for rule in group["rules"]:
            alerts.append(rule["alert"])
            assert rule["labels"]["severity"]
            assert rule["annotations"]["summary"]
            assert rule["annotations"]["runbook"]
            expr = rule["expr"]
            for token in metric_re.findall(expr):
                if token in {
                    "sum",
                    "by",
                    "rate",
                    "clamp_min",
                    "max",
                    "workflow_id",
                    "job",
                    "without",
                    "on",
                    "ignoring",
                    "group_left",
                    "group_right",
                }:
                    continue
                if token.replace(".", "", 1).isdigit() or token in {"1e", "e"}:
                    continue
                if token.startswith("hextory_") or token == "up":
                    assert token in allowed, f"unknown metric {token} in {rule['alert']}"
    assert alerts, "expected alert rules"

    tests = yaml.safe_load(RULE_TESTS.read_text(encoding="utf-8"))
    firing: set[str] = set()
    quiet: set[str] = set()
    for case in tests["tests"]:
        for art in case.get("alert_rule_test", []):
            name = art["alertname"]
            if art.get("exp_alerts"):
                firing.add(name)
            else:
                quiet.add(name)
    missing = [a for a in alerts if a not in firing or a not in quiet]
    assert missing == [], f"alerts missing firing or quiet cases: {missing}"


def test_oob_journey_safe_and_noop():
    NoOpJourney().record(
        JourneyEvent(
            correlation_id="c",
            traveler_id="t",
            workflow_id="w",
            seq=1,
            at=datetime.now(timezone.utc),
            station="gateway",
            decision="accept",
            kind="accepted",
        )
    )

    class Boom:
        def record(self, event):
            raise RuntimeError("sink down")

    SafeJourney(Boom()).record(  # type: ignore[arg-type]
        JourneyEvent(
            correlation_id="c",
            traveler_id="t",
            workflow_id="w",
            seq=1,
            at=datetime.now(timezone.utc),
            station="gateway",
            decision="accept",
            kind="accepted",
        )
    )
