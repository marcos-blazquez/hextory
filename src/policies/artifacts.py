"""Artifact manifest and SHA-256 digest verification.

Deterministic helpers for handoff artifacts. File hashing uses the stdlib
``hashlib``; models are Pydantic. Core never imports adapters.

Verification rules:
  * ``file://`` URI with a digest (``sha256:<hex>`` or raw 64-hex):
    match → ``verified``; different digest → ``mismatch``; file absent →
    ``missing``.
  * ``file://`` URI with no digest, or any non-``file://`` URI:
    ``unverified`` (not a failure).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Iterable, Literal, Optional, Sequence, Union
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, Field

from src.domain.traveler import ArtifactRef, DefectReport

VerificationStatus = Literal["verified", "unverified", "mismatch", "missing"]

DIGEST_MISMATCH_CODE = "artifact_digest_mismatch"
_SHA256_HEX = re.compile(r"^[0-9a-fA-F]{64}$")
_CHUNK_SIZE = 65536

PathLike = Union[str, Path]


class ArtifactVerificationEntry(BaseModel):
    """One artifact's digest-check outcome."""

    uri: str
    kind: str
    expected_digest: Optional[str] = None
    actual_digest: Optional[str] = None
    status: VerificationStatus


class ArtifactManifest(BaseModel):
    """Deterministic verification summary over a list of artifact refs."""

    entries: list[ArtifactVerificationEntry] = Field(default_factory=list)
    verified_count: int = 0
    unverified_count: int = 0
    mismatch_count: int = 0
    missing_count: int = 0
    manifest_digest: str


def compute_file_sha256(path: PathLike) -> str:
    """Return ``sha256:<hex>`` for the file at ``path``."""
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"


def normalize_sha256_digest(digest: Optional[str]) -> Optional[str]:
    """Return lowercase 64-hex, or None when ``digest`` is empty / not SHA-256."""
    if digest is None:
        return None
    raw = digest.strip()
    if not raw:
        return None
    if raw.lower().startswith("sha256:"):
        raw = raw.split(":", 1)[1].strip()
    if not _SHA256_HEX.match(raw):
        return None
    return raw.lower()


def _has_digest(digest: Optional[str]) -> bool:
    return bool(digest and digest.strip())


def _path_from_file_uri(uri: str) -> Optional[str]:
    if not uri.startswith("file://"):
        return None
    parsed = urlparse(uri)
    path = unquote(parsed.path)
    netloc = unquote(parsed.netloc)
    if netloc and netloc != "localhost":
        # ``file://relative/path`` puts the first segment in netloc.
        path = f"/{netloc}{path}" if path.startswith("/") else f"{netloc}{path}"
    return path or None


def _canonical_digest_label(digest: Optional[str]) -> Optional[str]:
    """Prefer ``sha256:<hex>`` when the value is a SHA-256 digest."""
    normalized = normalize_sha256_digest(digest)
    if normalized is not None:
        return f"sha256:{normalized}"
    if digest is None:
        return None
    stripped = digest.strip()
    return stripped or None


def _entry_for_ref(artifact: ArtifactRef) -> ArtifactVerificationEntry:
    expected_label = _canonical_digest_label(artifact.digest)
    path = _path_from_file_uri(artifact.uri)

    if path is None or not _has_digest(artifact.digest):
        return ArtifactVerificationEntry(
            uri=artifact.uri,
            kind=artifact.kind,
            expected_digest=expected_label,
            actual_digest=None,
            status="unverified",
        )

    file_path = Path(path)
    if not file_path.is_file():
        return ArtifactVerificationEntry(
            uri=artifact.uri,
            kind=artifact.kind,
            expected_digest=expected_label,
            actual_digest=None,
            status="missing",
        )

    actual = compute_file_sha256(file_path)
    expected_hex = normalize_sha256_digest(artifact.digest)
    actual_hex = normalize_sha256_digest(actual)
    status: VerificationStatus = (
        "verified" if expected_hex is not None and expected_hex == actual_hex else "mismatch"
    )
    return ArtifactVerificationEntry(
        uri=artifact.uri,
        kind=artifact.kind,
        expected_digest=expected_label,
        actual_digest=actual,
        status=status,
    )


def verify_artifact_digests(
    artifact_refs: Sequence[ArtifactRef],
) -> list[ArtifactVerificationEntry]:
    """Verify each artifact ref. Unverified entries are not failures."""
    return [_entry_for_ref(artifact) for artifact in artifact_refs]


def _count_status(entries: Iterable[ArtifactVerificationEntry], status: str) -> int:
    return sum(1 for entry in entries if entry.status == status)


def canonical_manifest_entries_json(entries: Sequence[ArtifactVerificationEntry]) -> str:
    """Canonical JSON of manifest entries (sorted object keys, compact)."""
    payload = [entry.model_dump(mode="json") for entry in entries]
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_manifest_digest(entries: Sequence[ArtifactVerificationEntry]) -> str:
    """``sha256:<hex>`` over the canonical JSON of ``entries``."""
    canonical = canonical_manifest_entries_json(entries)
    hex_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{hex_digest}"


def build_artifact_manifest(artifact_refs: Sequence[ArtifactRef]) -> ArtifactManifest:
    """Build a deterministic manifest for ``artifact_refs``."""
    entries = verify_artifact_digests(artifact_refs)
    return ArtifactManifest(
        entries=entries,
        verified_count=_count_status(entries, "verified"),
        unverified_count=_count_status(entries, "unverified"),
        mismatch_count=_count_status(entries, "mismatch"),
        missing_count=_count_status(entries, "missing"),
        manifest_digest=compute_manifest_digest(entries),
    )


def defect_for_digest_mismatch(manifest: ArtifactManifest) -> Optional[DefectReport]:
    """Structured defect when any entry is ``mismatch``; otherwise None.

    ``unverified`` and ``missing`` do not produce this defect. Callers decide
    whether a mismatch blocks shipping; the policy itself is inspect-only.
    """
    mismatched = [entry for entry in manifest.entries if entry.status == "mismatch"]
    if not mismatched:
        return None
    uris = ", ".join(entry.uri for entry in mismatched)
    return DefectReport(
        code=DIGEST_MISMATCH_CODE,
        summary="Artifact digest mismatch",
        details=(
            f"mismatch_count={manifest.mismatch_count} "
            f"manifest_digest={manifest.manifest_digest} uris={uris}"
        ),
    )
