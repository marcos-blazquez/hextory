#!/usr/bin/env python3
"""Refuse a local ub-mode leaf tree that disagrees with head.json.

Run this on a directory that contains head.json and leaves/. Python 3 stdlib
only. This is not a CI job and not a release gate. It does not score the tree
and it does not publish anything.

A leaf uses schema ub-mode-leaf/1. flow_id is null or a workflow slug. pr is
null or {number, url} for a marcos-blazquez/hextory pull request. On a
not_started leaf, dryer_pairs_ge_0_8, coverage_command, and test_command may
be null. Unknown measurements stay null and never count as done.

Against head.json: every listed leaf file exists, its state matches the head
entry, its sha and recorded_at are consistent with the head (a leaf is not
recorded later than the head; a leaf at the head sha uses the head
recorded_at), and the head's function counts equal the buckets summed from
the leaf files.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HEAD_SCHEMA = "ub-mode-leaf-head/1"
LEAF_SCHEMA = "ub-mode-leaf/1"
REPO = "marcos-blazquez/hextory"
ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
SHA40 = re.compile(r"^[0-9a-f]{40}$")
LEAF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,180}$")
SECRET_VALUE = re.compile(r"(AKIA[0-9A-Z]{16}|BEGIN (?:RSA |OPENSSH )?PRIVATE KEY)")
FORBIDDEN_KEYS = {"percentage", "combined_percentage"}
STATES = {"not_started", "in_progress", "done", "blocked"}
AREAS = {
    "domain",
    "ports",
    "graphs",
    "policies",
    "departments",
    "gateway",
    "adapters",
    "other",
}
SURFACES = {"src", "adapters", "scripts", "tests"}
ENTRY_KINDS = {"module", "http", "cli", "worker", "other"}
COUNT_FIELDS = (
    "functions_in_scope",
    "functions_done",
    "functions_in_progress",
    "functions_blocked",
    "functions_not_started",
    "functions_unverified",
)
BUCKET_FIELDS = (
    "functions_done",
    "functions_in_progress",
    "functions_blocked",
    "functions_not_started",
    "functions_unverified",
)
BUCKET_OF = {
    "done": "functions_done",
    "in_progress": "functions_in_progress",
    "blocked": "functions_blocked",
    "not_started": "functions_not_started",
    "unverified": "functions_unverified",
}
CRAPPER_FIELDS = ("crap", "complexity", "coverage")
MUTATOR_FIELDS = ("killed", "survived", "uncovered")
LEAF_FIELDS = {
    "schema",
    "repo",
    "leaf_id",
    "priority",
    "area",
    "flow_id",
    "surface",
    "stack",
    "entry_kind",
    "entry",
    "sha",
    "recorded_at",
    "state",
    "blocked_reason",
    "pr",
    "functions",
    "coverage_command",
    "test_command",
}


def check_tree(root: Path) -> list[str]:
    """Return a per-leaf error list. Empty means the local tree is consistent."""
    root = Path(root)
    head_path = root / "head.json"
    if not head_path.is_file():
        return ["missing head.json"]
    head, load_error = _load_json(head_path)
    if load_error:
        return [f"head.json: {load_error}"]
    errors = [f"head.json: {item}" for item in validate_head(head)]
    if not isinstance(head, dict):
        return errors
    listed = head.get("leaves")
    if not isinstance(listed, list):
        return errors
    bodies: list[dict] = []
    listed_ids = {
        item.get("leaf_id")
        for item in listed
        if isinstance(item, dict) and isinstance(item.get("leaf_id"), str)
    }
    complete = True
    for item in listed:
        if not isinstance(item, dict):
            complete = False
            continue
        body, leaf_errors, found = _check_listed_leaf(root, head, item)
        errors.extend(leaf_errors)
        if found and isinstance(body, dict):
            bodies.append(body)
        else:
            complete = False
    errors.extend(_orphan_leaves(root, listed_ids))
    if complete:
        errors.extend(_count_errors(head, bodies))
    return errors


def validate_head(document: Any) -> list[str]:
    if not isinstance(document, dict):
        return ["head must be an object"]
    errors: list[str] = []
    _reject_forbidden(document, "", errors)
    if document.get("schema") != HEAD_SCHEMA:
        errors.append("schema must be ub-mode-leaf-head/1")
        return errors
    if document.get("repo") != REPO:
        errors.append("repo must be marcos-blazquez/hextory")
    _sha(document.get("sha"), "sha", errors)
    _time(document.get("recorded_at"), "recorded_at", errors)
    _pr(document.get("current_pr"), "current_pr", errors)
    _tool_versions(document.get("tool_versions"), errors)
    _counts_shape(document.get("counts"), errors)
    _head_entries(document.get("leaves"), errors)
    inventory = document.get("inventory_complete") if "inventory_complete" in document else False
    if "inventory_complete" in document and inventory is not True and inventory is not False:
        errors.append("inventory_complete must be a boolean when present")
    allowed = {
        "schema",
        "repo",
        "sha",
        "recorded_at",
        "current_pr",
        "tool_versions",
        "counts",
        "leaves",
        "inventory_complete",
    }
    _unknown(document, allowed, errors)
    return errors


def validate_leaf(document: Any) -> list[str]:
    if not isinstance(document, dict):
        return ["leaf must be an object"]
    errors: list[str] = []
    _reject_forbidden(document, "", errors)
    if document.get("schema") != LEAF_SCHEMA:
        errors.append("schema must be ub-mode-leaf/1")
        return errors
    if document.get("repo") != REPO:
        errors.append("repo must be marcos-blazquez/hextory")
    _leaf_id(document.get("leaf_id"), "leaf_id", errors)
    _priority(document.get("priority"), errors)
    if document.get("area") not in AREAS:
        errors.append("area is not a known area")
    flow = document.get("flow_id")
    if flow is not None and (
        not isinstance(flow, str) or LEAF_ID.fullmatch(flow) is None or ".." in flow
    ):
        errors.append("flow_id must be a workflow slug or null")
    if document.get("surface") not in SURFACES:
        errors.append("surface must be src, adapters, scripts, or tests")
    _str(document.get("stack"), "stack", errors)
    if document.get("entry_kind") not in ENTRY_KINDS:
        errors.append("entry_kind is not a known kind")
    _str(document.get("entry"), "entry", errors)
    _sha(document.get("sha"), "sha", errors)
    _time(document.get("recorded_at"), "recorded_at", errors)
    state = document.get("state")
    if state not in STATES:
        errors.append("state must be not_started, in_progress, done, or blocked")
    _blocked_reason(state, document.get("blocked_reason"), errors)
    _pr(document.get("pr"), "pr", errors)
    _functions(document.get("functions"), errors)
    _command(document.get("coverage_command"), "coverage_command", errors)
    _command(document.get("test_command"), "test_command", errors)
    _unknown(document, LEAF_FIELDS, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a local ub-mode leaf tree. Not a CI gate."
    )
    parser.add_argument("tree", type=Path, help="Directory that contains head.json and leaves/")
    args = parser.parse_args(argv)
    errors = check_tree(args.tree)
    if errors:
        print("LEAF TREE CHECK FAILED", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    head = json.loads((args.tree / "head.json").read_text(encoding="utf-8"))
    print(f"leaf tree ok: {len(head.get('leaves') or [])} leaves, {head.get('counts')}")
    return 0


def _check_listed_leaf(
    root: Path, head: dict, item: dict
) -> tuple[dict | None, list[str], bool]:
    leaf_id = item.get("leaf_id")
    label = leaf_id if isinstance(leaf_id, str) else "<unknown>"
    rel = _leaf_rel(leaf_id) if isinstance(leaf_id, str) else ""
    where = rel or label
    if not rel:
        return None, [], False
    path = root / rel
    if not path.is_file():
        return None, [f"{where}: missing leaf file"], False
    body, load_error = _load_json(path)
    if load_error:
        return None, [f"{where}: {load_error}"], False
    errors = [f"{where}: {item_error}" for item_error in validate_leaf(body)]
    if not isinstance(body, dict):
        return None, errors, False
    if body.get("leaf_id") != leaf_id:
        errors.append(f"{where}: leaf_id mismatch: leaf={body.get('leaf_id')} head={leaf_id}")
    if body.get("state") != item.get("state"):
        errors.append(
            f"{where}: state mismatch: leaf={body.get('state')} head={item.get('state')}"
        )
    errors.extend(_sha_recorded_at(where, body, head))
    return body, errors, True


def _sha_recorded_at(where: str, leaf: dict, head: dict) -> list[str]:
    leaf_sha = leaf.get("sha")
    head_sha = head.get("sha")
    leaf_at = leaf.get("recorded_at")
    head_at = head.get("recorded_at")
    errors: list[str] = []
    if (
        isinstance(leaf_sha, str)
        and leaf_sha == head_sha
        and isinstance(leaf_at, str)
        and isinstance(head_at, str)
        and leaf_at != head_at
    ):
        errors.append(
            f"{where}: recorded_at {leaf_at} disagrees with head {head_at} at sha {leaf_sha}"
        )
    leaf_time = _parse_time(leaf_at)
    head_time = _parse_time(head_at)
    if leaf_time is not None and head_time is not None and leaf_time > head_time:
        errors.append(f"{where}: recorded_at {leaf_at} is after head recorded_at {head_at}")
    return errors


def _count_errors(head: dict, leaves: list[dict]) -> list[str]:
    claimed = head.get("counts")
    derived = _counts_for(leaves)
    if claimed != derived:
        return [
            "head.json: counts mismatch: "
            f"head={_stable(claimed)} leaves={_stable(derived)}"
        ]
    return []


def _counts_for(leaves: list[dict]) -> dict[str, int]:
    counts = {name: 0 for name in BUCKET_FIELDS}
    for leaf in leaves:
        blocked = leaf.get("state") == "blocked"
        functions = leaf.get("functions") if isinstance(leaf.get("functions"), list) else []
        for function in functions:
            if isinstance(function, dict):
                counts[BUCKET_OF[_function_bucket(function, blocked)]] += 1
    counts["functions_in_scope"] = sum(counts[name] for name in BUCKET_FIELDS)
    return {name: counts[name] for name in COUNT_FIELDS}


def _function_bucket(function: dict, leaf_blocked: bool) -> str:
    after = function.get("after") if "after" in function else None
    if leaf_blocked and not _bars_met(after):
        return "blocked"
    if not isinstance(after, dict):
        return "not_started"
    if _bars_met(after):
        return "done"
    if _incomplete(after):
        return "unverified"
    return "in_progress"


def _bars_met(after: Any) -> bool:
    if not isinstance(after, dict):
        return False
    crapper = after.get("crapper") if isinstance(after.get("crapper"), dict) else {}
    mutator = after.get("mutator") if isinstance(after.get("mutator"), dict) else {}
    crap = crapper.get("crap")
    survived = mutator.get("survived")
    return (
        crapper.get("status") == "measured"
        and _is_nonneg_number(crap)
        and crap < 10
        and _dryer_measured(after)
        and after.get("dryer_pairs_ge_0_8") == []
        and mutator.get("status") == "measured"
        and _is_nonneg_int(survived)
        and survived == 0
    )


def _incomplete(after: dict) -> bool:
    crapper = after.get("crapper") if isinstance(after.get("crapper"), dict) else {}
    mutator = after.get("mutator") if isinstance(after.get("mutator"), dict) else {}
    if crapper.get("status") != "measured" or mutator.get("status") != "measured":
        return True
    return not _dryer_measured(after)


def _dryer_measured(side: dict) -> bool:
    dryer = side.get("dryer")
    if isinstance(dryer, dict):
        return dryer.get("status") == "measured"
    return isinstance(side.get("dryer_pairs_ge_0_8"), list)


def _orphan_leaves(root: Path, listed_ids: set[Any]) -> list[str]:
    leaves_dir = root / "leaves"
    if not leaves_dir.is_dir():
        return []
    errors = []
    for path in sorted(leaves_dir.rglob("*.json")):
        rel = path.relative_to(root).as_posix()
        leaf_id = rel[len("leaves/") : -len(".json")] if rel.startswith("leaves/") else rel
        if leaf_id not in listed_ids:
            errors.append(f"{rel}: leaf file is not listed in head.json")
    return errors


def _head_entries(value: Any, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append("leaves must be an array")
        return
    seen: set[str] = set()
    for index, item in enumerate(value):
        prefix = f"leaves[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        leaf_id = item.get("leaf_id")
        _leaf_id(leaf_id, f"{prefix}.leaf_id", errors)
        if isinstance(leaf_id, str) and LEAF_ID.fullmatch(leaf_id) and ".." not in leaf_id:
            if leaf_id in seen:
                errors.append(f"{prefix}.leaf_id is duplicated")
            seen.add(leaf_id)
            expected = path_for_leaf(leaf_id)
            path = item.get("path")
            if path != expected:
                errors.append(f"{prefix}.path must be {expected}")
            if not _is_leaf_path(path):
                errors.append(f"{prefix}.path is not a readable ub-mode leaf path")
        if item.get("state") not in STATES:
            errors.append(f"{prefix}.state is not a leaf state")
        _unknown(item, {"leaf_id", "state", "path"}, errors, prefix)


def _functions(value: Any, errors: list[str]) -> None:
    if not isinstance(value, list) or not value:
        errors.append("functions must be a non-empty array")
        return
    for index, item in enumerate(value):
        prefix = f"functions[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        namespace = item.get("namespace")
        if namespace is not None and (not isinstance(namespace, str) or not namespace.strip()):
            errors.append(f"{prefix}.namespace must be a string or null")
        _str(item.get("name"), f"{prefix}.name", errors)
        file_name = item.get("file")
        if (
            not isinstance(file_name, str)
            or not file_name.strip()
            or ".." in file_name
            or file_name.startswith("/")
        ):
            errors.append(f"{prefix}.file must be a repo-relative path")
        elif not file_name.endswith(".py"):
            errors.append(f"{prefix}.file must be a Python source path")
        _side(item.get("before"), f"{prefix}.before", errors, allow_null=False)
        if "after" in item:
            _side(item.get("after"), f"{prefix}.after", errors, allow_null=True)
        _unknown(item, {"namespace", "name", "file", "before", "after"}, errors, prefix)


def _side(value: Any, name: str, errors: list[str], *, allow_null: bool) -> None:
    if value is None and allow_null:
        return
    if not isinstance(value, dict):
        message = f"{name} must be an object or null" if allow_null else f"{name} must be an object"
        errors.append(message)
        return
    _tool(value.get("crapper"), f"{name}.crapper", errors, CRAPPER_FIELDS, integers=False)
    _tool(value.get("mutator"), f"{name}.mutator", errors, MUTATOR_FIELDS, integers=True)
    _dryer_pairs(value.get("dryer_pairs_ge_0_8"), f"{name}.dryer_pairs_ge_0_8", errors)
    if "dryer" in value:
        _dryer_status(value, name, errors)
    _unknown(value, {"crapper", "mutator", "dryer_pairs_ge_0_8", "dryer"}, errors, name)


def _dryer_status(value: dict, name: str, errors: list[str]) -> None:
    dryer = value.get("dryer")
    if not isinstance(dryer, dict) or dryer.get("status") not in {"measured", "unknown"}:
        errors.append(f"{name}.dryer.status must be measured or unknown")
        return
    _unknown(dryer, {"status"}, errors, f"{name}.dryer")
    pairs = value.get("dryer_pairs_ge_0_8")
    if dryer.get("status") == "unknown" and pairs is not None:
        errors.append(f"{name}.dryer_pairs_ge_0_8 must be null when dryer status is unknown")
    if dryer.get("status") == "measured" and not isinstance(pairs, list):
        errors.append(f"{name}.dryer_pairs_ge_0_8 must be a list when dryer status is measured")


def _tool(
    value: Any, name: str, errors: list[str], fields: tuple[str, ...], *, integers: bool
) -> None:
    if not isinstance(value, dict):
        errors.append(f"{name} must be an object")
        return
    status = value.get("status")
    if status not in {"measured", "unknown"}:
        errors.append(f"{name}.status must be measured or unknown")
    for field in fields:
        metric = value.get(field)
        if status == "unknown" and metric is not None:
            errors.append(f"{name}.{field} must be null when status is unknown")
        elif status == "measured" and integers and not _is_nonneg_int(metric):
            errors.append(f"{name}.{field} must be a non-negative integer when status is measured")
        elif status == "measured" and not integers and not _is_nonneg_number(metric):
            errors.append(f"{name}.{field} must be a non-negative number when status is measured")
    _unknown(value, {"status", *fields}, errors, name)


def _dryer_pairs(value: Any, name: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        errors.append(f"{name} must be a list or null")
        return
    for index, item in enumerate(value):
        prefix = f"{name}[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        for field in ("other_namespace", "other_name", "other_file"):
            _str(item.get(field), f"{prefix}.{field}", errors)
        if not _is_nonneg_number(item.get("score")):
            errors.append(f"{prefix}.score must be a non-negative number")
        _unknown(item, {"other_namespace", "other_name", "other_file", "score"}, errors, prefix)


def _tool_versions(value: Any, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append("tool_versions must be an object")
        return
    for name in ("crapper", "dryer", "mutator"):
        sha = value.get(name)
        if not isinstance(sha, str) or SHA40.fullmatch(sha) is None:
            errors.append(f"tool_versions.{name} must be a 40-character sha")
    _unknown(value, {"crapper", "dryer", "mutator"}, errors, "tool_versions")


def _counts_shape(value: Any, errors: list[str]) -> None:
    if not isinstance(value, dict):
        errors.append("counts must be an object")
        return
    for name in COUNT_FIELDS:
        if not _is_nonneg_int(value.get(name)):
            errors.append(f"counts.{name} must be a non-negative integer")
    _unknown(value, set(COUNT_FIELDS), errors, "counts")
    if any(not _is_nonneg_int(value.get(name)) for name in COUNT_FIELDS):
        return
    summed = sum(value[name] for name in BUCKET_FIELDS)
    if summed != value["functions_in_scope"]:
        errors.append("counts are inconsistent: state buckets must sum to functions_in_scope")


def _pr(value: Any, name: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        errors.append(f"{name} must be an object or null")
        return
    number = value.get("number")
    if not _is_nonneg_int(number) or number < 1:
        errors.append(f"{name}.number must be a positive integer")
    expected = f"https://github.com/{REPO}/pull/{number}"
    if value.get("url") != expected:
        errors.append(f"{name}.url must be the hextory pull request URL")
    _unknown(value, {"number", "url"}, errors, name)


def _blocked_reason(state: Any, reason: Any, errors: list[str]) -> None:
    if state == "blocked":
        if not isinstance(reason, str) or not reason.strip():
            errors.append("blocked_reason is required when state is blocked")
        return
    if reason is not None:
        errors.append("blocked_reason must be null unless state is blocked")


def _priority(value: Any, errors: list[str]) -> None:
    if not _is_nonneg_int(value) or value < 1 or value > 5:
        errors.append("priority must be an integer from 1 to 5")


def _command(value: Any, name: str, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        errors.append(f"{name} must be a string or null")
        return
    if SECRET_VALUE.search(value):
        errors.append(f"{name} looks like a secret")


def _leaf_id(value: Any, name: str, errors: list[str]) -> None:
    if not isinstance(value, str) or LEAF_ID.fullmatch(value) is None or ".." in value:
        errors.append(f"{name} must be a stable slug")


def _sha(value: Any, name: str, errors: list[str]) -> None:
    if not isinstance(value, str) or SHA40.fullmatch(value) is None:
        errors.append(f"{name} must be a 40-character git sha")


def _time(value: Any, name: str, errors: list[str]) -> None:
    if _parse_time(value) is None:
        errors.append(f"{name} must be a UTC timestamp")


def _str(value: Any, name: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{name} must be a non-empty string")


def _unknown(document: dict, allowed: set[str], errors: list[str], prefix: str = "") -> None:
    extra = sorted(set(document) - allowed)
    if not extra:
        return
    where = f"{prefix}." if prefix else ""
    errors.append(f"unknown fields: {where}{', '.join(extra)}")


def _reject_forbidden(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}{key}"
            if key in FORBIDDEN_KEYS:
                errors.append(f"{here} is not allowed")
                continue
            if isinstance(item, str) and SECRET_VALUE.search(item):
                errors.append(f"{here} looks like a secret")
                continue
            _reject_forbidden(item, f"{here}.", errors)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_forbidden(item, f"{path}{index}.", errors)


def _load_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON ({exc.msg})"
    except OSError as exc:
        return None, f"unreadable ({exc.strerror})"


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or ISO_Z.fullmatch(value) is None:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_ub_mode_leaf_path(path: str) -> bool:
    """Local leaf-path rule: relative, no parent hops, under leaves/."""
    if not isinstance(path, str) or not path or ".." in path or "\\" in path or path.startswith("/"):
        return False
    if path == "head.json":
        return True
    if not path.startswith("leaves/") or not path.endswith(".json"):
        return False
    leaf_id = path[len("leaves/") : -len(".json")]
    if not leaf_id or leaf_id.startswith("/") or leaf_id.endswith("/") or "//" in leaf_id:
        return False
    return True


def _is_leaf_path(path: Any) -> bool:
    return isinstance(path, str) and path != "head.json" and is_ub_mode_leaf_path(path)


def _leaf_rel(leaf_id: str) -> str:
    if LEAF_ID.fullmatch(leaf_id) is None or ".." in leaf_id:
        return ""
    return f"leaves/{leaf_id}.json"


def path_for_leaf(leaf_id: str) -> str:
    return f"leaves/{leaf_id}.json"


def _stable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(", ", ": "))


def _is_nonneg_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _is_nonneg_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and value >= 0


if __name__ == "__main__":
    sys.exit(main())
