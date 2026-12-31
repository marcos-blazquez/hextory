"""Declared run-input bind at create (DES-0014-J/K).

Unknown trigger keys are ignored (Q-RIN-1). Mapping is top-level names only
(Q-RIN-2). Missing required / type mismatch fails closed.
"""

from __future__ import annotations

from typing import Any, Literal, Optional, Sequence

from pydantic import BaseModel

from src.ports.variable_resolver import VARS_PAYLOAD_KEY, is_identifier

RunInputType = Literal["string", "number", "boolean", "json"]
RUN_INPUT_ERROR_KEY = "_run_input_error"

ERROR_MISSING_REQUIRED = "missing_required"
ERROR_TYPE_MISMATCH = "type_mismatch"
ERROR_INVALID_NAME = "invalid_name"
ERROR_INVALID_DEFAULT = "invalid_default"


class RunInputSpec(BaseModel):
    name: str
    type: RunInputType
    required: bool = False
    default: Any = None


class RunInputError(Exception):
    def __init__(self, code: str, fields: Sequence[str], message: str = "") -> None:
        self.code = code
        self.fields = list(fields)
        self.message = message or f"{code}: {', '.join(self.fields)}"
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "fields": list(self.fields), "message": self.message}


def _matches_type(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "number":
        return not isinstance(value, bool) and isinstance(value, (int, float))
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "json":
        return True
    return False


def bind_run_inputs(
    payload: dict[str, Any],
    specs: Sequence[RunInputSpec | dict[str, Any]],
) -> dict[str, Any]:
    """Seed declared inputs into ``payload["vars"]``. Unknown keys ignored."""
    if not specs:
        return payload
    out = dict(payload)
    raw_vars = out.get(VARS_PAYLOAD_KEY) or {}
    vars_map = dict(raw_vars) if isinstance(raw_vars, dict) else {}
    for raw_spec in specs:
        spec = raw_spec if isinstance(raw_spec, RunInputSpec) else RunInputSpec(**raw_spec)
        if not is_identifier(spec.name):
            raise RunInputError(ERROR_INVALID_NAME, [spec.name])
        if spec.default is not None and not _matches_type(spec.default, spec.type):
            raise RunInputError(ERROR_INVALID_DEFAULT, [spec.name])
        if spec.name in out and spec.name != VARS_PAYLOAD_KEY:
            value = out[spec.name]
        elif spec.name in vars_map:
            value = vars_map[spec.name]
        elif spec.default is not None:
            value = spec.default
        elif spec.required:
            raise RunInputError(ERROR_MISSING_REQUIRED, [spec.name])
        else:
            continue
        if not _matches_type(value, spec.type):
            raise RunInputError(ERROR_TYPE_MISMATCH, [spec.name])
        vars_map[spec.name] = value
    out[VARS_PAYLOAD_KEY] = vars_map
    return out
