# DES-0012 — Station-kind catalog and HumanReviewPort

| Field | Value |
|---|---|
| **Doc ID** | DES-0012 |
| **Title** | Station-kind catalog (`hextory.station_kind@0.1`) and `HumanReviewPort` |
| **Status** | **Approved** |
| **Authors** | Marcos Blazquez (direction) + Clark Bot (draft) |
| **Reviewers (human)** | Marcos Blazquez (2026-12-30 — Approve, proposed defaults accepted) |
| **Reviewers (agent)** | Clark Bot (2026-12-30 — checklist pass; see review record) |
| **Created** | 2026-12-29 |
| **Last updated** | 2026-12-30 (dual Approve) |
| **Related REQs** | REQ-0010 (hexagonal ports); REQ-0011 (open-ended registry); REQ-0012 (traveler); REQ-0014 (quality outcomes / rework); REQ-0015 (TDD + BDD-style testing); REQ-0023 (external jobs — DES-0011); proposed **REQ-0024** (station-kind catalog + human review pause/resume) |
| **Supersedes** | none |
| **Depends on** | [DES-0001](0001-hextory-vision.md) (**Approved**), [DES-0002](0002-factory-engine.md) (**Approved**), [DES-0008](0008-env-and-flow-variables.md) (**Approved**), [DES-0011](0011-external-job-port.md) (**Approved**); related: [DES-0006](0006-factory-observability.md) / [DES-0010](0010-operated-observability.md) for metrics and journeys |
| **Implementation** | **Authorized** for the first station-kind catalog + `HumanReviewPort` slice per §9 / §13 and the end-of-doc slice list — catalog export, `validate_node_config`, additive `node_meta`, CLI `hextory station-kinds --format json`, pause/resume, fake adapter, TEST-SKC-* / TEST-HRV-* |

---

## 0. Document posture

This SDD (now **Approved**) is the design gate for two public-kernel gaps that show up as soon as visual workflow authoring tools try to draw graphs the engine already runs:

1. Stations are executable, but they are not **described**. `src/graphs/registry.py` stores `node_id → fn(DigitalTraveler)`. There is no station-kind catalog, no per-node config schema, and no human-readable node `description`. The only human text on a graph today is `Edge.label`. Quality knobs (`max_rework`, `stop_on_repeated_defect`, `non_retryable_codes`, `eval_port`) are Python arguments on `run_quality` / graph builders, not declared config.
2. There is no **human-in-the-loop port**. A run cannot pause at a station, checkpoint, and resume when a person approves, requests rework, or rejects.

This SDD specifies a versioned, language-neutral catalog contract (`hextory.station_kind@0.1`), additive per-node instance metadata, and a provider-agnostic `HumanReviewPort`. Concrete review providers, authoring UI, and orchestrator escalation (`ask_orchestrator`) are out of scope.

**Dual review complete (2026-12-30 America/Santiago).** Marcos Blazquez + Clark Bot **Approve**. §13 is green; the first implementation slice is authorized under the hard rules below. Q-SKC-1…11 proposed defaults are accepted as approved decisions.

**Hard rules (must survive into any future build):**

1. Catalog and port live in `src/` as plain data + protocols. No UI toolkit, review-provider SDK, or HTTP client under `src/` (TEST-0010 extended).
2. Catalog JSON is **plain data**: `id`, `display_name`, one-line `description`, config field schemas, and `outcomes[]` with `id` + human `label`. **No colors, port letters, icons, or other presentation** in the kernel.
3. Seed kinds come **only** from what exists on `main` plus the new `human_review` kind: `assembly`, `quality`, `packaging`, `external_job`, `human_review`.
4. Outcome ports map onto existing `RoutingDecision` values. Adapters never decide routing.
5. Traveler contract stays `hextory.digital_traveler@0.1`. Pause state uses reserved payload keys + `ArtifactRef`, not a new required traveler field or status.
6. `HumanReviewPort` really **pauses** the run (checkpoint) and resumes on decision. Secrets never appear in review payloads, logs, journey notes, or metric labels. Requests are idempotent and have a deadline.
7. Public kernel stays consumer-agnostic: visual workflow authoring tools consume the published catalog; this SDD names no private product.

---

## 1. Introduction / overview

### 1.1 Problem statement

On `main` today:

- `WorkflowDefinition.nodes` is `dict[str, NodeFn]` where `NodeFn = Callable[[DigitalTraveler], DigitalTraveler]`. Registration is `register_node(node_id, fn)`.
- `Edge` carries `source`, `target`, optional `on_status` / `on_decision`, and `label`. Only `label` is human text, and it describes an edge, not a station.
- Departments (`run_assembly`, `run_quality`, `run_packaging`) and the DES-0011 external-job station exist as callables. Their configurable knobs are code arguments (`stop_on_repeated_defect`, `non_retryable_codes`, `eval_port`, `JobSpec` fields). `WorkflowDefinition.max_rework` is a workflow-level override, not a declared quality-node field.
- Visual workflow authoring tools therefore invent kind names, form fields, and outcome ports **outside** the kernel, then try to keep that private copy in sync with Python.
- No port requests a human decision, waits with a deadline, or checkpoints a paused traveler.

Without a public catalog and a human-review port, authoring tools fork the station vocabulary, config forms drift from runtime, and human gates are hand-rolled beside Gatekeeper.

### 1.2 Goals

- **G1 (REQ-0024 / REQ-0011):** A versioned station-kind catalog contract `hextory.station_kind@0.1` (JSON Schema + vectors under `docs/contracts/`) that is plain data tools can render with no private copy.
- **G2:** Each kind declares stable `id`, `display_name`, one-line `description`, `config_fields[]`, `outcomes[]` (`id` + human `label` mapped onto `RoutingDecision`), and `backed_by` (existing department / port).
- **G3:** Each config field declares `key`, `type` (`int` \| `bool` \| `string` \| `enum` \| `string_list`), `default`, `min`/`max` where applicable, `enum_values` for enum, `required`, short `help`, `advanced` (progressive disclosure), and `secret_ref_allowed`.
- **G4:** Seed kinds strictly from existing stations: assembly, quality (PASS/FAIL → rework/escalate; `ReworkStopReason` `exhausted` / `repeated_defect` / `non_retryable`), packaging, external_job (DES-0011 `JobSpec` fields; outcomes success/failure/error), plus new `human_review`.
- **G5:** Additive per-node instance `config` + optional `description` on `WorkflowDefinition`. Legacy nodes without metadata keep current behavior. Traveler stays `@0.1`.
- **G6 (REQ-0010):** A `HumanReviewPort`: request review (optional `assignee` or `role`), await/poll decision with deadline, decisions `approve` / `rework` / `reject`, redaction, idempotency, pure outcome mapping, local fake adapter, pause via checkpoint, resume on decision.
- **G7:** A pure catalog export and first-slice CLI `hextory station-kinds --format json` so tools fetch the catalog from the kernel.
- **G8 (REQ-0015):** TEST-SKC-* and TEST-HRV-* plans with binary acceptance criteria.

