#!/usr/bin/env bash
# DES-0010 Q-OOB-1: pinned + checksummed promtool for alert-rule CI.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROM_VERSION="2.55.1"
PROM_DIST="prometheus-${PROM_VERSION}.linux-amd64"
PROM_TGZ="${PROM_DIST}.tar.gz"
PROM_SHA256="19700bdd42ec31ee162e4079ebda4cd0a44432df4daa637141bdbea4b1cd8927"
WORKDIR="${TMPDIR:-/tmp}/hextory-promtool-${PROM_VERSION}"
PROMTOOL="${WORKDIR}/${PROM_DIST}/promtool"

mkdir -p "${WORKDIR}"
if [[ ! -x "${PROMTOOL}" ]]; then
  curl -fsSL -o "${WORKDIR}/${PROM_TGZ}" \
    "https://github.com/prometheus/prometheus/releases/download/v${PROM_VERSION}/${PROM_TGZ}"
  echo "${PROM_SHA256}  ${WORKDIR}/${PROM_TGZ}" | sha256sum -c
  tar -xzf "${WORKDIR}/${PROM_TGZ}" -C "${WORKDIR}"
fi

RULES="${ROOT}/adapters/onprem/observability/alerts/hextory.rules.yml"
TESTS="${ROOT}/adapters/onprem/observability/alerts/hextory.rules.test.yml"
CFG_SRC="${ROOT}/adapters/onprem/observability/prometheus.yml"
CFG_TMP="${WORKDIR}/prometheus.check.yml"

"${PROMTOOL}" check rules "${RULES}"

# Rewrite container paths so check config can run on the CI workspace.
python3 - "${CFG_SRC}" "${CFG_TMP}" "${ROOT}" <<'PY'
import sys
from pathlib import Path
src, dest, root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
text = src.read_text(encoding="utf-8")
text = text.replace(
    "/etc/prometheus/alerts/*.rules.yml",
    str(root / "adapters/onprem/observability/alerts/*.rules.yml"),
)
dest.write_text(text, encoding="utf-8")
PY

"${PROMTOOL}" check config "${CFG_TMP}"
"${PROMTOOL}" test rules "${TESTS}"

# Guard: every alert in the rule file has firing + quiet cases (also in pytest).
python3 - "${RULES}" "${TESTS}" <<'PY'
import sys
from pathlib import Path
import yaml
rules = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
tests = yaml.safe_load(Path(sys.argv[2]).read_text(encoding="utf-8"))
alerts = [r["alert"] for g in rules["groups"] for r in g["rules"]]
firing, quiet = set(), set()
for case in tests["tests"]:
    for art in case.get("alert_rule_test", []):
        name = art["alertname"]
        (firing if art.get("exp_alerts") else quiet).add(name)
missing = [a for a in alerts if a not in firing or a not in quiet]
if missing:
    raise SystemExit(f"untested alerts: {missing}")
print(f"OK: {len(alerts)} alert(s) have firing and quiet cases")
PY
