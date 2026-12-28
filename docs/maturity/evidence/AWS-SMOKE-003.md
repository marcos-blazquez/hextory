# AWS-SMOKE-003 — EMF metrics + journey logs (manual, opt-in)

| Field | Value |
|---|---|
| **Evidence ID** | AWS-SMOKE-003 |
| **Related** | DES-0010 (operated observability); DES-0005 (authorized smoke) |
| **Status** | **NOT RUN** — manual opt-in only; CI must not deploy |

## Intent

Prove that a Lambda-hosted run with `HEXTORY_METRICS=emf` records frozen counters
in CloudWatch namespace `Hextory` and that Logs Insights can return the journey
by `correlation_id`.

## Boundaries

- Manual, operator opt-in only. Never from CI.
- Names: `hextory-` / `hextory-public-` only.
- No secrets in this repo.
- Format tests (`TEST-OOB-12` / `TEST-OOB-13`) are the CI proof.

## Procedure (operator)

1. Use an authorized smoke stack (`hextory-aws-smoke`, `us-east-2`) per DES-0005.
2. Set `HEXTORY_METRICS=emf` on the function (operator config; not committed).
3. Invoke `POST /runs` with `X-Correlation-Id`.
4. Confirm CloudWatch metrics in namespace `Hextory`.
5. Query CloudWatch Logs for the correlation id and confirm journey JSON lines.
6. Record the outcome in this file after the smoke. Do not invent a SUCCEEDED result.

## Result

Not run as part of the DES-0010 first implementation slice PR.
