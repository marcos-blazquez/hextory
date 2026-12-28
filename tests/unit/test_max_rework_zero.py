"""Regression: RequestGateway must honor max_rework=0 (DES-0007 A-1)."""

from __future__ import annotations

from src.domain.statuses import TravelerStatus
from src.domain.traveler import DEFAULT_MAX_REWORK
from src.gateway.request_gateway import RequestGateway
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gw(starter_registry) -> RequestGateway:
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=starter_registry,
    )


def test_gateway_max_rework_zero_is_not_coerced_to_default(starter_registry):
    """A-1: max_rework=0 is a real policy value, not a missing/falsy default."""
    result = _gw(starter_registry).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "FAIL", "product": "zero-budget"},
        max_rework=0,
    )
    traveler = result.traveler
    assert traveler.max_rework == 0
    assert traveler.max_rework != DEFAULT_MAX_REWORK
    assert traveler.status == TravelerStatus.ESCALATED
    assert traveler.rework_count == 1
    assert any(e.decision.value == "escalate" for e in traveler.routing_history)
    assert all(e.decision.value != "rework" for e in traveler.routing_history)


def test_gateway_omitted_max_rework_still_defaults_to_three(starter_registry):
    result = _gw(starter_registry).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"force_quality": "PASS"},
    )
    assert result.traveler.max_rework == DEFAULT_MAX_REWORK
