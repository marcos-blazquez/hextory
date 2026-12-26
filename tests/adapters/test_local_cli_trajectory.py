"""CLI trajectory export against a real local FileCheckpointer run."""

from __future__ import annotations

import json
from pathlib import Path

from adapters.local.cli import main

REPO = Path(__file__).resolve().parents[2]


def _run_pass(store: Path, capsys, monkeypatch, extra: list[str] | None = None) -> str:
    monkeypatch.chdir(REPO)
    args = [
        "run",
        "--sdd",
        "DES-0002",
        "--force-quality",
        "PASS",
        "--store-dir",
        str(store),
    ]
    if extra:
        args.extend(extra)
    code = main(args)
    out = capsys.readouterr().out
    assert code == 0
    traveler_id = None
    for line in out.splitlines():
        if line.startswith("traveler_id="):
            traveler_id = line.split("=", 1)[1].strip()
            break
    assert traveler_id
    return traveler_id


def test_cli_trajectory_json_and_text_from_file_checkpointer(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory"
    traveler_id = _run_pass(store, capsys, monkeypatch)

    code_json = main(
        [
            "trajectory",
            traveler_id,
            "--format",
            "json",
            "--store-dir",
            str(store),
        ]
    )
    json_out = capsys.readouterr().out
    assert code_json == 0
    doc = json.loads(json_out)
    assert doc["traveler_id"] == traveler_id
    assert doc["status"] == "shipped"
    assert doc["events"]
    assert [e["seq"] for e in doc["events"]] == list(range(1, len(doc["events"]) + 1))
    kinds = {e["kind"] for e in doc["events"]}
    assert "route" in kinds
    assert "quality" in kinds

    code_text = main(
        [
            "trajectory",
            traveler_id,
            "--format",
            "text",
            "--store-dir",
            str(store),
        ]
    )
    text_out = capsys.readouterr().out
    assert code_text == 0
    assert f"traveler_id={traveler_id}" in text_out
    assert "status=shipped" in text_out
    assert "events:" in text_out
    assert "route" in text_out


def test_cli_trajectory_output_file(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory"
    traveler_id = _run_pass(store, capsys, monkeypatch)
    dest = tmp_path / "traj.json"
    code = main(
        [
            "trajectory",
            traveler_id,
            "--format",
            "json",
            "--output",
            str(dest),
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert dest.is_file()
    doc = json.loads(dest.read_text(encoding="utf-8"))
    assert doc["traveler_id"] == traveler_id
    assert doc["events"]


def test_cli_trajectory_missing_traveler_exits_nonzero(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory"
    store.mkdir()
    code = main(
        [
            "trajectory",
            "trv_does_not_exist",
            "--format",
            "text",
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code != 0
    err = captured.err
    assert "traveler not found" in err
    assert "trv_does_not_exist" in err
    assert captured.out == ""


def test_cli_trajectory_includes_eval_score_after_eval_run(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-eval"
    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "product": "eval-cli-traj",
                "acceptance_criteria": [
                    {"ac_id": "AC-1", "passed": True},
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
    traveler_id = None
    for line in out.splitlines():
        if line.startswith("traveler_id="):
            traveler_id = line.split("=", 1)[1].strip()
            break
    assert traveler_id

    code2 = main(
        ["trajectory", traveler_id, "--format", "json", "--state-dir", str(store)]
    )
    doc = json.loads(capsys.readouterr().out)
    assert code2 == 0
    eval_events = [e for e in doc["events"] if e["kind"] == "eval_score"]
    assert eval_events
    assert eval_events[0]["details"]["score"] is not None
    assert "threshold" in eval_events[0]["details"]
    assert "passed" in eval_events[0]["details"]
