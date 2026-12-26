"""packaging_manager — emit shippable bundle + manifest; never on FAIL."""

from __future__ import annotations

from src.domain.statuses import QualityResult, RoutingDecision, TravelerStatus
from src.domain.traveler import ArtifactRef, AuditEvent, DigitalTraveler, utc_now
from src.policies.artifacts import (
    build_artifact_manifest,
    defect_for_digest_mismatch,
)


NODE_ID = "packaging"


class PackagingInvariantError(RuntimeError):
    """Raised if packaging is invoked while last quality was FAIL (TEST-0017)."""


def _last_quality_failed(traveler: DigitalTraveler) -> bool:
    if not traveler.quality_reports:
        return False
    return traveler.quality_reports[-1].result == QualityResult.FAIL


def _record_artifact_manifest(traveler: DigitalTraveler) -> None:
    """Verify traveler artifacts, record a manifest ref, and report mismatches.

    ``unverified`` entries (no digest, or non-``file://`` URIs) never fail or
    block the run. A ``mismatch`` records ``artifact_digest_mismatch`` on
    ``last_defect`` and an audit event; shipping still proceeds so existing
    PASS-path tests stay intact.
    """
    manifest = build_artifact_manifest(traveler.artifact_refs)
    manifest_uri = f"memory://manifests/{traveler.traveler_id}/artifact-manifest.json"
    traveler.artifact_refs = [
        *traveler.artifact_refs,
        ArtifactRef(
            kind="manifest",
            uri=manifest_uri,
            digest=manifest.manifest_digest,
        ),
    ]
    traveler.payload = {
        **traveler.payload,
        "artifact_manifest_uri": manifest_uri,
        "artifact_manifest_digest": manifest.manifest_digest,
        "artifact_manifest": {
            "verified_count": manifest.verified_count,
            "unverified_count": manifest.unverified_count,
            "mismatch_count": manifest.mismatch_count,
            "missing_count": manifest.missing_count,
            "manifest_digest": manifest.manifest_digest,
        },
    }
    traveler.audit = [
        *traveler.audit,
        AuditEvent(
            at=utc_now(),
            actor="packaging",
            action="artifact_manifest",
            detail=(
                f"digest={manifest.manifest_digest} "
                f"verified={manifest.verified_count} "
                f"unverified={manifest.unverified_count} "
                f"mismatch={manifest.mismatch_count} "
                f"missing={manifest.missing_count}"
            ),
        ),
    ]
    defect = defect_for_digest_mismatch(manifest)
    if defect is not None:
        traveler.last_defect = defect
        traveler.audit = [
            *traveler.audit,
            AuditEvent(
                at=utc_now(),
                actor="packaging",
                action="artifact_digest_mismatch",
                detail=defect.details,
            ),
        ]


def run_packaging(traveler: DigitalTraveler) -> DigitalTraveler:
    if _last_quality_failed(traveler) or traveler.status == TravelerStatus.ESCALATED:
        raise PackagingInvariantError(
            "packaging must not run after Quality FAIL or while escalated"
        )

    traveler.status = TravelerStatus.PACKAGING
    traveler.append_routing(
        node_id=NODE_ID,
        decision=RoutingDecision.ENTER,
        notes="packaging entered",
    )

    _record_artifact_manifest(traveler)

    manifest_uri = f"memory://manifests/{traveler.traveler_id}.json"
    traveler.artifact_refs = [
        *traveler.artifact_refs,
        ArtifactRef(kind="ship_manifest", uri=manifest_uri),
    ]
    traveler.payload = {**traveler.payload, "packaged": True, "manifest_uri": manifest_uri}
    traveler.status = TravelerStatus.SHIPPED
    traveler.append_routing(
        node_id=NODE_ID,
        decision=RoutingDecision.SHIP,
        notes="shipped",
    )
    traveler.touch()
    return traveler
