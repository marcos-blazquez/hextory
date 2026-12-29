# Hextory

**Hextory** is a public, design-gated "dark factory" for shipping production software without relying on human code review as the primary quality gate.

Instead of humans line-reading every pull request, **every workflow requires a Software Design Document (SDD)** that humans *and* agents review and approve. Code generation and implementation are **gated** on that approved design. Agents implement; design docs carry the shared contract.

> Status: **First-slice scaffold**. Vision [DES-0001](docs/design/0001-hextory-vision.md), factory engine [DES-0002](docs/design/0002-factory-engine.md), on-prem adapter [DES-0004](docs/design/0004-onprem-adapter.md), AWS adapter [DES-0005](docs/design/0005-aws-adapter.md), factory observability [DES-0006](docs/design/0006-factory-observability.md), linear quality gate workflow [DES-0007](docs/design/0007-linear-quality-gate.md) (`linear_quality_gate`), env + in-flow variables [DES-0008](docs/design/0008-env-and-flow-variables.md) (`VariableResolverPort`), RequestGateway run bind [DES-0009](docs/design/0009-request-gateway-run-bind.md) (consumer starts live factory runs), operated observability [DES-0010](docs/design/0010-operated-observability.md) (scrape, alerts-as-code, traveler journeys), ExternalJobPort [DES-0011](docs/design/0011-external-job-port.md), station-kind catalog [DES-0012](docs/design/0012-station-kind-catalog-and-human-review.md) (`hextory.station_kind@0.1` + `HumanReviewPort`), and ExternalJobPort providers [DES-0013](docs/design/0013-external-job-providers-github-actions-http.md) are **Approved**. Local vertical slice (`src/` + `adapters/local` + `tests/`) is in tree; on-prem first slice (`adapters/onprem` FastAPI + Postgres checkpointer + Compose) is in tree; AWS first slice (`adapters/aws` Lambda + DynamoDB/moto) is in tree; factory observability (DES-0006 MetricsPort + `/metrics`) is in tree. DES-0008 first-slice `VariableResolverPort` (plain `{{name}}` resolve at run accept, local Environment source, [JSON Schema contract](docs/contracts/variable-resolver-0.1.schema.json)) is in tree. [DES-0003](docs/design/0003-workflow-studio.md) (Hextory Studio UI) remains **Draft ideation only**. DES-0007 first-slice `linear_quality_gate` (intake → quality → packaging; FAIL escalates, `max_rework=0`) is in tree. DES-0009 first-slice RequestGateway run bind (pre-run resolve on create, merge consumer `payload["vars"]` with adapter env, resume from checkpoint) is in tree. DES-0010 first-slice operated observability (scrape, alerts-as-code, traveler journeys, AWS EMF) is in tree. DES-0011 first-slice `ExternalJobPort` is Authorized (impl follow-up). DES-0012 first-slice station-kind catalog, `validate_node_config`, CLI `hextory station-kinds --format json`, and `HumanReviewPort` pause/resume are in tree. DES-0013 first-slice GitHub Actions and generic HTTP ExternalJobPort providers are authorized. [DES-0014](docs/design/0014-agent-and-model-ports.md) (`ModelPort`, `model_step` / `agent_step` / `branch` stations, declared run inputs, end-of-run actions) is **Draft** pending dual review — not an implementation gate. See the [maturity scorecard](docs/maturity/SCORECARD.md).

## Dark-factory thesis

A **dark factory** (lights-out manufacturing) runs production without humans on the floor. Applied to software:

| Traditional | Hextory dark factory |
|---|---|
| Humans review code diffs | Humans + agents review **design docs** |
| Code is the source of truth for intent | **Approved SDD** is the source of truth for intent |
| Agents dump PRs for humans to babysit | Agents implement only after **design-doc gates** are green |
| Review bottlenecks scale poorly | Design review scales; implementation is automated |

Humans stay in the loop where it matters: architecture, non-goals, failure policy, and acceptance criteria. Agents draft, review against the SDD, implement, and rework when quality fails.

