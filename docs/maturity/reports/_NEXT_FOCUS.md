# Next focus (sticky)

Last pulse: **R-0103** (2026-12-30 21:55 America/Santiago) — overall **86.9** (+2.8 vs R-0102). Landed #119–#126 on `main` plus DES-0014 Approval + slice 1. AWS-SMOKE-003 remains **NOT RUN**.

## Active blockers (punch list)

1. **Live AWS metrics smoke (aspect 8/9)** — DES-0010 scrape/alerts/journeys/EMF format tests are in tree; AWS-SMOKE-003 is still **NOT RUN**.
2. **DES-0014 later slices** — `agent_step` and end-of-run actions are authorized later work; TEST-AGT-* / TEST-EOR-* are deferred.
3. **Thin named-workflow catalog (aspect 2)** — still `starter_factory` and `linear_quality_gate` only.

## Parked / waived (not active)

- `required_approving_review_count ≥ 1` — paused/waived **2026-09-19** solo-author interim. Dual design-doc Approve remains the review-rigor signal. Do not re-list approvals=0 as a blocker; do not change GitHub branch protection from maturity docs.

## Evidence landmarks

- Main tip before this PR: `ad9b171` (PR #126 DES-0012 catalog + HumanReviewPort); #125 DES-0013 providers at `64ac014`
- DES Approved: 0001, 0002, 0004, 0005, 0006, 0007, 0008, **0009**, **0010**, **0011**, **0012**, **0013**, **0014**; Draft: 0003, 9999
- AWS-SMOKE-001 + AWS-SMOKE-002 **SUCCEEDED** (held); AWS-SMOKE-003 **NOT RUN**; NG1: CI must not `sam deploy`
- Pytest landmark this fold-in: **572 passed / 1 skipped**; design-gates OK (14 docs; 15 manifest keys)
- Ruleset: required checks design-gates + pytest; approvals=0 waived/parked; strict up-to-date false

## Ordered next actions

1. Optional later DES-0014 slices: `agent_step` + end-of-run.
2. Manual opt-in AWS-SMOKE-003 (never from CI).
3. Optional: third named workflow SDD.
4. Keep DES-0003 Draft ideation only — no product UI; out-of-tree consumers stay out of public kernel score.
5. Continue scheduled pulses until overall ≥ 90; do not invent score lifts without new evidence.
6. When convenient: refresh Mac Documents SoT tree from GitHub `main`.

## Capability lenses

- Code-review avoidance is one capability among others; dual SDD Approve is the review-rigor signal under solo-author waiver.
- Open graphs proven via GraphRegistry plus `Edge.on_outcome` and DES-0012 `node_meta`.
- Testing: tests/{unit,behavior,adapters,contracts}, BDD-style not Cucumber.

## Scoring discipline

- Prefer GitHub `main` + local gates/pytest. Do not score Approved set from a stale Documents working tree alone.
- Docs-only tip commits and Draft inventory must not lift aspects.
- AWS-SMOKE-003 NOT RUN must not lift aspect 8/9 into a live-operated band.
- `required_approving_review_count=0` stays waived; do not re-list as a blocker.

## Parked / waived (not active punch list)

- **`required_approving_review_count ≥ 1`** — **paused/waived 2026-09-19** (solo-author interim; not feasible to require 1 approval currently). Solo merges with approvals=0 are accepted. Dual design-doc Approve (human+agent) is the review-rigor signal. Do **not** re-list approvals=0 as a blocker; do **not** change GitHub branch protection from maturity docs. Revisit only when a second reviewer exists (strict up-to-date parked with the same revisit).
