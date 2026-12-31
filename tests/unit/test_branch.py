"""TEST-BRN-01 / 03 — closed branch expression language."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.policies.branch import BranchParseError, evaluate_expr, parse_branch_expr

SRC = Path(__file__).resolve().parents[2] / "src" / "policies" / "branch.py"


def test_brn_01_keyword_ops_evaluate_without_eval():
    """
    TEST-BRN-01 / AC-BRN-01 / DES-0014-H / Q-BRN-1
    Given expressions covering eq ne in exists lt and or not
    When evaluated on a var map
    Then results match the truth table and no eval is used
    """
    # Given
    vars_map = {"status": "ready", "score": 5, "flag": True, "tags": "a"}
    cases = [
        ('status eq "ready"', True),
        ('status ne "ready"', False),
        ("score gt 3", True),
        ("score lt 3", False),
        ("score gte 5", True),
        ("score lte 4", False),
        ('status in ["ready", "done"]', True),
        ("exists status", True),
        ("exists missing", False),
        ('status eq "ready" and score gt 3', True),
        ('status eq "nope" or score gt 3', True),
        ('not status eq "ready"', False),
    ]
    # When / Then
    for expr, expected in cases:
        tree = parse_branch_expr(expr)
        assert evaluate_expr(tree, vars_map) is expected, expr

    source = SRC.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"eval", "exec"}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in {"eval", "exec"}


def test_brn_03_eval_calls_and_dotted_paths_are_rejected():
    """
    TEST-BRN-03 / AC-BRN-03
    Given expressions containing eval, a call, or a.b
    When parsed
    Then parse fails closed
    """
    # Given
    bad = [
        "eval status",
        "len(status)",
        "a.b eq 1",
        'status == "ready"',
        "status != 1",
    ]
    # When / Then
    for expr in bad:
        with pytest.raises(BranchParseError):
            parse_branch_expr(expr)
