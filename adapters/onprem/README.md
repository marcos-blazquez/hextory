"""On-prem adapter operator notes (DES-0004).

## What this is

HTTP binding of the same Hextory factory core used by `adapters/local`:

- `POST /runs` — start a run (JWT required)
- `GET /runs/{id}` — traveler status (JWT required)
- `GET /runs/{id}/journey` — traveler journey timeline (JWT required; DES-0010)
- `POST /runs/{id}/resume` — resume / reload from checkpointer (JWT required)
- `GET /health` — liveness (no JWT)
- `GET /metrics` — Prometheus scrape (no JWT; DES-0006)

Gatekeeper + `SddStatusReader` semantics match the local CLI. Non-Approved or
missing `sdd_id` → structured **403** denial (no assembly). Missing/invalid JWT
→ **401** (never confused with gate denial).

## Environment

| Variable | Required | Purpose |
|---|---|---|
| `HEXTORY_JWT_SECRET` | yes (workflow routes) | HS256 secret for bearer tokens |
| `HEXTORY_JWT_ISSUER` | no | Optional `iss` claim check |
| `HEXTORY_JWT_AUDIENCE` | no | Optional `aud` claim check |
| `HEXTORY_DATABASE_URL` | yes (Compose / durable) | Postgres DSN |
| `HEXTORY_ENV_PROFILES_FILE` | no | JSON Environment profiles for DES-0008/DES-0009 resolve |
| `HEXTORY_ENV_PROFILES` | no | Inline JSON Environment profiles (same shape as the file) |
| `HEXTORY_ONPREM_HOST` | no | Bind host (default `0.0.0.0`) |
| `HEXTORY_ONPREM_PORT` | no | Bind port (default `8080`) |

Without `HEXTORY_DATABASE_URL`, wiring falls back to process-local memory
(useful for unit tests only — not for real on-prem durability).

## Compose smoke

From the repo root (Docker required):

```bash
export HEXTORY_JWT_SECRET=dev-secret-change-me
docker compose up --build -d
curl -s http://localhost:8080/health
# Mint a test token (Python with PyJWT installed via .[onprem]):
TOKEN=$(python -c "from adapters.onprem.auth import mint_token; print(mint_token())")
curl -s -X POST http://localhost:8080/runs \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"sdd_id":"DES-0002","workflow_id":"starter_factory","payload":{"force_quality":"PASS"}}'
# DES-0009: optional env_profile + payload.vars (resolve on create; resume uses checkpoint):
# curl ... -d '{"sdd_id":"DES-0002","workflow_id":"starter_factory","env_profile":"staging","payload":{"vars":{"flow_greeting":"hi"},"prompt":"Say {{flow_greeting}} to {{region}}"}}'
# DES-0007 linear quality gate (same Gatekeeper / traveler contract):
# curl ... -d '{"sdd_id":"DES-0007","workflow_id":"linear_quality_gate","payload":{"force_quality":"PASS"}}'
```

Expected: JSON with `"status":"shipped"` and a `traveler_id`. Then:

```bash
curl -s http://localhost:8080/runs/$TRAVELER_ID -H "Authorization: Bearer $TOKEN"
curl -s -X POST http://localhost:8080/runs/$TRAVELER_ID/resume \
  -H "Authorization: Bearer $TOKEN"
```

TLS is expected to terminate at a reverse proxy (Q-ONP-3 interim); the app
speaks HTTP inside the Compose network.

## Install

```bash
pip install -e ".[onprem]"
# or with tests:
pip install -e ".[dev,onprem]"
python -m adapters.onprem
```

Postgres major version in Compose is **16** (Q-ONP-2 pin at first scaffold).
"""

## Observability (DES-0006)

`GET /metrics` exposes frozen counters:

- `hextory_gate_denials_total`
- `hextory_runs_accepted_total`
- `hextory_runs_terminal_total{status=…}`
- `hextory_quality_fail_total`
- `hextory_rework_total`

Grafana dashboard-as-code: `adapters/onprem/observability/grafana-factory-observability.json`
(also mirrored under `docs/ops/grafana/`). Labels allow `workflow_id` + `status` + `station` + `kind`;
`traveler_id` / `correlation_id` / PII labels are forbidden.

## Operated observability (DES-0010)

Opt-in Compose profile scrapes `api:8080/metrics` and loads alert rules:

```bash
docker compose --profile observability up --build
```

- Scrape config: `adapters/onprem/observability/prometheus.yml`
- Alert rules: `adapters/onprem/observability/alerts/hextory.rules.yml`
- Rule unit tests: `promtool test rules` via `scripts/ci_alert_rules.sh`
- Optional `X-Correlation-Id` on `POST /runs`; response echoes the effective id
- Journey timeline: `GET /runs/{id}/journey` (same JWT as `/runs`)