## Design-doc-over-code-review principle

1. **No Approved SDD → no implementation.** Agents must not generate mergeable product code until the workflow SDD is **Approved**.
2. **Dual design review.** Architecture-critical sections need human approval; agents provide structured design review as a required second pass.
3. **Traceability.** Requirements (`REQ-*`), design decisions (`DES-*`), implementation units, and tests (`TEST-*`) stay linked.
4. **Verification against the SDD.** "Done" means the shippable artifact satisfies the approved design and acceptance criteria—not that a human skimmed a diff.

### Human merge approval ≠ line-by-line code review

- **No human line-by-line CODE review is required** to ship. Agents implement and verify against the Approved SDD; humans do not walk the PR diff as the primary gate.
- **Merges to the main line still require human approval.** That approval is a **doc-review gate**: the human confirms the relevant SDD is Approved, gate criteria are green, and the change set is in scope for that design—not a code walkthrough.
- Optional human audits of code may happen, but they are not the merge prerequisite.

## Repository layout

```
hextory/
├── README.md                          # This file
├── LICENSE                            # MIT
├── .gitignore
├── pyproject.toml                     # pytest, pydantic v2; optional langgraph
├── config/
│   └── sdd_status.json                # Q-GATE-1 interim Approved/Draft manifest
├── docs/
│   ├── design/
│   │   ├── TEMPLATE.md                # SDD template for any workflow
│   │   ├── 0001-hextory-vision.md     # Meta-system vision (Approved)
│   │   ├── 0002-factory-engine.md     # Factory engine SDD (Approved)
│   │   ├── 0003-workflow-studio.md    # Studio UI (Draft ideation)
│   │   ├── 0004-onprem-adapter.md     # On-prem adapter (Approved)
│   │   ├── 0005-aws-adapter.md        # AWS adapter (Approved)
│   │   ├── 0006-factory-observability.md  # Factory metrics / ops view (Approved)
│   │   ├── 0007-linear-quality-gate.md    # Second workflow SDD (Approved)
│   │   ├── 0008-env-and-flow-variables.md # Env + in-flow variables (Approved)
│   │   ├── 0009-request-gateway-run-bind.md # RequestGateway run bind (Approved)
│   │   ├── 0010-operated-observability.md # Operated observability (Approved)
│   │   ├── 0011-external-job-port.md      # ExternalJobPort (Approved)
│   │   ├── 0012-station-kind-catalog-and-human-review.md # Station-kind catalog + HumanReviewPort (Approved)
│   │   ├── 0013-external-job-providers-github-actions-http.md # GitHub Actions + HTTP ExternalJobPort providers (Approved)
│   │   └── 0014-agent-and-model-ports.md  # ModelPort + agent/model/branch stations (Draft)
│   ├── workflows/
│   │   └── design-doc-review.md       # Ideation → Approved → Shipped
│   ├── maturity/
│   │   ├── ASPECTS.md                 # 0–100 maturity aspects
│   │   └── SCORECARD.md               # Current baseline scores
│   ├── contracts/
│   │   └── digital-traveler-0.1.md    # Published traveler schema id @0.1
│   └── architecture/
│       └── factory-engine-intent.md   # Intent input (non-gating; see DES-0002)
├── src/                               # PURE core (no adapters imports)
│   ├── domain/                        # DigitalTraveler, routing_history
│   ├── ports/                         # Gatekeeper, Checkpointer, GraphRunner, SddStatusReader, …
│   ├── departments/                   # assembly, quality, packaging
│   ├── graphs/                        # registry + starter + linear_quality_gate + runtime
│   ├── policies/                      # gate, rework, interceptors
│   └── gateway/                       # RequestGateway
├── adapters/
│   ├── local/                         # CLI + checkpointers + SddStatusReader + optional LangGraph runtime
│   ├── onprem/                        # FastAPI + JWT + Postgres checkpointer (DES-0004)
│   └── aws/                           # Lambda + DynamoDB/moto (DES-0005; authorized hextory-* smoke opt-in)
├── docker-compose.yml                 # on-prem api + postgres:16
└── tests/
    ├── unit/
    ├── behavior/                      # Given/When/Then in ordinary pytest (not Cucumber)
    └── adapters/
```

