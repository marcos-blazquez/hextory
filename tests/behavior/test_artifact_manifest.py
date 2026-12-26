"""Behavior: packaging records an artifact manifest and reports digest mismatches."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.departments.packaging import run_packaging
from src.departments.quality import run_quality
from src.domain.statuses import TravelerStatus
from src.domain.traveler import ArtifactRef, DigitalTraveler
from src.gateway.request_gateway import RequestGateway
from src.policies.artifacts import compute_file_sha256
from src.policies.gate import PolicyGatekeeper
from src.ports.sdd_status import SddStatus
from tests.conftest import FakeSddStatusReader


def _gw(starter_registry) -> RequestGateway:
    return RequestGateway(
        gatekeeper=PolicyGatekeeper(FakeSddStatusReader({"DES-0002": SddStatus.APPROVED})),
        registry=starter_registry,
    )


def _ready_traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {"assembled": True, "force_quality": "PASS"})
    base = dict(
        traveler_id="trv_beh_manifest",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload=payload,
        max_rework=3,
    )
    base.update(kwargs)
    return run_quality(DigitalTraveler(**base))


@pytest.mark.behavior
def test_given_normal_pass_run_when_packaging_then_records_manifest_artifact(
    starter_registry,
):
    """
    Given an Approved SDD and a starter_factory PASS path
    When the run reaches packaging
    Then the traveler records ArtifactRef(kind="manifest") with a sha256 digest
    """
    # Given / When
    result = _gw(starter_registry).run(
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        payload={"product": "widget", "force_quality": "PASS"},
    )

    # Then
    t = result.traveler
    assert result.denied is False
    assert t.status == TravelerStatus.SHIPPED
    manifests = [a for a in t.artifact_refs if a.kind == "manifest"]
    assert manifests, "expected ArtifactRef(kind='manifest') on the traveler"
    assert manifests[0].digest is not None
    assert manifests[0].digest.startswith("sha256:")
    assert t.payload.get("artifact_manifest_digest") == manifests[0].digest
    assert any(event.action == "artifact_manifest" for event in t.audit)
    # Existing ship_manifest remains; unverified memory:// artifacts do not fail.
    assert any(a.kind == "ship_manifest" for a in t.artifact_refs)
    assert t.last_defect is None


@pytest.mark.behavior
def test_given_tampered_file_artifact_when_packaging_then_reports_digest_mismatch(
    tmp_path: Path,
):
    """
    Given a quality-PASS traveler carrying a file:// artifact whose bytes no
    longer match the recorded sha256 digest
    When packaging runs
    Then it records ArtifactRef(kind="manifest") and a defect with
    code=artifact_digest_mismatch
    """
    # Given
    path = tmp_path / "handoff.bin"
    path.write_bytes(b"station-a-bytes")
    digest = compute_file_sha256(path)
    path.write_bytes(b"tampered-bytes")
    traveler = _ready_traveler(
        artifact_refs=[
            ArtifactRef(kind="handoff", uri=path.resolve().as_uri(), digest=digest),
        ]
    )

    # When
    out = run_packaging(traveler)

    # Then
    manifests = [a for a in out.artifact_refs if a.kind == "manifest"]
    assert manifests, "expected ArtifactRef(kind='manifest') after packaging"
    assert manifests[0].digest is not None
    assert manifests[0].digest.startswith("sha256:")
    assert out.last_defect is not None
    assert out.last_defect.code == "artifact_digest_mismatch"
    assert any(event.action == "artifact_digest_mismatch" for event in out.audit)
    summary = out.payload.get("artifact_manifest") or {}
    assert summary.get("mismatch_count") == 1
