"""Tiny JSON Schema subset for model_step structured output (DES-0014).

Supports ``type``, ``required``, ``properties``, ``items``, and ``enum``.
No network and no third-party validator in ``src/``.
"""

from __future__ import annotations

from typing import Any


def matches_schema(value: Any, schema: dict[str, Any] | None) -> bool:
    if not schema:
        return True
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            return False
        required = schema.get("required") or []
        for key in required:
            if key not in value:
                return False
        properties = schema.get("properties") or {}
        for key, sub in properties.items():
            if key in value and isinstance(sub, dict) and not matches_schema(value[key], sub):
                return False
        return True
    if expected == "array":
        if not isinstance(value, list):
            return False
        items = schema.get("items")
        if isinstance(items, dict):
            return all(matches_schema(item, items) for item in value)
        return True
    if expected == "string":
        if not isinstance(value, str):
            return False
    elif expected == "boolean":
        if not isinstance(value, bool):
            return False
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return False
    elif expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
    elif expected == "null":
        if value is not None:
            return False
    enum_values = schema.get("enum")
    if enum_values is not None and value not in enum_values:
        return False
    return True