First-slice engine (`DES-0002-J`) is present: pure `src/` + `adapters/local` + `tests/`. On-prem first slice ([DES-0004](docs/design/0004-onprem-adapter.md)) is in tree: `adapters/onprem` + Compose. AWS first slice ([DES-0005](docs/design/0005-aws-adapter.md)) is in tree: `adapters/aws` Lambda handlers + DynamoDB checkpointer (moto CI; optional LocalStack Compose; authorized manual `hextory-*` smoke in us-east-2). Factory observability ([DES-0006](docs/design/0006-factory-observability.md)) MetricsPort + on-prem `/metrics` is in tree. Studio UI ([DES-0003](docs/design/0003-workflow-studio.md)) stays Draft ideation.

## Run tests and local CLI (DES-0002 first slice)

Human **main-line merge** still means **design-doc readiness** (Approved SDD + green gates)—not a code walkthrough.

```bash
cd /workspace/hextory   # or your clone root
python -m pip install -e ".[dev]"
# Optional LangGraph runtime + parity tests:
# python -m pip install -e ".[dev,langgraph]"
python -m pytest
```

CLI smoke (Approved synthetic run → shipped):

```bash
python -m adapters.local.cli run --sdd DES-0002 --workflow starter_factory --force-quality PASS
# or, after install: hextory run --sdd DES-0002 --workflow starter_factory --force-quality PASS
```

RequestGateway run bind (DES-0009): resolve Environment + in-flow vars on **create**, then start the run. Resume uses the checkpointed traveler payload.

```bash
python -m adapters.local.cli run --sdd DES-0002 --workflow starter_factory \
  --env-profile staging --env-profiles-file ./env-profiles.json \
  --var flow_greeting=hi --force-quality PASS --memory
```

Linear quality gate (DES-0007; FAIL escalates on the first quality FAIL, no rework loop):

```bash
python -m adapters.local.cli run --sdd DES-0007 --workflow linear_quality_gate --force-quality PASS
# → shipped
python -m adapters.local.cli run --sdd DES-0007 --workflow linear_quality_gate --force-quality FAIL
# → escalated
```

Denied examples (Gatekeeper):

```bash
python -m adapters.local.cli run --sdd DES-9999 --workflow starter_factory   # Draft in config/sdd_status.json
```

`config/sdd_status.json` plus markdown `**Status**` in `docs/design/` feed the local `SddStatusReader` (Q-GATE-1: fail closed; both must agree when present).

### Persistent store (FileCheckpointer)

By default the CLI writes travelers and quality FAIL artifacts under **`.hextory/`** (gitignored):

```
.hextory/
  travelers/{traveler_id}.json
  artifacts/{traveler_id}/quality_fail_{report_id}.json
  idempotency/{key}.json
```

Read-only trajectory export (routing, quality, artifacts, eval scores, audit) from the same store:

```bash
python -m adapters.local.cli trajectory trv_… --format text --store-dir /tmp/hextory-store
python -m adapters.local.cli trajectory trv_… --format json --output /tmp/traj.json --store-dir /tmp/hextory-store
```

Offline eval-dataset export (JSONL) from the same store. Presets: `generic` (canonical Hextory record), `langsmith`, and `langfuse`. Secret-looking payload keys are redacted. No network calls.

```bash
python -m adapters.local.cli eval-export trv_… --preset langsmith --store-dir /tmp/hextory-store
python -m adapters.local.cli eval-export --all --preset langfuse --output /tmp/eval.jsonl --store-dir /tmp/hextory-store
```

Opt-in OTLP/HTTP trace export (stdlib only; JSON or protobuf). `--dry-run` prints the redacted payload and does not send. Live export uses vendor presets (`generic`, `langsmith`, `langfuse`) and never adds core runtime dependencies. `hextory run --otlp-export` is best-effort: export failures do not change the run exit code.

