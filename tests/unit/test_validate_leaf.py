"""Scoped tests for the ub-mode leaf checklist validator."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts" / "ub_mode"
sys.path.insert(0, str(SCRIPTS))

import validate_leaf  # noqa: E402

SHA = "a" * 40

COVERAGE = (
    "python -m pytest tests/unit/test_gatekeeper.py "
    "--cov=src.policies.gate --cov-report=lcov:target/coverage/python/gate/lcov.info"
)
MUTATOR_TEST = "python -m pytest tests/unit/test_gatekeeper.py"
MUTATOR = (
    "mutator --root . "
    f"--coverage-command '{COVERAGE}' --test-command '{MUTATOR_TEST}' "
    "src/policies/gate.py"
)
CRAPPER = "crapper --root . --use-existing-coverage src/policies/gate.py"
DRYER = "dryer --root . --threshold 0.8 -s src"

LCOV = "SF:src/policies/gate.py\nDA:17,1\nDA:18,1\nend_of_record\n"
CRAP = """{:entries [
  {:name "check", :namespace "src.policies.gate", :complexity 2, :coverage 100.0, :crap 2.0}
]}
"""
DRY = """{:candidates [
  {:score 1.0
   :language "python"
   :left {:file "src/policies/rework.py" :start-line 1 :end-line 20}
   :right {:file "src/policies/artifacts.py" :start-line 1 :end-line 20}
   :left-nodes 30
   :right-nodes 30}
]}
"""
MUTATE = """{:version 1
 :tested-at "2026-12-03T21:00:00Z"
 :source "src/policies/gate.py"
 :namespace "src.policies.gate"
 :outcomes {"[\\"src/policies/gate.py\\",\\"src.policies.gate\\",\\"defn/check\\"]" :killed}
 :forms [{:id "defn/check"
          :kind "defn"
          :file "src/policies/gate.py"
          :line 17
          :end-line 31
          :hash "abc"
          :killed 3
          :survived 0
          :uncovered 4
          :sites 7}]}
