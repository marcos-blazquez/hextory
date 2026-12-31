# DES-0013 — GitHub Actions and HTTP ExternalJobPort providers

| Field | Value |
|---|---|
| **Doc ID** | DES-0013 |
| **Title** | GitHub Actions and generic HTTP `ExternalJobPort` provider adapters |
| **Status** | **Approved** |
| **Authors** | Marcos Blazquez (direction) + Clark Bot (draft) |
| **Reviewers (human)** | Marcos Blazquez (2026-12-30 — Approve, proposed defaults accepted) |
| **Reviewers (agent)** | Clark Bot (2026-12-30 — checklist pass; see review record) |
| **Created** | 2026-12-29 |
| **Last updated** | 2026-12-30 (dual Approve) |
| **Related REQs** | REQ-0010 (hexagonal ports); REQ-0012 (traveler); REQ-0014 (quality outcomes / rework); REQ-0015 (TDD + BDD-style testing); proposed **REQ-0023** (external job execution from stations, DES-0011); proposed **REQ-0024** (concrete ExternalJobPort providers: GitHub Actions + generic HTTP) |
| **Supersedes** | none |
| **Depends on** | [DES-0001](0001-hextory-vision.md) (**Approved**), [DES-0002](0002-factory-engine.md) (**Approved**), [DES-0011](0011-external-job-port.md) (**Approved**); related: [DES-0006](0006-factory-observability.md) (**Approved**) for metrics, [DES-0008](0008-env-and-flow-variables.md) (**Approved**) for secret-bearing environment values |
| **Implementation** | **Authorized** for the first GitHub Actions + HTTP ExternalJobPort provider slice per §9 / §13 and the end-of-doc slice list |

---

## 0. Document posture

This SDD (now **Approved**) is the design gate for the first two **concrete** `ExternalJobPort` providers. DES-0011 froze the provider-agnostic port, kernel driver, redaction, fake adapter, and shared contract suite. DES-0011 §5.2, **NG1**, and **DES-0011-I** require each concrete provider adapter to get its **own** SDD. This document is that SDD for:

1. `adapters/external_jobs/github_actions.py` — GitHub Actions `workflow_dispatch` over stdlib `urllib`.
2. `adapters/external_jobs/http_job.py` — a generic HTTP job provider with configurable URL templates.

**Dual review complete (2026-12-30 America/Santiago).** Marcos Blazquez + Clark Bot **Approve**. §13 is green; the first implementation slice is authorized under the hard rules below. Q-GHA-1…6, Q-HJP-1…4, and Q-PRV-1…2 proposed defaults are accepted as approved decisions.

**Hard rules (must survive into any future build):**

1. Both adapters live under `adapters/external_jobs/`. `src/` stays free of provider SDKs, HTTP clients, and vendor names (TEST-EXJ-01 / TEST-0010).
2. Transport is **stdlib `urllib` only**. No `requests`, `httpx`, PyGithub, or other HTTP client libraries in these adapters.
3. Tokens and other secrets are resolved **only** from `JobSpec.secret_refs` via an **injected secret lookup**. Values never appear in logs, `JobError` messages, status detail, traveler notes, or metric labels.
4. Kernel `Redactor` (DES-0011-D) remains the choke point for strings leaving the port. Adapters still refuse to echo tokens.
5. `start` is **idempotent** per `JobSpec.idempotency_key` (DES-0011-E). A retried station never launches a duplicate GitHub Actions run or HTTP job.
6. CI proves both adapters against **injectable recorded transports / fakes** (no public network, no real tokens). Optional live smoke is manual, opt-in, and never a CI job.
7. Traveler contract stays `hextory.digital_traveler@0.1`. Handles persist as `ArtifactRef(kind="external_job")` (DES-0011-H). No Gatekeeper fork; no new engine.
8. Public kernel stays consumer- and vendor-agnostic. This SDD names only the two providers in scope.

---

## 1. Introduction / overview

### 1.1 Problem statement

DES-0011 authorized a fake adapter so stations can drive external jobs offline. Stations that must run a real GitHub Actions workflow, or call a generic HTTP job API, still have no Approved adapter contract. Without this SDD, each integration would invent its own dispatch, run-id lookup, status map, log fetch, cancel, token handling, and retry rules — and would be untestable in CI without live credentials.

### 1.2 Goals

- **G1 (REQ-0024 / REQ-0023 / REQ-0010):** Specify `GitHubActionsExternalJobs` implementing `start` / `poll` / `fetch_logs` / `cancel` against GitHub Actions REST, using stdlib `urllib` only.
- **G2:** `start` performs `workflow_dispatch` with `owner`, `repo`, `workflow`, `ref`, and `inputs` taken from `JobSpec.inputs`; resolve the workflow **run id** idempotently by embedding the idempotency key as a dispatch input and matching `run-name` inside a bounded lookup window.
- **G3:** Publish a **full** `status` + `conclusion` → `JobState` table for GitHub Actions workflow runs.
- **G4:** `fetch_logs` honors `LogMode` `none` / `tail` / `full` (Actions logs zip; tail last N lines). `cancel` is idempotent.
- **G5:** Token only via `secret_refs` + injected secret lookup; required token permissions documented; token never logged.
- **G6:** HTTP errors: rate limits and 5xx → retryable `JobError`; other 4xx → non-retryable `JobError`. Same rule on both adapters.
- **G7:** Specify `HttpJobExternalJobs`: configurable start / poll / logs / cancel URL templates, auth header from `secret_refs`, JSON-path-lite state mapping, same error and redaction rules.
- **G8 (REQ-0015):** Both adapters pass `tests/contracts/test_external_job_contract.py` against recorded fakes. Optional manual live smoke is documented and excluded from CI.

### 1.3 Success definition

- Dual review Approves the two adapter contracts, GitHub status table, idempotent run-id lookup, HTTP template/JSON-path-lite rules, secret handling, and CI fake/recorded-transport posture (**done 2026-12-30**).
- After Approval, the implementation slice lands both adapters, fake-backed contract factories, TEST-GHA-* / TEST-HJP-* green, and `src/` still free of HTTP clients.
- A station can run `run_external_job` against either adapter with the same outcome policy as the fake (DES-0011-F).