```bash
python -m adapters.local.cli otlp-export trv_… --preset generic --format json --endpoint http://127.0.0.1:4318/v1/traces --dry-run --store-dir /tmp/hextory-store
python -m adapters.local.cli otlp-export trv_… --preset langsmith --store-dir /tmp/hextory-store
python -m adapters.local.cli run --sdd DES-0002 --force-quality PASS --otlp-export --otlp-preset generic --otlp-endpoint http://127.0.0.1:4318/v1/traces --store-dir /tmp/hextory-store
```

`checkpoint_ref` is a `file://…` URI. Cross-process status no longer needs `--from-json`:

```bash
# Force FAIL → escalated; leaves traveler JSON + fail artifacts on disk
python -m adapters.local.cli run --sdd DES-0002 --force-quality FAIL --store-dir /tmp/hextory-store
# Note traveler_id from the run output, then in a new process:
python -m adapters.local.cli status --traveler trv_… --store-dir /tmp/hextory-store
```

- `--store-dir PATH` — override store root (run and status).
- `--memory` — process-local `MemoryCheckpointer` (unit tests / no disk).
- `--from-json` — still available on `status` as an optional snapshot override.


### Idempotency keys

Pass `--idempotency-key KEY` on `run`. Repeated requests with the same key return the **same traveler** (including prior denials) instead of starting a new run. Different keys create new travelers. Keys without a prior entry are recorded after the first completed run.

- In-process / `--memory`: `InMemoryIdempotencyStore`
- File store: `.hextory/idempotency/{key}.json` → `{traveler_id}` (`FileIdempotencyStore`)

Design choice: dedicated `IdempotencyStore` port (`src/ports/idempotency.py`) maps key→traveler_id; Checkpointer stays traveler_id-keyed. The interceptor resolves a replay id; the gateway loads and returns that traveler.

### Quota / timeout defaults

Interceptor order: logging → idempotency → **quota/timeout** → design-doc gate.

Default quota is generous so local suites stay green: **10_000 requests / 3600s** sliding window. Tests inject a fake `Clock` and lower `max_requests` to prove denial. Optional `payload["timeout_seconds"]` (or `--timeout-seconds`) records a deadline in traveler metadata without aborting the run in this slice.

### Local LLM modes (`HEXTORY_LLM_MODE`)

No cloud API keys are required for defaults or tests.

| Mode | Behavior |
|---|---|
| `null` (default) | `NullLlm` — empty completions |
| `echo` | `EchoLlm` — deterministic local echo of the prompt |
| `openai` | Optional OpenAI-compatible client; **fail-closed** if `HEXTORY_OPENAI_API_KEY` / `OPENAI_API_KEY` unset |

Pass `--llm-assist` (sets `payload["llm_assist"]=true`) so assembly/quality call the wired `LlmPort` and record a short note on the traveler. Existing `force_quality` paths work unchanged without assist / without an LLM.

```bash
HEXTORY_LLM_MODE=echo python -m adapters.local.cli run \
  --sdd DES-0002 --force-quality PASS --llm-assist --memory
```

### Graph runtimes (`--runtime pure|langgraph`)

Default execution is the **pure** registry walker in `src/graphs/runtime.py` (stable; no LangGraph dependency). An optional **LangGraph** adapter lives under `adapters/local/langgraph_runtime.py` and implements the same `GraphRunner` port so `RequestGateway` stays hexagonal — `src/` never imports `langgraph`.

```bash
# Stable default
python -m adapters.local.cli run --sdd DES-0002 --force-quality PASS --runtime pure

# Optional LangGraph path (requires: pip install -e ".[dev,langgraph]")
python -m adapters.local.cli run --sdd DES-0002 --force-quality PASS --runtime langgraph
```

Parity tests under `tests/adapters/test_langgraph_runtime.py` skip cleanly when `langgraph` is not installed. Traveler persistence always goes through the `Checkpointer` port (FileCheckpointer / MemoryCheckpointer), not LangGraph’s MemorySaver in core.

