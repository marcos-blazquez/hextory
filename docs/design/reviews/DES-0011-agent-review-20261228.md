# Agent review — DES-0011

| Field | Value |
|---|---|
| **Doc** | DES-0011 ExternalJobPort (provider-agnostic long-running external jobs) |
| **Reviewer** | Clark Bot |
| **Date** | 2026-12-28 America/Santiago |
| **Human counterpart** | Marcos Blazquez (Approve, proposed defaults accepted, 2026-12-28) |
| **Verdict** | **Approve** |

Reviewed against DES-0001 (vision / dual-review operating model), DES-0002 (engine, traveler, Gatekeeper, rework), DES-0006 (metrics), DES-0008 (secret-bearing variables), and the in-tree `src/` ports at `origin/main`.

## Findings

1. **Pass** — Port lives in `src/ports/`; no provider SDK, HTTP client, or vendor name under `src/` (hard rule 1, TEST-0010 extended). Future provider adapters are out of scope and need their own SDD (NG1, DES-0011-I).
2. **Pass** — Hexagonal fit: four-operation protocol, closed `JobState` vocabulary, kernel-enforced timeouts, pure driver with injected `Clock` / `Sleeper`; no Gatekeeper fork, no traveler schema change, no new engine (NG6).
3. **Pass** — Secrets never cross the port boundary: centralized `Redactor`, secret refs only, no secrets in logs / events / labels / errors (hard rule 2, NG5).
4. **Pass** — Outcome mapping is deterministic: `succeeded` → success/PASS; `failed` → failure/FAIL (rework); `cancelled` / `timed_out` / adapter error → error/escalate (DES-0011-F). Timeouts and cancel do not burn rework budget.
5. **Pass** — `start` is idempotent per key; every job has a deadline; `cancel_on_timeout` (default true) and `start_only` are specified with station defaults in §5.4.
6. **Pass** — Acceptance criteria AC-EXJ-01…17 are binary and map to TEST-EXJ-01…17; traceability IDs are complete and unique. Behavior tests stay in ordinary pytest (NG7).
7. **Pass** — Public kernel stays consumer- and vendor-agnostic (hard rule 7).
8. **Resolved** — Q-EXJ-1 (synchronous poll-in-station for the first slice; persisted handle enables resume), Q-EXJ-2 (handle as `ArtifactRef(kind="external_job")`; no schema change), and Q-EXJ-3 (masked tail on `failed` as `DefectReport.details`, same `log_tail_lines` N as `fetch_logs`, default 200) accepted as approved decisions. Soft Q-EXJ-4/5/6 remain non-blocking.

## Recommendation

**Approved.** §13 is green. Agents may implement the first ExternalJobPort slice in a follow-up PR citing DES-0011. This Approval package contains no implementation.
