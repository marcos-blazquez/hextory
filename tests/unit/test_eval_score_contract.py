"""Contract: eval-score-0.1 schema + shared vectors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from src.ports.eval import SCHEMA_ID

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "docs" / "contracts"
SCHEMA_PATH = CONTRACTS / "eval-score-0.1.schema.json"
VECTORS_PATH = CONTRACTS / "eval-score-0.1.vectors.json"
DOC_PATH = CONTRACTS / "eval-score-0.1.md"

SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VECTORS_DOC = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
VECTORS = VECTORS_DOC["vectors"]
VALIDATOR = Draft202012Validator(SCHEMA)


def test_eval_score_schema_is_valid_draft_2020_12_and_names_schema_id():
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["title"] == SCHEMA_ID
    assert SCHEMA["$defs"]["schema_id"]["const"] == SCHEMA_ID
    assert SCHEMA_ID == "hextory.eval_score@0.1"


def test_eval_score_contract_markdown_documents_artifact_ref_kind():
    text = DOC_PATH.read_text(encoding="utf-8")
    assert "hextory.eval_score@0.1" in text
    assert 'kind="eval_score"' in text or "kind=`eval_score`" in text or "`eval_score`" in text
    assert "eval-score-0.1.schema.json" in text
    assert "eval-score-0.1.vectors.json" in text


@pytest.mark.parametrize("vector", VECTORS, ids=[v["id"] for v in VECTORS])
def test_eval_score_vectors_validate_against_schema(vector):
    """
    Given a published eval-score vector document
    When it is checked against eval-score-0.1.schema.json
    Then validity matches the vector's schema_valid flag
    """
    doc = vector["document"]
    if vector["schema_valid"]:
        VALIDATOR.validate(doc)
    else:
        assert not VALIDATOR.is_valid(doc)


@pytest.mark.parametrize(
    "doc",
    [
        {"kind": "eval_score", "uri": "memory://eval/trv/x"},  # missing digest payload fields
        {
            "schema": "hextory.eval_score@0.1",
            "scorer": "acceptance_criteria",
            "score": 1.5,
            "threshold": 1.0,
            "passed": True,
        },
        {
            "kind": "ship_manifest",
            "uri": "memory://manifests/x.json",
        },
    ],
)
def test_eval_score_schema_rejects_malformed_documents(doc):
    assert not VALIDATOR.is_valid(doc)