### 1.3 Success definition

- Dual review Approves (or requests changes) the catalog shape, seed kinds, node-instance metadata, pause/resume semantics, and HumanReviewPort mapping without re-litigating DES-0002 / DES-0011 (**done 2026-12-30**).
- After Approval, a visual workflow authoring tool can render the palette and config forms from `hextory station-kinds --format json` (or the equivalent pure export) with no private kind table.
- A human_review station pauses, checkpoints, and resumes to PASS / rework / escalate according to the recorded decision, proven by TEST-HRV-* against `FakeHumanReview`.

### 1.4 Scope

**In scope:**

- Catalog contract, seed kinds, JSON Schema + vectors (published; Q-SKC-11).
- Per-node instance config + optional description; backward-compatible `WorkflowDefinition`.
- `HumanReviewPort`, pause/checkpoint/resume, redaction, idempotency, deadline, fake adapter.
- Pure catalog export + CLI; acceptance criteria; TEST-SKC-* / TEST-HRV-*; gate criteria; traceability.

**Out of scope:** see Explicit non-goals (§8). First-slice implementation is authorized while Status is **Approved** and §13 is green.

---

## 2. System architecture

### 2.1 Context

```
[Visual placeholder: context diagram]
Visual workflow authoring tools / CLI / tests
        │  GET catalog JSON (plain data; no presentation)
        ▼
export_station_kind_catalog()     hextory station-kinds --format json
        │
        ▼
Station-kind catalog (src/, pure)  hextory.station_kind@0.1
        │  kind id → config schema + outcomes
        ▼
WorkflowDefinition
  nodes: node_id → fn(DigitalTraveler)          ← unchanged execution
  node_meta (additive): kind, config, description
        │
        ▼
GraphRunner
  assembly / quality / packaging / external_job  ← existing
  human_review → HumanReviewPort
        │ request → checkpoint (pause) → resume on decision
        ▼
RoutingDecision (pass / rework / escalate / ship)
```

**Who calls it:** graph builders, RequestGateway, visual workflow authoring tools, CLI, tests.  
**What it calls:** `HumanReviewPort` adapters only for review I/O. Catalog export is pure.

### 2.2 Architectural style

Hexagonal / ports & adapters (DES-0002-A). The catalog is a pure domain document. `HumanReviewPort` lives in `src/ports/`; the fake adapter lives under `adapters/local/`. Pause uses the existing `Checkpointer`. No Gatekeeper fork, no second engine, no traveler schema bump.

### 2.3 High-level components

| Component | Placement | Responsibility | Department (if any) |
|---|---|---|---|
| Station-kind catalog + `export_station_kind_catalog()` | `src/domain/station_kind.py` | Seed kinds as plain data; JSON export matching `@0.1` | n/a |
| Published contract | `docs/contracts/station-kind-0.1.*` | Schema, vectors, short contract note | n/a |
| `NodeInstance` metadata | `src/graphs/registry.py` (additive) | Optional `kind`, `config`, `description` per node | n/a |
| Config validation | `src/policies/station_config.py` (pure) | Apply defaults; reject unknown keys / type errors | n/a |
| `HumanReviewPort` + value types | `src/ports/human_review.py` | `request`, `poll`, `cancel` | n/a |
| Review driver + outcome policy | `src/policies/human_review.py` (pure) | Idempotent request, deadline, redaction, map decision → routing | n/a |
| `run_human_review` station | `src/departments/human_review.py` | Pause or complete; append routing | human_review |
| Runner pause | `src/graphs/runtime.py` (additive) | Stop walking when a station checkpoints a pending review | n/a |
| `FakeHumanReview` | `adapters/local/fake_human_review.py` | Scriptable decisions, deadlines, injected errors | n/a |
| CLI export | `adapters/local/cli.py` | `hextory station-kinds --format json` | n/a |

### 2.4 Design decisions

