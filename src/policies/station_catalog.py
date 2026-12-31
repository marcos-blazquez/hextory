"""DES-0012 station-kind catalog records frozen by DES-0014 §5.6 (Q-CAT-1)."""

from __future__ import annotations

from typing import Any

CATALOG_KEYS = ("id", "display_name", "description", "outcomes", "config")
CONFIG_FIELD_KEYS = (
    "key",
    "type",
    "default",
    "min",
    "max",
    "enum_values",
    "required",
    "help",
    "advanced",
)

STATION_CATALOG: list[dict[str, Any]] = [
    {
        "id": "model_step",
        "display_name": "Model step",
        "description": "Call ModelPort and write the completion into a flow variable.",
        "outcomes": [
            {"id": "success", "label": "Success"},
            {"id": "failure", "label": "Failure"},
            {"id": "error", "label": "Error"},
        ],
        "config": [
            {
                "key": "model_id",
                "type": "string",
                "required": True,
                "help": "Opaque model identifier interpreted by the wired ModelPort adapter.",
                "advanced": False,
            },
            {
                "key": "prompt_template",
                "type": "string",
                "required": False,
                "help": "DES-0008 {{var}} template. Required unless messages_template is set.",
                "advanced": False,
            },
            {
                "key": "output_key",
                "type": "string",
                "default": "model_output",
                "required": False,
                "help": "Payload and flow-var key that receives the completion.",
                "advanced": False,
            },
            {
                "key": "json_schema",
                "type": "json",
                "required": False,
                "help": "When set, the response must parse and validate.",
                "advanced": True,
            },
        ],
    },
    {
        "id": "agent_step",
        "display_name": "Agent step",
        "description": "Run a coding or task agent as an ExternalJobPort job.",
        "outcomes": [
            {"id": "success", "label": "Success"},
            {"id": "failure", "label": "Failure"},
            {"id": "error", "label": "Error"},
        ],
        "config": [
            {
                "key": "provider_kind",
                "type": "string",
                "required": True,
                "help": "Opaque ExternalJobPort kind.",
                "advanced": False,
            },
            {
                "key": "repo",
                "type": "string",
                "required": True,
                "help": "Repository template resolved before start.",
                "advanced": False,
            },
            {
                "key": "instructions_template",
                "type": "string",
                "required": True,
                "help": "DES-0008 {{var}} instructions.",
                "advanced": False,
            },
        ],
    },
    {
        "id": "branch",
        "display_name": "Branch",
        "description": "Evaluate a safe expression on flow vars and emit a named outcome.",
        "outcomes": [
            {"id": "error", "label": "Error"},
        ],
        "config": [
            {
                "key": "branches",
                "type": "json",
                "required": True,
                "help": "Ordered {outcome_id, label, expr} list.",
                "advanced": False,
            },
            {
                "key": "default_outcome",
                "type": "string",
                "required": True,
                "help": "Named outcome when no expression matches.",
                "advanced": False,
            },
        ],
    },
]


def validate_catalog_record(record: dict[str, Any]) -> None:
    for key in CATALOG_KEYS:
        if key not in record:
            raise ValueError(f"catalog record missing {key}")
    if not isinstance(record["outcomes"], list) or not record["outcomes"]:
        raise ValueError("catalog outcomes must be a non-empty list")
    for outcome in record["outcomes"]:
        if "id" not in outcome or "label" not in outcome:
            raise ValueError("outcome needs id and label")
    if not isinstance(record["config"], list) or not record["config"]:
        raise ValueError("catalog config must be a non-empty list")
    for field in record["config"]:
        if "key" not in field or "type" not in field:
            raise ValueError("config field needs key and type")
        extra = set(field) - set(CONFIG_FIELD_KEYS)
        if extra:
            raise ValueError(f"unknown config keys: {sorted(extra)}")