## On-prem HTTP (DES-0004)

Second deploy target: FastAPI + JWT bearer + Postgres checkpointer under `adapters/onprem`. Same Gatekeeper / traveler semantics as the local CLI. Operator notes: [`adapters/onprem/README.md`](adapters/onprem/README.md).

```bash
pip install -e ".[dev,onprem]"
export HEXTORY_JWT_SECRET=dev-secret-change-me
# Unit/parity tests use in-memory fakes (no Docker required):
python -m pytest tests/adapters/test_onprem_api.py
# Compose smoke (Docker required) — api + postgres:16:
docker compose up --build
curl -s http://localhost:8080/health
```

Workflow routes require `Authorization: Bearer <JWT>` (401 if missing/invalid). Gate denials are structured **403**. Optional live Postgres tests run only when `HEXTORY_DATABASE_URL` is set.

## AWS Lambda / DynamoDB (DES-0005)

Third deploy target: API Gateway HTTP API + Lambda handlers + DynamoDB checkpointer under `adapters/aws`. Same Gatekeeper / traveler semantics as the local CLI. First-slice **CI** proof uses **moto** and optional LocalStack Compose — CI must not deploy. An **authorized** manual smoke (`hextory-*` names, `us-east-2`) is documented for operators who opt in. Operator notes: [`adapters/aws/README.md`](adapters/aws/README.md); evidence placeholder: [`docs/maturity/evidence/AWS-SMOKE-001.md`](docs/maturity/evidence/AWS-SMOKE-001.md).

```bash
pip install -e ".[dev,aws]"
export HEXTORY_JWT_SECRET=dev-secret-change-me
# Unit/parity tests use moto (no LocalStack / no real account):
python -m pytest tests/adapters/test_aws_api.py
# Optional LocalStack smoke (Docker):
# docker compose -f adapters/aws/docker-compose.localstack.yml up -d
```

SAM stub: `adapters/aws/template.yaml` — do not `sam deploy` from CI; authorized smoke uses `hextory-aws-smoke` names only.

## Contributing and CI

See **[CONTRIBUTING.md](CONTRIBUTING.md)** for the design-doc gate, hexagonal rules, and testing layout. Community participation follows the [Code of Conduct](CODE_OF_CONDUCT.md). Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

CI workflow (GitHub Actions, once the repo is hosted): [`.github/workflows/ci.yml`](.github/workflows/ci.yml) — pytest + `scripts/ci_design_gates.py` + pinned `promtool` alert-rule tests. Locally:

```bash
python scripts/ci_design_gates.py
pytest
bash scripts/ci_alert_rules.sh
```

Operated observability (DES-0010): `MetricsPort.set_gauge`, `JourneyPort`, correlation id (`payload["_correlation_id"]`), `GET /runs/{id}/journey`, `hextory journey`, Compose `--profile observability`, and opt-in AWS EMF (`HEXTORY_METRICS=emf`).

`git init` / remotes stay off until maintainers enable them; these files can land first.

## How to contribute (via design docs)

1. **Read** [docs/workflows/design-doc-review.md](docs/workflows/design-doc-review.md).
2. **Copy** [docs/design/TEMPLATE.md](docs/design/TEMPLATE.md) to `docs/design/NNNN-slug.md` (next free number).
3. **Fill** all sections, including dark-factory extras (acceptance criteria, non-goals, failure/rework policy, gate criteria, traceability IDs).
4. **Submit for dual review** (human + agent). Iterate until **Approved**.
5. **Only then** may agents generate implementation. Verification must map back to the SDD.

Code-only contributions that bypass an Approved SDD will be rejected once public git PR policy is active.

## Key links

