# DES-0014 — ModelPort, agent / model / branch stations, run inputs, and end-of-run actions

| Field | Value |
|---|---|
| **Doc ID** | DES-0014 |
| **Title** | ModelPort, `model_step` / `agent_step` / `branch` stations, declared run inputs, and end-of-run actions |
| **Status** | **Approved** |
| **Authors** | Marcos Blazquez (direction) + Clark Bot (draft) |
| **Reviewers (human)** | Marcos Blazquez (2026-12-30 — Approve, proposed defaults accepted) |
| **Reviewers (agent)** | Clark Bot (2026-12-30 — checklist pass; see review record) |
| **Created** | 2026-12-29 |
| **Last updated** | 2026-12-30 (dual Approve) |
| **Related REQs** | REQ-0010 (hexagonal ports); REQ-0011 (open-ended graphs); REQ-0012 (traveler); REQ-0013 (gateway / interceptors); REQ-0014 (quality outcomes / rework); REQ-0015 (TDD + BDD-style testing); REQ-0020 (env + in-flow vars, DES-0008); REQ-0021 (run bind, DES-0009); REQ-0023 (external jobs, DES-0011); proposed **REQ-0024** (runnable model / agent / branch stations, declared run inputs, end-of-run actions) |
| **Supersedes** | none — **extends** `LlmPort` (`src/ports/llm.py`) backward compatibly |
| **Depends on** | [DES-0001](0001-hextory-vision.md) (**Approved**), [DES-0002](0002-factory-engine.md) (**Approved**), [DES-0008](0008-env-and-flow-variables.md) (**Approved**), [DES-0009](0009-request-gateway-run-bind.md) (**Approved**), [DES-0011](0011-external-job-port.md) (**Approved**); related: [DES-0003](0003-workflow-studio.md) (**Draft**, authoring canvas), [DES-0006](0006-factory-observability.md) (**Approved**) / [DES-0010](0010-operated-observability.md) (**Approved**) for metrics and journeys, [DES-0012](0012-station-kind-catalog-and-human-review.md) (**Approved**, station-kind catalog — related; catalog field list frozen in §5.6; seed kinds stay the DES-0012 five until a catalog amendment) |
| **Implementation** | **Authorized** for the first slice per §9 / §13 and the end-of-doc slice list — `ModelPort` + `LlmPort` façade, `FakeModel`, `model_step`, `branch`, declared run inputs, catalog records, TEST-MDL-* / TEST-BRN-* / TEST-RIN-*. `agent_step` and end-of-run actions are authorized later slices. Provider adapters remain out of scope. |

---

## 0. Document posture

This SDD (now **Approved**) is the design gate so visual workflow authoring tools can place **agent**, **model / orchestrator**, and **branch** stations that the factory can actually run.

Today:

- `LlmPort.complete(prompt) -> str` is an optional assist on assembly / quality. It has no model id, messages, timeout, structured output, usage, or station-level routing.
- `ExternalJobPort` (DES-0011, first slice in tree) can start / poll / log / cancel long-running work, but no station kind maps a coding / task agent onto that port.
- Graphs route on traveler `status` and the last `RoutingDecision`. There is no authorable if/else on flow variables.
- Run create accepts a free-form `payload`. Trigger payloads (manual, webhook, GitHub event) are not validated against a declared input schema.
- After a terminal status, nothing optional runs (audit export, notification). Observability already never fails a run (DES-0010); end-of-run *actions* are unspecified.

This SDD specifies the **public kernel contracts** that make those stations runnable. Concrete model providers and agent providers each need their own follow-up SDD. Authoring UI remains DES-0003 (Draft).

**Dual review complete (2026-12-30 America/Santiago).** Marcos Blazquez + Clark Bot **Approve**. §13 is green; the first implementation slice is authorized under the hard rules below. Q-MDL-1/2/3, Q-AGT-1/2, Q-BRN-1/2/3, Q-RIN-1/2, Q-EOR-1, and Q-CAT-1 proposed defaults are accepted as approved decisions.

**Hard rules (must survive into any future build):**

1. Ports live in `src/ports/`; policies in `src/policies/` or `src/departments/`. No provider SDK, HTTP client, or vendor name appears under `src/` (TEST-0010 extended).
2. **Secrets never appear** in logs, journey / traveler events, metric labels, errors, usage artifacts, or end-of-run payloads. Credentials travel only as `secret_refs`. Redaction is enforced by the kernel.
3. Station outcomes map through **one pure, tested policy** per station family. Adapters never decide routing.
4. Existing `LlmPort.complete(prompt, **kwargs) -> str` callers keep working. `NullLlm` remains the default for tests.
5. Agent work is an `ExternalJobPort` job. This SDD does not invent a second long-running-job protocol.
6. Branch evaluation is a **closed, safe expression language**. No `eval`, no code execution, no attribute walks.
7. Run-input validation **fails closed** at run create. Invalid trigger payloads never enter the first station.
8. End-of-run actions **never change** the terminal status and **never fail** the run.
9. Traveler contract stays `hextory.digital_traveler@0.1`. No Gatekeeper fork. No new engine. Public kernel stays consumer- and vendor-agnostic.
10. Every new station kind is expressible in the DES-0012 station-kind catalog shape (§5.6).

---

## 1. Introduction / overview

### 1.1 Problem statement

Visual authoring tools can already sketch “call a model”, “run an agent”, and “if / else” nodes. Those nodes are not runnable against the public kernel:

- A model call cannot name a model, bound a timeout, request JSON, or record usage.
- An agent call cannot be started, awaited, or mapped to PASS / FAIL / escalate with a deadline.
- A branch cannot evaluate a flow variable without embedding code in the graph.
- A webhook or GitHub-event trigger cannot declare which fields become flow variables.
- After ship / escalate / deny, operators cannot attach a best-effort export or notification without risking the terminal verdict.

Without one SDD, each authoring client will invent private station configs, private agent façades, and private trigger bags.

### 1.2 Goals

- **G1 (REQ-0024 / REQ-0010):** Evolve `LlmPort` into **`ModelPort`**: `complete(request) -> ModelResponse`, backward compatible with `complete(prompt) -> str`.
- **G2:** `model_step` station: resolve templates via `VariableResolverPort`, call `ModelPort`, write the output into a flow variable / payload key, and map success / failure (rework) / error (escalate) through one pure policy.
- **G3:** `agent_step` station: invoke a coding / task agent as a long-running `ExternalJobPort` job; persist PR / branch URL as `ArtifactRef`; map outcomes through DES-0011’s policy.
- **G4:** `branch` station: evaluate a tiny safe expression on flow vars and route to a named outcome; a default branch is required.
- **G5:** Declared **run-input schema** on the workflow so trigger payloads map into flow vars at run create, building on DES-0009’s run bind; validation fails closed.
- **G6:** Optional **end-of-run actions** (audit record export, notification via `ExternalJobPort` / webhook) that never change terminal status and never fail the run.
- **G7:** Each new station kind is catalogued as DES-0012: `id`, `display_name`, `description`, `outcomes{id,label}`, config fields `key` / `type` / `default` / `min` / `max` / `enum_values` / `required` / `help` / `advanced`.
- **G8 (REQ-0015):** Deterministic fakes (`FakeModel`, existing `FakeExternalJobs`) so every behavior is testable offline.

### 1.3 Success definition

- Dual review Approves (or requests changes) the port shape, station contracts, expression language, run-input bind, and end-of-run rules without re-litigating DES-0002 / DES-0008 / DES-0011.
- After Approval, a workflow can run `model_step` + `branch` + declared run inputs against fakes with TEST-MDL-* / TEST-BRN-* / TEST-RIN-* green and no provider code in `src/`.
- A later model-provider or agent-provider adapter needs only to implement the published port and pass a shared contract suite.

### 1.4 Scope

