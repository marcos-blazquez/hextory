# Agent review — DES-0009

| Field | Value |
|---|---|
| **Doc** | DES-0009 RequestGateway run bind (consumer starts live factory runs) |
| **Reviewer** | Clark Bot |
| **Date** | 2026-12-29 America/Santiago |
| **Human counterpart** | Marcos Blazquez (Approve, proposed defaults accepted, 2026-12-29) |
| **Verdict** | **Approve** |

Reviewed against DES-0001 (vision / dual-review operating model), DES-0002 (engine, traveler, Gatekeeper, RequestGateway), DES-0004 / DES-0005 (HTTP binds and 401/403/404 map), DES-0008 (`VariableResolverPort`, `payload["vars"]`, DES-0008-G precedence, secret redaction), and the in-tree `src/` + adapter surfaces at `origin/main`.

## Findings

1. **Pass** — RequestGateway remains the sole inbound run authority (`run` / `status` / `resume`); HTTP is documented as its run bind. No parallel `FactoryRunPort` / second allow-deny engine (DES-0009-A, NG4).
2. **Pass** — Hexagonal fit: reuse DES-0002 DigitalTraveler (`hextory.digital_traveler@0.1`), Gatekeeper, and interceptor stack; no Gatekeeper fork; `src/` stays adapter-free (hard rules 1–2).
3. **Pass** — HTTP status map matches existing on-prem and AWS binds: **401** auth only, **403** structured gateway denial, **404** unknown traveler, **200** accepted/completed. No third status map (DES-0009-D).
4. **Pass** — Variable resolve is ordered on the create path before Stations execute; Gatekeeper is unchanged and is not consulted for var presence (DES-0009-C, hard rule 3).
5. **Pass** — Acceptance criteria AC-RUN-01…07 are binary and map to TEST-RUN-01…07; traceability IDs are complete and unique. Behavior tests stay in ordinary pytest (NG6).
6. **Pass** — Auth principal stays adapter-local (DES-0009-E, NG2); no Studio UI (NG1); public kernel stays consumer-agnostic (NG5).
7. **Resolved** — Q-RUN-1 (**merge** consumer `payload["vars"]` with adapter env using DES-0008-G precedence; never wipe client vars) and Q-RUN-2 (resolve applies on create / `POST /runs` only; resume uses the checkpointed traveler payload) accepted as approved decisions. Soft Q-RUN-3 remains non-blocking.

## Recommendation

**Approved.** §13 is green. Agents may implement the first RequestGateway run-bind slice citing DES-0009.