### 1.4 Scope

**In scope:** GitHub Actions adapter; generic HTTP job adapter; injected secret lookup; urllib transport; idempotent start; status mapping; log modes; cancel; error/retry classification; redaction rules at the adapter boundary; recorded fakes for CI; optional documented live smoke; contract-suite parametrization.

**Out of scope:** see Explicit non-goals (§8). First-slice implementation is authorized while Status is **Approved** and §13 is green.

---

## 2. System architecture

### 2.1 Context

```
[Visual placeholder: context diagram]
Department / station node (src/departments/*)
        │  JobSpec (inputs + secret_refs; never secret values in logs)
        ▼
run_external_job()  (pure driver — DES-0011)
        │   Clock + Sleeper; Redactor; outcome policy
        ▼
ExternalJobPort (src/ports/external_job.py)
        │
        ├── FakeExternalJobs (adapters/local/fake_external_jobs.py)          ← DES-0011, in tree
        ├── GitHubActionsExternalJobs (adapters/external_jobs/github_actions.py)  ← this SDD
        └── HttpJobExternalJobs (adapters/external_jobs/http_job.py)              ← this SDD
        │
        ▼
GitHub Actions REST  |  generic HTTP job API
        │
        ▼
StationOutcome(success | failure | error) → DES-0002 routing
```

CI substitutes the remote with an injectable recorded transport / fake. The kernel driver, timeouts, redaction, and outcome mapping stay in DES-0011.

### 2.2 Architectural style

Hexagonal / ports & adapters (DES-0002-A, DES-0011). Core owns the protocol and driver. These adapters own urllib transport, provider URLs, status maps, and secret resolution. The adapters are synchronous; polling cadence stays in the kernel driver.

### 2.3 High-level components

| Component | Placement | Responsibility |
|---|---|---|
| `GitHubActionsExternalJobs` | `adapters/external_jobs/github_actions.py` | `workflow_dispatch`, run-id lookup, poll map, logs zip, cancel |
| `HttpJobExternalJobs` | `adapters/external_jobs/http_job.py` | Templated HTTP start/poll/logs/cancel, JSON-path-lite mapping |
| Shared urllib helper | `adapters/external_jobs/_http.py` | Request, status classification, header redaction, zip/text decode; injectable transport |
| Injected `SecretLookup` | adapter constructor | `secret_refs` name → value; missing → `JobError(auth)` |
| GitHub Actions fake | `tests/adapters/fakes/github_actions.py` | Recorded REST stand-in for dispatch / runs / logs / cancel |
| HTTP job fake | `tests/adapters/fakes/http_job.py` | Recorded stand-in for templated start/poll/logs/cancel |
| Contract suite | `tests/contracts/test_external_job_contract.py` | Parametrize `ADAPTERS` with fake-backed factories |
| Adapter tests | `tests/adapters/test_github_actions_jobs.py`, `tests/adapters/test_http_job.py` | TEST-GHA-* / TEST-HJP-* |

### 2.4 Design decisions

| ID | Decision | Alternatives considered | Rationale |
|---|---|---|---|
| **DES-0013-A** | Two adapters in one SDD: GitHub Actions + generic HTTP, both under `adapters/external_jobs/` | One SDD per vendor; fold HTTP into GitHub adapter | DES-0011-I requires a provider SDD; these two share urllib, secret lookup, error map, stubs, and contract factories |
| **DES-0013-B** | Transport is stdlib `urllib.request` / `urllib.error` / `urllib.parse` only | `httpx` / `requests` / PyGithub | Matches DES-0011 hard rule 1; no new runtime dependency; TEST-EXJ-01 stays meaningful |
| **DES-0013-C** | GitHub `start` = `POST .../actions/workflows/{workflow}/dispatches` with `ref` + string `inputs` from `JobSpec.inputs` (`owner`, `repo`, `workflow`, `ref` required keys) | `repository_dispatch`; Checks API | `workflow_dispatch` is the documented way to start a named workflow with inputs |
| **DES-0013-D** | Idempotency key is written as dispatch input `hextory_idempotency_key` (Q-GHA-4). Run identity is resolved by matching `display_title` / `run-name` containing that key inside a bounded lookup window (Q-GHA-3). A seen key returns the existing `JobHandle` and skips a second dispatch | Trust 204 + “latest run”; in-memory map only | `workflow_dispatch` historically returns 204 with no run id; process restart must still find the same run (DES-0011-E/H) |
| **DES-0013-E** | Prefer GitHub `return_run_details` when the API returns a run id; **always** confirm via the lookup window so retries stay idempotent (Q-GHA-1) | Lookup-only; trust response id only | Fast path when available; lookup remains the source of truth |
| **DES-0013-F** | Full GitHub `status`+`conclusion` → `JobState` table in §5.3. Unmapped tokens pass through as `str` so the kernel treats them as unknown → error (DES-0011-F) | Collapse every non-success to `failed` | Stable routing; infrastructure-looking conclusions stay explicit |
| **DES-0013-G** | `fetch_logs`: `none` issues no download; `tail(N)` downloads the Actions logs zip, concatenates members, returns ≤ N last lines; `full` stores the zip and returns `ArtifactRef` only (DES-0011-G) | Always inline full logs | Traveler stays small; N uses `clamp_tail_lines` |
| **DES-0013-H** | Token / auth secret comes only from `JobSpec.secret_refs` through injected `SecretLookup`. GitHub uses `Authorization: Bearer <token>`. Missing ref → `JobError(auth)`. Token never logged | Read `GITHUB_TOKEN` from process env inside the adapter | DES-0011 §4.2; tests inject a dict; production wiring may bind env names without the adapter hard-coding them |
| **DES-0013-I** | HTTP classification shared by both adapters: 429 and 5xx → retryable `JobError(transport)`; 403 with rate-limit remaining 0 or `Retry-After` → retryable `JobError(transport)`; 401 / other 403 → non-retryable `JobError(auth)`; 404 → non-retryable `JobError(not_found)`; other 4xx → non-retryable `JobError(start_failed\|poll_failed)`; URL/timeout → retryable `JobError(transport)` | Retry every error; fail every 403 | Kernel retries only `retryable=True` within the deadline (DES-0011 §5.1) |
| **DES-0013-J** | Generic HTTP adapter: URL templates for start/poll/logs/cancel; method defaults POST/GET/GET/POST (Q-HJP-2); auth header name + secret ref configurable; JSON-path-lite (`a.b.0.c`) extracts job id, state, and log text (Q-HJP-1) | Hard-code one vendor JSON schema; full JSONPath library | One adapter covers in-house HTTP job APIs without a new SDD per URL shape |
| **DES-0013-K** | CI: both adapters talk only to injectable recorded transports / fakes. No public network, no real tokens. Optional live smoke is manual and documented (§9 / end-of-doc) | Live calls in CI; skip contract suite | Deterministic CI; DES-0005 posture that CI must not call real accounts |
| **DES-0013-L** | Required GitHub token permissions: fine-grained **Actions: Read and write** + **Metadata: Read**; classic PAT **`repo`** (private) or **`public_repo`** (public). Contents read is optional | `admin:org`; `workflow` scope as default | Least privilege for dispatch, list/get runs, download logs, cancel |