| ID | Decision | Alternatives considered | Rationale |
|---|---|---|---|
| **DES-0012-A** | Catalog schema id **`hextory.station_kind@0.1`**; documents are `catalog` \| `station_kind` \| `node_instance` | Python-only registry metadata; OpenAPI | Language-neutral; same pattern as DES-0008 / eval-score contracts |
| **DES-0012-B** | Kind identity is `id` + `display_name` + one-line `description`. Outcomes are `{id, label, routing_decision, …}`. **No presentation** in kernel JSON | Colors / port letters in the catalog | Authoring tools own chrome; kernel owns vocabulary and routing |
| **DES-0012-C** | Config field types closed: `int`, `bool`, `string`, `enum`, `string_list`. Fields carry `default`, `min`/`max`, `enum_values`, `required`, `help`, `advanced`, `secret_ref_allowed` | JSON Schema per field; free-form types | Enough to render forms; `advanced` supports progressive disclosure without a UI in this repo |
| **DES-0012-D** | Seed kinds **only**: `assembly`, `quality`, `packaging`, `external_job`, `human_review` | Invent extra kinds for authoring convenience | Catalog describes what the kernel can run |
| **DES-0012-E** | Quality outcomes: `pass`→`pass`, `rework`→`rework`, `escalate`→`escalate`. Escalate records `ReworkStopReason` (`exhausted` / `repeated_defect` / `non_retryable`) on the traveler as today | Separate outcome id per stop reason | Matches `run_quality` routing; stop reason stays on the defect/audit, not a fourth drawn port |
| **DES-0012-F** | `external_job` outcomes: `success`→`pass`, `failure`→`rework` (DES-0002-H), `error`→`escalate`. Config fields = DES-0011 `JobSpec` / §5.4 | Collapse failure+error | DES-0011-F already distinguishes verdict vs infrastructure fault |
| **DES-0012-G** | Per-node metadata is **additive**: `WorkflowDefinition.node_meta[node_id] = {kind, config, description?}`. `nodes` remains `node_id → fn`. Missing meta → current behavior | Replace `NodeFn` with a node object | Backward compatible; traveler unchanged |
| **DES-0012-H** | Optional node `description` is instance text, distinct from `Edge.label` and from kind `description` | Reuse `Edge.label` | Stations need their own human text; edges keep theirs |
| **DES-0012-I** | `HumanReviewPort`: `request(spec) → ReviewHandle`, `poll(handle) → ReviewStatus`, `cancel(handle) → ReviewStatus`. Decisions: `approve`, `rework`, `reject` | Blocking `review()` only; webhook-only | Poll + persisted handle enables pause/resume after process restart |
| **DES-0012-J** | Human-review outcomes: `approve`→`pass`, `rework`→`rework` (FAIL-equivalent; `rework_count` increments; DES-0002-H applies), `reject`→`escalate`. Timeout / adapter error / unknown → `escalate` with `rework_count` unchanged | Treat timeout as rework | A reviewer's change request is rework-worthy; silence and infrastructure faults are not |
| **DES-0012-K** | **Park, do not spin:** on request the station checkpoints the traveler and the runner **stops**. Resume (`RequestGateway.resume`) polls; pending + before deadline → stay paused; decided → map and continue from the paused node | Poll-in-station until deadline (DES-0011 first slice) | Human waits are hours/days; holding a worker is the wrong default. DES-0011 parked work was deferred because jobs already poll quickly |
| **DES-0012-L** | Pause state without traveler `@0.2`: reserved `payload["_human_review"]` + `ArtifactRef(kind="human_review")`. Status stays the last non-terminal existing value | New `TravelerStatus.waiting_review` | Honors `@0.1` (Q-SKC-2) |
| **DES-0012-M** | Idempotency key = `sha256(traveler_id, station, attempt)` (same recipe as DES-0011-E). Repeat `request` returns the existing handle | Provider-native dedupe only | Safe retry / resume; works with the fake |
| **DES-0012-N** | Redaction reuses DES-0011 `Redactor` on instructions, comments, error messages, and routing notes. `secret_refs` on a review spec are names only | Per-adapter masking | One tested choke point |
| **DES-0012-O** | Request may carry optional `assignee` and/or `role` (hints). Kernel does not authenticate reviewers; adapters may. Empty both → unassigned queue | Mandatory assignee | First slice stays provider-agnostic |
| **DES-0012-P** | Catalog export is a **pure** function returning `@0.1` JSON. First slice adds `hextory station-kinds --format json`. Tools must not keep a private kind copy | HTTP catalog service in this SDD | CLI/export is enough for local and CI; HTTP can follow an adapter SDD |
| **DES-0012-Q** | Quality knobs become declared config: `max_rework` (int, default 3, min 0), `stop_on_repeated_defect` (bool, default false, advanced), `non_retryable_codes` (string_list, advanced), `eval_port` (string binding id, default empty, advanced). Graph builders read node config when present and keep today's kwargs as fallback | Leave knobs as code-only | Authoring tools can render the same knobs the runtime already has |
| **DES-0012-R** | `eval_port` is a string binding id, not a live port object in JSON. Empty → eval off (today's default). Wiring still injects `EvalPort` in process | New field type `port_ref` | Keeps the closed type set; process wiring stays in adapters / builders |

---

## 3. Data design

### 3.1 Entities / state

| Entity | Key fields | Lifecycle |
|---|---|---|
| Catalog (`hextory.station_kind@0.1`) | `schema`, `kinds[]` | Versioned in git; exported as JSON; immutable at runtime |
| Station kind | `id`, `display_name`, `description`, `config_fields[]`, `outcomes[]`, `backed_by` | Seed set frozen by this SDD; additive kinds need a schema amendment |
| Config field | `key`, `type`, `default`, `min`/`max`, `enum_values`, `required`, `help`, `advanced`, `secret_ref_allowed` | Declared per kind |
| Outcome | `id`, `label`, `routing_decision`; optional `quality_result`, `rework_stop_reason`, `station_outcome`, `review_decision` | Mapped by pure policy onto `RoutingDecision` |
| Node instance | `node_id`, `kind`, optional `description`, optional `config` | Lives on `WorkflowDefinition.node_meta`; omitted on legacy graphs |
| DigitalTraveler | unchanged `@0.1`; reserved `payload["_human_review"]`; `ArtifactRef(kind="human_review")` | Pause persists via existing checkpointers |
| ReviewSpec | `instructions`, `assignee?`, `role?`, `deadline_s`, `idempotency_key`, `secret_refs` (names), `traveler_id`, `station`, `attempt` | Built by the station; no secret values |
| ReviewHandle | `adapter`, `review_id`, `idempotency_key` | Serializable; safe to persist and log |
| ReviewStatus | `state` (`pending` / `decided` / `cancelled` / `timed_out`), `decision?` (`approve` / `rework` / `reject`), `comment` (redacted), `actor?` | Returned by `poll` / `cancel` |
| ReviewDecision record | decision + redacted comment + actor + timestamps | Applied once; resume is idempotent |

### 3.2 Data flow

```
[Visual placeholder: data-flow diagram]
Authoring tool
  → hextory station-kinds --format json
  → render palette (display_name, description) and forms (config_fields; hide advanced until asked)
  → write WorkflowDefinition node_meta {kind, config, description}

Run
  → RequestGateway → GraphRunner walks nodes
  → human_review station:
       resolve node config (defaults)
       request(ReviewSpec) [idempotent]
       persist ArtifactRef + payload["_human_review"] = {handle, deadline_at, station, attempt}
       append routing ENTER note "human_review pending"
       checkpoint → runner returns (non-terminal pause)
  → later resume:
       load traveler → poll(handle)
       pending & now < deadline → checkpoint, return paused
       decided → Redactor → outcome policy → PASS / rework / escalate
       deadline passed → cancel → timed_out → escalate
       clear pending flag; continue from paused node_id (not entry_node)
```

### 3.3 Persistence & retention

No new stores. Catalog JSON is generated from kernel seed data (and may be checked in as a fixture after Approval). Paused travelers persist through existing checkpointers (memory / file / Postgres / DynamoDB). Review comments persist only after redaction. Retention follows the adapter checkpointer policy. Assignee / role are opaque hints, not credentials.

Reserved payload key `payload["_human_review"]` (proposed shape):

```json
{
  "station": "legal_review",
  "attempt": 0,
  "handle": {"adapter": "fake", "review_id": "rvw_…", "idempotency_key": "…"},
  "deadline_at": "2026-12-30T15:00:00Z",
  "state": "pending"
}
```

---

## 4. Interface design

### 4.1 Inbound interfaces

| Interface | Protocol | Auth | Contract summary |
|---|---|---|---|
| `export_station_kind_catalog() -> dict` | in-process, pure | n/a | `@0.1` catalog document; first slice |
| `hextory station-kinds --format json` | CLI | local | Prints the same document to stdout; first slice |
| `docs/contracts/station-kind-0.1.schema.json` | JSON Schema 2020-12 | n/a | Published contract |
| Node instance metadata on workflow builders | in-process | n/a | Optional `kind` / `config` / `description` |
| `RequestGateway.resume(traveler_id)` | in-process / existing HTTP resume | per adapter SDD | Paused human_review: poll then continue or stay paused |
| Review decision submit | **adapter-owned** (not this SDD) | adapter | Fake adapter accepts scripted decisions in tests |

### 4.2 Outbound interfaces

| Dependency | Purpose | Failure behavior |
|---|---|---|
| `HumanReviewPort` adapter | Deliver the request; return decisions | `ReviewError` → escalate (error path); never invent `approve` |
| `Checkpointer` | Persist paused traveler | Resume requires a loadable checkpoint; missing → existing 404 / None semantics |
| `Clock` | Deadline | Injected fake in tests |
| `Redactor` (DES-0011) | Mask secrets in instructions/comments/notes | Fail closed: unredacted strings do not cross the port boundary |
| `MetricsPort` (DES-0006) | Counts of requested / decided / timed_out | Best-effort (`SafeMetrics`) |
| Secret resolution | Resolve `secret_refs` inside the adapter | Missing secret → `ReviewError(auth)`; value never echoed |

### 4.3 Events / messages

Traveler `routing_history` notes (redacted), e.g.:

- `human_review pending handle=fake:rvw_… assignee=reviewer-1`
- `human_review decision=rework outcome=rework`
- `human_review state=timed_out outcome=escalate`

No new event topics. Journey events (DES-0010) may record station `human_review` with decision `enter` while paused; traveler id stays out of metric labels. Metric labels limited to `workflow_id`, `status` (`pending` / `approve` / `rework` / `reject` / `timed_out` / `error`).

### 4.4 Port (inbound to adapters)

```python
class HumanReviewPort(Protocol):
    def request(self, spec: ReviewSpec) -> ReviewHandle: ...
    def poll(self, handle: ReviewHandle) -> ReviewStatus: ...
    def cancel(self, handle: ReviewHandle) -> ReviewStatus: ...
```

| Operation | Contract |
|---|---|
| `request` | Returns a handle for a new or existing (same idempotency key) review; raises `ReviewError(start_failed/auth/transport)` |
| `poll` | Returns current `ReviewStatus`; `decided` / `cancelled` / `timed_out` are absorbing; unknown handle → `ReviewError(not_found)` |
| `cancel` | Idempotent; on a terminal review returns the existing status; otherwise marks `cancelled` |

---

## 5. Component design

### 5.1 Core (pure) logic

- Seed catalog as frozen data structures; `export_station_kind_catalog()` returns a JSON-serializable dict that validates against `@0.1`.
- `validate_node_config(kind, config) -> resolved_config`: unknown kind or unknown key → fail closed; missing optional keys take catalog defaults; `int` clamped/rejected outside `min`/`max`; enum values must be in `enum_values`; secret-ref fields accept names matching DES-0008 identifier rules.
- `map_review_outcome(status | ReviewError) -> (RoutingDecision, notes)` — pure; adapters never route.
- `run_human_review(...)`: ENTER → request → persist pause metadata → return traveler still non-terminal. Does **not** poll to completion on the first visit (DES-0012-K).
- Runner: after a node returns, if `payload["_human_review"].state == "pending"`, checkpoint and **stop** (do not follow edges).
- Resume path: if pending human_review, start at the paused `node_id`, poll once (first slice), apply decision or stay paused.
- No new third-party imports under `src/`.

### 5.2 Adapters

| Adapter | Scope |
|---|---|
| `adapters/local/fake_human_review.py` | **In scope after Approval.** Scriptable timeline (`pending` × N then `decided` with a decision), injectable `ReviewError`, honors cancel, in-memory idempotency. Deterministic under fake clock. |
| `adapters/local/cli.py` | **In scope after Approval.** `station-kinds --format json`. Optional test helper to submit a fake decision is allowed; a product review inbox is not. |
| Future review providers | **Out of scope.** Each needs its own SDD and a shared contract suite. |

### 5.3 Algorithms & policies

| Input | Station result | DES-0002 routing |
|---|---|---|
| `approve` | PASS | `pass` → next station |
| `rework` | FAIL-equivalent | `rework_count += 1`; if under `max_rework` and not stopped → `rework` to `rework_node` (default `assembly`); else `escalate` (`exhausted`) |
| `reject` | escalate | `escalate`; `rework_count` unchanged |
| `timed_out` / `cancelled` / non-retryable `ReviewError` / unknown | error | `escalate`; `rework_count` unchanged |
| `pending` and now < deadline | pause | no routing decision beyond ENTER; runner stops |
| Quality `pass` / `rework` / `escalate` | unchanged from `run_quality` | existing edges `on_decision` |
| External job success / failure / error | unchanged from DES-0011-F | `pass` / `rework` / `escalate` |

**Deadline:** `deadline_s` default **86400** (24h), min 1, hard max **604800** (7d). Kernel evaluates expiry with injected `Clock`. On expiry the driver calls `cancel` and records `timed_out`.

**Idempotency:** same key → same handle; a decided review applied twice does not increment `rework_count` twice.

**Redaction:** instructions, comments, error messages, routing notes, and exported trajectory snippets pass `Redactor`. Catalog JSON never contains secret values.

### 5.4 Seed catalog (normative for `@0.1`)

Normative JSON is VEC-01 in [`docs/contracts/station-kind-0.1.vectors.json`](../contracts/station-kind-0.1.vectors.json). Summary:

| Kind | `display_name` | Config keys | Outcomes |
|---|---|---|---|
| `assembly` | Assembly | *(none declared; LLM remains an injected port)* | `pass` |
| `quality` | Quality | `max_rework`, `stop_on_repeated_defect`, `non_retryable_codes`, `eval_port` | `pass`, `rework`, `escalate` |
| `packaging` | Packaging | *(none)* | `ship` |
| `external_job` | External job | `kind`, `mode`, `cancel_on_timeout`, `deadline_s`, `queue_timeout_s`, `run_timeout_s`, `log_tail_lines`, `log_mode`, `secret_refs` | `success`, `failure`, `error` |
| `human_review` | Human review | `instructions`, `deadline_s`, `assignee`, `role`, `rework_node` | `approve`, `rework`, `reject` |

Quality `max_rework` default 3 matches `DEFAULT_MAX_REWORK`. When quality node `config.max_rework` is present it wins; else workflow-level `WorkflowDefinition.max_rework`; else default 3 (Q-SKC-7).

### 5.5 Per-node instance (additive)

```text
WorkflowDefinition
  nodes: dict[str, NodeFn]                 # unchanged
  edges: list[Edge]                        # unchanged; Edge.label remains edge text
  node_meta: dict[str, NodeInstance]       # NEW, default empty
```

`NodeInstance`: `kind` (required when meta present), `config` (default `{}`), `description` (optional). `register_node(node_id, fn)` stays valid. Empty `node_meta` keeps current starter PASS → shipped behavior. First slice fills seed graphs' meta so export and runtime agree (Q-SKC-8).

---

## 6. UI (if any)

**N/A — no UI.** This SDD publishes plain catalog data and a human-review port. Visual workflow authoring tools live outside this public kernel and are out of scope.

```
[Visual placeholder: CLI transcript]
$ hextory station-kinds --format json
{"schema":"hextory.station_kind@0.1","kinds":[…]}
```

Authoring tools may hide fields with `"advanced": true` until the operator expands them. That chrome is not specified here.

---

## 7. Assumptions and dependencies

| ID | Assumption / dependency | Risk if wrong | Mitigation |
|---|---|---|---|
| A-1 | Existing `RoutingDecision` values are enough for seed outcomes | A kind needs a new routing token | New token requires traveler/runtime amendment; not in this SDD |
| A-2 | Reserved payload keys are acceptable under `@0.1` (DES-0008 / DES-0010 precedent) | Consumers reject unknown payload keys | Document `_human_review` on the traveler contract after Approval |
| A-3 | `RequestGateway.resume` can be extended to continue from a paused node | Resume restarts at `entry_node` (current `run_workflow`) | DES-0012-K requires resume-from-paused-node when pause metadata is present; TEST-HRV-06 |
| A-4 | DES-0011 `Redactor` is reusable | Review comments need different patterns | Extend the same redactor; do not fork |
| A-5 | Visual workflow authoring tools can consume JSON Schema + exported catalog | Tools need presentation fields | Presentation stays in the tool; kernel stays plain data (DES-0012-B) |
| A-6 | Human review providers can implement request / poll / cancel | Some inboxes are webhook-only | Webhooks may feed `poll` later (NG2) |

---

## 8. Explicit non-goals

- **NG1:** No authoring UI, canvas, form renderer, colors, port letters, or icons in this public kernel.
- **NG2:** No concrete human-review provider (ticket inbox, chat ops, email approval). Fake adapter only.
- **NG3:** No orchestrator / `ask_orchestrator` escalation path. Escalation remains DES-0002 terminal `escalated` (Q-SKC-3).
- **NG4:** No traveler schema bump (`@0.1` stays); no new required `TravelerStatus` in the first slice.
- **NG5:** No Gatekeeper fork, no new engine, no replacement of `NodeFn` execution.
- **NG6:** No new seed kinds beyond the five named here.
- **NG7:** No secret storage; config and review specs carry secret *refs* only.
- **NG8:** No webhook ingestion in the first slice.
- **NG9:** No Cucumber / Gherkin toolchain.
- **NG10:** No authoring UI, concrete review provider, `ask_orchestrator`, traveler schema bump, or catalog presentation fields in the first implementation slice.

---

## 9. Acceptance criteria for agent implementation

Concrete and binary. Status is **Approved** and §13 is green (2026-12-30).

| ID | Criterion | Verification method |
|---|---|---|
| AC-SKC-01 | Published schema + vectors exist; every `schema_valid=true` vector validates; every `schema_valid=false` vector is rejected | TEST-SKC-01 |
| AC-SKC-02 | Seed catalog contains exactly the five kinds in §5.4, each with `id`, `display_name`, one-line `description`, `config_fields`, `outcomes` (`id`+`label`), `backed_by` | TEST-SKC-02 |
| AC-SKC-03 | Catalog JSON contains no `color`, `icon`, `port_letter`, or other presentation keys | TEST-SKC-03 |
| AC-SKC-04 | Every outcome `routing_decision` is an existing `RoutingDecision` value; quality escalate documents the three `ReworkStopReason` values; external_job maps success/failure/error; human_review maps approve/rework/reject | TEST-SKC-04 |
| AC-SKC-05 | Every config field has `key`, allowed `type`, `required`, `help`, `advanced`, `secret_ref_allowed`; `int` fields used with bounds declare `min`/`max` where §5.4 does; `enum` fields declare `enum_values` | TEST-SKC-05 |
| AC-SKC-06 | `export_station_kind_catalog()` returns a document identical to the seed catalog and valid against the schema | TEST-SKC-06 |
| AC-SKC-07 | `hextory station-kinds --format json` prints that document to stdout and exits 0 | TEST-SKC-07 |
| AC-SKC-08 | `WorkflowDefinition` accepts optional `node_meta` with `kind`, `config`, and optional `description`; graphs with empty meta still run starter PASS → shipped | TEST-SKC-08 |
| AC-SKC-09 | Unknown kind, unknown config key, wrong type, enum miss, or int out of range fails closed before the node runs | TEST-SKC-09 |
| AC-SKC-10 | Quality node config drives `max_rework`, `stop_on_repeated_defect`, `non_retryable_codes`, and `eval_port` binding; omitted config preserves today's code-arg defaults | TEST-SKC-10 |
| AC-SKC-11 | Traveler schema id remains `hextory.digital_traveler@0.1`; no new required traveler field | TEST-SKC-11 |
| AC-SKC-12 | `src/` gains no UI / provider / HTTP imports | TEST-SKC-12 + TEST-0010 |
| AC-HRV-01 | `HumanReviewPort` + value types exist in `src/ports/human_review.py` | TEST-HRV-01 |
| AC-HRV-02 | First visit to human_review requests once, checkpoints, returns non-terminal paused traveler; runner does not enter the next node | TEST-HRV-02 |
| AC-HRV-03 | Resume while `pending` and before deadline stays paused and does not create a second review | TEST-HRV-03 |
| AC-HRV-04 | `approve` → `pass` and the run continues; `rework` → rework policy; `reject` → `escalated` with `rework_count` unchanged | TEST-HRV-04 |
| AC-HRV-05 | Deadline expiry → `cancel`, `timed_out`, escalate, `rework_count` unchanged; fake clock, zero real sleeping | TEST-HRV-05 |
| AC-HRV-06 | Resume continues from the paused `node_id`, not from `entry_node` | TEST-HRV-06 |
| AC-HRV-07 | Same idempotency key → same handle; applying a decision twice does not double-increment `rework_count` | TEST-HRV-07 |
| AC-HRV-08 | Optional `assignee` and `role` are copied onto `ReviewSpec`; both empty is allowed | TEST-HRV-08 |
| AC-HRV-09 | Seeded secrets never appear in comments, notes, errors, catalog JSON, or metric labels | TEST-HRV-09 |
| AC-HRV-10 | `FakeHumanReview` passes a shared contract suite parametrizable for future adapters | TEST-HRV-10 |
| AC-HRV-11 | Behavior tests use Given/When/Then narrative in ordinary pytest | TEST-HRV-11 |
| AC-HRV-12 | Metrics facts use only allowed labels (`workflow_id`, `status`) | TEST-HRV-12 |

---

## 10. Failure modes & rework policy

| Failure mode | Detection | Immediate action | Rework loop |
|---|---|---|---|
| Authoring tool uses unknown kind / field | Config validation | Fail closed; do not start the node | Fix the workflow definition |
| Catalog export drifts from schema | TEST-SKC-01/06 | Fail CI | Repair seed data or schema via SDD revision |
| Reviewer requests changes | `poll` → `rework` | Increment `rework_count`; route to `rework_node` | DES-0002-H (`max_rework`, then escalate `exhausted`) |
| Reviewer rejects | `poll` → `reject` | `escalate` | None |
| No decision before deadline | Clock ≥ `deadline_at` | `cancel`; `timed_out`; escalate | None |
| Provider / adapter error | `ReviewError` | Escalate; do not invent approve | None |
| Duplicate request on retry / resume | Idempotency key | Return existing handle | None |
| Process restart while paused | Checkpoint + handle `ArtifactRef` | Resume polls the same handle | None |
| Secret leak in comment or instructions | Redactor | Mask before crossing the port boundary | TEST-HRV-09 guards |
| Resume restarts at entry_node | TEST-HRV-06 | Fail CI | Continue from paused node |

**Rework policy defaults:** inherit DES-0002-H. Human `rework` uses the same `max_rework` budget as quality FAIL (default 3). `reject` and timeouts escalate without burning extra budget beyond the recorded count. Partial ships are forbidden.

---

## 11. Human + agent review checklist

Reviewers must check each item. Architecture-critical items require **human** sign-off.

| # | Check | Human | Agent | Critical? |
|---|---|---|---|---|
| 1 | Goals and non-goals are clear and consistent | ☑ | ☑ | Yes |
| 2 | Architecture fits hexagonal / factory rules | ☑ | ☑ | Yes |
| 3 | Interfaces and failure modes are specified | ☑ | ☑ | Yes |
| 4 | Acceptance criteria are testable | ☑ | ☑ | Yes |
| 5 | Traceability IDs are complete and unique | ☑ | ☑ | Yes |
| 6 | Gate criteria are unambiguous | ☑ | ☑ | Yes |
| 7 | Security / privacy: redaction, secret refs, assignee/role are hints not credentials | ☑ | ☑ | Yes |
| 8 | Glossary terms used consistently | ☑ | ☑ | No |
| 9 | Visuals / diagrams present or explicitly deferred | ☑ | ☑ | No |
| 10 | No implementation leakage; catalog has no presentation; no private product names | ☑ | ☑ | Yes |
| 11 | Seed kinds match `main` + `human_review` only | ☑ | ☑ | Yes |
| 12 | Pause/resume and `@0.1` traveler posture acceptable | ☑ | ☑ | Yes |
| 13 | Open questions each have a proposed default | ☑ | ☑ | Yes |

**Sign-off**

| Role | Name | Date | Decision |
|---|---|---|---|
| Human reviewer | Marcos Blazquez | 2026-12-30 America/Santiago | **Approve** |
| Agent reviewer | Clark Bot | 2026-12-30 America/Santiago | **Approve** |

---

## 12. Traceability

| REQ ID | Description | DES IDs | TEST IDs | IMPL notes (post-approval) |
|---|---|---|---|---|
| **REQ-0024** (proposed) | Station-kind catalog + human review pause/resume | DES-0012-A…R | TEST-SKC-01…12, TEST-HRV-01…12 | first slice: catalog, node_meta, CLI, HumanReviewPort, fake adapter |
| REQ-0010 | Hexagonal ports | DES-0012-I/N/P | TEST-HRV-01/10, TEST-SKC-12, TEST-0010 | port in `src/ports`; export pure |
| REQ-0011 | Open-ended registry | DES-0012-D/G | TEST-SKC-02/08 | catalog describes kinds; registry stays open |
| REQ-0012 | Traveler unchanged | DES-0012-L | TEST-SKC-11, TEST-HRV-02 | reserved payload + ArtifactRef |
| REQ-0014 | Quality outcomes / rework | DES-0012-E/J | TEST-SKC-04/10, TEST-HRV-04 | human rework shares max_rework |
| REQ-0015 | TDD + BDD-style | DES-0012-A | TEST-SKC-01, TEST-HRV-11 | schema vectors + Given/When/Then |
| REQ-0023 | External jobs | DES-0012-F/R | TEST-SKC-02/04 | JobSpec fields declared as config |

IDs must remain stable once Approved. New work gets new IDs; do not reuse.

---

## 13. Gate criteria (must be green before code generation)

All of the following must be true:

- [x] Status is **Approved** (both human and agent reviews recorded).
- [x] All **Critical** checklist items signed off by a human.
- [x] Every `REQ-*` maps to at least one `DES-*` and planned `TEST-*`.
- [x] Non-goals and failure/rework policy are non-empty and specific.
- [x] Acceptance criteria are binary/testable (no vague “should be good”).
- [x] No open blocking questions in §15 (or each has an approved interim decision) — **Q-SKC-1…11 accepted as approved decisions** (Marcos + Clark, 2026-12-30).
- [x] Maturity / process owners acknowledge this SDD in the workflow tracker (when tooling exists) — README / CONTRIBUTING / `config/sdd_status.json` updated.
- [x] `config/sdd_status.json` lists `"DES-0012": "Approved"` matching the Status cell.

**Only when every box is checked may agents generate implementation for this workflow.**

**Current state:** Status is **Approved** — §13 is **green**. First-slice station-kind catalog and `HumanReviewPort` are authorized.

---

## 14. Glossary (document-local)

| Term | Meaning in this SDD |
|---|---|
| **Station kind** | A catalogued, runnable station type (`assembly`, `quality`, …) with declared config and outcomes |
| **Catalog** | The `hextory.station_kind@0.1` JSON document of seed kinds |
| **Outcome port** | A named kind result (`id` + human `label`) mapped onto a `RoutingDecision` |
| **Node instance** | One `node_id` on a workflow, optionally carrying `kind`, `config`, and `description` |
| **Advanced field** | Config field with `advanced: true`, intended for progressive disclosure in authoring tools |
| **Human review** | A station that pauses the run until a person approves, requests rework, or rejects |
| **Pause** | Checkpoint a non-terminal traveler and stop the runner until resume |
| **Assignee / role** | Optional hints on a review request; not authentication |
| **Plain data** | Catalog JSON with vocabulary and schemas only — no presentation |

Prefer project glossary terms from [0001-hextory-vision.md](0001-hextory-vision.md), [0002-factory-engine.md](0002-factory-engine.md), and [0011-external-job-port.md](0011-external-job-port.md) when overlapping.

---

## 15. Open questions

| ID | Question | Owner | Due | Resolution |
|---|---|---|---|---|
| **Q-SKC-1** | First-slice wait: park-and-resume (checkpoint, return) vs poll-in-station until deadline? | Marcos | Before Approval (blocking unless interim accepted) | **Approved (2026-12-30):** park-and-resume (DES-0012-K). Poll-in-station is not the default for human waits. |
| **Q-SKC-2** | Pause storage: reserved `payload["_human_review"]` + `ArtifactRef` vs a new `TravelerStatus` / `@0.2` field? | Marcos | Before Approval (or accept interim) | **Approved (2026-12-30):** reserved `payload["_human_review"]` + `ArtifactRef(kind="human_review")`; traveler stays `@0.1`; status remains the last non-terminal value. |
| **Q-SKC-3** | Should escalation call an orchestrator (`ask_orchestrator`) instead of stopping at `escalated`? | Marcos | Follow-up SDD | **Approved (2026-12-30):** out of scope. Keep DES-0002 terminal `escalated`. No `ask_orchestrator` in this SDD. |
| **Q-SKC-4** | Default human-review `deadline_s` and hard max? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** 86400s (24h) default; hard max 604800s (7d). |
| **Q-SKC-5** | Does human `rework` increment `rework_count` and share quality's `max_rework` budget? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** yes — same DES-0002-H budget (default 3). `reject` / timeout do not increment. |
| **Q-SKC-6** | Resume of a paused run: poll once per `resume` call, or poll-loop until deadline inside resume? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** poll once per resume; still pending → return paused. Callers / operators resume again later. |
| **Q-SKC-7** | When both `WorkflowDefinition.max_rework` and quality node `config.max_rework` are set, which wins? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** node config wins when present; else workflow override; else default 3. |
| **Q-SKC-8** | Must starter / `linear_quality_gate` fill `node_meta` in the first slice, or only accept meta when provided? | Dual review | During first impl slice | **Approved (2026-12-30):** accept meta when provided; fill seed graphs' meta in the same slice so export and runtime agree. |
| **Q-SKC-9** | If both `assignee` and `role` are set, which wins? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** both are recorded; adapters may prefer `assignee` when they can route to one person. Kernel does not drop either. |
| **Q-SKC-10** | HTTP catalog endpoint in this slice, or CLI / pure export only? | Dual review | During first impl slice | **Approved (2026-12-30):** pure export + `hextory station-kinds --format json` only. HTTP catalog is a later adapter SDD. |
| **Q-SKC-11** | Publish schema + vectors in this Draft (done) vs wait until Approval? | Dual review | This Draft | **Approved (2026-12-30):** schema + vectors stay published; runtime export is authorized with this Approval. |

---

## 16. Revision history

| Date | Author | Change |
|---|---|---|
| 2026-12-29 | Marcos Blazquez (direction) + Clark Bot | Initial **Draft**: station-kind catalog `@0.1` (schema + vectors), additive node config/description, `HumanReviewPort` pause/resume; dual review pending; implementation not authorized |
| 2026-12-30 | Marcos Blazquez + Clark Bot | Dual review → **Approved**; Q-SKC-1…11 proposed defaults accepted as approved decisions; §13 green; first station-kind catalog + `HumanReviewPort` slice authorized |

---

## Best-practice reminders (keep this SDD healthy)

- **Clear language** — prefer concrete nouns and measurable verbs.
- **Visuals** — diagram placeholders until real diagrams land.
- **Consistency** — same names as DES-0002 for traveler, departments, rework policy; DES-0011 for redaction, idempotency, fake adapters.
- **Keep current** — update status and revision history on every material change.
- **Central access** — live only under `docs/design/`; listed in README / CONTRIBUTING / `config/sdd_status.json`.
- **Collaboration** — dual review mandatory before Approval; record dissent in open questions.
- **Traceability** — REQ ↔ DES ↔ IMPL ↔ TEST must stay walkable after ship.

## Testing approach (required when the workflow produces code)

| Item | Guidance |
|---|---|
| TDD | Each TEST-SKC-* / TEST-HRV-* is written failing first, then the smallest change makes it pass |
| BDD-style | Given/When/Then narrative in docstrings + section comments in ordinary pytest — **not Cucumber** |
| Testing layer | `tests/unit/` (catalog export, config validation, outcome policy), `tests/behavior/` (pause/resume narratives), `tests/contracts/` (schema vectors + HumanReviewPort suite), `tests/adapters/` (CLI export, fake adapter) |
| Time | Fake `Clock`; no real sleeps |
| Traceability | Test docstrings cite TEST-SKC-NN / TEST-HRV-NN and DES-0012-* |

### TEST IDs (authorized)

| TEST ID | Layer | Given / When / Then |
|---|---|---|
| TEST-SKC-01 | contracts | **Given** `station-kind-0.1.vectors.json` **When** each document is validated **Then** `schema_valid=true` vectors pass and `schema_valid=false` vectors fail |
| TEST-SKC-02 | unit | **Given** the seed catalog **When** kinds are listed **Then** the ids are exactly `assembly`, `quality`, `packaging`, `external_job`, `human_review` and each kind has `display_name`, one-line `description`, `outcomes[].id` + `label` |
| TEST-SKC-03 | unit | **Given** exported catalog JSON **When** keys are walked **Then** no `color`, `icon`, `port_letter`, or presentation key appears |
| TEST-SKC-04 | unit | **Given** seed outcomes **When** mapped **Then** every `routing_decision` is a `RoutingDecision` value; quality escalate cites stop reasons `exhausted` / `repeated_defect` / `non_retryable`; external_job and human_review maps match §5.3 |
| TEST-SKC-05 | unit | **Given** every seed `config_fields[]` entry **When** inspected **Then** `key`/`type`/`required`/`help`/`advanced`/`secret_ref_allowed` are present; int bounds and enum_values match §5.4 / DES-0011 |
| TEST-SKC-06 | unit | **Given** `export_station_kind_catalog()` **When** compared to VEC-01 **Then** the documents are equal and schema-valid |
| TEST-SKC-07 | adapters | **Given** the local CLI **When** `hextory station-kinds --format json` runs **Then** stdout is the seed catalog JSON and exit code is 0 |
| TEST-SKC-08 | behavior | **Given** starter_factory with empty `node_meta` **When** a PASS run executes **Then** status is `shipped`; **Given** a node with `description` **When** the definition is inspected **Then** the description is stored on `node_meta` |
| TEST-SKC-09 | unit | **Given** node config with unknown kind / unknown key / bad enum / int above max **When** validation runs **Then** it fails closed and the node is not invoked |
| TEST-SKC-10 | behavior | **Given** a quality node config `max_rework=0` **When** quality FAILs **Then** the traveler escalates on the first FAIL; **Given** omitted config **Then** default max_rework 3 still applies |
| TEST-SKC-11 | unit | **Given** a paused or catalog-backed run **When** the traveler is serialized **Then** required `@0.1` fields are unchanged and no new required core field exists |
| TEST-SKC-12 | unit | **Given** `src/` **When** imports are scanned **Then** catalog/review modules import no adapters, UI toolkit, or HTTP client |
| TEST-HRV-01 | unit | **Given** `src/ports/human_review.py` **When** imported **Then** `HumanReviewPort`, `ReviewSpec`, `ReviewHandle`, `ReviewStatus` exist |
| TEST-HRV-02 | behavior | **Given** a workflow whose next node is human_review and a fake that stays pending **When** the run starts **Then** `request` is called once, the traveler is checkpointed, status is non-terminal, and the following node has not run |
| TEST-HRV-03 | behavior | **Given** a paused traveler and a fake still pending before deadline **When** `resume` is called **Then** the traveler stays paused and `request` is not called again |
| TEST-HRV-04 | behavior | **Given** paused reviews decided `approve` / `rework` / `reject` **When** each run resumes **Then** routing is `pass` / rework policy / `escalated`, and `reject` leaves `rework_count` unchanged |
| TEST-HRV-05 | unit | **Given** a pending review and a fake clock past `deadline_at` **When** resume runs **Then** `cancel` is called, state is `timed_out`, the traveler is `escalated`, and no real time passed |
| TEST-HRV-06 | behavior | **Given** assembly then human_review, paused after assembly **When** the review is approved and the run resumes **Then** assembly is not re-executed and packaging (or the next node) runs |
| TEST-HRV-07 | unit | **Given** a requested review **When** `request` repeats with the same key and a decision is applied twice **Then** the handle is unchanged and `rework_count` increments at most once |
| TEST-HRV-08 | unit | **Given** node config `assignee=reviewer-1` and `role=release_approver` **When** the station requests **Then** `ReviewSpec` carries both; **Given** both empty **Then** request still succeeds |
| TEST-HRV-09 | unit + behavior | **Given** a secret seeded into instructions and the reviewer comment **When** the review completes **Then** the secret appears in no comment, routing note, error, catalog export, or metric label |
| TEST-HRV-10 | contracts | **Given** the HumanReviewPort contract suite parametrized with `FakeHumanReview` **When** run **Then** request / poll / cancel cases pass |
| TEST-HRV-11 | behavior | **Given** DES-0012 behavior modules **When** inspected **Then** each test carries Given/When/Then narrative |
| TEST-HRV-12 | unit | **Given** `InMemoryMetrics` **When** reviews pause, decide, and time out **Then** counters use only `workflow_id` and `status` labels |

### First implementation slice (authorized after Approval)

§13 is green. The authorized first slice:

1. Pure catalog seed + `export_station_kind_catalog()` + config validation; TEST-SKC-01…06, TEST-SKC-09, TEST-SKC-11/12.
2. Additive `WorkflowDefinition.node_meta` + optional description; quality knobs readable from node config with today's defaults as fallback; fill seed graphs' `node_meta`; TEST-SKC-08/10.
3. CLI `hextory station-kinds --format json`; TEST-SKC-07.
4. `HumanReviewPort`, pause/resume runner+gateway changes, `FakeHumanReview`, contract suite; TEST-HRV-01…12.
5. Do **not** add a UI, a concrete review provider, `ask_orchestrator`, a traveler schema bump, or presentation fields on the catalog.

---

## Review records

Dual Approval recorded: human Approve (Marcos Blazquez, 2026-12-30 America/Santiago — proposed defaults accepted) + agent Approve (Clark Bot, 2026-12-30 America/Santiago — checklist pass; [DES-0012-agent-review-20261230.md](reviews/DES-0012-agent-review-20261230.md)). Q-SKC-1…11 proposed defaults accepted as approved decisions. §13 is green; the first station-kind catalog + `HumanReviewPort` slice is authorized.
