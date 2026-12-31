"""TEST-SKC-01 — station-kind-0.1 schema + shared vectors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "docs" / "contracts"
SCHEMA_PATH = CONTRACTS / "station-kind-0.1.schema.json"
VECTORS_PATH = CONTRACTS / "station-kind-0.1.vectors.json"
DOC_PATH = CONTRACTS / "station-kind-0.1.md"

SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VECTORS_DOC = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
VECTORS = VECTORS_DOC["vectors"]
VALIDATOR = Draft202012Validator(SCHEMA)
SCHEMA_ID = "hextory.station_kind@0.1"


def test_skc_01_schema_is_valid_draft_2020_12_and_names_schema_id():
    """
    TEST-SKC-01 / AC-SKC-01 / DES-0012-A
    Given the published station-kind schema
    When it is checked as JSON Schema 2020-12
    Then the schema is valid and names hextory.station_kind@0.1
    """
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["title"] == SCHEMA_ID
    assert SCHEMA["$defs"]["schema_id"]["const"] == SCHEMA_ID


def test_skc_01_contract_markdown_cites_schema_and_vectors():
    text = DOC_PATH.read_text(encoding="utf-8")
    assert SCHEMA_ID in text
    assert "station-kind-0.1.schema.json" in text
    assert "station-kind-0.1.vectors.json" in text


@pytest.mark.parametrize("vector", VECTORS, ids=[v["id"] for v in VECTORS])
def test_skc_01_vectors_validate_against_schema(vector):
    """
    TEST-SKC-01 / AC-SKC-01
    Given station-kind-0.1.vectors.json
    When each document is validated
    Then schema_valid=true vectors pass and schema_valid=false vectors fail
    """
    doc = vector["document"]
    if vector["schema_valid"]:
        VALIDATOR.validate(doc)
    else:
        assert not VALIDATOR.is_valid(doc)
