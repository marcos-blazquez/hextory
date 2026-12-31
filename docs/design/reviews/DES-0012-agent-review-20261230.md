# Agent review — DES-0012

| Field | Value |
|---|---|
| **Doc** | DES-0012 Station-kind catalog (`hextory.station_kind@0.1`) and `HumanReviewPort` |
| **Reviewer** | Clark Bot |
| **Date** | 2026-12-30 America/Santiago |
| **Human counterpart** | Marcos Blazquez (Approve, proposed defaults accepted, 2026-12-30) |
| **Verdict** | **Approve** |

Reviewed against DES-0001 (vision / dual-review operating model), DES-0002 (engine, traveler, Gatekeeper, rework), DES-0008 (identifier rules / reserved payload keys), DES-0011 (`ExternalJobPort`, `Redactor`, idempotency recipe, fake adapters), and the in-tree `src/` + adapter surfaces at `origin/main`.

## Findings

1. **Pass** — Catalog and port live in `src/` as plain data + protocols. No UI toolkit, review-provider SDK, or HTTP client under `src/` (hard rule 1, TEST-0010 extended).
2. **Pass** — Catalog JSON is plain data: `id`, `display_name`, one-line `description`, config field schemas, and `outcomes[]` with `id` + human `label`. No colors, port letters, icons, or other presentation (hard rule 2, DES-0012-B).
3. **Pass** — Seed kinds are exactly `assembly`, `quality`, `packaging`, `external_job`, `human_review` (hard rule 3, DES-0012-D). Outcome ports map onto existing `RoutingDecision` values; adapters never decide routing (hard rule 4).
4. **Pass** — Traveler contract stays `hextory.digital_traveler@0.1`. Pause uses reserved `payload["_human_review"]` + `ArtifactRef(kind="human_review")` (hard rule 5, DES-0012-L, Q-SKC-2).
5. **Pass** — `HumanReviewPort` parks the run (checkpoint) and resumes on decision. Requests are idempotent, have a deadline, and secrets never appear in review payloads, logs, journey notes, or metric labels (hard rule 6, DES-0012-K/M/N).
6. **Pass** — Acceptance criteria AC-SKC-01…12 and AC-HRV-01…12 are binary and map to TEST-SKC-* / TEST-HRV-*; traceability IDs are complete and unique. Behavior tests stay in ordinary pytest (NG9).
7. **Pass** — Public kernel stays consumer-agnostic; this SDD names no private product (hard rule 7).
8. **Resolved** — Q-SKC-1 park-and-resume; Q-SKC-2 reserved payload + `ArtifactRef`, traveler `@0.1`; Q-SKC-3 `ask_orchestrator` out of scope; Q-SKC-4 deadline 86400s default / 604800s max; Q-SKC-5 human rework shares `max_rework`; Q-SKC-6 poll once per resume; Q-SKC-7 node config wins; Q-SKC-8 fill seed `node_meta`; Q-SKC-9 record assignee and role; Q-SKC-10 CLI `hextory station-kinds --format json`; Q-SKC-11 schema published. All accepted as approved decisions.

## Recommendation

**Approved.** §13 is green. Agents may implement the first station-kind catalog and `HumanReviewPort` slice citing DES-0012.
