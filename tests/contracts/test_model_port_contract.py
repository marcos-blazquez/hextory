"""Shared ModelPort contract: FakeModel is deterministic and offline."""

from __future__ import annotations

from adapters.local.fake_model import FakeModel
from src.ports.model import ModelPort, ModelRequest


def test_fake_model_satisfies_model_port_contract():
    """
    TEST-MDL-09 / DES-0014-N
    Given FakeModel
    When complete is called twice with the same request
    Then both responses match and no network is required
    """
    port: ModelPort = FakeModel(scripts={"ping": "pong"}, latency_ms=2)
    request = ModelRequest(model_id="scripted-1", prompt="ping")
    first = port.complete(request)
    second = port.complete(request)
    assert first.text == "pong"
    assert first.model_dump() == second.model_dump()