---

## 3. Data design

### 3.1 Entities / state

| Entity | Key fields | Lifecycle |
|---|---|---|
| `JobSpec` (DES-0011) | `kind`, `inputs`, `secret_refs`, `idempotency_key`, timeouts, `log_mode` | Created by the station; contains refs only |
| GitHub `inputs` (required) | `owner`, `repo`, `workflow`, `ref`; remaining keys become workflow_dispatch `inputs` (stringified). Adapter injects `hextory_idempotency_key` | Consumed at `start` |
| HTTP adapter config | `start_url`, `poll_url`, `logs_url`, `cancel_url` templates; `auth_header`; `auth_scheme`; `secret_ref`; JSON-path-lite fields; `state_map` | Constructor / station wiring; not traveler schema |
| `JobHandle` | `adapter` (`github_actions` \| `http_job`), `job_id` (GitHub run id or remote job id), `idempotency_key` | Returned by `start`; persisted as `ArtifactRef` |
| GitHub run snapshot | `id`, `status`, `conclusion`, `display_title`, `html_url`, `run_started_at`, `updated_at` | Read on `poll` / lookup |
| `JobStatus` | DES-0011 fields; `provider_state` = `"{status}/{conclusion}"` (redacted) | `poll` / `cancel` |
| Logs zip / body | Actions: zip of per-job text files. HTTP: response body (text or JSON via path) | `fetch_logs`; `full` → artifact |
| `SecretLookup` | `Callable[[str], Optional[str]]` | Injected; values registered with kernel `Redactor` by the driver |

### 3.2 Data flow

```
station → JobSpec
  GitHubActionsExternalJobs.start:
    resolve token via SecretLookup(secret_refs)
    lookup runs in window for hextory_idempotency_key → existing run id? return handle
    else POST workflow_dispatch (ref + inputs including key)
    resolve run id (return_run_details and/or bounded lookup)
    return JobHandle(adapter="github_actions", job_id=<run_id>, key)
  poll: GET .../actions/runs/{run_id} → map status+conclusion → JobStatus
  fetch_logs: none | GET .../logs → zip → tail N | full ArtifactRef
  cancel: POST .../runs/{run_id}/cancel → poll latest status

  HttpJobExternalJobs.start:
    resolve auth secret; render start_url; POST JSON {inputs, idempotency_key}
    extract job id via JSON-path-lite; in-process + remote key → same handle
  poll / logs / cancel: render templates with {job_id} / {idempotency_key}
```

### 3.3 Persistence & retention

Handles persist on the traveler as `ArtifactRef(kind="external_job")` (DES-0011-H). GitHub run ids and HTTP job ids are safe to log. Full log zips / bodies live in adapter artifact storage (Q-PRV-1); the traveler holds the `ArtifactRef` only. Tokens are never persisted on the traveler. In-process idempotency maps are a cache; GitHub lookup-by-key and HTTP remote key handling are the restart-safe paths.

---

## 4. Interface design

### 4.1 Inbound interfaces

| Interface | Protocol | Auth | Contract summary |
|---|---|---|---|
| `ExternalJobPort` | in-process Python | n/a (adapter resolves secrets) | Same four methods as DES-0011 §4.1 |
| Adapter constructors | in-process | injected `SecretLookup` | Base URL override for stubs (`api_base`); HTTP templates + maps |

### 4.2 Outbound interfaces

| Dependency | Purpose | Failure behavior |
|---|---|---|
| GitHub Actions REST (`https://api.github.com` default; fake transport in CI) | dispatch, list/get runs, logs zip, cancel | Mapped per DES-0013-I |
| Generic HTTP job API | start / poll / logs / cancel | Mapped per DES-0013-I |
| `SecretLookup` | Resolve `secret_refs` | Missing / empty → `JobError(auth, retryable=False)`; value never echoed |
| Kernel `Redactor` | Mask secrets in strings leaving the port | DES-0011-D; adapter must not put tokens in messages |
| Local artifact dir (Q-PRV-1) | Store `full` logs | Write failure → `JobError(unknown)` |

GitHub request defaults (implementation after Approval):

- `Accept: application/vnd.github+json`
- `X-GitHub-Api-Version: 2022-11-28`
- `Authorization: Bearer <token>`
- `User-Agent: hextory-external-jobs`
- Follow logs `302` to the signed zip URL **without** forwarding `Authorization` (Q-GHA-5)

### 4.3 Events / messages

No new event topics. Traveler routing notes stay DES-0011 §4.3 (`external_job state=… outcome=… handle=…`). Metric labels stay `workflow_id` + `status` only. Adapter logs, if any, may include owner/repo/run id and never the token or `Authorization` header.

---

## 5. Component design

### 5.1 Core (pure) logic

**N/A for new core modules.** DES-0011 already owns `run_external_job`, timeouts, outcome policy, and `Redactor`. This SDD adds adapters only. `src/` gains no GitHub or HTTP client code.

### 5.2 Adapters

#### 5.2.1 `GitHubActionsExternalJobs`

**Constructor:** `GitHubActionsExternalJobs(*, secret_lookup, api_base="https://api.github.com", lookup_limit=20, lookup_window_s=900, artifact_dir=..., transport=...)`.

