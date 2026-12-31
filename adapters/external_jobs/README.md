# External job providers (DES-0013)

GitHub Actions and generic HTTP adapters for `ExternalJobPort`.

CI uses recorded fakes only. No public network and no real tokens.

## Optional live smoke (manual)

Live smoke is **never** a CI job. Run it only on an operator machine:

```bash
# GitHub Actions — requires HEXTORY_GHA_SMOKE=1 and a real token in the process env
# named by the JobSpec secret ref. The adapter still reads the token through SecretLookup.
HEXTORY_GHA_SMOKE=1 python -m adapters.external_jobs.live_smoke github

# Generic HTTP job API
HEXTORY_HTTP_JOB_SMOKE=1 python -m adapters.external_jobs.live_smoke http
```

Without those flags the smoke module exits without calling a remote API.

Target GitHub workflows should declare:

```yaml
run-name: hextory-${{ inputs.hextory_idempotency_key }}
on:
  workflow_dispatch:
    inputs:
      hextory_idempotency_key:
        required: true
        type: string
```

Token permissions: fine-grained **Actions: Read and write** + **Metadata: Read**, or classic PAT `repo` / `public_repo`.