**In scope:** `ModelPort` protocol and value types; backward-compatible `LlmPort` shim; `model_step` / `agent_step` / `branch` station contracts and outcome policies; safe branch expression language; declared run-input schema and trigger mapping; end-of-run action contract; DES-0012 catalog entries for the new kinds; redaction and secret-ref rules; fake adapters; planned TEST IDs.

**Out of scope:** see Explicit non-goals (§8). First-slice implementation is authorized while Status is **Approved** and §13 is green.

---

## 2. System architecture

### 2.1 Context

```
[Visual placeholder: context diagram]
Authoring client / CLI / HTTP trigger (manual, webhook, GitHub event)
        │  workflow definition + declared run_inputs + trigger payload
        ▼
RequestGateway.run  (DES-0009 bind; DES-0008 resolve)
        │  validate run_inputs → seed payload["vars"]  (fail closed)
        │  Gatekeeper(sdd_id) unchanged
        ▼
GraphRunner / registered stations
        ├── model_step  → VariableResolverPort → ModelPort.complete
        │                    └── FakeModel | <future adapters/models/…>
        ├── agent_step  → VariableResolverPort → ExternalJobPort
        │                    └── FakeExternalJobs | <future agent providers>
        ├── branch      → evaluate_branch(expr, payload["vars"]) → named outcome
        └── existing departments (assembly / quality / packaging / …)
        │
        ▼
Terminal status (shipped | escalated | denied)
        │
        ▼
End-of-run actions (best-effort; status unchanged)
        ├── audit record export
        └── notification via ExternalJobPort or webhook
```

**Who calls it:** RequestGateway / GraphRunner when a registered station runs; authoring clients when they emit catalog-shaped station configs.  
**What it does not call:** Gatekeeper policy is unchanged. Model and agent adapters never route the traveler.

### 2.2 Architectural style

Hexagonal / ports & adapters (DES-0002-A). This SDD owns:

- the **model completion boundary** (`ModelPort`);
- three **station kinds** registered on the open graph (DES-0002-C);
- **run-input bind** at create (extends DES-0008 / DES-0009);
- **end-of-run actions** after the terminal status is recorded.

Engine, traveler schema, Gatekeeper, `VariableResolverPort`, and `ExternalJobPort` remain their owning SDDs.

### 2.3 High-level components

| Component | Placement | Responsibility |
|---|---|---|
| `ModelPort` + value types | `src/ports/model.py` (or additive `src/ports/llm.py`) | `ModelRequest`, `ModelResponse`, `ModelUsage`, `ModelError`; `complete(request)` |
| `LlmPort` shim | `src/ports/llm.py` | Existing `complete(prompt) -> str` delegates to `ModelPort` when wired |
| `FakeModel` | `adapters/local/fake_model.py` | Scripted responses, usage, latency, injectable errors; deterministic |
| `run_model_step` | `src/policies/model_step.py` (pure) | Resolve → complete → write output → outcome policy |
| `run_agent_step` | `src/policies/agent_step.py` (pure) | Build `JobSpec` → DES-0011 `run_external_job` → map outputs to `ArtifactRef` |
| `evaluate_branch` | `src/policies/branch.py` (pure) | Parse + evaluate safe expressions; pick named outcome or default |
| Run-input binder | `src/policies/run_inputs.py` (pure) | Validate trigger payload against declared schema; seed flow vars |
| End-of-run runner | `src/policies/end_of_run.py` (pure driver) | After terminal status: export / notify; swallow failures |
| Station-kind catalog entries | docs / registry metadata | DES-0012 shape for `model_step`, `agent_step`, `branch` |
| Future model adapters | `adapters/models/` | Cloud and OpenAI-compatible HTTP providers — **each needs its own SDD** |
| Future agent providers | `adapters/` as `ExternalJobPort` | Each needs its own SDD |

### 2.4 Design decisions

| ID | Decision | Alternatives considered | Rationale |
|---|---|---|---|
| **DES-0014-A** | Introduce **`ModelPort.complete(request: ModelRequest) -> ModelResponse`**. Keep **`LlmPort.complete(prompt: str, **kwargs) -> str`** as a compatibility façade that wraps a one-message request and returns `ModelResponse.text` | Replace `LlmPort` in place; two unrelated ports | Existing assembly / quality assist keeps working; new stations get a typed contract |
| **DES-0014-B** | `ModelRequest` carries `model_id`, `messages` **or** `prompt_template`, `max_tokens`, `temperature`, `timeout_s`, optional `json_schema`, `secret_refs` (names only). Templates resolve through `VariableResolverPort` **before** the port is called | Resolve inside the adapter; pass raw `{{var}}` to the provider | One resolve choke point (DES-0008-D); adapters never see unresolved binds |
| **DES-0014-C** | `ModelResponse` carries `text`, optional parsed `json`, `usage` (`input_tokens`, `output_tokens`, `total_tokens`), `latency_ms`, `model_id`, `finish_reason`. Usage + latency persist as `ArtifactRef(kind="model_usage")` and an audit / journey note with **no prompt or completion body** | Inline full transcripts on the traveler; metrics-only | Traveler stays small; journeys stay payload-free (DES-0010); usage remains auditable |
| **DES-0014-D** | Secrets only via `secret_refs`. Kernel redacts prompts, completions, errors, and usage dumps before they cross logs / events / artifacts. `payload["vars"]` continues to snapshot secrets as `***` (DES-0008) | Per-adapter masking | Same rule as DES-0011-D |
| **DES-0014-E** | `model_step` outcome policy: transport / timeout / auth / unresolved bind / `ModelError` → **error** (escalate); empty text when `require_non_empty` (default true) or JSON-schema mismatch → **failure** (rework); otherwise **success** (PASS) | Treat schema mismatch as error; treat timeout as failure | Verdicts are rework-worthy; infrastructure faults are not (DES-0011-F analogy) |
| **DES-0014-F** | `agent_step` is a thin station over DES-0011: `JobSpec.kind` = provider kind; inputs include resolved `repo`, `ref`, `instructions`; `mode` `await` \| `start_only`; `deadline_s` from station config. Outcomes use DES-0011-F unchanged | New `AgentPort`; blocking in-process agent SDK | One job protocol; agent providers are ExternalJobPort providers with their own SDDs |
| **DES-0014-G** | On `succeeded` (await) or accepted `start` (`start_only`), persist provider-reported PR URL and/or branch URL as `ArtifactRef(kind="agent_pr")` / `ArtifactRef(kind="agent_branch")`. Missing URL on success is allowed (note only) unless `require_pr_url=true` (then **failure**) | Require a PR on every success; store URLs only in payload | Artifacts match traveler `@0.1`; some agent jobs produce a branch without a PR |
| **DES-0014-H** | `branch` evaluates a closed expression language: keyword `eq` / `ne` / `in` / `exists`, numeric `lt` / `lte` / `gt` / `gte`, combined with `and` / `or` / `not` (Q-BRN-1). Operands are flow-var identifiers or JSON literals. **No `eval`, no calls, no dotted paths.** First matching named branch wins; **`default` is required**. Missing var: `exists` is false; any other predicate is **error** (Q-BRN-3) | Jinja; Python `eval`; JSONPath; symbolic `==` / `!=` | Authorable, testable, fail closed; matches DES-0008 flat identifiers (Q-VAR-3) |
| **DES-0014-I** | Branch routing writes `payload["_branch_outcome"] = {station_id: outcome_id}` and records `RoutingDecision.PASS` with note `branch outcome=<id>`. Graph `Edge` gains optional `on_outcome` (Q-BRN-2, **Approved 2026-12-30**). Runtime prefers `on_outcome`, then existing `on_status` / `on_decision` | Overload `RoutingDecision` with free-form strings; encode outcome in `status` | Named outcomes stay out of the closed decision enum; existing graphs keep working |
| **DES-0014-J** | Workflow definition may declare `run_inputs[]`: `{name, type, required, default}`. Types: `string`, `number`, `boolean`, `json`. At run create, trigger payload fields map **by name** into flow vars. Missing required / type mismatch / non-identifier name → **fail closed** (deny, no station entry). Unknown trigger keys are ignored (Q-RIN-1, **Approved 2026-12-30**) | Free-form payload only; fail on unknown keys | Declared schema is the public contract; extra webhook fields must not deny a run |
| **DES-0014-K** | Trigger kinds in first slice: `manual`, `webhook`, `github_event`. Mapping is the same name-based bind; GitHub-event nested paths are **not** walked in first slice (Q-RIN-2, **Approved 2026-12-30**: top-level names only) | Per-trigger mapping language | One binder; nested event shapes wait for a follow-up |
| **DES-0014-L** | End-of-run actions run **after** terminal status is checkpointed. Failures are audited and swallowed. Actions never mutate `status`, `rework_count`, or routing verdict. Kinds: `audit_export`, `notify_job` (`ExternalJobPort` `start_only`), `notify_webhook` | Actions as ordinary stations; fail the run on notify error | Terminal verdict is the factory’s product; hooks are side effects |
| **DES-0014-M** | Each new station kind publishes a DES-0012 catalog record (§5.6). Authoring tools render inspectors from that record; they do not invent private field names | UI-only schemas | One catalog shape for canvas and kernel |
| **DES-0014-N** | Test-first with `FakeModel` + `FakeExternalJobs`. Provider adapters under `adapters/models/` (candidates: cloud model APIs, OpenAI-compatible HTTP) and agent providers are **out of scope** except the contract | Ship a first real provider now | Provider-agnostic kernel; real adapters get their own SDD |
| **DES-0014-O** | First implementation slice, after Approval, lands **`model_step` + `branch` + run inputs** before `agent_step` and end-of-run actions | All six surfaces in one PR | Unblocks authoring of the common path with the fewest new ports |