| Doc | Purpose |
|---|---|
| [Maturity scorecard](docs/maturity/SCORECARD.md) | Honest baseline + next actions |
| [Maturity aspects](docs/maturity/ASPECTS.md) | What 0–100 means per aspect |
| [Design-doc review workflow](docs/workflows/design-doc-review.md) | States, rules, naming |
| [Vision SDD (0001)](docs/design/0001-hextory-vision.md) | Meta-system design (**Approved**) |
| [Factory engine SDD (0002)](docs/design/0002-factory-engine.md) | Hexagonal multi-agent engine (**Approved**) |
| [Hextory Studio SDD (0003)](docs/design/0003-workflow-studio.md) | Managed workflow canvas — Twilio Studio–like (**Draft**, ideation only) |
| [On-prem adapter SDD (0004)](docs/design/0004-onprem-adapter.md) | FastAPI + Postgres + Docker — second deploy target (**Approved**; first slice in tree) |
| [AWS adapter SDD (0005)](docs/design/0005-aws-adapter.md) | API Gateway + Lambda + DynamoDB; LocalStack/moto first (**Approved**; first slice in tree; no real-account deploy) |
| [Factory observability SDD (0006)](docs/design/0006-factory-observability.md) | Gate-denial metrics + Prometheus `/metrics` + Grafana-as-code (**Approved**; first slice in tree) |
| [Linear quality gate SDD (0007)](docs/design/0007-linear-quality-gate.md) | Second concrete workflow (`linear_quality_gate`) — **Approved**; first slice in tree |
| [Env + flow variables SDD (0008)](docs/design/0008-env-and-flow-variables.md) | Environment + in-flow vars (`{{var}}` / `VariableResolverPort`) — **Approved**; first slice authorized (impl follow-up) |
| [RequestGateway run bind SDD (0009)](docs/design/0009-request-gateway-run-bind.md) | Consumer starts live factory runs (resolve → `POST /runs`) — **Approved**; first slice in tree |
| [Operated observability SDD (0010)](docs/design/0010-operated-observability.md) | Real scrape + alert rules as code + traveler-journey tracking + AWS metrics wiring (extends DES-0006) — **Approved**; first slice in tree |
| [ExternalJobPort SDD (0011)](docs/design/0011-external-job-port.md) | Provider-agnostic external jobs (start / poll / fetch_logs / cancel, timeouts, redaction, fake adapter) — **Approved**; first slice authorized (impl follow-up) |
| [Station-kind catalog SDD (0012)](docs/design/0012-station-kind-catalog-and-human-review.md) | Station-kind catalog (`hextory.station_kind@0.1`) + `HumanReviewPort` pause/resume — **Approved**; first slice in tree |
| [External job providers SDD (0013)](docs/design/0013-external-job-providers-github-actions-http.md) | GitHub Actions + generic HTTP `ExternalJobPort` adapters — **Approved**; first slice authorized |
| [Agent and model ports SDD (0014)](docs/design/0014-agent-and-model-ports.md) | `ModelPort`, `model_step` / `agent_step` / `branch`, declared run inputs, end-of-run actions — **Draft**; dual review pending; **no implementation until Approved** |
| [On-prem operator notes](adapters/onprem/README.md) | Compose smoke, JWT/DSN env, curl examples |
| [AWS operator notes](adapters/aws/README.md) | moto / LocalStack smoke, JWT env, uneployed SAM stub |
| [Factory engine intent](docs/architecture/factory-engine-intent.md) | Historical intent; gate is DES-0002 **Approved** |
| [CONTRIBUTING](CONTRIBUTING.md) | Design-doc gate, tests, CI on-ramp |
| [Code of Conduct](CODE_OF_CONDUCT.md) | Contributor Covenant 2.1; contact via GitHub issues |
| [Security policy](SECURITY.md) | Private reports via GitHub security advisories; supported version v0.1.x |
| [SDD template](docs/design/TEMPLATE.md) | Start here for new workflows |

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Marcos Blazquez.

## Maturity pulse reports

Hourly assessments write design-doc-style reports under [`docs/maturity/reports/`](docs/maturity/reports/). Template: [`docs/maturity/REPORT_TEMPLATE.md`](docs/maturity/REPORT_TEMPLATE.md). Overall ≥ 90 pauses the pulse until a human restarts it. Every run reports back, including when scores are unchanged.
