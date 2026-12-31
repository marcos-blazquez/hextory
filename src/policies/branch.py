"""Closed branch expression language and branch station (DES-0014-H/I).

Keyword ops only (Q-BRN-1). No eval, no calls, no dotted paths.
Missing var: ``exists`` is false; any other predicate is error (Q-BRN-3).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from src.domain.statuses import RoutingDecision, TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.ports.variable_resolver import VARS_PAYLOAD_KEY, is_identifier, render_value

MAX_EXPR_CHARS = 512
MAX_TOKENS = 64
BRANCH_OUTCOME_KEY = "_branch_outcome"

_TOKEN_RE = re.compile(
    r"""
    \s+
  | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
  | (?P<number>-?\d+(?:\.\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>[\[\]\(\),])
  | (?P<bad>.)
    """,
    re.VERBOSE,
)

_KEYWORDS = frozenset(
    {"and", "or", "not", "eq", "ne", "lt", "lte", "gt", "gte", "in", "exists"}
)
_COMPARE_OPS = frozenset({"eq", "ne", "lt", "lte", "gt", "gte"})
_NUMERIC_OPS = frozenset({"lt", "lte", "gt", "gte"})


class BranchParseError(ValueError):
    """Expression is outside the closed language."""


class BranchEvalError(ValueError):
    """Evaluation failed closed (missing var, type error)."""


class BranchConfigError(ValueError):
    """Station config is incomplete (missing default, bad expr)."""


@dataclass(frozen=True)
class Token:
    kind: str
    value: str


@dataclass(frozen=True)
class ExistsNode:
    name: str


@dataclass(frozen=True)
class CompareNode:
    name: str
    op: str
    value: Any
    value_is_ident: bool


@dataclass(frozen=True)
class InNode:
    name: str
    values: tuple[Any, ...]
    ident_flags: tuple[bool, ...]


@dataclass(frozen=True)
class NotNode:
    inner: Any


@dataclass(frozen=True)
class BoolNode:
    op: str
    left: Any
    right: Any


def tokenize(expr: str) -> list[Token]:
    if len(expr) > MAX_EXPR_CHARS:
        raise BranchParseError("expression exceeds length cap")
    tokens: list[Token] = []
    for match in _TOKEN_RE.finditer(expr):
        if match.group(0).isspace():
            continue
        if match.group("bad") is not None:
            raise BranchParseError(f"unexpected character {match.group('bad')!r}")
        if match.group("string") is not None:
            tokens.append(Token("string", match.group("string")))
        elif match.group("number") is not None:
            tokens.append(Token("number", match.group("number")))
        elif match.group("ident") is not None:
            tokens.append(Token("ident", match.group("ident")))
        elif match.group("punct") is not None:
            tokens.append(Token("punct", match.group("punct")))
        if len(tokens) > MAX_TOKENS:
            raise BranchParseError("expression exceeds token cap")
    return tokens


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0

    def peek(self) -> Optional[Token]:
        if self.i >= len(self.tokens):
            return None
        return self.tokens[self.i]

    def eat(self, kind: Optional[str] = None, value: Optional[str] = None) -> Token:
        tok = self.peek()
        if tok is None:
            raise BranchParseError("unexpected end of expression")
        if kind is not None and tok.kind != kind:
            raise BranchParseError(f"expected {kind}, got {tok.value}")
        if value is not None and tok.value != value:
            raise BranchParseError(f"expected {value}, got {tok.value}")
        self.i += 1
        return tok

    def parse(self) -> Any:
        node = self.parse_or()
        if self.peek() is not None:
            raise BranchParseError(f"unexpected token {self.peek().value}")
        return node

    def parse_or(self) -> Any:
        node = self.parse_and()
        while self.peek() is not None and self.peek().value == "or":
            self.eat("ident", "or")
            node = BoolNode("or", node, self.parse_and())
        return node

    def parse_and(self) -> Any:
        node = self.parse_not()
        while self.peek() is not None and self.peek().value == "and":
            self.eat("ident", "and")
            node = BoolNode("and", node, self.parse_not())
        return node

    def parse_not(self) -> Any:
        if self.peek() is not None and self.peek().value == "not":
            self.eat("ident", "not")
            return NotNode(self.parse_not())
        return self.parse_pred()

    def parse_pred(self) -> Any:
        tok = self.peek()
        if tok is None:
            raise BranchParseError("expected predicate")
        if tok.kind == "punct" and tok.value == "(":
            self.eat("punct", "(")
            node = self.parse_or()
            self.eat("punct", ")")
            return node
        if tok.kind == "ident" and tok.value == "exists":
            self.eat("ident", "exists")
            name = self.eat("ident").value
            if name in _KEYWORDS:
                raise BranchParseError("exists requires an identifier")
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.value == "(":
                raise BranchParseError("calls are not allowed")
            return ExistsNode(name)
        if tok.kind != "ident":
            raise BranchParseError(f"expected identifier, got {tok.value}")
        name = self.eat("ident").value
        if name in _KEYWORDS:
            raise BranchParseError(f"unexpected keyword {name}")
        nxt = self.peek()
        if nxt is not None and nxt.kind == "punct" and nxt.value == "(":
            raise BranchParseError("calls are not allowed")
        if nxt is not None and nxt.kind == "ident" and nxt.value == "in":
            self.eat("ident", "in")
            return self.parse_in_list(name)
        if nxt is None or nxt.kind != "ident" or nxt.value not in _COMPARE_OPS:
            raise BranchParseError("expected compare operator")
        op = self.eat("ident").value
        value, is_ident = self.parse_value()
        return CompareNode(name, op, value, is_ident)

    def parse_in_list(self, name: str) -> InNode:
        self.eat("punct", "[")
        values: list[Any] = []
        flags: list[bool] = []
        if self.peek() is not None and self.peek().value != "]":
            value, is_ident = self.parse_value()
            values.append(value)
            flags.append(is_ident)
            while self.peek() is not None and self.peek().value == ",":
                self.eat("punct", ",")
                value, is_ident = self.parse_value()
                values.append(value)
                flags.append(is_ident)
        self.eat("punct", "]")
        return InNode(name, tuple(values), tuple(flags))

    def parse_value(self) -> tuple[Any, bool]:
        tok = self.peek()
        if tok is None:
            raise BranchParseError("expected value")
        if tok.kind == "string":
            self.eat("string")
            return json.loads(tok.value.replace("'", '"') if tok.value.startswith("'") else tok.value), False
        if tok.kind == "number":
            self.eat("number")
            raw = tok.value
            return (float(raw) if "." in raw else int(raw)), False
        if tok.kind == "ident":
            if tok.value in {"true", "false", "null"}:
                self.eat("ident")
                return {"true": True, "false": False, "null": None}[tok.value], False
            if tok.value in _KEYWORDS:
                raise BranchParseError(f"unexpected keyword {tok.value}")
            self.eat("ident")
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.value == "(":
                raise BranchParseError("calls are not allowed")
            return tok.value, True
        raise BranchParseError(f"expected value, got {tok.value}")


def parse_branch_expr(expr: str) -> Any:
    if not isinstance(expr, str) or not expr.strip():
        raise BranchParseError("empty expression")
    if "." in expr:
        raise BranchParseError("dotted paths are not allowed")
    if "eval" in expr.split() or expr.strip().startswith("eval"):
        # Still parse; bare `eval` as a predicate fails closed below.
        pass
    tokens = tokenize(expr)
    if any(tok.kind == "ident" and tok.value == "eval" for tok in tokens):
        # `eval` may appear as a var name, but `eval status` is not a predicate.
        # Reject the builtin spelling when used as a leading call-like token.
        if tokens and tokens[0].value == "eval":
            raise BranchParseError("eval is not allowed")
    return _Parser(tokens).parse()


def _lookup(vars_map: Mapping[str, Any], name: str) -> Any:
    if name not in vars_map:
        raise BranchEvalError(f"missing var {name}")
    return vars_map[name]


def _as_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or value is None:
        raise BranchEvalError(f"var {name} is not numeric")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError as exc:
            raise BranchEvalError(f"var {name} is not numeric") from exc
    raise BranchEvalError(f"var {name} is not numeric")


def _resolve_value(value: Any, is_ident: bool, vars_map: Mapping[str, Any]) -> Any:
    if is_ident:
        return _lookup(vars_map, str(value))
    return value


def evaluate_expr(node: Any, vars_map: Mapping[str, Any]) -> bool:
    if isinstance(node, ExistsNode):
        return node.name in vars_map
    if isinstance(node, NotNode):
        return not evaluate_expr(node.inner, vars_map)
    if isinstance(node, BoolNode):
        left = evaluate_expr(node.left, vars_map)
        if node.op == "and":
            return left and evaluate_expr(node.right, vars_map)
        return left or evaluate_expr(node.right, vars_map)
    if isinstance(node, CompareNode):
        left = _lookup(vars_map, node.name)
        right = _resolve_value(node.value, node.value_is_ident, vars_map)
        if node.op in _NUMERIC_OPS:
            lv = _as_number(left, node.name)
            rv = _as_number(right, node.name if node.value_is_ident else "literal")
            if node.op == "lt":
                return lv < rv
            if node.op == "lte":
                return lv <= rv
            if node.op == "gt":
                return lv > rv
            return lv >= rv
        left_c = render_value(left)
        right_c = render_value(right)
        if node.op == "eq":
            return left_c == right_c
        return left_c != right_c
    if isinstance(node, InNode):
        left = render_value(_lookup(vars_map, node.name))
        options = [
            render_value(_resolve_value(value, flag, vars_map))
            for value, flag in zip(node.values, node.ident_flags)
        ]
        return left in options
    raise BranchEvalError("unknown expression node")


def pick_outcome(
    branches: Sequence[Mapping[str, Any]],
    default_outcome: str,
    vars_map: Mapping[str, Any],
) -> str:
    if not default_outcome:
        raise BranchConfigError("default_outcome is required")
    parsed: list[tuple[str, Any]] = []
    for branch in branches:
        outcome_id = str(branch.get("outcome_id") or "")
        expr = str(branch.get("expr") or "")
        if not outcome_id or not expr:
            raise BranchConfigError("each branch needs outcome_id and expr")
        try:
            parsed.append((outcome_id, parse_branch_expr(expr)))
        except BranchParseError as err:
            raise BranchConfigError(str(err)) from err
    for outcome_id, tree in parsed:
        if evaluate_expr(tree, vars_map):
            return outcome_id
    return default_outcome


def run_branch(
    traveler: DigitalTraveler,
    *,
    station_id: str,
    branches: Sequence[Mapping[str, Any]],
    default_outcome: str,
) -> DigitalTraveler:
    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.ENTER,
        notes=f"branch station={station_id} enter",
    )
    raw_vars = traveler.payload.get(VARS_PAYLOAD_KEY) or {}
    vars_map = dict(raw_vars) if isinstance(raw_vars, dict) else {}
    try:
        outcome_id = pick_outcome(branches, default_outcome, vars_map)
    except (BranchConfigError, BranchParseError):
        raise
    except BranchEvalError as err:
        traveler.status = TravelerStatus.ESCALATED
        traveler.append_routing(
            node_id=station_id,
            decision=RoutingDecision.ESCALATE,
            notes=f"branch outcome=error {err}",
        )
        traveler.touch()
        return traveler
    current = dict(traveler.payload.get(BRANCH_OUTCOME_KEY) or {})
    current[station_id] = outcome_id
    traveler.payload = {**traveler.payload, BRANCH_OUTCOME_KEY: current}
    traveler.append_routing(
        node_id=station_id,
        decision=RoutingDecision.PASS,
        notes=f"branch outcome={outcome_id}",
    )
    traveler.touch()
    return traveler