---

## 3. Data design

### 3.1 Entities / state

| Entity | Key fields | Lifecycle |
|---|---|---|
| DigitalTraveler | unchanged `hextory.digital_traveler@0.1` | created → routed → shipped / escalated / denied |
| `payload["vars"]` | DES-0008 effective map; run inputs seed in-flow names | seeded at create; updated by `model_step` / `agent_step` writes |
| `ModelRequest` | `model_id`, `messages[]` (`role`, `content`) or resolved `prompt`, `max_tokens`, `temperature`, `timeout_s`, `json_schema?`, `secret_refs[]` | built per `model_step` call; never persisted with secret values |
| `ModelResponse` | `text`, `json?`, `usage`, `latency_ms`, `model_id`, `finish_reason` | returned to the station; text/json written to the configured output key |
| `ArtifactRef(kind="model_usage")` | `uri` (`model-usage://{traveler_id}/{station}/{attempt}`), `digest` of redacted usage JSON | appended after each completion |
| `JobSpec` / `JobHandle` | DES-0011 | `agent_step` start; handle stored as `ArtifactRef(kind="external_job")` |
| `ArtifactRef(kind="agent_pr")` / `agent_branch` | `uri` = reported URL | appended on agent success when the provider reports a URL |
| `payload["_branch_outcome"]` | map `station_id → outcome_id` | written by `branch`; read by edge match |
| `run_inputs` (workflow) | `name`, `type`, `required`, `default` | declared at authoring; validated at create |
| `end_of_run[]` (workflow) | `kind`, config, `secret_refs` | declared at authoring; executed after terminal |
| `ModelError` | `code` (`timeout` / `auth` / `transport` / `invalid_request` / `schema` / `unknown`), `message` (redacted), `retryable` | raised by adapters; never contains secrets |
| `RunInputError` | `code` (`missing_required` / `type_mismatch` / `invalid_name` / `invalid_default`), `fields[]` | fail closed at create |

No new required DigitalTraveler core field. Additive `payload` keys and `ArtifactRef.kind` values stay under `@0.1`.

### 3.2 Data flow

```
[Visual placeholder: data-flow diagram]
Trigger payload + workflow.run_inputs
  → bind_run_inputs (fail closed) → flow vars
  → DES-0008 effective_vars (flow > env > defaults)
  → RequestGateway create traveler (payload["vars"] snapshot, redacted)

model_step:
  resolve prompt_template / messages via VariableResolverPort
  ModelPort.complete(ModelRequest) → ModelResponse
  write output_key into payload and payload["vars"]
  append ArtifactRef(model_usage); audit + journey note (no body)
  outcome_policy → PASS / FAIL→rework / escalate

agent_step:
  resolve repo / ref / instructions
  JobSpec(kind=provider_kind, inputs, secret_refs, deadline_s, mode)
  run_external_job (DES-0011) → StationOutcome
  on success: ArtifactRef(agent_pr and/or agent_branch) when URLs present
  DES-0011-F mapping unchanged

branch:
  evaluate_branch(branches[], default, payload["vars"])
  write payload["_branch_outcome"][station] = outcome_id
  RoutingDecision.PASS; edge on_outcome selects the next node

terminal:
  checkpoint status
  run end_of_run actions (best-effort)
```

### 3.3 Persistence, retention, security & redaction

Same checkpointer ports as DES-0002. `payload["vars"]`, artifacts, and audit persist with the traveler snapshot.

| Concern | Rule |
|---|---|
| Secrets | Station config and `ModelRequest` / `JobSpec` carry **`secret_refs` only**. Adapters resolve refs at call time. Raw values never enter workflow JSON, catalog defaults, or canvas artifacts |
| Prompts / completions | May contain sensitive run data. Persist the configured output key (needed for downstream stations). Do **not** copy full prompt or completion text into journey events, metric labels, or end-of-run notifications by default (Q-MDL-2) |
| Usage artifacts | Token counts, latency, model id, finish reason — no prompt, no completion, no secret |
| Redaction | Kernel `Redactor` (DES-0011) plus DES-0008 secret-value masking apply to `ModelError.message`, routing notes, audit detail, usage dumps, and end-of-run payloads |
| Logs / metrics | Labels limited to `workflow_id`, `station_kind`, `outcome` — never traveler id, prompt, model output, or URL |
| PII | Treat model output, agent instructions, and trigger payloads as potentially sensitive |
| Branch expressions | Expressions may name vars; evaluation errors list var **names**, never secret values |
| Run inputs | Secret-typed inputs are **not** in the first-slice type list. A trigger must not place credentials in declared run inputs; credentials stay Environment / `secret_refs` |
| End-of-run | Export and notify payloads are redacted snapshots (traveler summary + artifact URIs). Webhook secrets are `secret_refs` |

---

## 4. Interface design

### 4.1 Inbound interfaces

| Interface | Protocol | Auth | Contract summary |
|---|---|---|---|
| `RequestGateway.run` | In-process | n/a | After Approval: bind `run_inputs` then existing DES-0008 resolve |
| `POST /runs` | HTTP JSON | per adapter SDD | Same body as DES-0009; trigger fields live in `payload` |
| Authoring catalog | JSON records | n/a | DES-0012 shape (§5.6); no runtime I/O |
| In-process tests | Python API | n/a | `FakeModel` + `FakeExternalJobs` |

Gatekeeper still requires an Approved `sdd_id` for the **workflow** being run. This SDD authorizes the kernel contracts; it does not authorize unrelated workflow implementations.

### 4.2 Port sketches (illustrative — not implementation)

```python
class ModelPort(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse: ...

class LlmPort(Protocol):
    def complete(self, prompt: str, **kwargs: Any) -> str: ...
    # Compatibility: implementations MAY also satisfy ModelPort.
```

