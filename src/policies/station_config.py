"""Validate and resolve per-node station config (DES-0012).

Unknown kind, unknown key, type error, enum miss, or int out of range fails
closed. Missing optional keys take catalog defaults.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from src.domain.station_kind import kind_by_id
from src.ports.variable_resolver import is_identifier


class StationConfigError(ValueError):
    """Fail-closed node config error. The node must not run."""


def validate_node_config(kind: str, config: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Apply catalog defaults and reject invalid node config.

    Returns a resolved config dict. Raises :class:`StationConfigError` on any
    unknown kind / key / type / bound / enum problem.
    """
    spec = kind_by_id(kind)
    if spec is None:
        raise StationConfigError(f"unknown station kind {kind!r}")
    raw = dict(config or {})
    fields = {field["key"]: field for field in spec["config_fields"]}
    unknown = sorted(set(raw) - set(fields))
    if unknown:
        raise StationConfigError(f"unknown config key(s) for {kind}: {unknown}")

    resolved: dict[str, Any] = {}
    for key, field in fields.items():
        if key in raw:
            value = raw[key]
        elif "default" in field:
            value = field["default"]
        elif field.get("required"):
            raise StationConfigError(f"missing required config key {kind}.{key}")
        else:
            continue
        resolved[key] = _coerce_and_check(kind, field, value)
        if field.get("required") and _is_empty(resolved[key]) and field["type"] == "string":
            raise StationConfigError(f"missing required config key {kind}.{key}")
    return resolved


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def _coerce_and_check(kind: str, field: Mapping[str, Any], value: Any) -> Any:
    key = field["key"]
    ftype = field["type"]
    loc = f"{kind}.{key}"
    if ftype == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise StationConfigError(f"{loc} must be int, got {type(value).__name__}")
        minimum = field.get("min")
        maximum = field.get("max")
        if minimum is not None and value < int(minimum):
            raise StationConfigError(f"{loc}={value} is below min {minimum}")
        if maximum is not None and value > int(maximum):
            raise StationConfigError(f"{loc}={value} is above max {maximum}")
        return int(value)
    if ftype == "bool":
        if not isinstance(value, bool):
            raise StationConfigError(f"{loc} must be bool, got {type(value).__name__}")
        return value
    if ftype == "string":
        if not isinstance(value, str):
            raise StationConfigError(f"{loc} must be string, got {type(value).__name__}")
        if field.get("secret_ref_allowed") and value and not is_identifier(value):
            raise StationConfigError(f"{loc} secret ref must be an identifier")
        return value
    if ftype == "enum":
        if not isinstance(value, str):
            raise StationConfigError(f"{loc} must be enum string, got {type(value).__name__}")
        allowed = list(field.get("enum_values") or [])
        if value not in allowed:
            raise StationConfigError(f"{loc}={value!r} is not in {allowed}")
        return value
    if ftype == "string_list":
        if not isinstance(value, (list, tuple)):
            raise StationConfigError(f"{loc} must be string_list, got {type(value).__name__}")
        items = []
        for item in value:
            if not isinstance(item, str):
                raise StationConfigError(f"{loc} items must be strings")
            if field.get("secret_ref_allowed") and item and not is_identifier(item):
                raise StationConfigError(f"{loc} secret ref {item!r} must be an identifier")
            items.append(item)
        return items
    raise StationConfigError(f"{loc} has unsupported type {ftype!r}")


def validate_workflow_node(kind: str, config: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Alias used by the graph runner before a node is invoked."""
    return validate_node_config(kind, config)