"""


def checklist(**overrides):
    document = {
        "schema": "ub-mode-leaf-checklist/1",
        "repo": "marcos-blazquez/hextory",
        "sha": SHA,
        "state": "done",
        "function": {
            "namespace": "src.policies.gate",
            "name": "check",
            "file": "src/policies/gate.py",
            "start_line": 17,
            "end_line": 31,
        },
        "commands": {
            "coverage": COVERAGE,
            "crapper": CRAPPER,
            "dryer": DRYER,
            "mutator": MUTATOR,
            "mutator_test": MUTATOR_TEST,
        },
        "coverage": {
            "exit_code": 0,
            "lcov": "target/coverage/python/gate/lcov.info",
        },
        "outputs": {
            "crapper": "fixtures/crap.edn",
            "dryer": "fixtures/dry.edn",
            "mutator": "fixtures/mutate.edn",
        },
        "mutator_exit_code": 0,
        "after": {
            "crapper": {"status": "measured", "crap": 2.0, "complexity": 2, "coverage": 100.0},
            "mutator": {"status": "measured", "killed": 3, "survived": 0, "uncovered": 4},
            "dryer_pairs_ge_0_8": [],
        },
    }
    for key, value in overrides.items():
        document[key] = value
    return document


def write_case(root: Path, document, lcov=LCOV, crap=CRAP, dry=DRY, mutate=MUTATE, write_lcov=True):
    (root / "fixtures").mkdir(parents=True, exist_ok=True)
    (root / "target/coverage/python/gate").mkdir(parents=True, exist_ok=True)
    (root / "fixtures/crap.edn").write_text(crap, encoding="utf-8")
    (root / "fixtures/dry.edn").write_text(dry, encoding="utf-8")
    (root / "fixtures/mutate.edn").write_text(mutate, encoding="utf-8")
    lcov_path = root / "target/coverage/python/gate/lcov.info"
    if write_lcov:
        lcov_path.write_text(lcov, encoding="utf-8")
    elif lcov_path.exists():
        lcov_path.unlink()
    path = root / "leaf.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def run_case(document, sha=SHA, **files):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write_case(root, document, **files)
        return validate_leaf.validate(document, sha, root)


def test_parser_reads_escaped_mutator_keys_and_hyphen_keywords():
    parsed = validate_leaf.parse_edn(MUTATE)
    assert parsed["namespace"] == "src.policies.gate"
    assert parsed["forms"][0]["end-line"] == 31
    assert parsed["forms"][0]["survived"] == 0
    assert "src/policies/gate.py" in next(iter(parsed["outcomes"]))


def test_passes_when_bars_hold_and_uncovered_sites_remain():
    result = run_case(checklist())
    assert result["reasons"] == [], result
    assert result["ok"] is True


def test_all_zero_lcov_with_sf_is_real_coverage_not_a_failed_run():
    document = checklist()
    document["after"] = {
        "crapper": {"status": "measured", "crap": 2.0, "complexity": 1, "coverage": 0.0},
        "mutator": {"status": "measured", "killed": 0, "survived": 0, "uncovered": 8},
        "dryer_pairs_ge_0_8": [],
    }
    result = run_case(
        document,
        lcov="SF:src/policies/gate.py\nDA:17,0\nDA:18,0\nend_of_record\n",
        crap='{:entries [{:name "check", :namespace "src.policies.gate", :complexity 1, :coverage 0.0, :crap 2.0}]}',
        dry="{:candidates []}",
        mutate=(
            '{:namespace "src.policies.gate" :forms [{:id "defn/check" '
            ':file "src/policies/gate.py" :line 17 :end-line 31 '
            ":killed 0 :survived 0 :uncovered 8 :sites 8}]}"
        ),
    )
    assert result["ok"] is True, result


def test_crap_of_10_does_not_close():
    document = checklist()
    document["after"]["crapper"]["crap"] = 10.0
    result = run_case(
        document,
        crap='{:entries [{:name "check", :namespace "src.policies.gate", :complexity 10, :coverage 100.0, :crap 10.0}]}',
    )
    assert result["ok"] is False
    assert "bars: CRAP is not < 10" in result["reasons"]
    assert any(item.startswith("state:") for item in result["reasons"])


def test_dryer_pair_at_0_8_blocks_and_unrelated_pair_does_not():
    blocking = """{:candidates [
      {:score 0.8
       :language "python"
       :left {:file "src/policies/gate.py" :start-line 17 :end-line 31}
       :right {:file "src/policies/rework.py" :start-line 4 :end-line 14}
       :left-nodes 20 :right-nodes 20}
    ]}
    """
    document = checklist()
    document["after"]["dryer_pairs_ge_0_8"] = [
        {
            "other_file": "src/policies/rework.py",
            "other_start_line": 4,
            "other_end_line": 14,
            "score": 0.8,
            "other_namespace": None,
            "other_name": None,
        }
    ]
    blocked = run_case(document, dry=blocking)
    assert blocked["ok"] is False
    assert "bars: a Dryer pair >= 0.8 includes the function" in blocked["reasons"]

    nearby = """{:candidates [
      {:score 1.0
       :language "python"
       :left {:file "src/policies/gate.py" :start-line 1 :end-line 4}
       :right {:file "src/policies/rework.py" :start-line 1 :end-line 4}
       :left-nodes 20 :right-nodes 20}
    ]}
    """
    clear = run_case(checklist(), dry=nearby)
    assert clear["ok"] is True, clear


def test_survivor_blocks_and_exit_2_is_not_a_pass():
    survived = MUTATE.replace(":survived 0", ":survived 1", 1)
    document = checklist()
    document["mutator_exit_code"] = 3
    document["after"]["mutator"]["survived"] = 1
    result = run_case(document, mutate=survived)
    assert result["ok"] is False
    assert "bars: Mutator survivors is not 0" in result["reasons"]
    assert any("exit status is 3" in item for item in result["reasons"])

    baseline = checklist()
    baseline["mutator_exit_code"] = 2
    failed = run_case(baseline)
    assert failed["ok"] is False
    assert any("exit status is 2" in item for item in failed["reasons"])


def test_missing_empty_and_sf_less_lcov_are_unknown():
    missing = run_case(checklist(), write_lcov=False)
    assert missing["ok"] is False
    assert any("missing or empty" in item for item in missing["reasons"])

    empty = run_case(checklist(), lcov="\n")
    assert empty["ok"] is False
    assert any("missing or empty" in item for item in empty["reasons"])

    no_sf = run_case(checklist(), lcov="TN:\nend_of_record\n")
    assert no_sf["ok"] is False
    assert any("no SF" in item for item in no_sf["reasons"])


def test_failed_coverage_recorded_as_zero_is_rejected():
    document = checklist()
    document["coverage"]["exit_code"] = 1
    document["after"] = {
        "crapper": {"status": "measured", "crap": 0, "complexity": 1, "coverage": 0},
        "mutator": {"status": "measured", "killed": 0, "survived": 0, "uncovered": 0},
        "dryer_pairs_ge_0_8": [],
    }
    result = run_case(document)
    assert result["ok"] is False
    assert any(item.startswith("unknown-as-zero:") for item in result["reasons"])
    assert any("exit status is 1" in item for item in result["reasons"])


def test_unknown_status_with_a_number_is_rejected():
    document = checklist()
    document["state"] = "in_progress"
    document["after"]["crapper"] = {
        "status": "unknown",
        "crap": 0,
        "complexity": None,
        "coverage": None,
    }
    result = run_case(document)
    assert result["ok"] is False
    assert any(item.startswith("unknown-as-zero:") for item in result["reasons"])


def test_absent_function_is_not_zero_survivors_or_zero_crap():
    document = checklist()
    document["state"] = "in_progress"
    document["after"] = {
        "crapper": {"status": "unknown", "crap": None, "complexity": None, "coverage": None},
        "mutator": {"status": "unknown", "killed": None, "survived": None, "uncovered": None},
        "dryer_pairs_ge_0_8": [],
    }
    result = run_case(
        document,
        crap="{:entries []}",
        mutate='{:namespace "src.policies.gate" :forms []}',
    )
    assert result["ok"] is False
    assert any("absent from crap.edn" in item for item in result["reasons"])
    assert any("absent from mutator edn" in item for item in result["reasons"])
    assert not any(item.startswith("unknown-as-zero:") for item in result["reasons"])


def test_dishonest_commands_cannot_close():
    absolute = checklist()
    absolute["commands"] = dict(absolute["commands"])
    absolute["commands"]["mutator_test"] = (
        "cd /tmp/other-checkout && python -m pytest tests/unit/test_gatekeeper.py"
    )
    absolute["commands"]["mutator"] = MUTATOR.replace(
        MUTATOR_TEST, absolute["commands"]["mutator_test"]
    )
    absolute_result = run_case(absolute)
    assert absolute_result["ok"] is False
    assert any("absolute or parent cd" in item for item in absolute_result["reasons"])

    path_cov = checklist()
    path_cov["commands"] = dict(path_cov["commands"])
    path_cov["commands"]["coverage"] = COVERAGE.replace(
        "--cov=src.policies.gate", "--cov=src/policies/gate.py"
    )
    path_cov["commands"]["mutator"] = MUTATOR.replace(COVERAGE, path_cov["commands"]["coverage"])
    path_result = run_case(path_cov)
    assert path_result["ok"] is False
    assert any(
        "dotted --cov" in item or "path collects nothing" in item for item in path_result["reasons"]
    )

    no_coverage = checklist()
    no_coverage["commands"] = dict(no_coverage["commands"])
    no_coverage["commands"]["crapper"] = CRAPPER + " --no-coverage"
    no_cov_result = run_case(no_coverage)
    assert no_cov_result["ok"] is False
    assert any("--no-coverage" in item for item in no_cov_result["reasons"])

    scan = checklist()
    scan["commands"] = dict(scan["commands"])
    scan["commands"]["mutator"] = MUTATOR + " --scan"
    scan_result = run_case(scan)
    assert scan_result["ok"] is False
    assert any("--scan is not a score" in item for item in scan_result["reasons"])

    default_threshold = checklist()
    default_threshold["commands"] = dict(default_threshold["commands"])
    default_threshold["commands"]["dryer"] = DRYER.replace("--threshold 0.8", "--threshold 0.82")
    threshold_result = run_case(default_threshold)
    assert threshold_result["ok"] is False
    assert any("--threshold 0.8" in item for item in threshold_result["reasons"])

    full = checklist()
    full["commands"] = dict(full["commands"])
    full["commands"]["mutator_test"] = "python -m pytest"
    full["commands"]["mutator"] = MUTATOR.replace(MUTATOR_TEST, full["commands"]["mutator_test"])
    full_result = run_case(full)
    assert full_result["ok"] is False
    assert any("no test path" in item for item in full_result["reasons"])

    low_score = run_case(
        checklist(),
        dry=(
            '{:candidates [{:score 0.79 :left {:file "src/policies/rework.py" '
            ':start-line 1 :end-line 9} :right {:file "src/policies/artifacts.py" '
            ":start-line 1 :end-line 9}}]}"
        ),
    )
    assert low_score["ok"] is False
    assert any("score below 0.8" in item for item in low_score["reasons"])


def test_non_python_runner_cannot_close():
    document = checklist()
    document["commands"] = dict(document["commands"])
    document["commands"]["coverage"] = "npx coverage-runner tests/unit/test_gatekeeper.py"
    document["commands"]["mutator"] = MUTATOR.replace(COVERAGE, document["commands"]["coverage"])
    result = run_case(document)
    assert result["ok"] is False
    assert any("scoped pytest command" in item for item in result["reasons"])


def test_percentage_and_sha_mismatch_are_rejected():
    stored = checklist()
    stored["percentage"] = 100
    result = run_case(stored)
    assert result["ok"] is False
    assert any("percentage" in item for item in result["reasons"])

    mismatched = run_case(checklist(), sha="b" * 40)
    assert mismatched["ok"] is False
    assert any("does not match --sha" in item for item in mismatched["reasons"])


def test_wrong_repo_const_is_rejected():
    document = checklist()
    document["repo"] = "example/other"
    result = run_case(document)
    assert result["ok"] is False
    assert any("marcos-blazquez/hextory" in item for item in result["reasons"])


def test_git_head_must_contain_the_measured_function_bytes():
    changed = validate_leaf.validate(
        checklist(),
        SHA,
        Path("."),
        verify_git=True,
        git_head="b" * 40,
        sha_is_ancestor=True,
        function_changed_after_sha=True,
    )
    assert changed["ok"] is False
    assert any("changed after the stated SHA" in item for item in changed["reasons"])

    unknown = validate_leaf.validate(
        checklist(),
        SHA,
        Path("."),
        verify_git=True,
        git_head="b" * 40,
        sha_is_ancestor=True,
        function_changed_after_sha=None,
    )
    assert unknown["ok"] is False
    assert any("cannot confirm the function file" in item for item in unknown["reasons"])


def test_schema_and_docs_pin_repo_and_tool_shas():
    schema = json.loads((SCRIPTS / "leaf_checklist.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["repo"]["const"] == "marcos-blazquez/hextory"
    docs = (REPO / "docs" / "ub-mode.md").read_text(encoding="utf-8")
    for sha in (
        "6fd92c4c9bcc56efb64a2f8743d5a2993bcfd42d",
        "66ff6d21a42c04afcad89c78a80066176d1294b0",
        "a5a0cb803b66e0cdb8bf471b3b08af701d424a41",
    ):
        assert sha in docs
    lowered = docs.lower()
    assert "not a ci gate" in lowered
    assert "does not score the tree" in lowered
    assert "validate_leaf.py" in docs


def test_cli_accepts_the_worktree_head():
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    document = checklist()
    document["sha"] = head
    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        root = Path(tmp)
        checklist_path = write_case(root, document)
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "validate_leaf.py"),
                "--checklist",
                str(checklist_path),
                "--sha",
                head,
            ],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
        )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout)["ok"] is True
