#!/usr/bin/env python3
"""Close one ub-mode function leaf only when the three tool bars hold.

This script is not a CI job and not a release gate. It does not score the
tree. It refuses to exit 0 unless a single Python function, at the stated git
SHA, has honest coverage, CRAP < 10, no Dryer pair at similarity >= 0.8, and
zero Mutator survivors. Uncovered Mutator sites do not block.

Unknown measurements stay null. A missing file, a failed command, --no-coverage,
or --scan is not 0% and is not done. Agent-written state "done" is ignored
when those bars are unmet.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("leaf_checklist.schema.json")
SCHEMA_ID = "ub-mode-leaf-checklist/1"
REPO = "marcos-blazquez/hextory"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PY_LCOV_RE = re.compile(r"^target/coverage/python/[A-Za-z0-9_.-]+/lcov\.info$")
CD_RE = re.compile(r"\bcd\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))")
THRESHOLD_RE = re.compile(r"--threshold(?:=|\s+)([0-9]*\.?[0-9]+)")

PYTEST_TAKES_VALUE = {
    "--cov",
    "--cov-report",
    "--cov-config",
    "--cov-fail-under",
    "-k",
    "-m",
    "--tb",
    "-n",
    "-p",
    "--rootdir",
    "--confcutdir",
    "--junitxml",
    "--html",
    "--maxfail",
    "-W",
    "--override-ini",
    "-c",
    "--timeout",
    "--basetemp",
    "-o",
}


class EdnError(ValueError):
    pass


class _Edn:
    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0
        self.n = len(text)

    def parse(self):
        value = self._form()
        self._skip()
        if self.i < self.n:
            raise EdnError(f"trailing input at {self.i}")
        return value

    def _peek(self) -> str:
        return self.s[self.i] if self.i < self.n else ""

    def _skip(self) -> None:
        while self.i < self.n:
            c = self.s[self.i]
            if c in " \t\r\n,":
                self.i += 1
                continue
            if c == ";":
                while self.i < self.n and self.s[self.i] != "\n":
                    self.i += 1
                continue
            break

    def _form(self):
        self._skip()
        if self.i >= self.n:
            raise EdnError("unexpected end of edn")
        c = self._peek()
        if c == "{":
            return self._map()
        if c == "[":
            return self._seq("]")
        if c == "(":
            return self._seq(")")
        if c == '"':
            return self._string()
        if c == ":":
            return self._keyword()
        if c == "#":
            return self._dispatch()
        if c == "-" or c.isdigit():
            return self._number()
        if c.isalpha() or c in "_*+!?$%&=<>.":
            return self._symbol()
        raise EdnError(f"unexpected {c!r} at {self.i}")

    def _map(self) -> dict:
        self.i += 1
        out: dict = {}
        while True:
            self._skip()
            if self._peek() == "}":
                self.i += 1
                return out
            key = self._form()
            value = self._form()
            out[key] = value

    def _seq(self, end: str) -> list:
        self.i += 1
        out = []
        while True:
            self._skip()
            if self._peek() == end:
                self.i += 1
                return out
            out.append(self._form())

    def _string(self) -> str:
        self.i += 1
        chars: list[str] = []
        while self.i < self.n:
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                return "".join(chars)
            if c == "\\":
                self.i += 1
                if self.i >= self.n:
                    raise EdnError("unterminated string escape")
                esc = self.s[self.i]
                chars.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(esc, esc))
                self.i += 1
                continue
            chars.append(c)
            self.i += 1
        raise EdnError("unterminated string")

    def _keyword(self) -> str:
        self.i += 1
        start = self.i
        while self.i < self.n and self.s[self.i] not in " \t\r\n,{}[]()\"":
            self.i += 1
        if self.i == start:
            raise EdnError("empty keyword")
        return self.s[start : self.i]

    def _dispatch(self):
        self.i += 1
        if self._peek() == "{":
            return self._map()
        if self._peek() == "_":
            self.i += 1
            self._form()
            return self._form()
        raise EdnError(f"unsupported dispatch at {self.i}")

    def _number(self):
        start = self.i
        if self._peek() == "-":
            self.i += 1
        while self.i < self.n and (self.s[self.i].isdigit() or self.s[self.i] == "."):
            self.i += 1
        text = self.s[start : self.i]
        if text in ("-", ".", "-."):
            raise EdnError(f"bad number {text!r}")
        if "." in text:
            return float(text)
        return int(text)

    def _symbol(self):
        start = self.i
        while self.i < self.n and self.s[self.i] not in " \t\r\n,{}[]()\"":
            self.i += 1
        text = self.s[start : self.i]
        if text == "nil":
            return None
        if text == "true":
            return True
        if text == "false":
            return False
        return text


def parse_edn(text: str):
    return _Edn(text).parse()


def _is_type(value, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    return False


def schema_errors(instance, schema: dict, path: str = "$") -> list[str]:
    errors: list[str] = []
    if "const" in schema and instance != schema["const"]:
        errors.append(f"schema: {path} must be {schema['const']!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"schema: {path} must be one of {schema['enum']}")
    types = schema.get("type")
    if isinstance(types, str):
        types = [types]
    if types and not any(_is_type(instance, item) for item in types):
        errors.append(f"schema: {path} has the wrong type")
        return errors
    if "pattern" in schema and isinstance(instance, str):
        if re.fullmatch(schema["pattern"], instance) is None:
            errors.append(f"schema: {path} does not match {schema['pattern']}")
    if "minLength" in schema and isinstance(instance, str) and len(instance) < schema["minLength"]:
        errors.append(f"schema: {path} is empty")
    if (
        "minimum" in schema
        and isinstance(instance, (int, float))
        and not isinstance(instance, bool)
        and instance < schema["minimum"]
    ):
        errors.append(f"schema: {path} is below {schema['minimum']}")
    if "properties" in schema:
        if not isinstance(instance, dict):
            return errors
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"schema: {path}.{key} is required")
        if schema.get("additionalProperties") is False:
            for key in instance:
                if key not in props:
                    if key in ("percentage", "combined_percentage"):
                        errors.append(
                            f"schema: {path}.{key} must not be stored; "
                            "display percent on read and keep unknown as null"
                        )
                    else:
                        errors.append(f"schema: {path}.{key} is not in the checklist schema")
        for key, sub in props.items():
            if key in instance:
                errors.extend(schema_errors(instance[key], sub, f"{path}.{key}"))
    if "items" in schema and isinstance(instance, list):
        for index, item in enumerate(instance):
            errors.extend(schema_errors(item, schema["items"], f"{path}[{index}]"))
    return errors


def _segments(command: str) -> list[str]:
    return [part for part in re.split(r"\s*(?:&&|\|\||;)\s*", command) if part.strip()]


def _positionals(command: str, program: str, takes_value: set[str]) -> list[str] | None:
    found: list[str] = []
    saw = False
    for segment in _segments(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            return None
        if program not in tokens:
            continue
        saw = True
        index = tokens.index(program) + 1
        while index < len(tokens):
            token = tokens[index]
            if token.startswith("-"):
                name, _, _value = token.partition("=")
                if "=" not in token and name in takes_value:
                    index += 2
                    continue
                index += 1
                continue
            found.append(token)
            index += 1
    if not saw:
        return []
    return found


def _cd_targets(command: str) -> list[str]:
    targets = []
    for match in CD_RE.finditer(command):
        targets.append(next(group for group in match.groups() if group is not None))
    return targets


def _absolute_cd(command: str) -> str | None:
    for target in _cd_targets(command):
        path = target.strip()
        if path.startswith("/") or path.startswith("~") or path.startswith("$"):
            return path
        if ".." in Path(path).parts:
            return path
    return None


def _has_test_path(positionals: list[str]) -> bool:
    for token in positionals:
        if "/" in token or token.endswith(".py"):
            return True
    return False


def _cov_values(command: str) -> list[str]:
    values = []
    for segment in _segments(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            return ["<unparsed>"]
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token.startswith("--cov="):
                values.append(token.split("=", 1)[1].strip("\"'"))
            elif token == "--cov" and index + 1 < len(tokens):
                values.append(tokens[index + 1].strip("\"'"))
                index += 1
            index += 1
    return values


def command_problems(checklist: dict) -> list[str]:
    reasons: list[str] = []
    commands = checklist["commands"]
    coverage = commands["coverage"]
    mutator = commands["mutator"]
    mutator_test = commands["mutator_test"]
    crapper = commands["crapper"]
    dryer = commands["dryer"]

    for label, command in (
        ("coverage", coverage),
        ("crapper", crapper),
        ("mutator", mutator),
        ("mutator_test", mutator_test),
    ):
        if "--no-coverage" in command:
            reasons.append(f"command: {label} passes --no-coverage, which cannot close a leaf")

    if re.search(r"(?:^|\s)--scan(?:\s|$)", mutator):
        reasons.append("command: mutator --scan is not a score")

    for label, command in (("mutator", mutator), ("mutator_test", mutator_test), ("coverage", coverage)):
        absolute = _absolute_cd(command)
        if absolute:
            reasons.append(
                f"command: {label} uses absolute or parent cd {absolute!r}; "
                "commands must use a relative cd from the repository root"
            )

    if not re.search(r"(?:^|\s)--coverage-command(?:\s|=|$)", mutator):
        reasons.append("command: mutator is missing a scoped --coverage-command")
    if not re.search(r"(?:^|\s)--test-command(?:\s|=|$)", mutator):
        reasons.append("command: mutator is missing a scoped --test-command")
    if coverage not in mutator:
        reasons.append("command: mutator --coverage-command must copy commands.coverage verbatim")
    if mutator_test not in mutator:
        reasons.append("command: mutator --test-command must copy commands.mutator_test verbatim")

    if "--use-existing-coverage" not in crapper and not re.search(
        r"(?:^|\s)--coverage-command(?:\s|=|$)", crapper
    ):
        reasons.append(
            "command: crapper must take a scoped --coverage-command or --use-existing-coverage"
        )
    if "--coverage-command" in crapper and coverage not in crapper:
        reasons.append("command: crapper --coverage-command must copy commands.coverage verbatim")

    thresholds = [float(value) for value in THRESHOLD_RE.findall(dryer)]
    if thresholds != [0.8]:
        reasons.append(
            "command: dryer must be run with --threshold 0.8 "
            "(the tool default 0.82 hides pairs at 0.80-0.819)"
        )

    reasons.extend(_scoped_runner_problems("coverage", coverage, require_report=True))
    reasons.extend(_scoped_runner_problems("mutator_test", mutator_test, require_report=False))
    return reasons


def _scoped_runner_problems(label: str, command: str, *, require_report: bool) -> list[str]:
    reasons: list[str] = []
    if "pytest" in command:
        positionals = _positionals(command, "pytest", PYTEST_TAKES_VALUE)
        if positionals is None:
            reasons.append(f"command: {label} could not be parsed")
            return reasons
        if not _has_test_path(positionals):
            reasons.append(f"command: {label} runs pytest with no test path")
        if require_report:
            covs = _cov_values(command)
            if not covs:
                reasons.append(f"command: {label} is missing dotted --cov=src.x.y")
            for cov in covs:
                if "/" in cov or cov.endswith(".py") or "." not in cov:
                    reasons.append(
                        f"command: {label} uses --cov {cov!r}; use dotted --cov=src.x.y "
                        "(a path collects nothing)"
                    )
            if "target/coverage/python/" not in command or "--cov-report" not in command:
                reasons.append(
                    "command: coverage must write LCOV under target/coverage/python/<name>/lcov.info"
                )
        return reasons
    reasons.append(f"command: {label} is not a scoped pytest command")
    return reasons


def _norm(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def _same_file(left: str, right: str) -> bool:
    left, right = _norm(left), _norm(right)
    return left == right or left.endswith("/" + right) or right.endswith("/" + left)


def _overlaps(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    return start_a <= end_b and start_b <= end_a


def _read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _lcov_sources(text: str) -> list[str]:
    return [line[3:].strip().replace("\\", "/") for line in text.splitlines() if line.startswith("SF:")]


def _num_eq(left, right) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) <= 1e-6
    return left == right


def _pair_sort_key(pair: dict):
    return (
        pair["other_file"],
        pair["other_start_line"],
        pair["other_end_line"],
        round(float(pair["score"]), 6),
        pair.get("other_namespace"),
        pair.get("other_name"),
    )


def _unknown_crapper() -> dict:
    return {"status": "unknown", "crap": None, "complexity": None, "coverage": None}


def _unknown_mutator() -> dict:
    return {"status": "unknown", "killed": None, "survived": None, "uncovered": None}


def _null_when_unknown(block: dict, fields: list[str], label: str, reasons: list[str]) -> None:
    if block.get("status") != "unknown":
        return
    for field in fields:
        if block.get(field) is not None:
            reasons.append(
                f"unknown-as-zero: {label}.{field} must be null while status is unknown, never 0"
            )


def _load_edn(path: Path, label: str, reasons: list[str]):
    text = _read_text(path)
    if text is None or not text.strip():
        reasons.append(f"{label}: output is missing or empty; measurement is unknown, not 0%")
        return None
    try:
        return parse_edn(text)
    except EdnError as exc:
        reasons.append(f"{label}: edn did not parse ({exc})")
        return None


def _find_crapper(data, namespace: str, name: str):
    if not isinstance(data, dict):
        return None
    entries = data.get("entries")
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("namespace") == namespace and entry.get("name") == name:
            return entry
    return None


def _find_form(data, namespace: str, name: str, file: str, start: int, end: int, reasons: list[str]):
    if not isinstance(data, dict):
        reasons.append("mutator: edn is not a map")
        return None
    edn_ns = data.get("namespace")
    if edn_ns is not None and edn_ns != namespace:
        reasons.append(
            f"mutator: namespace {edn_ns!r} does not match the function namespace {namespace!r}"
        )
        return None
    forms = data.get("forms")
    if not isinstance(forms, list):
        reasons.append("mutator: edn has no forms vector; measurement is unknown, not 0 survivors")
        return None
    matches = []
    for form in forms:
        if not isinstance(form, dict):
            continue
        form_id = str(form.get("id", ""))
        if form_id.startswith("defn-/"):
            form_name = form_id[len("defn-/") :]
        elif form_id.startswith("defn/"):
            form_name = form_id[len("defn/") :]
        else:
            form_name = form_id
        form_file = str(form.get("file", ""))
        if form_name == name and _same_file(form_file, file):
            matches.append(form)
    exact = [
        form
        for form in matches
        if form.get("line") == start and form.get("end-line") == end
    ]
    if len(exact) == 1:
        return exact[0]
    if matches and not exact:
        reasons.append("mutator: function line range does not match the mutator form")
        return None
    reasons.append("mutator: function is absent from mutator edn; missing output is unknown, not 0 survivors")
    return None


def _dryer_pairs(data, file: str, start: int, end: int, reasons: list[str]) -> list[dict] | None:
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        reasons.append("dryer: edn has no candidates vector")
        return None
    pairs = []
    for candidate in data["candidates"]:
        if not isinstance(candidate, dict):
            continue
        score = candidate.get("score")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            reasons.append("dryer: a candidate has no numeric score")
            return None
        if float(score) < 0.8:
            reasons.append(
                "dryer: edn contains a score below 0.8, so it was not produced with --threshold 0.8"
            )
            return None
        left = candidate.get("left") if isinstance(candidate.get("left"), dict) else {}
        right = candidate.get("right") if isinstance(candidate.get("right"), dict) else {}
        hits = []
        for side in (left, right):
            side_file = str(side.get("file", ""))
            side_start = side.get("start-line")
            side_end = side.get("end-line")
            if (
                isinstance(side_start, int)
                and isinstance(side_end, int)
                and _same_file(side_file, file)
                and _overlaps(start, end, side_start, side_end)
            ):
                hits.append(side)
        if not hits:
            continue
        others = [left, right] if len(hits) == 2 else [right if hits[0] is left else left]
        for other in others:
            other_start = other.get("start-line")
            other_end = other.get("end-line")
            other_file = other.get("file")
            if not isinstance(other_start, int) or not isinstance(other_end, int) or not other_file:
                reasons.append("dryer: a pair involving the function has no other file and lines")
                return None
            pairs.append(
                {
                    "other_file": _norm(str(other_file)),
                    "other_start_line": other_start,
                    "other_end_line": other_end,
                    "score": float(score),
                    "other_namespace": None,
                    "other_name": None,
                }
            )
    return pairs


def _coverage_is_honest(checklist: dict, lcov_path: Path, reasons: list[str]) -> bool:
    exit_code = checklist["coverage"]["exit_code"]
    recorded = checklist["coverage"]["lcov"]
    coverage_cmd = checklist["commands"]["coverage"]
    honest = True
    if exit_code != 0:
        reasons.append(
            f"coverage: exit status is {exit_code}; a failed run is unknown, not 0%"
        )
        honest = False
    if PY_LCOV_RE.fullmatch(recorded) is None:
        reasons.append(
            "coverage: lcov path must be target/coverage/python/<name>/lcov.info"
        )
        honest = False
    text = _read_text(lcov_path)
    if text is None or not text.strip():
        reasons.append("coverage: LCOV is missing or empty; measurement is unknown, not 0%")
        return False
    sources = _lcov_sources(text)
    function_file = checklist["function"]["file"]
    if not any(_same_file(function_file, source) for source in sources):
        reasons.append(
            "coverage: LCOV has no SF for the target file; measurement is unknown, not 0%"
        )
        honest = False
    return honest


def _metrics_match(after: dict, measured: dict, reasons: list[str]) -> None:
    for field in ("crap", "complexity", "coverage"):
        if not _num_eq(after["crapper"].get(field), measured["crapper"].get(field)):
            reasons.append(
                f"record: after.crapper.{field} does not match the crapper edn at this SHA"
            )
    if after["crapper"].get("status") != measured["crapper"].get("status"):
        reasons.append("record: after.crapper.status does not match the measurement")
    for field in ("killed", "survived", "uncovered"):
        if after["mutator"].get(field) != measured["mutator"].get(field):
            reasons.append(
                f"record: after.mutator.{field} does not match the mutator edn at this SHA"
            )
    if after["mutator"].get("status") != measured["mutator"].get("status"):
        reasons.append("record: after.mutator.status does not match the measurement")
    recorded = sorted(after["dryer_pairs_ge_0_8"], key=_pair_sort_key)
    found = sorted(measured["dryer_pairs_ge_0_8"], key=_pair_sort_key)
    if [_pair_sort_key(item) for item in recorded] != [_pair_sort_key(item) for item in found]:
        reasons.append("record: after.dryer_pairs_ge_0_8 does not match the dryer edn")


def _reject_untrusted_coverage(after: dict, reasons: list[str]) -> None:
    """Failed or missing coverage is not a measurement and is not numeric zero."""
    crapper = after["crapper"]
    mutator = after["mutator"]
    if crapper.get("coverage") == 0 or crapper.get("crap") == 0:
        reasons.append("unknown-as-zero: do not record failed or missing coverage as 0")
    if crapper.get("status") == "measured":
        reasons.append("record: after.crapper.status is measured but coverage is not a measurement")
    counts = (mutator.get("killed"), mutator.get("survived"), mutator.get("uncovered"))
    if mutator.get("status") == "measured" and counts == (0, 0, 0):
        reasons.append("unknown-as-zero: do not record a missing mutator result as 0")
    elif mutator.get("status") == "measured":
        reasons.append("record: after.mutator.status is measured but coverage is not a measurement")


def _flag_unknown_zeros(after: dict, *, crapper_known: bool, mutator_known: bool, reasons: list[str]) -> None:
    crapper = after["crapper"]
    mutator = after["mutator"]
    if not crapper_known and (crapper.get("crap") == 0 or crapper.get("coverage") == 0):
        reasons.append("unknown-as-zero: do not record a missing crapper score as 0")
    if not mutator_known and (
        mutator.get("survived") == 0 or mutator.get("killed") == 0 or mutator.get("uncovered") == 0
    ):
        reasons.append("unknown-as-zero: do not record a missing mutator result as 0")


def _close_result(checklist: dict, reasons: list[str]) -> dict:
    if reasons and checklist["state"] == "done":
        reasons.append("state: agent-written state done is ignored because the bars are unmet")
    reasons = _unique(reasons)
    return {"ok": not reasons, "reasons": reasons}


def validate(
    checklist: dict,
    sha: str,
    root: Path,
    *,
    verify_git: bool = False,
    git_head: str | None = None,
    sha_is_ancestor: bool | None = None,
    function_changed_after_sha: bool | None = None,
) -> dict:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    reasons = schema_errors(checklist, schema)
    if reasons:
        return {"ok": False, "reasons": reasons}

    if not SHA_RE.fullmatch(sha):
        reasons.append("sha: --sha must be the 40-character lowercase git SHA")
    elif checklist["sha"] != sha:
        reasons.append("sha: checklist sha does not match --sha")

    if verify_git:
        if git_head is None or not SHA_RE.fullmatch(git_head):
            reasons.append("sha: git HEAD is unavailable, so the stated SHA is unverified")
        elif sha_is_ancestor is not True:
            reasons.append("sha: stated SHA is not an ancestor of HEAD in this worktree")
        elif function_changed_after_sha is None:
            reasons.append("sha: cannot confirm the function file is unchanged since the stated SHA")
        elif function_changed_after_sha:
            reasons.append("sha: the function file changed after the stated SHA")

    function = checklist["function"]
    if function["start_line"] > function["end_line"]:
        reasons.append("schema: function start_line is after end_line")
    file_path = function["file"]
    if file_path.startswith("/") or ".." in Path(file_path).parts:
        reasons.append("schema: function.file must be a repo-relative path")
    if not str(file_path).endswith(".py"):
        reasons.append("schema: function.file must be a Python source path")

    reasons.extend(command_problems(checklist))
    _null_when_unknown(
        checklist["after"]["crapper"],
        ["crap", "complexity", "coverage"],
        "after.crapper",
        reasons,
    )
    _null_when_unknown(
        checklist["after"]["mutator"],
        ["killed", "survived", "uncovered"],
        "after.mutator",
        reasons,
    )

    lcov_path = _resolve(root, checklist["coverage"]["lcov"])
    crapper_path = _resolve(root, checklist["outputs"]["crapper"])
    dryer_path = _resolve(root, checklist["outputs"]["dryer"])
    mutator_path = _resolve(root, checklist["outputs"]["mutator"])

    command_bad = any(item.startswith("command:") for item in reasons)
    coverage_ok = _coverage_is_honest(checklist, lcov_path, reasons)
    if command_bad or not coverage_ok:
        if not coverage_ok:
            _reject_untrusted_coverage(checklist["after"], reasons)
        return _close_result(checklist, reasons)

    crapper_data = _load_edn(crapper_path, "crapper", reasons)
    dryer_data = _load_edn(dryer_path, "dryer", reasons)
    mutator_data = _load_edn(mutator_path, "mutator", reasons)
    if crapper_data is None or dryer_data is None or mutator_data is None:
        _flag_unknown_zeros(
            checklist["after"],
            crapper_known=crapper_data is not None,
            mutator_known=mutator_data is not None,
            reasons=reasons,
        )
        return _close_result(checklist, reasons)

    entry = _find_crapper(crapper_data, function["namespace"], function["name"])
    form = _find_form(
        mutator_data,
        function["namespace"],
        function["name"],
        file_path,
        function["start_line"],
        function["end_line"],
        reasons,
    )
    pairs = _dryer_pairs(
        dryer_data,
        file_path,
        function["start_line"],
        function["end_line"],
        reasons,
    )

    measured_crapper = _unknown_crapper()
    if entry is None:
        reasons.append(
            "crapper: function is absent from crap.edn; missing output is unknown, not 0%"
        )
    else:
        crap = entry.get("crap")
        complexity = entry.get("complexity")
        coverage_value = entry.get("coverage")
        if (
            not isinstance(crap, (int, float))
            or isinstance(crap, bool)
            or not isinstance(complexity, (int, float))
            or isinstance(complexity, bool)
            or not isinstance(coverage_value, (int, float))
            or isinstance(coverage_value, bool)
        ):
            reasons.append(
                "crapper: crap, complexity, or coverage is null; --no-coverage and missing "
                "coverage stay unknown, never 0"
            )
        else:
            measured_crapper = {
                "status": "measured",
                "crap": crap,
                "complexity": complexity,
                "coverage": coverage_value,
            }

    measured_mutator = _unknown_mutator()
    if form is not None:
        killed = form.get("killed")
        survived = form.get("survived")
        uncovered = form.get("uncovered")
        if (
            not all(isinstance(value, int) and not isinstance(value, bool) for value in (killed, survived, uncovered))
        ):
            reasons.append("mutator: killed, survived, or uncovered is missing; unknown stays null, never 0")
        else:
            measured_mutator = {
                "status": "measured",
                "killed": killed,
                "survived": survived,
                "uncovered": uncovered,
            }

    if checklist["mutator_exit_code"] != 0:
        reasons.append(
            f"mutator: exit status is {checklist['mutator_exit_code']}; "
            "only exit 0 closes a leaf (exit 2 is a failed baseline, not a pass)"
        )

    crapper_known = measured_crapper["status"] == "measured"
    mutator_known = measured_mutator["status"] == "measured"
    if not crapper_known or not mutator_known or pairs is None:
        _flag_unknown_zeros(
            checklist["after"],
            crapper_known=crapper_known,
            mutator_known=mutator_known,
            reasons=reasons,
        )
    if crapper_known and mutator_known and pairs is not None:
        if float(measured_crapper["crap"]) >= 10:
            reasons.append("bars: CRAP is not < 10")
        if pairs:
            reasons.append("bars: a Dryer pair >= 0.8 includes the function")
        if measured_mutator["survived"] != 0:
            reasons.append("bars: Mutator survivors is not 0")
    measured = {
        "crapper": measured_crapper if crapper_known else _unknown_crapper(),
        "mutator": measured_mutator if mutator_known else _unknown_mutator(),
        "dryer_pairs_ge_0_8": pairs if pairs is not None else [],
    }
    if pairs is None:
        checklist_pairs = checklist["after"]["dryer_pairs_ge_0_8"]
        measured_for_match = dict(measured)
        measured_for_match["dryer_pairs_ge_0_8"] = checklist_pairs
        _metrics_match(checklist["after"], measured_for_match, reasons)
    else:
        _metrics_match(checklist["after"], measured, reasons)
    return _close_result(checklist, reasons)


def _resolve(root: Path, recorded: str) -> Path:
    path = Path(recorded)
    if path.is_absolute():
        return path
    return root / path


def _unique(reasons: list[str]) -> list[str]:
    seen = []
    for reason in reasons:
        if reason not in seen:
            seen.append(reason)
    return seen


def git_facts(start: Path, sha: str, function_file: str) -> tuple[str | None, bool | None, bool | None]:
    """Return HEAD, whether sha is an ancestor of HEAD, and whether the file differs."""
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=start,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, None, None
    if head == sha:
        return head, True, False
    ancestor = subprocess.call(
        ["git", "merge-base", "--is-ancestor", sha, "HEAD"],
        cwd=start,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ancestor != 0:
        return head, False, None
    diff = subprocess.run(
        ["git", "diff", "--name-only", sha, "HEAD", "--", function_file],
        cwd=start,
        check=False,
        capture_output=True,
        text=True,
    )
    if diff.returncode != 0:
        return head, True, None
    return head, True, bool(diff.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Exit 0 only when one function leaf meets CRAP < 10, no Dryer pair "
            ">= 0.8, and 0 Mutator survivors at the stated SHA. Not a release gate."
        )
    )
    parser.add_argument("--checklist", required=True, help="Path to the leaf checklist JSON")
    parser.add_argument("--sha", required=True, help="40-character lowercase git SHA the tools measured")
    args = parser.parse_args(argv)

    checklist_path = Path(args.checklist)
    try:
        checklist = json.loads(checklist_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        json.dump({"ok": False, "reasons": [f"schema: checklist JSON could not be read ({exc})"]}, sys.stdout)
        sys.stdout.write("\n")
        return 1
    if not isinstance(checklist, dict):
        json.dump({"ok": False, "reasons": ["schema: checklist JSON must be an object"]}, sys.stdout)
        sys.stdout.write("\n")
        return 1

    root = checklist_path.parent
    function_file = ""
    function = checklist.get("function")
    if isinstance(function, dict) and isinstance(function.get("file"), str):
        function_file = function["file"]
    head, ancestor, changed = git_facts(root, args.sha, function_file)
    result = validate(
        checklist,
        args.sha,
        root,
        verify_git=True,
        git_head=head,
        sha_is_ancestor=ancestor,
        function_changed_after_sha=changed,
    )
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