**`start(spec)`**

1. Require `spec.idempotency_key`; missing → `JobError(start_failed)`.
2. Read `owner`, `repo`, `workflow`, `ref` from `spec.inputs`; missing → `JobError(start_failed)`.
3. Resolve token from the first `secret_refs` entry (or a dedicated constructor ref; Q-GHA-6). Missing → `JobError(auth)`.
4. Build workflow_dispatch `inputs`: every `spec.inputs` key except `owner`/`repo`/`workflow`/`ref`, values coerced to **strings** (GitHub requires string inputs). Set `hextory_idempotency_key` to `spec.idempotency_key`. If the caller already set that input to a different value → `JobError(start_failed)`.
5. **Lookup first:** `GET /repos/{owner}/{repo}/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page={lookup_limit}`. Keep runs whose `created_at` is within `lookup_window_s` **or** whose `display_title` contains the key (window still bounds pagination: at most `lookup_limit` runs). Match `display_title` (GitHub `run-name`) containing the idempotency key. Hit → return existing handle; **no dispatch**.
6. **Dispatch:** `POST /repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches` body `{"ref": ref, "inputs": {...}}`. Optional query/body `return_run_details` when supported (DES-0013-E).
7. **Resolve run id:** if the response includes a run id, use it, then confirm the run’s title/key when the get-run payload is available. Otherwise poll the lookup endpoint with the same match rule until the run appears or the lookup window budget is exhausted → `JobError(start_failed, retryable=True)` if the dispatch was accepted but the run is not yet listed; non-retryable if dispatch itself failed.
8. Return `JobHandle(adapter="github_actions", job_id=str(run_id), idempotency_key=key)`.

The target workflow is expected to declare the input and set:

```yaml
run-name: hextory-${{ inputs.hextory_idempotency_key }}
on:
  workflow_dispatch:
    inputs:
      hextory_idempotency_key:
        required: true
        type: string
```

If `run-name` is absent, lookup cannot match; `start` fails with `JobError(start_failed)` after the lookup budget (documented operator requirement).

**`poll(handle)`**

`GET /repos/{owner}/{repo}/actions/runs/{run_id}`. Map with §5.3. Unknown handle / 404 → `JobError(not_found)`. Terminal states absorbing: a later poll returns the same `JobState`.

**`fetch_logs(handle, mode)`**

| Mode | Behavior |
|---|---|
| `none` | Return empty `JobLogs`; **no** HTTP call |
| `tail(N)` | Download logs zip; concatenate `*.txt` members in sorted name order; split lines; keep last `clamp_tail_lines(N)` lines; set `truncated` when more lines existed |
| `full` | Download logs zip; write artifact; return `JobLogs(lines=[], artifact=ArtifactRef(...))` |

Logs not yet available (run queued / 404 on logs while the run exists) → empty lines, not an error. Run missing → `JobError(not_found)`. Zip decode errors → `JobError(poll_failed)`.

**`cancel(handle)`**

If `poll` is already terminal, return that status (idempotent). Else `POST /repos/{owner}/{repo}/actions/runs/{run_id}/cancel`. `202` → poll and return latest status. `409` (already completed) → poll and return terminal status. Second `cancel` is consistent with the first.

#### 5.2.2 `HttpJobExternalJobs`

**Constructor:** templates and maps, plus `secret_lookup`, `api_base` (optional prefix), `artifact_dir`, and injectable `transport`.

| Setting | Default | Notes |
|---|---|---|
| `start_url` | required | Template; may include `{idempotency_key}` |
| `poll_url` | required | Template; `{job_id}` required |
| `logs_url` | required | Template; `{job_id}` required |
| `cancel_url` | required | Template; `{job_id}` required |
| `start_method` / `poll_method` / `logs_method` / `cancel_method` | `POST` / `GET` / `GET` / `POST` | Q-HJP-2 |
| `auth_header` | `Authorization` | |
| `auth_scheme` | `Bearer` | Empty scheme sends the raw secret as the header value |
| `secret_ref` | first `JobSpec.secret_refs` entry | Q-HJP-3 |
| `job_id_path` | `id` | JSON-path-lite into start (and optional poll) JSON |
| `state_path` | `state` | JSON-path-lite |
| `state_map` | identity for DES-0011 tokens | Provider string → `JobState` or pass-through `str` |
| `logs_path` | unset (raw body text) | If set, extract a string or list of strings from JSON |
| `idempotency_header` | `Idempotency-Key` | Also send `idempotency_key` in JSON body |

**JSON-path-lite (Q-HJP-1):** dotted segments only. Each segment is an object key or a decimal array index. No filters, wildcards, slices, or recursive descent. Missing path on start job id → `JobError(start_failed)`. Missing state path → `JobError(poll_failed, retryable=False)` (Q-HJP-4).

**`start`:** resolve secret; if in-process map hits the key, return the stored handle; else render `start_url`, send JSON `{"kind", "inputs", "idempotency_key", "labels"}` plus idempotency header; extract job id; store handle. Retry with the same key must return the same `job_id` (stub and remote are expected to honor the key).

**`poll` / `fetch_logs` / `cancel`:** render templates; apply the same `LogMode` rules as §5.2.1 (`none` skips HTTP; `tail` last N lines of decoded text; `full` artifact only). Cancel on terminal returns the terminal status.

### 5.3 Algorithms & policies

#### GitHub Actions `status` + `conclusion` → `JobState`

When `status` is not `completed`, `conclusion` is ignored (GitHub sends `null`).

| GitHub `status` | GitHub `conclusion` | `JobState` | Notes |
|---|---|---|---|
| `queued` | (`null` / any) | `queued` | |
| `requested` | (`null` / any) | `queued` | |
| `pending` | (`null` / any) | `queued` | |
| `waiting` | (`null` / any) | `queued` | Environment / concurrency wait; work is not running |
| `in_progress` | (`null` / any) | `running` | |
| `completed` | `success` | `succeeded` | |
| `completed` | `failure` | `failed` | |
| `completed` | `cancelled` | `cancelled` | |
| `completed` | `timed_out` | `timed_out` | Provider-reported; kernel deadlines still apply |
| `completed` | `startup_failure` | `failed` | |
| `completed` | `action_required` | `failed` | Needs a human on the forge; treated as job verdict |
| `completed` | `skipped` | `succeeded` | Q-GHA-2 approved default |
| `completed` | `neutral` | `succeeded` | Q-GHA-2 approved default |
| `completed` | `stale` | `failed` | |
| `completed` | `null` / missing / unknown | pass-through `str` | Kernel unknown → error |
| unknown / missing `status` | * | pass-through `str` | Kernel unknown → error |

