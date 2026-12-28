# Next focus (sticky)

Last pulse: **R-0102** (2026-12-28 02:15 America/Santiago) — overall **84.1** (+1.9 vs R-0101). Landed DES-0007/0008 IMPL + U1–U5 + offline eval-export. Observability remains the active 90+ blocker.

## Active blockers (punch list)

1. **Observability first-slice (aspect 8 = 77)** — MetricsPort + /metrics + Grafana JSON + TEST-OBS + local trajectory/eval-export exist; need operated scrape/alerts and traveler-journey visibility toward 85+. DES-0010 (#109) is still **Draft**. AWS-SMOKE metrics scrape still deferred.

## Parked / waived (not active)

- `required_approving_review_count ≥ 1` — paused/waived **2026-09-19** solo-author interim. Dual design-doc Approve remains the review-rigor signal. Do not re-list approvals=0 as a blocker; do not change GitHub branch protection from maturity docs.

## Evidence landmarks

- Main tip (before this eval-export PR): `46e9c21` (PR #116 `linear_quality_gate`)
- DES Approved: 0001, 0002, 0004, 0005, 0006, **0007**, **0008**; Draft: 0003, 0009, 9999. DES-0010 remains Draft on open PR #109 (not on main).
- AWS-SMOKE-001 + AWS-SMOKE-002 **SUCCEEDED** (held); NG1: CI must not `sam deploy`
- Pytest landmark this fold-in: **297 passed / 4 skipped**; design-gates OK (9 docs; 10 manifest keys)
- Ruleset: required checks design-gates + pytest; approvals=0 waived/parked; strict up-to-date false

## Ordered next actions

1. Deepen observability beyond first slice (operated scrape/alerts / traveler-journey) — aspect 8 toward 85+. Dual-review DES-0010 before implementing JourneyPort or HTTP trace exporters.
2. Optional: dual-review DES-0009 when ready — does not substitute for operated observability.
3. Optional: CoC/security for aspect 10 residual.
4. Keep DES-0003 Draft ideation only — no product UI; out-of-tree consumers stay out of public kernel score.
5. Continue scheduled pulses until overall ≥ 90; do not invent score lifts without new evidence.
6. When convenient: refresh Mac Documents SoT working tree from GitHub `main`.

## Capability lenses

- Code-review avoidance is one capability among others; dual SDD Approve is the review-rigor signal under solo-author waiver.
- Open graphs proven via GraphRegistry with `starter_factory` and `linear_quality_gate`.
- Testing: tests/{unit,behavior,adapters}, BDD-style not Cucumber.

## Scoring discipline

- Prefer GitHub `main` + local gates/pytest. Do not score Approved set from a stale Documents working tree alone.
- Docs-only tip commits and Draft inventory must not lift aspects.
- DES-0010 Draft must not lift aspect 8 into the 85+ operated-ops band.
- `required_approving_review_count=0` stays waived; do not re-list as a blocker.

## Parked / waived (not active punch list)

- **`required_approving_review_count ≥ 1`** — **paused/waived 2026-09-19** (solo-author interim; not feasible to require 1 approval currently). Solo merges with approvals=0 are accepted. Dual design-doc Approve (human+agent) is the review-rigor signal. Do **not** re-list approvals=0 as a blocker; do **not** change GitHub branch protection from maturity docs. Revisit only when a second reviewer exists (strict up-to-date parked with the same revisit).
