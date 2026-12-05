#!/usr/bin/env bash
# Trigger Jenkins: Automation Framework / Spectrum
#
# Example:
#   ./jenkins/trigger-spectrum.sh --stand test-qa-lab-01 \
#     --primary 192.168.3.20 --secondary 192.168.1.111 \
#     --channels 149 --widths HT80 --seconds 30

set -euo pipefail

JENKINS_URL="${JENKINS_URL:-http://127.0.0.1:8081}"
JENKINS_USER="${JENKINS_USER:-harman}"
JOB_PATH="job/Automation%20Framework/job/Spectrum"
TOKEN_FILE="${JENKINS_TOKEN_FILE:-${HOME}/.jenkins-api-token}"

TARGET_STAND="${TARGET_STAND:-test-qa-lab-01}"
PRIMARY="${PRIMARY:-192.168.3.20}"
SECONDARY="${SECONDARY:-192.168.1.111}"
SECONDARY_JUMP="${SECONDARY_JUMP:-desktop-026@10.0.150.141}"
SECONDARY_JUMP_PASSWORD="${SECONDARY_JUMP_PASSWORD:-senao1234#}"
CHANNELS="${CHANNELS:-36,100,149}"
WIDTHS="${WIDTHS:-HT20,HT40,HT80}"
SECONDS="${SECONDS:-30}"
TREX="${TREX:-192.168.1.2}"

usage() {
  cat <<'EOF'
Usage: trigger-spectrum.sh [OPTIONS]

Options:
  --stand STAND       Agent label (default: test-qa-lab-01)
  --primary IP        Primary BTS (default: 192.168.3.20)
  --secondary IP      Secondary BTS (default: 192.168.1.111)
  --secondary-jump U@H  Jump host for secondary (default: desktop-026@10.0.150.141)
  --channels LIST     Secondary channels, one iteration each (default: 36,100,149)
  --widths LIST       Widths to check, e.g. HT80 or HT20,HT40,HT80 (default: all)
  --seconds N         Length of each 50+50 check (default: 30)
  --trex IP           TRex server (default: 192.168.1.2)
  -h, --help          Show help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stand) TARGET_STAND="$2"; shift 2 ;;
    --primary) PRIMARY="$2"; shift 2 ;;
    --secondary) SECONDARY="$2"; shift 2 ;;
    --secondary-jump) SECONDARY_JUMP="$2"; shift 2 ;;
    --channels) CHANNELS="$2"; shift 2 ;;
    --widths) WIDTHS="$2"; shift 2 ;;
    --seconds) SECONDS="$2"; shift 2 ;;
    --trex) TREX="$2"; shift 2 ;;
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

echo "[jenkins] Triggering Spectrum on stand=${TARGET_STAND} secondary=${SECONDARY} via ${SECONDARY_JUMP:-direct} channels=${CHANNELS} widths=${WIDTHS}"
HTTP="$(curl -s -D /tmp/trigger-spectrum.hdr -o /tmp/trigger-spectrum.out -w "%{http_code}" \
  -u "${JENKINS_USER}:${JENKINS_TOKEN}" -X POST \
  -H "${CRUMB_FIELD}: ${CRUMB}" \
  "${JENKINS_URL}/${JOB_PATH}/buildWithParameters" \
  --data-urlencode "TARGET_STAND=${TARGET_STAND}" \
  --data-urlencode "Primary BTS=${PRIMARY}" \
  --data-urlencode "Secondary BTS=${SECONDARY}" \
  --data-urlencode "Secondary jump=${SECONDARY_JUMP}" \
  --data-urlencode "Secondary jump password=${SECONDARY_JUMP_PASSWORD}" \
  --data-urlencode "Secondary channels=${CHANNELS}" \
  --data-urlencode "Widths=${WIDTHS}" \
  --data-urlencode "Traffic seconds=${SECONDS}" \
  --data-urlencode "TRex server=${TREX}")"

if [[ "$HTTP" != "201" && "$HTTP" != "200" && "$HTTP" != "302" ]]; then
  echo "Trigger failed (HTTP ${HTTP})" >&2
  head -20 /tmp/trigger-spectrum.out >&2
  exit 1
fi

QUEUE_URL="$(grep -i '^Location:' /tmp/trigger-spectrum.hdr | awk '{print $2}' | tr -d '\r' || true)"
echo "[jenkins] Queued: ${QUEUE_URL:-'(see Jenkins UI)'}"