`provider_state` records the raw `status/conclusion` pair (redacted). `exit_code` is `0` for `succeeded`, `1` for `failed`, unset otherwise.

#### Shared HTTP error map (DES-0013-I)

| Condition | `JobError.code` | `retryable` |
|---|---|---|
| HTTP 429 | `transport` | true |
| HTTP 5xx | `transport` | true |
| HTTP 403 and (`x-ratelimit-remaining: 0` or `Retry-After` present) | `transport` | true |
| HTTP 401, other 403 | `auth` | false |
| HTTP 404 | `not_found` | false |
| Other HTTP 4xx on `start` | `start_failed` | false |
| Other HTTP 4xx on `poll` / `fetch_logs` / `cancel` | `poll_failed` | false |
| DNS / connection / timeout / TLS | `transport` | true |
| Missing secret | `auth` | false |

`JobError.message` may include HTTP status and a short redacted reason. It never includes the token, `Authorization` header, or raw secret.

#### Token permissions (GitHub)

| Token type | Required | Purpose |
|---|---|---|
| Fine-grained PAT or GitHub App | Actions: **Read and write**; Metadata: **Read** | Dispatch, list/get runs, logs, cancel |
| Classic PAT | `repo` (private repositories) or `public_repo` (public only) | Same operations |
| Optional | Contents: **Read** | Confirm workflow file exists before dispatch (not required for first slice) |

The adapter does not request `admin:org`, `delete_repo`, or `workflow` (workflow-file write).

---

## 6. UI (if any)

**N/A — no UI.** Adapter + stub tests only.

```
[Visual placeholder: stub transcript]
Given a recorded GitHub fake and a JobSpec with owner/repo/workflow/ref
When start is called twice with the same idempotency key
Then one dispatch is recorded and both calls return the same run id
```

---

## 7. Assumptions and dependencies

| ID | Assumption / dependency | Risk if wrong | Mitigation |
|---|---|---|---|
| A-1 | DES-0011 port, driver, redactor, and contract suite remain the kernel contract | Adapter drift | Adapters implement the four methods only; contract suite is the gate |
| A-2 | Target workflows declare `hextory_idempotency_key` and set `run-name` to include it | Lookup cannot find the run | Operator requirement in §5.2.1; start fails closed after lookup budget |
| A-3 | `workflow_dispatch` may return 204 with no run id | Handle cannot be built from the POST alone | Bounded lookup (DES-0013-D/E) |
| A-4 | GitHub logs endpoint returns a zip (possibly after 302) | Tail/full cannot decode | TEST-GHA-07 with stub zip; decode error → `JobError` |
| A-5 | Generic HTTP APIs can return a stable job id and honor the idempotency key | Duplicate remote jobs | Contract stub requires key honor; live APIs documented as operator requirement |
| A-6 | Secret values are available to `SecretLookup` at `start` | Auth failures / redaction gaps | Missing → `JobError(auth)`; driver registers resolved values with `Redactor` |
| A-7 | Injectable recorded transports can stand in for GitHub and HTTP job APIs | CI would need network | DES-0013-K; fakes ship with the implementation slice |

---

## 8. Explicit non-goals

- **NG1:** No webhook / `workflow_run` / check-run callback ingestion. Polling remains the observation path (DES-0011 NG2).
- **NG2:** No other CI vendors or hosted job products in this SDD (no additional forge, batch, or container adapters).
- **NG3:** No GitHub Apps installation-token minting, OAuth dance, or secret-manager SDK. Callers inject `SecretLookup`.
- **NG4:** No `repository_dispatch`, Checks API, or deployment API.
- **NG5:** No third-party HTTP client libraries in these adapters.
- **NG6:** No live GitHub or remote HTTP calls from CI; no real tokens in CI.
- **NG7:** No traveler schema change, Gatekeeper fork, or new engine.
- **NG8:** No UI; no Cucumber / Gherkin toolchain.
- **NG9:** No implementation outside the authorized first slice. Webhook ingestion, other vendors, and live CI calls remain out of scope.
- **NG10:** No change to DES-0011 outcome mapping, timeout defaults, or fake adapter behavior.

---

## 9. Acceptance criteria for agent implementation

Concrete and binary. Status is **Approved** and §13 is green (2026-12-30).

