"""CLI eval-export against real FileCheckpointer runs."""

from __future__ import annotations

import json
from pathlib import Path

from adapters.local.cli import main

REPO = Path(__file__).resolve().parents[2]


def _traveler_id_from_out(out: str) -> str:
    for line in out.splitlines():
        if line.startswith("traveler_id="):
            return line.split("=", 1)[1].strip()
    raise AssertionError(f"traveler_id missing from output:\n{out}")


def _run(
    store: Path,
    capsys,
    monkeypatch,
    *,
    sdd: str,
    workflow: str,
    extra: list[str] | None = None,
    payload: dict | None = None,
    payload_path: Path | None = None,
) -> str:
    monkeypatch.chdir(REPO)
    args = [
        "run",
        "--sdd",
        sdd,
        "--workflow",
        workflow,
        "--store-dir",
        str(store),
    ]
    if payload is not None:
        path = payload_path or (store.parent / f"{workflow}-payload.json")
        path.write_text(json.dumps(payload), encoding="utf-8")
        args.extend(["--payload", str(path)])
    if extra:
        args.extend(extra)
    code = main(args)
    out = capsys.readouterr().out
    assert code == 0, out
    return _traveler_id_from_out(out)


def _parse_jsonl(text: str) -> list[dict]:
    lines = [line for line in text.splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    for line, record in zip(lines, records):
        assert json.dumps(record, sort_keys=True, separators=(",", ":")) == line
    return records


def test_cli_eval_export_langsmith_and_langfuse_from_file_checkpointer(
    capsys, monkeypatch, tmp_path
):
    store = tmp_path / ".hextory"
    traveler_id = _run(
        store,
        capsys,
        monkeypatch,
        sdd="DES-0002",
        workflow="starter_factory",
        extra=["--eval", "--force-quality", "PASS"],
        payload={
            "product": "eval-cli-export",
            "acceptance_criteria": [{"ac_id": "AC-1", "passed": True}],
        },
        payload_path=tmp_path / "payload.json",
    )

    code_ls = main(
        [
            "eval-export",
            traveler_id,
            "--preset",
            "langsmith",
            "--store-dir",
            str(store),
        ]
    )
    ls_out = capsys.readouterr().out
    assert code_ls == 0
    ls_records = _parse_jsonl(ls_out)
    assert len(ls_records) == 1
    ls = ls_records[0]
    assert set(ls) == {"inputs", "outputs", "metadata"}
    assert ls["metadata"]["traveler_id"] == traveler_id
    assert ls["metadata"]["workflow_id"] == "starter_factory"
    assert ls["outputs"]["status"] == "shipped"
    assert ls["metadata"]["eval_scores"]
    assert ls["metadata"]["manifest_digest"]

    code_lf = main(
        [
            "eval-export",
            traveler_id,
            "--preset",
            "langfuse",
            "--state-dir",
            str(store),
        ]
    )
    lf_out = capsys.readouterr().out
    assert code_lf == 0
    lf_records = _parse_jsonl(lf_out)
    assert len(lf_records) == 1
    lf = lf_records[0]
    assert set(lf) == {"input", "expectedOutput", "metadata", "scores"}
    assert lf["metadata"]["traveler_id"] == traveler_id
    assert lf["scores"]
    assert set(lf["scores"][0]) == {"name", "value", "threshold", "passed"}
    assert lf["expectedOutput"]["status"] == "shipped"


def test_cli_eval_export_all_includes_starter_and_linear_quality_gate(
    capsys, monkeypatch, tmp_path
):
    store = tmp_path / ".hextory-all"
    starter_id = _run(
        store,
        capsys,
        monkeypatch,
        sdd="DES-0002",
        workflow="starter_factory",
        extra=["--force-quality", "PASS"],
    )
    linear_id = _run(
        store,
        capsys,
        monkeypatch,
        sdd="DES-0007",
        workflow="linear_quality_gate",
        extra=["--force-quality", "PASS"],
    )

    code = main(["eval-export", "--all", "--store-dir", str(store)])
    out = capsys.readouterr().out
    assert code == 0
    records = _parse_jsonl(out)
    ids = {record["traveler_id"] for record in records}
    workflows = {record["workflow_id"] for record in records}
    assert starter_id in ids
    assert linear_id in ids
    assert "starter_factory" in workflows
    assert "linear_quality_gate" in workflows
    assert len(records) >= 2


def test_cli_eval_export_output_file_writes_valid_jsonl(capsys, monkeypatch, tmp_path):
    store = tmp_path / ".hextory-out"
    traveler_id = _run(
        store,
        capsys,
        monkeypatch,
        sdd="DES-0002",
        workflow="starter_factory",
        extra=["--force-quality", "PASS"],
    )
    dest = tmp_path / "eval.jsonl"
    code = main(
        [
            "eval-export",
            traveler_id,
            "--preset",
            "generic",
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
    records = _parse_jsonl(dest.read_text(encoding="utf-8"))
    assert len(records) == 1
    assert records[0]["traveler_id"] == traveler_id
    assert records[0]["status"] == "shipped"


def test_cli_eval_export_missing_traveler_exits_nonzero(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-missing"
    store.mkdir()
    code = main(
        [
            "eval-export",
            "trv_does_not_exist",
            "--store-dir",
            str(store),
        ]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert "traveler not found" in captured.err
    assert "trv_does_not_exist" in captured.err
    assert captured.out == ""


def test_cli_eval_export_requires_ids_or_all(capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(REPO)
    store = tmp_path / ".hextory-none"
    store.mkdir()
    code = main(["eval-export", "--store-dir", str(store)])
    captured = capsys.readouterr()
    assert code != 0
    assert "traveler ids" in captured.err or "--all" in captured.err
