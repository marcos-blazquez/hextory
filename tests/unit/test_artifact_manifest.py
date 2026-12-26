"""Unit: artifact manifest digest verification policy."""

from __future__ import annotations

from pathlib import Path

from src.departments.packaging import run_packaging
from src.departments.quality import run_quality
from src.domain.statuses import TravelerStatus
from src.domain.traveler import ArtifactRef, DigitalTraveler
from src.policies.artifacts import (
    DIGEST_MISMATCH_CODE,
    build_artifact_manifest,
    compute_file_sha256,
    defect_for_digest_mismatch,
    verify_artifact_digests,
)


def _write(tmp_path: Path, name: str, content: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def _file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def _ready_traveler(**kwargs) -> DigitalTraveler:
    payload = kwargs.pop("payload", {"assembled": True, "force_quality": "PASS"})
    base = dict(
        traveler_id="trv_manifest",
        workflow_id="starter_factory",
        sdd_id="DES-0002",
        status=TravelerStatus.ACCEPTED,
        payload=payload,
        max_rework=3,
    )
    base.update(kwargs)
    traveler = DigitalTraveler(**base)
    return run_quality(traveler)


def test_matching_sha256_digest_is_verified(tmp_path: Path):
    path = _write(tmp_path, "ok.bin", b"handoff-bytes")
    digest = compute_file_sha256(path)
    refs = [ArtifactRef(kind="blob", uri=_file_uri(path), digest=digest)]

    entries = verify_artifact_digests(refs)
    assert len(entries) == 1
    assert entries[0].status == "verified"
    assert entries[0].actual_digest == digest
    assert entries[0].expected_digest == digest

    manifest = build_artifact_manifest(refs)
    assert manifest.verified_count == 1
    assert manifest.mismatch_count == 0
    assert defect_for_digest_mismatch(manifest) is None


def test_raw_hex_digest_matches_prefixed_form(tmp_path: Path):
    path = _write(tmp_path, "raw.bin", b"raw-hex")
    digest = compute_file_sha256(path)
    raw = digest.removeprefix("sha256:")
    refs = [ArtifactRef(kind="blob", uri=_file_uri(path), digest=raw)]

    entries = verify_artifact_digests(refs)
    assert entries[0].status == "verified"
    assert entries[0].actual_digest == digest


def test_tampered_file_is_mismatch_and_produces_defect(tmp_path: Path):
    path = _write(tmp_path, "tamper.bin", b"original")
    digest = compute_file_sha256(path)
    path.write_bytes(b"tampered")
    refs = [ArtifactRef(kind="blob", uri=_file_uri(path), digest=digest)]

    entries = verify_artifact_digests(refs)
    assert entries[0].status == "mismatch"
    assert entries[0].expected_digest == digest
    assert entries[0].actual_digest == compute_file_sha256(path)
    assert entries[0].actual_digest != digest

    manifest = build_artifact_manifest(refs)
    assert manifest.mismatch_count == 1
    defect = defect_for_digest_mismatch(manifest)
    assert defect is not None
    assert defect.code == DIGEST_MISMATCH_CODE
    assert defect.code == "artifact_digest_mismatch"

    traveler = _ready_traveler(artifact_refs=refs)
    out = run_packaging(traveler)
    assert out.last_defect is not None
    assert out.last_defect.code == "artifact_digest_mismatch"
    assert out.status == TravelerStatus.SHIPPED


def test_missing_file_with_digest_is_missing(tmp_path: Path):
    path = tmp_path / "gone.bin"
    refs = [
        ArtifactRef(
            kind="blob",
            uri=_file_uri(path),
            digest="sha256:" + ("ab" * 32),
        )
    ]
    entries = verify_artifact_digests(refs)
    assert entries[0].status == "missing"
    assert entries[0].actual_digest is None

    manifest = build_artifact_manifest(refs)
    assert manifest.missing_count == 1
    assert defect_for_digest_mismatch(manifest) is None


def test_artifact_without_digest_is_unverified_not_failure(tmp_path: Path):
    path = _write(tmp_path, "nodigest.bin", b"plain")
    refs = [ArtifactRef(kind="blob", uri=_file_uri(path), digest=None)]

    entries = verify_artifact_digests(refs)
    assert entries[0].status == "unverified"

    manifest = build_artifact_manifest(refs)
    assert manifest.unverified_count == 1
    assert manifest.mismatch_count == 0
    assert defect_for_digest_mismatch(manifest) is None

    traveler = _ready_traveler(artifact_refs=refs)
    out = run_packaging(traveler)
    assert out.status == TravelerStatus.SHIPPED
    assert out.last_defect is None


def test_non_file_uri_is_unverified_not_failure():
    refs = [
        ArtifactRef(
            kind="assembly_output",
            uri="memory://artifacts/trv/assembly-0",
            digest="sha256:" + ("cd" * 32),
        )
    ]
    entries = verify_artifact_digests(refs)
    assert entries[0].status == "unverified"

    manifest = build_artifact_manifest(refs)
    assert manifest.unverified_count == 1
    assert defect_for_digest_mismatch(manifest) is None

    traveler = _ready_traveler(artifact_refs=refs)
    out = run_packaging(traveler)
    assert out.status == TravelerStatus.SHIPPED
    assert out.last_defect is None


def test_manifest_digest_is_deterministic_across_repeated_calls(tmp_path: Path):
    path = _write(tmp_path, "stable.bin", b"same-bytes")
    digest = compute_file_sha256(path)
    refs = [
        ArtifactRef(kind="blob", uri=_file_uri(path), digest=digest),
        ArtifactRef(kind="note", uri="memory://notes/1"),
    ]
    first = build_artifact_manifest(refs)
    second = build_artifact_manifest(refs)
    third = build_artifact_manifest(list(refs))
    assert first.manifest_digest == second.manifest_digest == third.manifest_digest
    assert first.manifest_digest.startswith("sha256:")
    assert len(first.manifest_digest) == len("sha256:") + 64
    assert first.model_dump() == second.model_dump()