| ID | Criterion | Verification method |
|---|---|---|
| AC-GHA-01 | `GitHubActionsExternalJobs` lives in `adapters/external_jobs/github_actions.py` and imports only stdlib + `src.ports` / `src.domain` types | TEST-GHA-01 |
| AC-GHA-02 | `start` reads `owner`/`repo`/`workflow`/`ref`/`inputs` from `JobSpec.inputs` and POSTs `workflow_dispatch` | TEST-GHA-02 |
| AC-GHA-03 | Same idempotency key → one dispatch and the same run id; lookup matches `run-name` inside the bounded window | TEST-GHA-03 |
| AC-GHA-04 | Every row of the §5.3 GitHub mapping table produces the listed `JobState` (or pass-through `str`) | TEST-GHA-04 |
| AC-GHA-05 | `fetch_logs` `none` performs no download; `tail(N)` returns ≤ N lines from the zip; `full` returns `ArtifactRef` and empty `lines` | TEST-GHA-05 |
| AC-GHA-06 | `cancel` is idempotent; cancel on a terminal run returns that terminal state | TEST-GHA-06 |
| AC-GHA-07 | Token is read only via `secret_refs` + `SecretLookup`; missing secret → `JobError(auth)`; token string is absent from errors, logs, and captured stub access logs that the adapter writes | TEST-GHA-07 |
| AC-GHA-08 | Stub 429 and 503 → retryable `JobError`; stub 401 and 422 → non-retryable | TEST-GHA-08 |
| AC-GHA-09 | Contract suite passes for the GitHub adapter against the recorded fake | TEST-GHA-09 |
| AC-HJP-01 | `HttpJobExternalJobs` lives in `adapters/external_jobs/http_job.py` and uses stdlib urllib only | TEST-HJP-01 |
| AC-HJP-02 | Start/poll/logs/cancel call the configured URL templates with `{job_id}` / `{idempotency_key}` substituted | TEST-HJP-02 |
| AC-HJP-03 | Auth header is built from the resolved secret; missing secret → `JobError(auth)`; secret absent from errors | TEST-HJP-03 |
| AC-HJP-04 | JSON-path-lite extracts job id and state; `state_map` maps provider tokens onto `JobState` | TEST-HJP-04 |
| AC-HJP-05 | Same idempotency key → same `job_id`; stub records one start | TEST-HJP-05 |
| AC-HJP-06 | `fetch_logs` honors `none` / `tail` / `full` | TEST-HJP-06 |
| AC-HJP-07 | `cancel` is idempotent; terminal cancel leaves state unchanged | TEST-HJP-07 |
| AC-HJP-08 | Same retryable / non-retryable HTTP classification as DES-0013-I | TEST-HJP-08 |
| AC-HJP-09 | Contract suite passes for the HTTP adapter against the recorded fake | TEST-HJP-09 |
| AC-PRV-01 | CI / pytest for these adapters uses recorded fakes and needs no real token or network | TEST-GHA-09 + TEST-HJP-09 |
| AC-PRV-02 | `src/` still imports no urllib.request, provider SDK, or `adapters` package | TEST-EXJ-01 |
| AC-PRV-03 | Behavior tests use Given/When/Then narrative in ordinary pytest | TEST-GHA-10 / TEST-HJP-10 |
| AC-PRV-04 | Optional live smoke is documented and is not invoked by CI workflows | TEST-PRV-01 (inspect `.github/workflows`) |

---

## 10. Failure modes & rework policy

| Failure mode | Detection | Immediate action | Rework loop |
|---|---|---|---|
| Workflow run conclusion `failure` | `poll` → `failed` | Station FAIL | DES-0002-H rework (DES-0011-F) |
| Run cancelled / timed_out | `poll` map | error / escalate | None |
| Dispatch accepted, run not listed in window | Lookup budget exhausted | `JobError(start_failed, retryable=True)` then kernel deadline | None |
| Duplicate start | Idempotency key + lookup | Return existing handle | None |
| Rate limit / 5xx | HTTP map | Retryable `JobError`; driver retries within deadline | None |
| Bad token / 401 | HTTP map | `JobError(auth)` → error / escalate | None |
| Logs zip missing while run exists | Empty logs | Continue; tail empty | None |
| Secret in log body | Kernel `Redactor` | Mask before port boundary | TEST-GHA-07 / TEST-HJP-03 guard adapter echo |
| Process restart mid-run | Persisted handle + GitHub get-run | Resume `poll`; start lookup finds the same key | None |
| Live smoke misconfigured | Manual operator | Skip; CI unaffected | None |

**Rework policy defaults:** unchanged from DES-0011 / DES-0002-H. Job **verdict** `failed` is rework-worthy; adapter/transport/`auth` errors escalate. Max rework stays the station/`max_rework` setting. Partial ships are forbidden.

---

## 11. Human + agent review checklist

Reviewers must check each item. Architecture-critical items require **human** sign-off.

| # | Check | Human | Agent | Critical? |
|---|---|---|---|---|
| 1 | Goals and non-goals are clear and consistent | ☑ | ☑ | Yes |
| 2 | Architecture fits hexagonal / factory rules (adapters only; `src/` pure) | ☑ | ☑ | Yes |
| 3 | Interfaces and failure modes are specified | ☑ | ☑ | Yes |
| 4 | Acceptance criteria are testable | ☑ | ☑ | Yes |
| 5 | Traceability IDs are complete and unique | ☑ | ☑ | Yes |
| 6 | Gate criteria are unambiguous | ☑ | ☑ | Yes |
| 7 | Security: secret_refs + injected lookup, token never logged, redaction | ☑ | ☑ | Yes |
| 8 | Glossary terms used consistently | ☑ | ☑ | No |
| 9 | Visuals / diagrams present or explicitly deferred | ☑ | ☑ | No |
| 10 | No implementation leakage that bypasses this SDD; Approval authorizes the first slice only | ☑ | ☑ | Yes |
| 11 | GitHub status table, idempotent run-id lookup, and token permissions acceptable | ☑ | ☑ | Yes |
| 12 | HTTP templates, JSON-path-lite, CI fake/recorded-transport posture acceptable | ☑ | ☑ | Yes |

**Sign-off**

| Role | Name | Date | Decision |
|---|---|---|---|
| Human reviewer | Marcos Blazquez | 2026-12-30 America/Santiago | **Approve** |
| Agent reviewer | Clark Bot | 2026-12-30 America/Santiago | **Approve** |

---

## 12. Traceability

| REQ ID | Description | DES IDs | TEST IDs | IMPL notes (post-approval) |
|---|---|---|---|---|
| **REQ-0024** (proposed) | Concrete ExternalJobPort providers: GitHub Actions + generic HTTP | DES-0013-A…L | TEST-GHA-01…10, TEST-HJP-01…10, TEST-PRV-01 | |
| **REQ-0023** (proposed) | External job execution from stations | DES-0013-A; DES-0011-A…K | TEST-GHA-09, TEST-HJP-09, TEST-EXJ-12 | adapters plug into the port |
| REQ-0010 | Hexagonal ports | DES-0013-A/B | TEST-GHA-01, TEST-HJP-01, TEST-EXJ-01 | urllib only in adapters |
| REQ-0012 | Traveler unchanged | DES-0011-H | TEST-GHA-03 | handle as `ArtifactRef` |
| REQ-0014 | Quality outcomes / rework | DES-0013-F; DES-0011-F | TEST-GHA-04 | mapping feeds outcome policy |
| REQ-0015 | TDD + BDD-style | DES-0013-K | TEST-GHA-09/10, TEST-HJP-09/10 | stub + contract suite |
| REQ-0018 | Factory metrics | DES-0011 §4.3 | (unchanged TEST-EXJ-11) | adapters emit no extra labels |

