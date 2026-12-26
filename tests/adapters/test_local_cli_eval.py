"""CLI --eval enables default deterministic scorers and prints scores."""

from __future__ import annotations

import json
from pathlib import Path

from adapters.local.cli import main

REPO = Path(__file__).resolve().parents[2]


def test_cli_without_eval_does_not_print_eval_scores(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory"
    code = main(
        [
            "run",
            "--sdd",
            "DES-0002",
            "--force-quality",
            "PASS",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=shipped" in out
    assert "eval_scores" not in out


def test_cli_eval_flag_prints_scores_and_ships_when_criteria_pass(
    capsys, monkeypatch, tmp_path
):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-eval"
    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "product": "eval-cli",
                "acceptance_criteria": [
                    {"ac_id": "AC-1", "passed": True},
                    {"ac_id": "AC-2", "passed": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    code = main(
        [
            "run",
            "--sdd",
            "DES-0002",
            "--payload",
            str(payload),
            "--eval",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=shipped" in out
    assert "eval_scores:" in out
    assert "acceptance_criteria" in out
    assert "artifact_refs" in out
    assert "rework_budget" in out
    assert "passed=true" in out


def test_cli_eval_flag_failing_criteria_escalates(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-eval-fail"
    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "force_quality": "PASS",
                "acceptance_criteria": [
                    {"ac_id": "AC-1", "passed": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    code = main(
        [
            "run",
            "--sdd",
            "DES-0002",
            "--payload",
            str(payload),
            "--eval",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=escalated" in out
    assert "eval_scores:" in out
    assert "passed=false" in out
