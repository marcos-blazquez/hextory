"""The local leaf-tree checker accepts a consistent tree and names the leaf that is not."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts" / "ub_mode"
sys.path.insert(0, str(SCRIPTS))
import check_leaf_tree  # noqa: E402

SCRIPT = SCRIPTS / "check_leaf_tree.py"
SHA = "8ed95789e12a7124bc5c079df75819a1db558f2e"
OLDER = "d93d80668be94983b16b9ecfc7fa35c14222b9c9"
WHEN = "2026-12-07T13:13:19Z"
EARLIER = "2026-12-03T20:21:39Z"
TOOL = "6fd92c4c9bcc56efb64a2f8743d5a2993bcfd42d"
NOT_STARTED = "src/policies/gate"
DONE = "src/graphs/linear_quality_gate"


def _unknown_side():
    return {
        "crapper": {"status": "unknown", "crap": None, "complexity": None, "coverage": None},
        "mutator": {"status": "unknown", "killed": None, "survived": None, "uncovered": None},
        "dryer_pairs_ge_0_8": None,
        "dryer": {"status": "unknown"},
    }


def _done_side(crap=4, survived=0, pairs=None):
    return {
        "crapper": {"status": "measured", "crap": crap, "complexity": 4, "coverage": 100},
        "mutator": {"status": "measured", "killed": 1, "survived": survived, "uncovered": 0},
        "dryer_pairs_ge_0_8": [] if pairs is None else pairs,
    }


def _pair(score=0.8):
    return {
        "other_namespace": "src.policies.rework",
        "other_name": "next_action",
        "other_file": "src/policies/rework.py",
        "score": score,
    }


def _leaf(leaf_id, *, state, flow_id, sha, recorded_at, pr, side, commands_null, entry=None):
    area = "policies" if "policies" in leaf_id else "graphs"
    file_name = "src/policies/gate.py" if area == "policies" else "src/graphs/linear_quality_gate.py"
    return {
        "schema": "ub-mode-leaf/1",
        "repo": "marcos-blazquez/hextory",
        "leaf_id": leaf_id,
        "priority": 1,
        "area": area,
        "flow_id": flow_id,
        "surface": "src",
        "stack": "src",
        "entry_kind": "module",
        "entry": (leaf_id.rsplit("/", 1)[-1] or "check") if entry is None else entry,
        "sha": sha,
        "recorded_at": recorded_at,
        "state": state,
        "blocked_reason": None,
        "pr": pr,
        "functions": [
            {
                "namespace": "src.policies.gate" if area == "policies" else "src.graphs.linear_quality_gate",
                "name": "check" if area == "policies" else "run",
                "file": file_name,
                "before": side,
                "after": None if state == "not_started" else side,
            }
        ],
        "coverage_command": None
        if commands_null
        else "python -m pytest tests/unit/test_gatekeeper.py --cov=src.policies.gate",
        "test_command": None
        if commands_null
        else "python -m pytest tests/unit/test_gatekeeper.py",
    }


def _head(leaves):
    return {
        "schema": "ub-mode-leaf-head/1",
        "repo": "marcos-blazquez/hextory",
        "sha": SHA,
        "recorded_at": WHEN,
        "inventory_complete": False,
        "current_pr": None,
        "tool_versions": {"crapper": TOOL, "dryer": TOOL, "mutator": TOOL},
        "counts": {
            "functions_in_scope": 2,
            "functions_done": 1,
            "functions_in_progress": 0,
            "functions_blocked": 0,
            "functions_not_started": 1,
            "functions_unverified": 0,
        },
        "leaves": [
            {
                "leaf_id": leaf["leaf_id"],
                "state": leaf["state"],
                "path": f"leaves/{leaf['leaf_id']}.json",
            }
            for leaf in leaves
        ],
    }


def _write_tree(root: Path, head: dict, leaves: list[dict]) -> None:
    (root / "head.json").write_text(json.dumps(head), encoding="utf-8")
    for leaf in leaves:
        path = root / "leaves" / f"{leaf['leaf_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(leaf), encoding="utf-8")


def _valid_parts():
    not_started = _leaf(
        NOT_STARTED,
        state="not_started",
        flow_id="starter_factory",
        sha=OLDER,
        recorded_at=EARLIER,
        pr=None,
        side=_unknown_side(),
        commands_null=True,
    )
    done = _leaf(
        DONE,
        state="done",
        flow_id="linear_quality_gate",
        sha=SHA,
        recorded_at=WHEN,
        pr={"number": 12, "url": "https://github.com/marcos-blazquez/hextory/pull/12"},
        side=_done_side(),
        commands_null=False,
    )
    return _head([not_started, done]), [not_started, done]


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_single(side, state, *, flow_id="linear_quality_gate", leaf_id=DONE, recorded_at=WHEN, entry=None):
    """One leaf whose head counts match `state` as its only function bucket."""
    leaf = _leaf(
        leaf_id,
        state=state,
        flow_id=flow_id,
        sha=SHA,
        recorded_at=recorded_at,
        pr=None,
        side=side,
        commands_null=state == "not_started",
        entry=entry,
    )
    head = _head([leaf])
    bucket = {
        "done": "functions_done",
        "in_progress": "functions_in_progress",
        "blocked": "functions_blocked",
        "not_started": "functions_not_started",
        "unverified": "functions_unverified",
    }[state]
    head["counts"] = {name: 0 for name in head["counts"]}
    head["counts"][bucket] = 1
    head["counts"]["functions_in_scope"] = 1
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    _write_tree(root, head, [leaf])
    return tmp, _run(root)


def test_valid_tree_passes_including_null_measurements_on_not_started():
    head, leaves = _valid_parts()
    assert leaves[0]["coverage_command"] is None
    assert leaves[0]["test_command"] is None
    assert leaves[0]["functions"][0]["before"]["dryer_pairs_ge_0_8"] is None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode == 0, result.stderr
    assert "leaf tree ok: 2 leaves" in result.stdout
    assert result.stderr == ""


def test_null_flow_id_is_accepted():
    head, leaves = _valid_parts()
    leaves[0]["flow_id"] = None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode == 0, result.stderr
    assert "leaf tree ok:" in result.stdout


def test_flow_id_that_is_not_a_slug_fails():
    head, leaves = _valid_parts()
    leaves[0]["flow_id"] = "not a flow"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert f"leaves/{NOT_STARTED}.json" in result.stderr
    assert "flow_id must be a workflow slug or null" in result.stderr


def test_non_string_flow_id_fails():
    head, leaves = _valid_parts()
    leaves[0]["flow_id"] = 1
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert "flow_id must be a workflow slug or null" in result.stderr


def test_state_mismatch_with_head_fails():
    head, leaves = _valid_parts()
    leaves[1]["state"] = "in_progress"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert f"leaves/{DONE}.json" in result.stderr
    assert "state mismatch: leaf=in_progress head=done" in result.stderr
    assert "counts mismatch" not in result.stderr


def test_count_mismatch_fails():
    head, leaves = _valid_parts()
    head["counts"]["functions_done"] = 2
    head["counts"]["functions_in_scope"] = 3
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert "head.json: counts mismatch:" in result.stderr
    assert '"functions_done": 2' in result.stderr
    assert '"functions_done": 1' in result.stderr


def test_leaf_recorded_after_the_head_fails():
    head, leaves = _valid_parts()
    leaves[1]["recorded_at"] = "2026-12-08T00:00:00Z"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert f"leaves/{DONE}.json" in result.stderr
    assert "recorded_at 2026-12-08T00:00:00Z is after head recorded_at" in result.stderr


def test_impossible_calendar_date_fails_without_a_traceback():
    head, leaves = _valid_parts()
    leaves[0]["recorded_at"] = "2026-13-01T00:00:00Z"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, leaves)
        result = _run(root)
    assert result.returncode != 0
    assert "LEAF TREE CHECK FAILED" in result.stderr
    assert f"leaves/{NOT_STARTED}.json" in result.stderr
    assert "recorded_at must be a UTC timestamp" in result.stderr
    assert "Traceback" not in result.stderr
    assert "ValueError" not in result.stderr


def test_leaf_id_ending_in_slash_is_rejected():
    leaf_id = NOT_STARTED + "/"
    held, result = _run_single(_unknown_side(), "not_started", flow_id=None, leaf_id=leaf_id)
    try:
        assert result.returncode != 0
        assert "LEAF TREE CHECK FAILED" in result.stderr
        assert "path is not a readable ub-mode leaf path" in result.stderr
        assert "Traceback" not in result.stderr
    finally:
        held.cleanup()


def test_local_leaf_path_rule_accepts_and_rejects_the_same_paths():
    accepted = [
        "head.json",
        "leaves/src/policies/gate.json",
        "leaves/adapters/local/cli.json",
    ]
    rejected = [
        "",
        "leaves/src/policies/gate/.json",
        "leaves/src/policies//gate.json",
        "leaves//gate.json",
        "leaves/.json",
        "leaves/../gate.json",
        "leaves/src\\gate.json",
        "/leaves/src/policies/gate.json",
        "leaves/gate.txt",
        "other/gate.json",
    ]
    for path in accepted:
        assert check_leaf_tree.is_ub_mode_leaf_path(path), path
    for path in rejected:
        assert not check_leaf_tree.is_ub_mode_leaf_path(path), path
    assert check_leaf_tree._is_leaf_path("head.json") is False


def test_crap_below_10_counts_as_done():
    held, result = _run_single(_done_side(crap=9), "done")
    try:
        assert result.returncode == 0, result.stderr
        assert "'functions_done': 1" in result.stdout
    finally:
        held.cleanup()


def test_crap_at_10_does_not_count_as_done():
    held, result = _run_single(_done_side(crap=10), "in_progress")
    try:
        assert result.returncode == 0, result.stderr
        assert "'functions_in_progress': 1" in result.stdout
        assert "'functions_done': 0" in result.stdout
    finally:
        held.cleanup()


def test_dryer_pair_does_not_count_as_done():
    held, result = _run_single(_done_side(pairs=[_pair(0.8)]), "in_progress")
    try:
        assert result.returncode == 0, result.stderr
        assert "'functions_in_progress': 1" in result.stdout
        assert "'functions_done': 0" in result.stdout
    finally:
        held.cleanup()


def test_mutator_survivor_does_not_count_as_done():
    held, result = _run_single(_done_side(survived=1), "in_progress")
    try:
        assert result.returncode == 0, result.stderr
        assert "'functions_in_progress': 1" in result.stdout
        assert "'functions_done': 0" in result.stdout
    finally:
        held.cleanup()


def test_unknown_measurements_do_not_count_as_done():
    leaf = _leaf(
        DONE,
        state="in_progress",
        flow_id="linear_quality_gate",
        sha=SHA,
        recorded_at=WHEN,
        pr=None,
        side=_unknown_side(),
        commands_null=False,
    )
    head = _head([leaf])
    head["counts"] = {name: 0 for name in head["counts"]}
    head["counts"]["functions_unverified"] = 1
    head["counts"]["functions_in_scope"] = 1
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _write_tree(root, head, [leaf])
        result = _run(root)
    assert result.returncode == 0, result.stderr
    assert "'functions_unverified': 1" in result.stdout
    assert "'functions_done': 0" in result.stdout


def test_unknown_status_with_zero_is_rejected():
    side = _unknown_side()
    side["crapper"]["crap"] = 0
    held, result = _run_single(side, "in_progress")
    try:
        assert result.returncode != 0
        assert "must be null when status is unknown" in result.stderr
    finally:
        held.cleanup()


def test_sample_hextory_leaf_is_valid():
    sample = _leaf(
        DONE,
        state="done",
        flow_id="linear_quality_gate",
        sha=SHA,
        recorded_at=WHEN,
        pr=None,
        side=_done_side(),
        commands_null=False,
    )
    assert check_leaf_tree.validate_leaf(sample) == []
