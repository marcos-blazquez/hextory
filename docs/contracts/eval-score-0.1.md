# Eval score published contract — `hextory.eval_score@0.1`

| Field | Value |
|---|---|
| **Schema id** | `hextory.eval_score@0.1` |
| **JSON Schema** | [`eval-score-0.1.schema.json`](eval-score-0.1.schema.json) (JSON Schema 2020-12) |
| **Shared vectors** | [`eval-score-0.1.vectors.json`](eval-score-0.1.vectors.json) |
| **Core package** | `src/ports/eval.py` (`EvalResult`, `EvalPort`, `NoOpEval`) |

Language-neutral contract for a quality-gate eval score so downstream tools can depend on the traveler artifact alone.

## `ArtifactRef(kind="eval_score")`

When eval scoring is configured, quality records one artifact per scorer:

| Field | Contract rule |
|---|---|
| `kind` | MUST be `eval_score` |
| `uri` | MUST be `memory://eval/{traveler_id}/{scorer}` |
| `digest` | MUST be canonical compact JSON of an `eval_result` (sorted keys, no extra whitespace) |

`digest` decodes to:

| Member | Rule |
|---|---|
| `schema` | `hextory.eval_score@0.1` |
| `scorer` | Stable scorer name (`acceptance_criteria`, `artifact_refs`, `rework_budget`, or a consumer-defined name) |
| `score` | Number in `[0.0, 1.0]` |
| `threshold` | Number in `[0.0, 1.0]` |
| `passed` | `true` iff `score >= threshold` |
| `details` | Optional object with scorer-specific facts |

A score **strictly below** threshold (`score < threshold`) is a gate FAIL. Equality (`score == threshold`) passes.

## Default deterministic scorers

| Scorer | Score | Default threshold |
|---|---|---|
| `acceptance_criteria` | Pass ratio of `payload["acceptance_criteria"]`. Missing key → `1.0` (not configured). Empty list → `0.0`. | `1.0` |
| `artifact_refs` | Presence ratio of required kinds on `artifact_refs`. Default required kind: `assembly_output`. | `1.0` |
| `rework_budget` | Remaining budget ratio `(max_rework - rework_count) / max_rework` (clamped at 0). | `0.0` (informational; existing `max_rework` policy owns escalation) |

Eval scoring is **opt-in**. When it is not configured, quality records no `eval_score` artifacts and default PASS/FAIL behavior is unchanged.

## Versioning

Additive optional members (`details` keys, new scorer names) are allowed under `@0.1`. Changing `kind`, `uri` shape, digest encoding, or the `score < threshold` FAIL rule needs a new schema id.
