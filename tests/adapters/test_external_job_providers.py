"""TEST-PRV-01 / AC-PRV-02 / AC-PRV-04 — provider CI posture (DES-0013)."""

from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
WORKFLOWS = REPO / ".github" / "workflows"


def test_prv_01_ci_never_enables_live_smoke():
    """
    TEST-PRV-01 / AC-PRV-04 / Q-PRV-2
    Given .github/workflows
    When scanned
    Then no job sets live-smoke flags or calls api.github.com for these adapters
    """
    banned = (
        "HEXTORY_GHA_SMOKE",
        "HEXTORY_HTTP_JOB_SMOKE",
        "api.github.com",
    )
    hits: list[str] = []
    for path in WORKFLOWS.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for token in banned:
            if token in text:
                hits.append(f"{path.relative_to(REPO)} contains {token}")
    assert hits == []


def test_prv_02_src_still_has_no_urllib_request():
    """
    TEST-EXJ-01 / AC-PRV-02
    Given all Python modules under src/
    When imports are scanned
    Then urllib.request and adapters stay out of the kernel
    """
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for mod in names:
                if mod == "urllib.request" or mod == "adapters" or mod.startswith("adapters."):
                    offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == []
