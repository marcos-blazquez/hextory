# ub-mode leaf closure

Local tooling for closing **one Python function leaf** in `marcos-blazquez/hextory`. It is **not a CI gate** and **does not score the tree**. `scripts/ci_design_gates.py` and `python -m pytest` remain the repository checks.

A leaf closes only at one 40-hex git SHA when all three bars hold:

1. **CRAP < 10**
2. **no Dryer pair with similarity >= 0.8** that includes the function
3. **0 surviving Mutator mutants**

Unknown measurements stay `null` and never count as done. A missing file, a failed command, `--no-coverage`, or `--scan` is not 0% and is not done. Agent-written state `done` is ignored when those bars are unmet. Uncovered Mutator sites do not block.

## Pinned tools

Build these public tools at the listed commits. Do not float to a later default branch.

| Tool | Repository | SHA |
|---|---|---|
| Crapper | `unclebob/crapper` | `6fd92c4c9bcc56efb64a2f8743d5a2993bcfd42d` |
| Dryer | `unclebob/dryer` | `66ff6d21a42c04afcad89c78a80066176d1294b0` |
| Mutator | `unclebob/mutator` | `a5a0cb803b66e0cdb8bf471b3b08af701d424a41` |

Dryer must run with `--threshold 0.8`. The tool default `0.82` hides pairs at `0.80`–`0.819`. Coverage is Python-only: scoped `pytest` with dotted `--cov=src.x.y`, writing LCOV under `target/coverage/python/<name>/lcov.info`.

## Validate one function

Record the function, the commands, the tool outputs, and the SHA in a checklist that matches [`scripts/ub_mode/leaf_checklist.schema.json`](../scripts/ub_mode/leaf_checklist.schema.json). Then:

```bash
python3 scripts/ub_mode/validate_leaf.py \
  --checklist .metrics/leaves/gate-check.json \
  --sha "$(git rev-parse HEAD)"
```

Exit 0 only when that one function meets the three bars at the stated SHA. Example scoped coverage command for `PolicyGatekeeper.check`:

```bash
python -m pytest tests/unit/test_gatekeeper.py \
  --cov=src.policies.gate \
  --cov-report=lcov:target/coverage/python/gate/lcov.info
```

`scripts/ub_mode/check_leaf_tree.py` checks a local `head.json` + `leaves/` directory for consistency. It is also not a CI gate.

`.metrics/` and `target/` hold tool scratch and are gitignored.