IDs must remain stable once Approved. New work gets new IDs; do not reuse.

---

## 13. Gate criteria (must be green before code generation)

All of the following must be true:

- [x] Status is **Approved** (both human and agent reviews recorded).
- [x] All **Critical** checklist items signed off by a human.
- [x] Every `REQ-*` maps to at least one `DES-*` and planned `TEST-*`.
- [x] Non-goals and failure/rework policy are non-empty and specific.
- [x] Acceptance criteria are binary/testable (no vague “should be good”).
- [x] No open blocking questions in §15 (or each has an approved interim decision) — **Q-GHA-1…6 / Q-HJP-1…4 / Q-PRV-1…2 accepted as approved decisions** (Marcos + Clark, 2026-12-30).
- [x] Maturity / process owners acknowledge this SDD in the workflow tracker (when tooling exists) — README / CONTRIBUTING / `config/sdd_status.json` updated.
- [x] `config/sdd_status.json` lists `"DES-0013": "Approved"` matching the Status cell.

**Only when every box is checked may agents generate implementation for these provider adapters.**

**Current state:** Status is **Approved** — §13 is **green**. First-slice GitHub Actions and HTTP ExternalJobPort providers are authorized.

---

## 14. Glossary (document-local)

| Term | Meaning in this SDD |
|---|---|
| **workflow_dispatch** | GitHub Actions REST call that starts a workflow with `ref` and string `inputs` |
| **Run id** | GitHub Actions workflow run identifier stored as `JobHandle.job_id` |
| **Lookup window** | Bounded list of recent workflow_dispatch runs used to match `run-name` to the idempotency key |
| **JSON-path-lite** | Dotted object keys and decimal array indexes; no JSONPath filters |
| **SecretLookup** | Injected callable from secret ref name to value |
| **Stub / fake** | Injectable recorded transport standing in for GitHub or a generic HTTP job API |
| **Live smoke** | Optional manual call against a real API; never part of CI |

Prefer project glossary terms from [0001-hextory-vision.md](0001-hextory-vision.md) and [0011-external-job-port.md](0011-external-job-port.md) when overlapping.

---

## 15. Open questions

Blocking questions are resolved. Dual review accepted each proposed default on 2026-12-30.

| ID | Question | Owner | Due | Resolution |
|---|---|---|---|---|
| **Q-GHA-1** | Use GitHub `return_run_details` when a run id is returned, or lookup-only? | Dual review | Before Approval | **Approved (2026-12-30):** use `return_run_details` when present, and always confirm / fall back to bounded `run-name` lookup so retries stay idempotent |
| **Q-GHA-2** | Map GitHub conclusions `skipped` and `neutral` to `succeeded` or `failed`? | Dual review | Before Approval | **Approved (2026-12-30):** both → `succeeded` (they are not failure verdicts) |
| **Q-GHA-3** | Lookup window size? | Dual review | Before Approval | **Approved (2026-12-30):** `per_page=20` most recent `workflow_dispatch` runs, and ignore runs older than 900s unless `display_title` still contains the key within those 20 |
| **Q-GHA-4** | Dispatch input name for the idempotency key? | Dual review | Before Approval | **Approved (2026-12-30):** `hextory_idempotency_key`; workflow `run-name` `hextory-${{ inputs.hextory_idempotency_key }}` |
| **Q-GHA-5** | Forward `Authorization` on the logs `302` signed URL? | Dual review | Before Approval | **Approved (2026-12-30):** do not forward; fetch the signed URL without the token |
| **Q-GHA-6** | Which `secret_refs` entry is the GitHub token? | Dual review | Before Approval | **Approved (2026-12-30):** first `JobSpec.secret_refs` entry; constructor may override with an explicit ref name |
| **Q-HJP-1** | JSON-path-lite syntax? | Dual review | Before Approval | **Approved (2026-12-30):** dotted keys + decimal indexes only (`data.items.0.id`); no filters or wildcards |
| **Q-HJP-2** | Default HTTP methods? | Dual review | Before Approval | **Approved (2026-12-30):** start `POST`, poll `GET`, logs `GET`, cancel `POST` |
| **Q-HJP-3** | HTTP auth secret selection? | Dual review | Before Approval | **Approved (2026-12-30):** constructor `secret_ref` if set, else first `JobSpec.secret_refs` entry; header `Authorization: Bearer <value>` |
| **Q-HJP-4** | Missing JSON state path on poll? | Dual review | Before Approval | **Approved (2026-12-30):** `JobError(poll_failed, retryable=False)` |
| **Q-PRV-1** | Where do `full` log artifacts land? | Dual review | Before Approval | **Approved (2026-12-30):** adapter `artifact_dir` (tests: temp dir); `ArtifactRef(kind="external_job_logs", uri=file://…, digest=sha256)` |
| **Q-PRV-2** | Live smoke controls? | Dual review | Before Approval | **Approved (2026-12-30):** manual only; env flags `HEXTORY_GHA_SMOKE=1` / `HEXTORY_HTTP_JOB_SMOKE=1`; never referenced by `.github/workflows` |

---

## 16. Revision history

| Date | Author | Change |
|---|---|---|
| 2026-12-29 | Marcos Blazquez (direction) + Clark Bot | Initial **Draft**: GitHub Actions + generic HTTP `ExternalJobPort` providers; urllib; idempotent run-id lookup; full status table; log modes; secret_refs; stub-only CI; dual review pending; no implementation |
| 2026-12-30 | Marcos Blazquez + Clark Bot | Dual review → **Approved**; Q-GHA-1…6 / Q-HJP-1…4 / Q-PRV-1…2 proposed defaults accepted as approved decisions; §13 green; first provider slice authorized |

---

## Best-practice reminders (keep this SDD healthy)

- **Clear language** — prefer concrete nouns and measurable verbs.
- **Visuals** — leave diagram placeholders until real diagrams land; never omit the slot if structure is non-trivial.
- **Consistency** — same names as DES-0011 for port types, redaction, and outcome mapping.
- **Keep current** — update status and revision history on every material change.
- **Central access** — live only under `docs/design/`; listed in README / CONTRIBUTING / `config/sdd_status.json`.
- **Collaboration** — dual review is mandatory; record dissent in open questions or changes-requested notes.
- **Future growth** — additional vendors need their own SDD; this document covers only GitHub Actions and generic HTTP.
- **Traceability** — REQ ↔ DES ↔ IMPL ↔ TEST must stay walkable after ship.

