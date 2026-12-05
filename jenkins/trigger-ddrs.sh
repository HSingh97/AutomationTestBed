#!/usr/bin/env bash
# Trigger Jenkins: Automation Framework / DDRS
#
# Example:
#   ./jenkins/trigger-ddrs.sh --stand test-qa-lab-01 --monitor 900 --per-limit 35

set -euo pipefail

JENKINS_URL="${JENKINS_URL:-http://127.0.0.1:8081}"
JENKINS_USER="${JENKINS_USER:-harman}"
JOB_PATH="job/Automation%20Framework/job/DDRS"
TOKEN_FILE="${JENKINS_TOKEN_FILE:-${HOME}/.jenkins-api-token}"

TARGET_STAND="${TARGET_STAND:-test-qa-lab-01}"
PRIMARY="${PRIMARY:-192.168.3.20}"
SECONDARY="${SECONDARY:-192.168.1.111}"
SECONDARY_CPE="${SECONDARY_CPE:-192.168.1.112}"
SECONDARY_JUMP="${SECONDARY_JUMP:-desktop-026@10.0.150.141}"
SECONDARY_JUMP_PASSWORD="${SECONDARY_JUMP_PASSWORD:-senao1234#}"
MONITOR="${MONITOR:-900}"
PER_LIMIT="${PER_LIMIT:-35}"
DCS_WAIT="${DCS_WAIT:-600}"

usage() {
  cat <<'EOF'
Usage: trigger-ddrs.sh [OPTIONS]

Options:
  --stand STAND         Agent label (default: test-qa-lab-01)
  --primary IP          Primary BTS (default: 192.168.3.20)
  --secondary IP        Secondary BTS (default: 192.168.1.111)
  --secondary-cpe IP    Secondary CPE / link-test peer (default: 192.168.1.112)
  --secondary-jump U@H  Jump host for secondary
  --monitor N           Monitor window seconds (default: 900)
  --per-limit N         PER fail threshold percent (default: 35)
  --dcs-wait N          Max wait for first DCS best-3 (default: 600)
  -h, --help            Show help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stand) TARGET_STAND="$2"; shift 2 ;;
    --primary) PRIMARY="$2"; shift 2 ;;
    --secondary) SECONDARY="$2"; shift 2 ;;
    --secondary-cpe) SECONDARY_CPE="$2"; shift 2 ;;
    --secondary-jump) SECONDARY_JUMP="$2"; shift 2 ;;
    --monitor) MONITOR="$2"; shift 2 ;;
    --per-limit) PER_LIMIT="$2"; shift 2 ;;
    --dcs-wait) DCS_WAIT="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [[ ! -f "$TOKEN_FILE" ]]; then
  echo "Jenkins token file not found: $TOKEN_FILE" >&2
  exit 1
fi
JENKINS_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"

CRUMB_JSON="$(curl -fsS -u "${JENKINS_USER}:${JENKINS_TOKEN}" "${JENKINS_URL}/crumbIssuer/api/json")"
CRUMB="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumb',''))" <<<"$CRUMB_JSON")"
CRUMB_FIELD="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumbRequestField','Jenkins-Crumb'))" <<<"$CRUMB_JSON")"

echo "[jenkins] Triggering DDRS on stand=${TARGET_STAND} monitor=${MONITOR}s per_limit=${PER_LIMIT}"
HTTP="$(curl -s -D /tmp/trigger-ddrs.hdr -o /tmp/trigger-ddrs.out -w "%{http_code}" \
  -u "${JENKINS_USER}:${JENKINS_TOKEN}" -X POST \
  -H "${CRUMB_FIELD}: ${CRUMB}" \
  "${JENKINS_URL}/${JOB_PATH}/buildWithParameters" \
  --data-urlencode "TARGET_STAND=${TARGET_STAND}" \
  --data-urlencode "Primary BTS=${PRIMARY}" \
  --data-urlencode "Secondary BTS=${SECONDARY}" \
  --data-urlencode "Secondary CPE=${SECONDARY_CPE}" \
  --data-urlencode "Secondary jump=${SECONDARY_JUMP}" \
  --data-urlencode "Secondary jump password=${SECONDARY_JUMP_PASSWORD}" \
  --data-urlencode "Monitor seconds=${MONITOR}" \
  --data-urlencode "PER limit=${PER_LIMIT}" \
  --data-urlencode "DCS wait seconds=${DCS_WAIT}")"

if [[ "$HTTP" != "201" && "$HTTP" != "200" && "$HTTP" != "302" ]]; then
  echo "Trigger failed (HTTP ${HTTP})" >&2
  head -20 /tmp/trigger-ddrs.out >&2
  exit 1
fi

QUEUE_URL="$(grep -i '^Location:' /tmp/trigger-ddrs.hdr | awk '{print $2}' | tr -d '\r' || true)"
echo "[jenkins] Queued: ${QUEUE_URL:-'(see Jenkins UI)'}"
