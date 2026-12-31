# Agent review — DES-0014

| Field | Value |
|---|---|
| **Doc** | DES-0014 ModelPort, agent / model / branch stations, run inputs, and end-of-run actions |
| **Reviewer** | Clark Bot |
| **Date** | 2026-12-30 America/Santiago |
| **Human counterpart** | Marcos Blazquez (Approve, proposed defaults accepted, 2026-12-30) |
| **Verdict** | **Approve** |

Reviewed against DES-0001 (vision / dual-review operating model), DES-0002 (engine, traveler, Gatekeeper, open graphs), DES-0008 (`VariableResolverPort`, `payload["vars"]`, secret masking), DES-0009 (RequestGateway run bind), DES-0011 (`ExternalJobPort`), and the in-tree `src/` + adapter surfaces at `origin/main`.

## Findings

1. **Pass** — Hexagonal fit: `ModelPort` lives under `src/ports/`; `FakeModel` lives under `adapters/local/`; `src/` stays free of provider SDKs, HTTP clients, and vendor names (hard rule 1, NG1, TEST-0010).
2. **Pass** — `LlmPort.complete(prompt) -> str` remains a compatibility façade over `ModelPort` (DES-0014-A, Q-MDL-1). Existing assembly / quality assist keeps working; `NullLlm` stays the default for tests.
3. **Pass** — Secrets travel only as `secret_refs`. Kernel redaction covers errors, routing notes, usage artifacts, and metric labels (DES-0014-D, AC-MDL-08/10).
4. **Pass** — `model_step` outcome policy is binary: schema mismatch and empty completion are **failure** / rework (Q-MDL-3); timeout / auth / transport / unresolved bind are **error** / escalate (DES-0014-E).
5. **Pass** — Branch language is closed keyword ops (`eq`, `exists`, …); no `eval`, calls, or dotted paths (Q-BRN-1, DES-0014-H). Named outcomes route via additive `Edge.on_outcome` (Q-BRN-2). Missing vars fail closed except `exists` (Q-BRN-3). Default outcome is required.
6. **Pass** — Run-input bind fails closed at create; unknown trigger keys are ignored (Q-RIN-1); GitHub-event mapping is top-level names only (Q-RIN-2). Gatekeeper is unchanged.
7. **Pass** — Acceptance criteria AC-MDL-* / AC-BRN-* / AC-RIN-* / AC-AGT-* / AC-EOR-* are binary and map to TEST IDs. Behavior tests stay in ordinary pytest (NG8).
8. **Pass** — `agent_step` reuses DES-0011 rather than a second job port (DES-0014-F). End-of-run actions never change terminal status (DES-0014-L, Q-EOR-1). Catalog field list is frozen in §5.6 (Q-CAT-1).
9. **Resolved** — Q-MDL-1/2/3, Q-AGT-1/2, Q-BRN-1/2/3, Q-RIN-1/2, Q-EOR-1, and Q-CAT-1 proposed defaults accepted as approved decisions.

## Recommendation

**Approved.** §13 is green. Agents may implement the first DES-0014 slice (`ModelPort` + `model_step` + `branch` + run inputs) citing this SDD. `agent_step` and end-of-run actions remain authorized later slices.
