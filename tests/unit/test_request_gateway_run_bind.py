"""TEST-RUN-01 — RequestGateway remains the sole inbound run façade (DES-0009-A)."""

from __future__ import annotations

import ast
from pathlib import Path

from src.gateway.request_gateway import RequestGateway

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"


def _class_names(root: Path) -> set[str]:
    names: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names.add(node.name)
    return names


def test_run_01_given_core_when_inspected_then_request_gateway_is_the_run_facade():
    """
    TEST-RUN-01 / AC-RUN-01 / DES-0009-A
    Given the public kernel under src/
    When inbound run types are inspected
    Then RequestGateway exposes run/status/resume and no FactoryRunPort exists
    """
    assert hasattr(RequestGateway, "run")
    assert hasattr(RequestGateway, "status")
    assert hasattr(RequestGateway, "resume")
    names = _class_names(SRC)
    assert "RequestGateway" in names
    assert "FactoryRunPort" not in names
    assert "RunPort" not in names
