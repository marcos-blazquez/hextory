"""CLI / adapter wiring for linear_quality_gate (DES-0007 Q-LQG-3)."""

from __future__ import annotations

from pathlib import Path

from adapters.aws.wiring import build_gateway as build_aws_gateway
from adapters.local.cli import build_gateway as build_local_gateway
from adapters.local.cli import main
from adapters.onprem.wiring import build_gateway as build_onprem_gateway
from src.domain.statuses import TravelerStatus

REPO = Path(__file__).resolve().parents[2]


def test_local_cli_registers_linear_quality_gate():
    gw, _ = build_local_gateway(root=REPO, use_memory=True)
    assert gw._registry.has("starter_factory")
    assert gw._registry.has("linear_quality_gate")


def test_onprem_and_aws_wiring_register_linear_quality_gate():
    onprem, _ = build_onprem_gateway(root=REPO, use_memory=True)
    aws, _ = build_aws_gateway(root=REPO, use_memory=True)
    assert onprem._registry.has("linear_quality_gate")
    assert aws._registry.has("linear_quality_gate")


def test_cli_linear_quality_gate_pass_ships(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-lqg"
    code = main(
        [
            "run",
            "--sdd",
            "DES-0007",
            "--workflow",
            "linear_quality_gate",
            "--force-quality",
            "PASS",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=shipped" in out
    assert "workflow_id=linear_quality_gate" in out
    assert "rework_count=0/0" in out
    assert "packaging" in out


def test_cli_linear_quality_gate_fail_escalates(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-lqg-fail"
    code = main(
        [
            "run",
            "--sdd",
            "DES-0007",
            "--workflow",
            "linear_quality_gate",
            "--force-quality",
            "FAIL",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=escalated" in out
    assert "workflow_id=linear_quality_gate" in out
    assert "rework_count=1/0" in out
    assert "escalate" in out
    assert "packaging" not in out


def test_cli_linear_quality_gate_eval_pass_still_ships(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-lqg-eval"
    code = main(
        [
            "run",
            "--sdd",
            "DES-0007",
            "--workflow",
            "linear_quality_gate",
            "--force-quality",
            "PASS",
            "--eval",
            "--store-dir",
            str(store),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "status=shipped" in out
    assert "eval_scores:" in out


def test_onprem_gateway_linear_quality_gate_fail_escalates():
    gw, _ = build_onprem_gateway(root=REPO, use_memory=True)
    result = gw.run(
        workflow_id="linear_quality_gate",
        sdd_id="DES-0007",
        payload={"force_quality": "FAIL"},
    )
    assert result.denied is False
    assert result.traveler.status == TravelerStatus.ESCALATED
    assert result.traveler.max_rework == 0