| Operation | Contract |
|---|---|
| `ModelPort.complete` | Returns `ModelResponse` or raises `ModelError`. Honors `timeout_s`. Does not log secrets. Does not route |
| `LlmPort.complete` | Unchanged signature. Shim builds `ModelRequest(messages=[{role:user, content:prompt}], model_id=kwargs.get("model_id") or default)` and returns `text` |
| `ExternalJobPort` | Unchanged DES-0011 four operations; `agent_step` is a caller |
| `VariableResolverPort` | Unchanged DES-0008; stations resolve templates before I/O |

### 4.3 Outbound interfaces

| Dependency | Purpose | Failure behavior |
|---|---|---|
| `ModelPort` | Completion | `ModelError` → `model_step` **error** |
| `ExternalJobPort` | Agent job; optional end-of-run notify | DES-0011 mapping for `agent_step`; end-of-run swallows errors |
| `VariableResolverPort` | Resolve templates and read flow vars | Undefined bind → fail closed (`model_step` / `agent_step` **error**; run-input bind denies) |
| `Clock` | Timeouts and latency | Injected; fakes in tests |
| `MetricsPort` / `JourneyPort` | Counts, durations, station notes | Best-effort (`SafeMetrics` / `SafeJourney`) |
| Secret resolution | Resolve `secret_refs` inside adapters | Missing secret → `ModelError(auth)` / `JobError(auth)`; value never echoed |
| Webhook (end-of-run) | Notification | Failure audited; run status unchanged |

### 4.4 Events / messages

- Traveler `routing_history` note: `model_step outcome=<…> model_id=<id> latency_ms=<n>` (no body).
- Traveler `routing_history` note: `agent_step` reuses DES-0011 `external_job state=… outcome=… handle=…`.
- Traveler `routing_history` note: `branch outcome=<id>`.
- Audit: `model_usage`, `agent_artifact`, `run_input_rejected`, `end_of_run` (success or swallowed failure).
- Journey: existing `kind="station"` events; `note` carries the redacted routing note only (DES-0010: no payload content).
- Metrics (proposed, low-cardinality): `hextory_model_completions_total{workflow_id,outcome}`, `hextory_model_latency_seconds{workflow_id}`, `hextory_branch_evaluations_total{workflow_id,outcome}`. Agent jobs reuse DES-0011 metrics.

No new broker topics.

---

## 5. Component design

### 5.1 Core (pure) logic

Allowed in `src/` **only after Approval** and §13 green:

- `ModelPort` protocol, value types, `ModelError`, `LlmPort` compatibility shim, `NullModel` / in-core scripted fake if kept beside `NullLlm`.
- `run_model_step`, `model_step_outcome` policy.
- `run_agent_step` wrapping DES-0011 `run_external_job`.
- `parse_branch_expr` / `evaluate_branch` (no `eval`, no `exec`, no import of user strings as code).
- `bind_run_inputs`.
- `run_end_of_run` driver with injected ports.
- Registry: `Edge.on_outcome`; `WorkflowDefinition.run_inputs` and `end_of_run` (additive).

Forbidden in `src/`:

- Provider SDKs, HTTP clients, vendor names, OS environment reads, secret-store SDKs.
- Authoring UI.
- A second job protocol for agents.

### 5.2 Adapters

| Adapter | Scope |
|---|---|
| `adapters/local/fake_model.py` | **In scope after Approval.** `FakeModel(script=...)`: exact / prefix prompt match (same idea as `ScriptedLlm`), scripted usage + latency, injectable `ModelError`, optional JSON body. Deterministic. |
| Existing `NullLlm` / `ScriptedLlm` / `EchoLlm` | Remain valid `LlmPort` implementations. After Approval they MAY gain a `ModelPort` shim. |
| Existing `FakeExternalJobs` | Reused by `agent_step` tests. Scripted success may include `outputs.pr_url` / `outputs.branch_url`. |
| `adapters/models/` (cloud model APIs, OpenAI-compatible HTTP, …) | **Out of scope.** Each candidate needs its own follow-up SDD and a shared `ModelPort` contract suite. |
| Agent providers as `ExternalJobPort` | **Out of scope.** Each provider needs its own SDD and the DES-0011 contract suite. |
| End-of-run webhook | Adapter-owned HTTP; kernel sees a small notify port or `ExternalJobPort` `kind="webhook"`. |

### 5.3 Algorithms & policies

#### 5.3.1 `model_step` outcome policy (DES-0014-E)

| Condition | Station outcome | DES-0002 routing |
|---|---|---|
| Completion ok; optional schema valid; non-empty if required | success | PASS → next station |
| Empty text when `require_non_empty` | failure | FAIL → rework (`max_rework`) |
| `json_schema` set and body fails validation | failure | FAIL → rework |
| Unresolved `{{var}}`, timeout, auth, transport, `ModelError` | error | escalate; `rework_count` unchanged |
| Unknown / unmapped adapter fault | error | escalate |

Default `suggested_rework_node` = the same `model_step` station (retry the call) unless the station config names another node.

#### 5.3.2 `agent_step` outcome policy (DES-0014-F)

Reuse DES-0011 §5.3 unchanged:

| Job result | StationOutcome | DES-0002 routing |
|---|---|---|
| `succeeded` | success | PASS |
| `failed` | failure | FAIL → rework |
| `cancelled` / `timed_out` / `JobError` / unknown | error | escalate |
| `start_only` accepted | success | PASS (handle recorded) |
| `start_only` `JobError` | error | escalate |

`require_pr_url=true` and success with no PR URL → **failure** (rework), not error.

#### 5.3.3 Branch evaluation (DES-0014-H)

Grammar (first slice):

```
expr     := or_expr
or_expr  := and_expr ( "or" and_expr )*
and_expr := not_expr ( "and" not_expr )*
not_expr := "not" not_expr | pred
pred     := exists | compare | in_list | "(" expr ")"
exists   := "exists" identifier
compare  := identifier op value
op       := "eq" | "ne" | "lt" | "lte" | "gt" | "gte"
in_list  := identifier "in" "[" value ( "," value )* "]"
value    := identifier | json_literal
```

Rules:

- Identifiers are DES-0008 flat names. Missing var: `exists` → false; any other predicate → evaluation error → station **error** (escalate), not default (fail closed; Q-BRN-3).
- Numeric ops require both sides to parse as numbers; otherwise evaluation error.
- `eq` / `ne` compare canonical JSON renderings (DES-0008 `render_value`) so `1` and `"1"` are unequal.
- Branches are an ordered list `{outcome_id, expr}`. First true expr wins. If none match, take `default`. Missing `default` is a **config error** at workflow register / run accept.
- Expression length cap: 512 characters. Token cap: 64. Exceeding either → config error.

#### 5.3.4 Run-input bind (DES-0014-J)

1. If the workflow declares no `run_inputs`, behavior is unchanged (payload passthrough + DES-0008).
2. For each declared input, read `payload[name]` then `payload["vars"][name]`.
3. If absent and `default` is set, use `default`. If absent and `required`, fail closed.
4. Coerce / check `type`. Mismatch → fail closed.
5. Write accepted values into in-flow vars **before** DES-0008 merge so they participate as in-flow (highest precedence among authored seeds; later station writes still win).
6. Denial shape matches DES-0008 resolve failure: traveler `denied`, structured error under `payload["_run_input_error"]`, no station entry. Not a Gatekeeper SDD denial.

#### 5.3.5 End-of-run (DES-0014-L)

After the runner records a terminal status and checkpoints:

1. Iterate declared actions in order.
2. Each action is attempted once (no rework loop).
3. Success or failure appends an audit event.
4. Exceptions never propagate into the run result.
5. Terminal status, `rework_count`, and last routing decision stay as they were.

### 5.4 Per-station configuration and defaults

#### `model_step`