## Testing approach (required when the workflow produces code)

| Item | Guidance |
|---|---|
| TDD | Each TEST-GHA-* / TEST-HJP-* written failing first against the fake-backed adapter |
| BDD-style | Given/When/Then narrative in docstrings + section comments in ordinary pytest — **not Cucumber** |
| Testing layer | `tests/adapters/` (provider behavior), `tests/contracts/` (shared port suite), `tests/unit/` (TEST-EXJ-01 purity unchanged) |
| Network | Injectable recorded transports / fakes only in CI; no real tokens |
| Traceability | Test docstrings cite TEST-GHA-NN / TEST-HJP-NN and DES-0013-* |

### Planned TEST IDs (post-Approval)

| TEST ID | Layer | Given / When / Then |
|---|---|---|
| TEST-GHA-01 | adapters | **Given** `adapters/external_jobs/github_actions.py` **When** imports are scanned **Then** only stdlib + `src` types appear, and `urllib.request` is used |
| TEST-GHA-02 | adapters | **Given** a recorded fake and `JobSpec.inputs` with owner/repo/workflow/ref/extra **When** `start` runs **Then** the fake records one `workflow_dispatch` with those fields and string inputs |
| TEST-GHA-03 | adapters | **Given** a started job **When** `start` is called again with the same key, including after a new adapter instance with an empty memory map **Then** the fake records one dispatch and both handles share the run id |
| TEST-GHA-04 | adapters | **Given** fake runs for every §5.3 row **When** `poll` is called **Then** `JobState` matches the table |
| TEST-GHA-05 | adapters | **Given** a fake logs zip with 30 lines **When** `fetch_logs` uses `none` / `tail(5)` / `full` **Then** no download / 5 lines / `ArtifactRef` with empty lines |
| TEST-GHA-06 | adapters | **Given** a running fake run **When** `cancel` is called twice, and on a completed run **Then** results stay consistent and terminal state is unchanged |
| TEST-GHA-07 | adapters | **Given** `SecretLookup` with a token, and a second case with a missing ref **When** `start` runs **Then** the fake sees `Authorization: Bearer …`, the missing ref raises `JobError(auth)`, and the token string is absent from the error and adapter-emitted text |
| TEST-GHA-08 | adapters | **Given** fake 429, 503, 401, and 422 **When** `poll` or `start` runs **Then** retryable true/true/false/false with the DES-0013-I codes |
| TEST-GHA-09 | contracts | **Given** the contract suite factory for GitHub Actions bound to the fake **When** TEST-EXJ-12 cases run **Then** all pass |
| TEST-GHA-10 | adapters | **Given** DES-0013 GitHub test modules **When** inspected **Then** each test carries Given/When/Then narrative |
| TEST-HJP-01 | adapters | **Given** `adapters/external_jobs/http_job.py` **When** imports are scanned **Then** only stdlib + `src` types appear |
| TEST-HJP-02 | adapters | **Given** templates containing `{job_id}` and `{idempotency_key}` **When** the four methods run **Then** the fake sees the rendered URLs and default methods |
| TEST-HJP-03 | adapters | **Given** a resolved secret and a missing secret **When** `start` runs **Then** the configured auth header is sent, missing secret raises `JobError(auth)`, and the secret is absent from errors |
| TEST-HJP-04 | adapters | **Given** JSON `{"data":{"id":"j1","state":"ok"}}` and paths `data.id` / `data.state` with `state_map` **When** start+poll run **Then** handle id is `j1` and state maps to the configured `JobState` |
| TEST-HJP-05 | adapters | **Given** two `start` calls with the same key **When** the fake honors `Idempotency-Key` **Then** one remote job exists and both handles match |
| TEST-HJP-06 | adapters | **Given** a fake log body of 12 lines **When** `fetch_logs` uses `none` / `tail(3)` / `full` **Then** empty / 3 lines / `ArtifactRef` only |
| TEST-HJP-07 | adapters | **Given** a running fake job **When** `cancel` is called twice and on a terminal job **Then** cancel is idempotent |
| TEST-HJP-08 | adapters | **Given** the same HTTP error cases as TEST-GHA-08 **When** the HTTP adapter calls the fake **Then** classification matches DES-0013-I |
| TEST-HJP-09 | contracts | **Given** the contract suite factory for the HTTP adapter bound to the fake **When** TEST-EXJ-12 cases run **Then** all pass |
| TEST-HJP-10 | adapters | **Given** DES-0013 HTTP test modules **When** inspected **Then** each test carries Given/When/Then narrative |
| TEST-PRV-01 | adapters | **Given** `.github/workflows` **When** scanned **Then** no job sets live-smoke flags or calls `api.github.com` for these adapters |

### First implementation slice (authorized after Approval)

§13 is green. The authorized first slice:

1. Add `adapters/external_jobs/github_actions.py`, `adapters/external_jobs/http_job.py`, and a shared urllib helper with injectable transport.
2. Add recorded fakes and parametrize `tests/contracts/test_external_job_contract.py` with both adapters.
3. Add TEST-GHA-01…10, TEST-HJP-01…10, and TEST-PRV-01.
4. Document optional manual live smoke behind `HEXTORY_GHA_SMOKE=1` / `HEXTORY_HTTP_JOB_SMOKE=1` (never CI).
5. Leave webhook ingestion, other vendors, `src/` HTTP clients, and traveler schema unchanged.

---

## Review records

Dual Approval recorded: human Approve (Marcos Blazquez, 2026-12-30 America/Santiago — proposed defaults accepted) + agent Approve (Clark Bot, 2026-12-30 America/Santiago — checklist pass; [DES-0013-agent-review-20261230.md](reviews/DES-0013-agent-review-20261230.md)). Q-GHA-1…6 / Q-HJP-1…4 / Q-PRV-1…2 proposed defaults accepted as approved decisions. §13 is green; the first GitHub Actions and HTTP ExternalJobPort provider slice is authorized.
