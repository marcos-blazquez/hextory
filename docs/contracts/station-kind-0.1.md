# Station-kind catalog published contract — `hextory.station_kind@0.1`

| Field | Value |
|---|---|
| **Schema id** | `hextory.station_kind@0.1` |
| **Authority** | [DES-0012](../design/0012-station-kind-catalog-and-human-review.md) (**Draft** — not an implementation gate) |
| **JSON Schema** | [`station-kind-0.1.schema.json`](station-kind-0.1.schema.json) (JSON Schema 2020-12) |
| **Shared vectors** | [`station-kind-0.1.vectors.json`](station-kind-0.1.vectors.json) |
| **Traveler** | Unchanged [`hextory.digital_traveler@0.1`](digital-traveler-0.1.md) |

Language-neutral catalog of station kinds so visual workflow authoring tools can render palettes and config forms from public kernel data. No private copy of kind names or fields.

**Draft posture:** DES-0012 is not Approved. These files freeze the proposed contract shape for dual review. Runtime export (`export_station_kind_catalog`, `hextory station-kinds --format json`) is planned for the first implementation slice after Approval.

## Documents

A document is exactly one of:

| Def | Meaning |
|---|---|
| `catalog` | `{ schema, kinds[] }` — the full seed catalog |
| `station_kind` | One kind: `id`, `display_name`, one-line `description`, `config_fields[]`, `outcomes[]`, `backed_by` |
| `node_instance` | Per-node metadata: `node_id`, `kind`, optional `description`, optional `config` map |

## Kind rules

- `id` is stable (`^[a-z][a-z0-9_]*$`). Seed kinds only: `assembly`, `quality`, `packaging`, `external_job`, `human_review`.
- `display_name` and `description` are human text. The kernel catalog carries **no** colors, port letters, icons, or other presentation.
- Each outcome has `id` + human `label` and maps onto an existing `RoutingDecision` value (`pass`, `rework`, `escalate`, `ship`, …).
- Config fields declare `key`, `type` (`int` \| `bool` \| `string` \| `enum` \| `string_list`), `default`, `min`/`max` for `int`, `enum_values` for `enum`, `required`, `help`, `advanced`, and `secret_ref_allowed`.
- Secret values never appear in the catalog or in node `config`. When `secret_ref_allowed` is true, the instance stores a secret *name* only.

## Seed kinds (from code on `main` + DES-0012 `human_review`)

| Kind id | Backed by | Outcomes (id → RoutingDecision) |
|---|---|---|
| `assembly` | `run_assembly` | `pass` → `pass` |
| `quality` | `run_quality` | `pass` → `pass`; `rework` → `rework`; `escalate` → `escalate` (stop reasons `exhausted` / `repeated_defect` / `non_retryable`) |
| `packaging` | `run_packaging` | `ship` → `ship` |
| `external_job` | DES-0011 `ExternalJobPort` | `success` → `pass`; `failure` → `rework`; `error` → `escalate` |
| `human_review` | DES-0012 `HumanReviewPort` | `approve` → `pass`; `rework` → `rework`; `reject` → `escalate` |

Quality config fields today passed as code args: `max_rework`, `stop_on_repeated_defect`, `non_retryable_codes`, `eval_port`. External-job fields follow DES-0011 `JobSpec` / §5.4 defaults.

## Node instance

`WorkflowDefinition` nodes remain `node_id → fn(DigitalTraveler)` for execution. Additive optional metadata per node: `kind`, `config`, `description`. Legacy workflows that omit metadata keep current behavior. Traveler schema id stays `@0.1`.

## Versioning

Additive optional members are allowed under `@0.1`. New seed kinds, new field types, or presentation fields need an Approved DES-0012 amendment and a new schema id.