| Setting | Type | Default | Notes |
|---|---|---|---|
| `model_id` | string | required | Opaque to the kernel; adapter interprets |
| `prompt_template` | string | required unless `messages_template` set | DES-0008 `{{var}}` |
| `messages_template` | json | unset | List of `{role, content}` templates |
| `output_key` | string | `model_output` | Identifier; written to payload and `payload["vars"]` |
| `max_tokens` | int | 1024 | min 1, max 128000 |
| `temperature` | number | 0 | min 0, max 2 |
| `timeout_s` | number | 60 | min 1, max 600 |
| `json_schema` | json | unset | When set, response must parse and validate |
| `require_non_empty` | bool | `true` | Empty → failure |
| `secret_refs` | json (string list) | `[]` | Names only |
| `rework_node` | string | this station | FAIL target |

#### `agent_step`

| Setting | Type | Default | Notes |
|---|---|---|---|
| `provider_kind` | string | required | `JobSpec.kind`; opaque |
| `repo` | string | required | Template; resolved before start |
| `ref` | string | `main` | Template |
| `instructions_template` | string | required | DES-0008 `{{var}}` |
| `deadline_s` | number | 1800 | DES-0011 default; max 86400 |
| `mode` | enum | `await` | `await` \| `start_only` |
| `cancel_on_timeout` | bool | `true` | DES-0011-J |
| `require_pr_url` | bool | `false` | Success without URL → failure when true |
| `secret_refs` | json (string list) | `[]` | Names only |
| `log_tail_lines` | int | 200 | DES-0011 |

#### `branch`

| Setting | Type | Default | Notes |
|---|---|---|---|
| `branches` | json | required | Ordered `{outcome_id, label, expr}` |
| `default_outcome` | string | required | Named outcome when no expr matches |

### 5.5 Run-input and end-of-run configuration

**Run input field:** `name` (identifier), `type` (`string` \| `number` \| `boolean` \| `json`), `required` (bool, default false), `default` (optional, must match `type`).

**End-of-run action:** `kind` (`audit_export` \| `notify_job` \| `notify_webhook`), plus kind-specific config (`export_preset`, `provider_kind`, `webhook_url_template`, `secret_refs`). All actions are optional; omitted list = no hooks.

### 5.6 DES-0012 station-kind catalog shape

DES-0012 is the related station-kind catalog. Each new kind MUST be expressible as:

```json
{
  "id": "model_step",
  "display_name": "Model step",
  "description": "Call ModelPort and write the completion into a flow variable.",
  "outcomes": [
    {"id": "success", "label": "Success"},
    {"id": "failure", "label": "Failure"},
    {"id": "error", "label": "Error"}
  ],
  "config": [
    {
      "key": "model_id",
      "type": "string",
      "required": true,
      "help": "Opaque model identifier interpreted by the wired ModelPort adapter.",
      "advanced": false
    }
  ]
}
```

Config field keys: `key`, `type`, `default`, `min`, `max`, `enum_values`, `required`, `help`, `advanced`. Unused numeric / enum slots are omitted or null.

| Kind id | display_name | outcomes |
|---|---|---|
| `model_step` | Model step | `success`, `failure`, `error` |
| `agent_step` | Agent step | `success`, `failure`, `error` |
| `branch` | Branch | one outcome per authored branch **plus** `default_outcome` (and `error` for evaluation / config faults) |

Catalog records are metadata for authoring tools. Runtime still registers ordinary graph nodes (DES-0002-C). This SDD does not implement DES-0012’s catalog store.

---

## 6. UI (if any)

**N/A — no UI in this SDD.** Inspectors and canvas nodes belong to DES-0003 (Draft). This document only requires that authoring tools emit the catalog shape in §5.6 and the station configs in §5.4.

```
[Visual placeholder: authoring transcript]
Station: model_step
  model_id: fake-scripted
  prompt_template: Summarize {{ticket_title}}
  output_key: summary
  → outcomes: success | failure | error

Station: branch
  branches: [{outcome_id: needs_agent, expr: "exists summary and summary ne \"\""}]
  default_outcome: skip_agent
```

---

## 7. Assumptions and dependencies

| ID | Assumption / dependency | Risk if wrong | Mitigation |
|---|---|---|---|
| A-1 | DES-0008 flat `{{identifier}}` is enough for first-slice templates | Authors need dotted paths | Q-VAR-3 remains; this SDD does not extend the grammar |
| A-2 | DES-0011 first slice (port + fake + driver) is available when `agent_step` is implemented | Agent station blocked | First slice of *this* SDD lands `model_step` + `branch` + run inputs first (DES-0014-O) |
| A-3 | DES-0009 run bind (**Approved**) remains the only create path | Private trigger endpoints appear | Run-input bind hooks RequestGateway create; no second inbound authority |
| A-4 | DES-0012 catalog shape stays `{id, display_name, description, outcomes, config[]}` | Catalog SDD diverges | §5.6 freezes the fields this SDD needs (Q-CAT-1); align when DES-0012 lands |
| A-5 | `Edge` can gain optional `on_outcome` without breaking existing graphs | Runtime match order surprises | Unconditional and `on_status` / `on_decision` edges keep current precedence after `on_outcome` |
| A-6 | Dual review before any implementation merge | Agents implement from Draft | Dual Approve recorded 2026-12-30; §13 green |

---

## 8. Explicit non-goals

- **NG1:** No concrete model-provider adapter (including cloud model APIs and OpenAI-compatible HTTP) in this SDD. Candidates are listed only so follow-up SDDs have a home under `adapters/models/`.
- **NG2:** No concrete agent-provider adapter and no named third-party coding-agent product in this SDD or its tests.
- **NG3:** No authoring UI or canvas implementation (DES-0003 remains Draft).
- **NG4:** No `eval`, user-supplied code, Jinja, or dotted-path binds in branch or templates.
- **NG5:** No traveler schema id bump, Gatekeeper fork, or new engine.
- **NG6:** No secret manager; ports consume `secret_refs` only.
- **NG7:** No end-of-run action that can change terminal status or fail the run.
- **NG8:** No Cucumber / Gherkin toolchain.
- **NG9:** No real cloud account deploy from an implementation PR or CI.
- **NG10:** No provider adapters, authoring UI, traveler schema bump, or nested trigger-path language in the first implementation slice. `agent_step` and end-of-run actions stay later slices.
- **NG11:** Public kernel stays consumer-agnostic. Named reviewers on this SDD are Marcos Blazquez and Clark Bot only.

---

## 9. Acceptance criteria for agent implementation

Concrete and binary. Status is **Approved** and §13 is green (2026-12-30). First-slice agents implement AC-MDL-01…10, AC-BRN-01…05, AC-RIN-01…05, AC-CAT-01, and AC-TST-01. AC-AGT-* and AC-EOR-* remain later slices.

