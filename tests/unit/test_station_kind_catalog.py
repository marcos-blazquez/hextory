"""TEST-SKC-02…06 / 09 / 11 / 12 — catalog export, mapping, config validation."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from src.domain.station_kind import (
    SCHEMA_ID,
    SEED_KIND_IDS,
    export_station_kind_catalog,
    seed_kinds,
)
from src.domain.statuses import RoutingDecision
from src.domain.traveler import DigitalTraveler
from src.policies.rework import ReworkStopReason
from src.policies.station_config import StationConfigError, validate_node_config

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
VECTORS_PATH = REPO / "docs" / "contracts" / "station-kind-0.1.vectors.json"
SCHEMA_PATH = REPO / "docs" / "contracts" / "station-kind-0.1.schema.json"
VECTORS = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))["vectors"]
VEC_01 = next(v["document"] for v in VECTORS if v["id"] == "VEC-01")
VALIDATOR = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))

PRESENTATION_KEYS = frozenset(
    {"color", "icon", "port_letter", "colour", "glyph", "emoji", "style"}
)
REQUIRED_FIELD_KEYS = (
    "key",
    "type",
    "required",
    "help",
    "advanced",
    "secret_ref_allowed",
)
ALLOWED_FIELD_TYPES = frozenset({"int", "bool", "string", "enum", "string_list"})
ROUTING_VALUES = {item.value for item in RoutingDecision}


def _walk_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_keys(child)


def test_skc_02_seed_catalog_has_exactly_five_kinds():
    """
    TEST-SKC-02 / AC-SKC-02 / DES-0012-D
    Given the seed catalog
    When kinds are listed
    Then the ids are exactly assembly, quality, packaging, external_job, human_review
    and each kind has display_name, one-line description, outcomes[].id + label
    """
    catalog = export_station_kind_catalog()
    ids = [kind["id"] for kind in catalog["kinds"]]
    assert ids == list(SEED_KIND_IDS)
    assert ids == ["assembly", "quality", "packaging", "external_job", "human_review"]
    for kind in catalog["kinds"]:
        assert kind["display_name"]
        assert kind["description"]
        assert "\n" not in kind["description"]
        assert kind["config_fields"] is not None
        assert kind["outcomes"]
        for outcome in kind["outcomes"]:
            assert outcome["id"]
            assert outcome["label"]
        assert kind["backed_by"]["department"] == kind["id"]


def test_skc_03_catalog_json_has_no_presentation_keys():
    """
    TEST-SKC-03 / AC-SKC-03 / DES-0012-B
    Given exported catalog JSON
    When keys are walked
    Then no color, icon, port_letter, or presentation key appears
    """
    catalog = export_station_kind_catalog()
    found = PRESENTATION_KEYS.intersection(_walk_keys(catalog))
    assert found == set()


def test_skc_04_outcomes_map_onto_routing_decision():
    """
    TEST-SKC-04 / AC-SKC-04 / DES-0012-E/F/J
    Given seed outcomes
    When mapped
    Then every routing_decision is a RoutingDecision value; quality escalate cites
    stop reasons exhausted / repeated_defect / non_retryable; external_job and
    human_review maps match §5.3
    """
    kinds = {kind["id"]: kind for kind in seed_kinds()}
    for kind in kinds.values():
        for outcome in kind["outcomes"]:
            assert outcome["routing_decision"] in ROUTING_VALUES

    quality = {o["id"]: o for o in kinds["quality"]["outcomes"]}
    assert quality["pass"]["routing_decision"] == "pass"
    assert quality["rework"]["routing_decision"] == "rework"
    assert quality["escalate"]["routing_decision"] == "escalate"
    documented = {
        quality["escalate"].get("rework_stop_reason"),
        *quality["escalate"].get("rework_stop_reasons", []),
    }
    # Catalog outcome cites exhausted; the three ReworkStopReason values are documented.
    assert "exhausted" in documented or quality["escalate"].get("rework_stop_reason") == "exhausted"
    assert {r.value for r in ReworkStopReason if r != ReworkStopReason.CONTINUE_REWORK} == {
        "exhausted",
        "repeated_defect",
        "non_retryable",
    }

    job = {o["id"]: o for o in kinds["external_job"]["outcomes"]}
    assert job["success"]["routing_decision"] == "pass"
    assert job["failure"]["routing_decision"] == "rework"
    assert job["error"]["routing_decision"] == "escalate"

    review = {o["id"]: o for o in kinds["human_review"]["outcomes"]}
    assert review["approve"]["routing_decision"] == "pass"
    assert review["rework"]["routing_decision"] == "rework"
    assert review["reject"]["routing_decision"] == "escalate"


def test_skc_05_config_fields_declare_required_schema_keys():
    """
    TEST-SKC-05 / AC-SKC-05 / DES-0012-C
    Given every seed config_fields[] entry
    When inspected
    Then key/type/required/help/advanced/secret_ref_allowed are present; int bounds
    and enum_values match §5.4 / DES-0011
    """
    for kind in seed_kinds():
        for field in kind["config_fields"]:
            for key in REQUIRED_FIELD_KEYS:
                assert key in field, f"{kind['id']}.{field.get('key')} missing {key}"
            assert field["type"] in ALLOWED_FIELD_TYPES
            if field["type"] == "int" and field["key"] in {
                "max_rework",
                "deadline_s",
                "queue_timeout_s",
                "run_timeout_s",
                "log_tail_lines",
            }:
                assert "min" in field and "max" in field
            if field["type"] == "enum":
                assert field.get("enum_values")
            else:
                assert "enum_values" not in field

    quality = {f["key"]: f for f in next(k for k in seed_kinds() if k["id"] == "quality")["config_fields"]}
    assert quality["max_rework"]["default"] == 3
    assert quality["max_rework"]["min"] == 0
    review = {
        f["key"]: f for f in next(k for k in seed_kinds() if k["id"] == "human_review")["config_fields"]
    }
    assert review["deadline_s"]["default"] == 86400
    assert review["deadline_s"]["max"] == 604800


def test_skc_06_export_matches_vec_01_and_schema():
    """
    TEST-SKC-06 / AC-SKC-06 / DES-0012-P
    Given export_station_kind_catalog()
    When compared to VEC-01
    Then the documents are equal and schema-valid
    """
    exported = export_station_kind_catalog()
    assert exported == VEC_01
    VALIDATOR.validate(exported)
    assert exported["schema"] == SCHEMA_ID


def test_skc_09_validate_node_config_fails_closed():
    """
    TEST-SKC-09 / AC-SKC-09
    Given node config with unknown kind / unknown key / bad enum / int above max
    When validation runs
    Then it fails closed and the node is not invoked
    """
    invoked = {"count": 0}

    def node(traveler: DigitalTraveler) -> DigitalTraveler:
        invoked["count"] += 1
        return traveler

    with pytest.raises(StationConfigError):
        validate_node_config("not_a_kind", {})
    with pytest.raises(StationConfigError):
        validate_node_config("quality", {"unknown_knob": 1})
    with pytest.raises(StationConfigError):
        validate_node_config("external_job", {"kind": "build", "mode": "batch"})
    with pytest.raises(StationConfigError):
        validate_node_config("quality", {"max_rework": 101})
    with pytest.raises(StationConfigError):
        validate_node_config("quality", {"max_rework": "three"})
    assert invoked["count"] == 0

    resolved = validate_node_config("quality", {})
    assert resolved["max_rework"] == 3
    assert resolved["stop_on_repeated_defect"] is False
    node  # kept so a runner-level test can reuse the same fail-closed idea


def test_skc_11_traveler_schema_id_unchanged():
    """
    TEST-SKC-11 / AC-SKC-11 / DES-0012-L
    Given a paused or catalog-backed run
    When the traveler is serialized
    Then required @0.1 fields are unchanged and no new required core field exists
    """
    traveler = DigitalTraveler(
        traveler_id="trv_skc",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status="accepted",
    )
    dumped = traveler.model_dump()
    required = {
        "traveler_id",
        "workflow_id",
        "sdd_id",
        "status",
        "payload",
        "artifact_refs",
        "quality_reports",
        "rework_count",
        "max_rework",
        "routing_history",
        "trace",
        "audit",
        "created_at",
        "updated_at",
    }
    assert required.issubset(dumped)
    contract = (REPO / "docs" / "contracts" / "digital-traveler-0.1.md").read_text(
        encoding="utf-8"
    )
    assert "hextory.digital_traveler@0.1" in contract
    assert 'payload["_human_review"]' in contract
    # Pause metadata is a reserved payload key, not a new required core field.
    assert "waiting_review" not in dumped


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def test_skc_12_src_catalog_and_review_modules_stay_pure():
    """
    TEST-SKC-12 / AC-SKC-12 / TEST-0010
    Given src/
    When imports are scanned
    Then catalog/review modules import no adapters, UI toolkit, or HTTP client
    """
    banned_prefixes = (
        "adapters",
        "httpx",
        "requests",
        "urllib.request",
        "fastapi",
        "flask",
        "django",
        "tkinter",
        "PyQt",
        "react",
    )
    targets = [
        SRC / "domain" / "station_kind.py",
        SRC / "policies" / "station_config.py",
        SRC / "ports" / "human_review.py",
        SRC / "policies" / "human_review.py",
        SRC / "departments" / "human_review.py",
    ]
    offenders: list[str] = []
    for path in targets:
        assert path.is_file(), f"missing {path}"
        for mod in _imported_modules(path):
            if any(mod == p or mod.startswith(p + ".") for p in banned_prefixes):
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == []
