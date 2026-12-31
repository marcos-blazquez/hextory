# Agent review — DES-0013

| Field | Value |
|---|---|
| **Doc** | DES-0013 GitHub Actions and HTTP ExternalJobPort providers |
| **Reviewer** | Clark Bot |
| **Date** | 2026-12-30 America/Santiago |
| **Human counterpart** | Marcos Blazquez (Approve, proposed defaults accepted, 2026-12-30) |
| **Verdict** | **Approve** |

Reviewed against DES-0001 (vision / dual-review operating model), DES-0002 (engine, traveler, Gatekeeper), DES-0011 (`ExternalJobPort`, redaction, fake adapter, contract suite), DES-0006 (metrics labels), DES-0008 (secret-bearing environment values), and the in-tree `src/ports/external_job.py` + `src/policies/external_job.py` surfaces at `origin/main`.

## Findings

1. **Pass** — Both adapters live under `adapters/external_jobs/`; `src/` stays free of provider SDKs, HTTP clients, and vendor names (hard rule 1, TEST-EXJ-01 / TEST-0010).
2. **Pass** — Hexagonal fit: four-operation `ExternalJobPort` only; kernel driver, timeouts, outcome policy, and `Redactor` stay in DES-0011; no Gatekeeper fork; traveler contract stays `hextory.digital_traveler@0.1` (hard rules 4, 7).
3. **Pass** — Secrets resolve only from `JobSpec.secret_refs` via injected lookup; tokens never appear in logs, `JobError` messages, status detail, traveler notes, or metric labels (hard rules 3–4).
4. **Pass** — `start` is idempotent per `JobSpec.idempotency_key`; GitHub lookup matches `run-name` / `hextory_idempotency_key` inside the bounded window; HTTP start honors `Idempotency-Key` (hard rule 5, DES-0013-D/E).
5. **Pass** — GitHub `status`+`conclusion` table, log modes, cancel idempotency, and DES-0013-I retry classification are specified and testable (G3–G6, AC-GHA-*).
6. **Pass** — HTTP templates, JSON-path-lite, Bearer auth from `secret_ref`, and missing state path → non-retryable `poll_failed` are specified (G7, Q-HJP-*).
7. **Pass** — Acceptance criteria AC-GHA-01…09, AC-HJP-01…09, AC-PRV-01…04 are binary and map to TEST-GHA-* / TEST-HJP-* / TEST-PRV-01. Behavior tests stay in ordinary pytest (NG8).
8. **Pass** — CI uses recorded fakes / injectable transports; live smoke stays behind explicit manual flags and is never a CI job (NG6, Q-PRV-2).
9. **Resolved** — Q-GHA-1 (`return_run_details` plus bounded lookup), Q-GHA-2 (`skipped`/`neutral` → `succeeded`), Q-GHA-3 (`per_page=20` within 900s), Q-GHA-4 (`hextory_idempotency_key`), Q-GHA-5 (do not forward auth on logs 302), Q-GHA-6 (first `secret_refs` is the token), Q-HJP-1 (dotted JSON paths), Q-HJP-2 (POST/GET/GET/POST), Q-HJP-3 (Bearer from `secret_ref`), Q-HJP-4 (missing state path → non-retryable `poll_failed`), Q-PRV-1 (`artifact_dir` + `file://` refs), and Q-PRV-2 (manual smoke flags) accepted as approved decisions.

## Recommendation

**Approved.** §13 is green. Agents may implement the first GitHub Actions and HTTP ExternalJobPort provider slice citing DES-0013.