| ID | Criterion | Verification method |
|---|---|---|
| AC-MDL-01 | `ModelPort` exists under `src/ports/`; `LlmPort.complete(prompt) -> str` still works; no provider/HTTP imports under `src/` | TEST-MDL-01 + TEST-0010 |
| AC-MDL-02 | `complete(request)` honors `model_id`, messages or resolved prompt, `max_tokens`, `temperature`, `timeout_s` | TEST-MDL-02 |
| AC-MDL-03 | Prompt / message templates resolve via `VariableResolverPort`; undefined bind never reaches the adapter | TEST-MDL-03 |
| AC-MDL-04 | Optional `json_schema`: valid body → success; invalid / non-JSON → failure (rework) | TEST-MDL-04 |
| AC-MDL-05 | Usage + latency recorded as `ArtifactRef(kind="model_usage")` and an audit / journey note with no prompt or completion body | TEST-MDL-05 |
| AC-MDL-06 | Timeout / auth / transport / `ModelError` → error / escalate; `rework_count` unchanged | TEST-MDL-06 |
| AC-MDL-07 | Empty completion with default `require_non_empty` → failure / rework | TEST-MDL-07 |
| AC-MDL-08 | Seeded secrets never appear in errors, notes, usage artifacts, journey notes, or metric labels | TEST-MDL-08 |
| AC-MDL-09 | `FakeModel` is deterministic and needs no network or keys | TEST-MDL-09 |
| AC-MDL-10 | `secret_refs` only on the request; missing secret → auth error; value never echoed | TEST-MDL-10 |
| AC-AGT-01 | `agent_step` starts an `ExternalJobPort` job with resolved repo / ref / instructions | TEST-AGT-01 |
| AC-AGT-02 | Outcomes match DES-0011-F (`succeeded`→success, `failed`→failure, cancel/timeout/error→error) | TEST-AGT-02 |
| AC-AGT-03 | `mode=await` polls to terminal; `mode=start_only` records handle and does not poll | TEST-AGT-03 |
| AC-AGT-04 | PR / branch URLs persist as `ArtifactRef`; `require_pr_url=true` and missing URL → failure | TEST-AGT-04 |
| AC-AGT-05 | Deadline default 1800s; timeout follows DES-0011 (`cancel_on_timeout` default true) | TEST-AGT-05 |
| AC-AGT-06 | Agent instructions and logs are redacted; secrets only via `secret_refs` | TEST-AGT-06 |
| AC-BRN-01 | `eq` / `ne` / `in` / `exists` / numeric compares / `and` / `or` / `not` evaluate without `eval` | TEST-BRN-01 |
| AC-BRN-02 | First matching branch wins; otherwise `default_outcome`; missing default is rejected | TEST-BRN-02 |
| AC-BRN-03 | Expression with `eval`, calls, or dotted paths is rejected at parse | TEST-BRN-03 |
| AC-BRN-04 | Missing var on a non-`exists` predicate → error / escalate (not silent default) | TEST-BRN-04 |
| AC-BRN-05 | Named outcome selects the next node via `on_outcome` | TEST-BRN-05 |
| AC-RIN-01 | Declared inputs map from trigger payload into flow vars at create | TEST-RIN-01 |
| AC-RIN-02 | Missing required or type mismatch → fail closed; no station entry | TEST-RIN-02 |
| AC-RIN-03 | Defaults apply when the trigger omits an optional input | TEST-RIN-03 |
| AC-RIN-04 | `manual`, `webhook`, and GitHub event use the same name-based bind | TEST-RIN-04 |
| AC-RIN-05 | Gatekeeper Approved-SDD check is unchanged | TEST-RIN-05 |
| AC-EOR-01 | End-of-run actions run after terminal status is recorded | TEST-EOR-01 |
| AC-EOR-02 | Action failure leaves terminal status, `rework_count`, and run result unchanged | TEST-EOR-02 |
| AC-EOR-03 | `notify_job` uses `ExternalJobPort` `start_only`; notify payloads are redacted | TEST-EOR-03 |
| AC-CAT-01 | Catalog records for the three kinds include id, display_name, description, outcomes, and config field keys listed in §5.6 | TEST-MDL-11 / review |
| AC-TST-01 | Behavior tests use Given/When/Then narrative in ordinary pytest | TEST-MDL-12 |

---

## 10. Failure modes & rework policy

| Failure mode | Detection | Immediate action | Rework loop |
|---|---|---|---|
| Model empty / schema mismatch | `model_step` policy | Station FAIL | DES-0002-H rework (`max_rework`, default 3) |
| Model timeout / auth / transport | `ModelError` | escalate | None |
| Undefined template bind | `VariableResolverPort` | `model_step` / `agent_step` error → escalate (or deny if at create) | None |
| Agent job `failed` | DES-0011 poll | Station FAIL | DES-0002-H rework |
| Agent timeout / cancel / transport | DES-0011 driver | escalate | None |
| Branch parse / missing default | Register or evaluate | Config error → deny or escalate | Fix workflow definition |
| Branch missing var | Evaluate | error → escalate | None |
| Run-input missing / type mismatch | Bind at create | Traveler `denied`; no station entry | Fix trigger payload or schema |
| End-of-run export / notify fails | Action runner | Audit; swallow | None — terminal status stands |
| Secret leak attempt | Redactor + tests | Mask before crossing boundary | TEST-MDL-08 / TEST-AGT-06 guard |
| Impl without Approved SDD / §13 green | Process / review | Reject | Dual review + status hygiene |

**Rework policy defaults:** Quality / station **FAIL** returns the traveler to the configured rework node with a structured defect report. Max rework attempts before escalation: **3** (DES-0002-H) unless the workflow overrides. Partial ships are forbidden. End-of-run failures are **not** rework.

---

## 11. Human + agent review checklist

Reviewers must check each item. Architecture-critical items require **human** sign-off. Dual review recorded 2026-12-30.

| # | Check | Human | Agent | Critical? |
|---|---|---|---|---|
| 1 | Goals and non-goals are clear and consistent | ☑ | ☑ | Yes |
| 2 | Architecture fits hexagonal / factory rules; no provider code in `src/`; no Gatekeeper fork | ☑ | ☑ | Yes |
| 3 | Interfaces and failure modes are specified | ☑ | ☑ | Yes |
| 4 | Acceptance criteria are testable | ☑ | ☑ | Yes |
| 5 | Traceability IDs are complete and unique | ☑ | ☑ | Yes |
| 6 | Gate criteria are unambiguous | ☑ | ☑ | Yes |
| 7 | Security: secret refs only, redaction, no secrets in labels / events / usage artifacts | ☑ | ☑ | Yes |
| 8 | Glossary terms used consistently | ☑ | ☑ | No |
| 9 | Visuals / diagrams present or explicitly deferred | ☑ | ☑ | No |
| 10 | No implementation leakage; no private product names; no named third-party coding-agent products | ☑ | ☑ | Yes |
| 11 | `LlmPort` backward compatibility and `ModelPort` shape acceptable | ☑ | ☑ | Yes |
| 12 | `agent_step` reuses DES-0011 rather than a new job port | ☑ | ☑ | Yes |
| 13 | Branch language is closed and fail-closed; default branch required | ☑ | ☑ | Yes |
| 14 | Run-input bind fails closed; end-of-run never changes terminal status | ☑ | ☑ | Yes |
| 15 | DES-0012 catalog shape is sufficient for the three kinds | ☑ | ☑ | Yes |

**Sign-off**

| Role | Name | Date | Decision |
|---|---|---|---|
| Human reviewer | Marcos Blazquez | 2026-12-30 America/Santiago | **Approve** |
| Agent reviewer | Clark Bot | 2026-12-30 America/Santiago | **Approve** |

---

## 12. Traceability

| REQ ID | Description | DES IDs | TEST IDs | IMPL notes (post-approval) |
|---|---|---|---|---|
| **REQ-0024** (proposed) | Runnable model / agent / branch stations, declared run inputs, end-of-run actions | DES-0014-A…O | TEST-MDL-*, TEST-AGT-*, TEST-BRN-*, TEST-RIN-*, TEST-EOR-* | |
| REQ-0010 | Hexagonal ports | DES-0014-A/F/N | TEST-MDL-01, TEST-AGT-01, TEST-0010 | ports in `src/ports`; adapters outside |
| REQ-0011 | Open-ended graphs | DES-0014-I/M | TEST-BRN-05 | register station kinds; `Edge.on_outcome` |
| REQ-0012 | Traveler unchanged | DES-0014-C/G | TEST-MDL-05, TEST-AGT-04 | artifacts + additive payload keys |
| REQ-0013 | Gateway / interceptors | DES-0014-J | TEST-RIN-01/05 | bind at create; Gatekeeper unchanged |
| REQ-0014 | Quality outcomes / rework | DES-0014-E/F | TEST-MDL-04/06/07, TEST-AGT-02 | outcome policies |
| REQ-0015 | TDD + BDD-style | DES-0014-N | TEST-MDL-09/12 | fakes + Given/When/Then |
| REQ-0020 | Env + in-flow vars | DES-0014-B/J | TEST-MDL-03, TEST-RIN-01 | resolve before I/O; seed flow vars |
| REQ-0021 | Run bind | DES-0014-J/K | TEST-RIN-04 | trigger payloads enter at create |
| REQ-0023 | External jobs | DES-0014-F/L | TEST-AGT-01…06, TEST-EOR-03 | `agent_step` + notify_job |

IDs must remain stable once Approved. New work gets new IDs; do not reuse.

---

## 13. Gate criteria (must be green before code generation)

All of the following must be true:

- [x] Status is **Approved** (both human and agent reviews recorded).
- [x] All **Critical** checklist items signed off by a human.
- [x] Every `REQ-*` maps to at least one `DES-*` and planned `TEST-*`.
- [x] Non-goals and failure/rework policy are non-empty and specific.
- [x] Acceptance criteria are binary/testable (no vague “should be good”).
- [x] No open blocking questions in §15 (or each has an approved interim decision) — **Q-MDL-1/2/3, Q-AGT-1/2, Q-BRN-1/2/3, Q-RIN-1/2, Q-EOR-1, Q-CAT-1 accepted as approved decisions** (Marcos + Clark, 2026-12-30).
- [x] Maturity / process owners acknowledge this SDD in the workflow tracker (when tooling exists) — README / CONTRIBUTING / `config/sdd_status.json` updated.
- [x] `config/sdd_status.json` lists `"DES-0014": "Approved"` matching the Status cell.

**Only when every box is checked may agents generate implementation for this workflow.**

**Current state:** Status is **Approved** — §13 is **green**. First-slice `ModelPort` + `model_step` + `branch` + run inputs is authorized. `agent_step` and end-of-run actions remain later slices.

---

## 14. Glossary (document-local)

| Term | Meaning in this SDD |
|---|---|
| **`ModelPort`** | Typed completion port: `complete(ModelRequest) -> ModelResponse` |
| **`LlmPort`** | Existing string completion façade kept for backward compatibility |
| **`model_step`** | Station that calls `ModelPort` and writes an output key |
| **`agent_step`** | Station that runs a coding / task agent as an `ExternalJobPort` job |
| **`branch`** | Station that evaluates a safe expression and emits a named outcome |
| **Run input** | Declared workflow field mapped from a trigger payload into a flow var at create |
| **End-of-run action** | Best-effort hook after terminal status; cannot change that status |
| **Station-kind catalog** | DES-0012 record shape authoring tools use to render a station |
| **`secret_refs`** | Names of secrets; never the secret values |
| **Safe expression** | Closed branch language with no code execution |

Prefer project glossary terms from [0001-hextory-vision.md](0001-hextory-vision.md) and [0002-factory-engine.md](0002-factory-engine.md) when overlapping.

---

## 15. Open questions

| ID | Question | Owner | Due | Resolution |
|---|---|---|---|---|
| **Q-MDL-1** | Keep `LlmPort.complete(prompt) -> str` as a façade over `ModelPort`, or require every caller to migrate in the first slice? | Dual review | Before Approval (blocking unless interim accepted) | **Approved (2026-12-30):** keep the façade. Existing assembly / quality assist stays on `LlmPort`. New stations use `ModelPort`. |
| **Q-MDL-2** | Persist full model completion text on the traveler, or only the configured `output_key` plus a usage artifact? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** write `output_key` (needed downstream) and `ArtifactRef(kind="model_usage")`. Do not copy prompt or raw completion into journey notes, metrics, or end-of-run payloads. |
| **Q-MDL-3** | JSON-schema mismatch: **failure** (rework) or **error** (escalate)? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** **failure** (rework). The model returned a verdict-shaped body that did not meet the contract; infrastructure faults stay **error**. |
| **Q-AGT-1** | Where do PR / branch URLs come from — `JobLogs` artifact, a provider output map on poll, or a follow-up fetch? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** provider maps optional `pr_url` / `branch_url` on the terminal poll (or start result). Station copies present URLs to `ArtifactRef`. Fake adapter scripts those fields. |
| **Q-AGT-2** | Default `agent_step` deadline: DES-0011’s 1800s, or a longer agent-oriented default? | Marcos | Before Approval (or accept interim) | **Approved (2026-12-30):** **1800s**, same as DES-0011, configurable per station, hard max 86400s. |
| **Q-BRN-1** | Expression surface: keyword ops (`eq`, `exists`) as in §5.3.3, or symbolic (`==`, `!=`)? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** keyword ops only in the first slice (easier to scan; no ambiguity with templates). |
| **Q-BRN-2** | Route named outcomes by extending `Edge` with `on_outcome`, or by overloading `RoutingDecision`? | Dual review | Before Approval (blocking unless interim accepted) | **Approved (2026-12-30):** additive `Edge.on_outcome` plus `payload["_branch_outcome"]`. Do not widen the closed `RoutingDecision` enum. |
| **Q-BRN-3** | Missing flow var during branch evaluate: take `default`, or fail closed as **error**? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** `exists` is false when missing; any other predicate on a missing var is **error** (escalate). Silent default would hide authoring mistakes. |
| **Q-RIN-1** | Unknown trigger keys: ignore, or fail closed? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** **ignore** unknown keys. Declared required fields still fail closed when missing or mistyped. |
| **Q-RIN-2** | First-slice GitHub-event mapping: top-level names only, or nested field paths? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** **top-level names only**, matching DES-0008 flat identifiers. Nested event walks need a later amendment. |
| **Q-EOR-1** | End-of-run webhook: dedicated tiny notify port, or `ExternalJobPort` `kind="webhook"` `start_only`? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** `notify_webhook` may use either; first slice implements `notify_job` via `ExternalJobPort` `start_only` and treats webhook as the same job kind when a webhook provider adapter exists. |
| **Q-CAT-1** | DES-0012 is not in tree on `main` at draft time. Freeze the catalog field list here, or wait for DES-0012? | Dual review | Before Approval (or accept interim) | **Approved (2026-12-30):** freeze the field list in §5.6 (`id`, `display_name`, `description`, `outcomes{id,label}`, config `key`/`type`/`default`/`min`/`max`/`enum_values`/`required`/`help`/`advanced`) and align wording when DES-0012 lands. |

---

## 16. Revision history

| Date | Author | Change |
|---|---|---|
| 2026-12-29 | Marcos Blazquez (direction) + Clark Bot | Initial **Draft**: `ModelPort` (backward-compatible `LlmPort`), `model_step` / `agent_step` / `branch`, declared run inputs, end-of-run actions, DES-0012 catalog shape; dual review TBD; no implementation |
| 2026-12-30 | Marcos Blazquez + Clark Bot | Dual review → **Approved**; Q-MDL-1/2/3, Q-AGT-1/2, Q-BRN-1/2/3, Q-RIN-1/2, Q-EOR-1, Q-CAT-1 proposed defaults accepted as approved decisions; §13 green; first slice (`ModelPort`, `model_step`, `branch`, run inputs) authorized |

---

## Best-practice reminders (keep this SDD healthy)

- **Clear language** — prefer concrete nouns and measurable verbs.
- **Visuals** — diagram placeholders until real diagrams land.
- **Consistency** — same names as DES-0002 for traveler, gateway, Gatekeeper; DES-0008 for `{{var}}`; DES-0011 for jobs and outcomes.
- **Keep current** — update status and revision history on every material change.
- **Central access** — live only under `docs/design/`; listed in README / CONTRIBUTING / `config/sdd_status.json`.
- **Collaboration** — dual review mandatory before Approval.
- **Future growth** — each model-provider and agent-provider adapter gets its own SDD and must pass the matching contract suite.
- **Traceability** — REQ ↔ DES ↔ IMPL ↔ TEST must stay walkable after ship.

## Testing approach (required when the workflow produces code)

| Item | Guidance |
|---|---|
| TDD | Each TEST-* written failing first against `FakeModel` / `FakeExternalJobs` |
| BDD-style | Given/When/Then narrative in docstrings + section comments in ordinary pytest — **not Cucumber** |
| Testing layer | `tests/unit/` (types, policies, expression parser, run-input bind), `tests/behavior/` (station narratives), `tests/contracts/` (ModelPort suite; ExternalJobPort suite reused) |
| Time | Fake `Clock`; no real sleeps |
| Traceability | Test docstrings cite TEST-* and DES-0014-* |

### TEST IDs (first slice implements MDL / BRN / RIN; AGT / EOR deferred)

| TEST ID | Layer | Given / When / Then |
|---|---|---|
| TEST-MDL-01 | unit | **Given** `src/` **When** imports are scanned **Then** `ModelPort` exists, `LlmPort.complete(prompt)` still returns `str`, and no provider/HTTP client is imported |
| TEST-MDL-02 | unit | **Given** `FakeModel` **When** `complete` is called with model id, messages, max tokens, temperature, timeout **Then** the fake records those fields and returns a `ModelResponse` |
| TEST-MDL-03 | behavior | **Given** `prompt_template` = `Hello {{name}}` and `name` defined / missing **When** `model_step` runs **Then** the fake sees `Hello Ada` / the station errors without calling the port |
| TEST-MDL-04 | behavior | **Given** `json_schema` requiring `{ok: boolean}` **When** the fake returns valid JSON / `{ok: "yes"}` **Then** success / failure (rework) |
| TEST-MDL-05 | unit | **Given** a completion with usage **When** `model_step` finishes **Then** the traveler has `ArtifactRef(kind="model_usage")` and audit/journey notes contain latency and token counts and do not contain the prompt or completion text |
| TEST-MDL-06 | behavior | **Given** `FakeModel` raising timeout / auth / transport **When** `model_step` runs **Then** outcome is error, traveler escalates, `rework_count` unchanged |
| TEST-MDL-07 | behavior | **Given** default `require_non_empty` and an empty completion **When** `model_step` runs **Then** outcome is failure and rework policy applies |
| TEST-MDL-08 | unit + behavior | **Given** a secret seeded into a resolved prompt and echoed by a faulty fake error **When** the station runs **Then** the secret is absent from errors, notes, usage artifacts, journey notes, and metric labels |
| TEST-MDL-09 | unit | **Given** the same `FakeModel` script twice **When** `complete` is called **Then** responses, usage, and call log match |
| TEST-MDL-10 | unit | **Given** `secret_refs=["MODEL_KEY"]` and a missing secret **When** the adapter/fake is asked to complete **Then** `ModelError(auth)` and the error text does not include a key value |
| TEST-MDL-11 | unit | **Given** catalog records for `model_step`, `agent_step`, `branch` **When** validated against §5.6 **Then** required catalog keys and config field keys are present |
| TEST-MDL-12 | behavior | **Given** DES-0014 behavior modules **When** inspected **Then** each test carries Given/When/Then narrative |
| TEST-AGT-01 | behavior | **Given** `agent_step` with templates for repo / ref / instructions **When** the station runs against `FakeExternalJobs` **Then** `start` receives a `JobSpec` with resolved inputs and `kind=provider_kind` |
| TEST-AGT-02 | behavior | **Given** fake jobs ending `succeeded` / `failed` / `timed_out` **When** `agent_step` runs in `await` **Then** PASS / FAIL+rework / escalate per DES-0011-F |
| TEST-AGT-03 | behavior | **Given** `mode=start_only` **When** `start` is accepted **Then** success, handle `ArtifactRef` present, zero `poll` calls |
| TEST-AGT-04 | behavior | **Given** a succeeded fake job with `pr_url` **When** the station finishes **Then** `ArtifactRef(kind="agent_pr")` is on the traveler; **Given** `require_pr_url=true` and no URL **Then** failure |
| TEST-AGT-05 | unit | **Given** unset deadline **When** config is resolved **Then** `deadline_s=1800`; **Given** a stuck fake job **When** the deadline passes **Then** DES-0011 timeout / cancel default applies |
| TEST-AGT-06 | unit + behavior | **Given** a secret in instructions and fake logs **When** the job fails **Then** DES-0011 redaction holds and the secret is absent from notes and defect details |
| TEST-BRN-01 | unit | **Given** expressions covering `eq` `ne` `in` `exists` `lt` `and` `or` `not` **When** evaluated on a var map **Then** results match the truth table and no `eval` is used |
| TEST-BRN-02 | behavior | **Given** two branches plus default **When** the first is false and the second true **Then** the second outcome is taken; **When** none match **Then** default; **When** default is missing **Then** config is rejected |
| TEST-BRN-03 | unit | **Given** expressions containing `eval`, a call, or `a.b` **When** parsed **Then** parse fails closed |
| TEST-BRN-04 | behavior | **Given** `score gt 3` and `score` missing **When** `branch` runs **Then** outcome is error / escalate, not default |
| TEST-BRN-05 | behavior | **Given** edges with `on_outcome` **When** `branch` emits `needs_agent` **Then** the matching target node runs |
| TEST-RIN-01 | behavior | **Given** run input `ticket_title:string` required **When** a manual / webhook payload includes `ticket_title` **Then** `payload["vars"].ticket_title` is set before the first station |
| TEST-RIN-02 | behavior | **Given** required `ticket_title` missing, or `count:number` set to `"x"` **When** run create is attempted **Then** traveler is `denied`, `_run_input_error` is set, and no station runs |
| TEST-RIN-03 | unit | **Given** optional `priority` with default `normal` **When** the trigger omits it **Then** flow var `priority=normal` |
| TEST-RIN-04 | behavior | **Given** the same declared schema **When** payloads arrive as manual, webhook, and GitHub event with the same top-level names **Then** bound flow vars are identical |
| TEST-RIN-05 | behavior | **Given** a Draft workflow SDD **When** run create includes valid run inputs **Then** Gatekeeper still denies |
| TEST-EOR-01 | behavior | **Given** a workflow with `audit_export` **When** the run reaches `shipped` **Then** the export action is invoked after terminal status is checkpointed |
| TEST-EOR-02 | behavior | **Given** an end-of-run action that raises **When** the run has already `escalated` **Then** status stays `escalated`, `rework_count` is unchanged, and the run result is the escalated traveler |
| TEST-EOR-03 | behavior | **Given** `notify_job` **When** the run terminals **Then** `ExternalJobPort.start` is called with `mode=start_only` and the notify payload contains no seeded secret |

### First implementation slice (authorized)

§13 is green. The authorized first slice lands:

1. **`ModelPort` + `LlmPort` façade + `FakeModel`** and TEST-MDL-01/02/09/10.
2. **`model_step` station** (resolve, write `output_key`, outcome policy, usage artifact) and TEST-MDL-03…08.
3. **`branch` station** (parser, evaluator, `Edge.on_outcome`) and TEST-BRN-01…05.
4. **Declared run inputs** at RequestGateway create and TEST-RIN-01…05.
5. Catalog records for `model_step`, `agent_step`, and `branch` (TEST-MDL-11) plus TEST-MDL-12.
6. **Deferred:** `agent_step` on DES-0011 + TEST-AGT-01…06.
7. **Deferred:** end-of-run actions + TEST-EOR-01…03.
8. Do **not** add any concrete model-provider or agent-provider adapter, authoring UI, traveler schema bump, or nested trigger-path language.

---

## Review records

Dual Approval recorded: human Approve (Marcos Blazquez, 2026-12-30 America/Santiago — proposed defaults accepted) + agent Approve (Clark Bot, 2026-12-30 America/Santiago — checklist pass; [DES-0014-agent-review-20261230.md](reviews/DES-0014-agent-review-20261230.md)). Q-MDL-1/2/3, Q-AGT-1/2, Q-BRN-1/2/3, Q-RIN-1/2, Q-EOR-1, and Q-CAT-1 proposed defaults accepted as approved decisions. §13 is green; the first slice (`ModelPort`, `model_step`, `branch`, run inputs) is authorized.
