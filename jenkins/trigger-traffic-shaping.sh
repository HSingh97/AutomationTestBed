#!/usr/bin/env bash
# Trigger Jenkins: Automation Framework / Traffic Shaping
#
# The job runs the shaping plan. The form only asks for stability duration,
# BTS IP, CPE IP, packet size, and the TRex server.
#
# Auth: JENKINS_USER + ~/.jenkins-api-token (token is never placed in the URL)

set -euo pipefail

JENKINS_URL="${JENKINS_URL:-http://127.0.0.1:8081}"
JENKINS_USER="${JENKINS_USER:-harman}"
JOB_PATH="job/Automation%20Framework/job/Traffic%20Shaping"

STABILITY="${STABILITY:-120}"
PACKET_SIZE="${PACKET_SIZE:-1500}"
TREX_SERVER="${TREX_SERVER:-192.168.1.2}"
BTS_IP="${BTS_IP:-192.168.3.20}"
CPE_IP="${CPE_IP:-192.168.3.21}"
WAIT="${WAIT:-false}"
POLL_SECONDS="${POLL_SECONDS:-20}"

usage() {
  cat <<'EOF'
Usage: trigger-traffic-shaping.sh [OPTIONS]

Options:
  --stability-time SECONDS  Stability cases, used as given (default: 120)
  --packet-size N           Frame size bytes (default: 1500)
  --trex-server IP          TRex server (default: 192.168.1.2)
  --bts-ip IP               BTS (default: 192.168.3.20)
  --cpe-ip IP               CPE (default: 192.168.3.21)
  --wait                    Poll until the build completes
  -h, --help                Show help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stand) echo "This job runs only on qa-lab-01" >&2; exit 1 ;;
    --stability-time) STABILITY="$2"; shift 2 ;;
    --packet-size) PACKET_SIZE="$2"; shift 2 ;;
    --trex-server|--trex-ip) TREX_SERVER="$2"; shift 2 ;;
    --bts-ip) BTS_IP="$2"; shift 2 ;;
    --cpe-ip) CPE_IP="$2"; shift 2 ;;
    --wait) WAIT=true; shift ;;
    -h|--help) usage; exit 0 ;;
    --) shift; break ;;
    -*) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
    *) echo "Unexpected argument: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "${JENKINS_TOKEN:-}" ]]; then
  if [[ -f "${HOME}/.jenkins-api-token" ]]; then
    JENKINS_TOKEN="$(<"${HOME}/.jenkins-api-token")"
  else
    echo "Set JENKINS_TOKEN or create ~/.jenkins-api-token" >&2
    exit 1
  fi
fi

if [[ ! "${STABILITY}" =~ ^[1-9][0-9]*$ ]]; then
  echo "Stability time must be a whole number, 1 or more." >&2
  exit 1
fi
if [[ ! "${PACKET_SIZE}" =~ ^[1-9][0-9]*$ ]]; then
  echo "Packet size must be a whole number, 1 or more." >&2
  exit 1
fi

CRUMB_JSON="$(curl -fsS -u "${JENKINS_USER}:${JENKINS_TOKEN}" "${JENKINS_URL}/crumbIssuer/api/json")"
CRUMB="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumb',''))" <<<"$CRUMB_JSON")"
CRUMB_FIELD="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumbRequestField','Jenkins-Crumb'))" <<<"$CRUMB_JSON")"

echo "[jenkins] Triggering Traffic Shaping on qa-lab-01"
echo "[jenkins] BTS ${BTS_IP}  CPE ${CPE_IP}  packet ${PACKET_SIZE}  stability ${STABILITY}s  TRex ${TREX_SERVER}"
HTTP="$(curl -s -D /tmp/trigger-shaping.hdr -o /tmp/trigger-shaping.out -w "%{http_code}" \
  -u "${JENKINS_USER}:${JENKINS_TOKEN}" -X POST \
  -H "${CRUMB_FIELD}: ${CRUMB}" \
  "${JENKINS_URL}/${JOB_PATH}/buildWithParameters" \
  --data-urlencode "Stability seconds=${STABILITY}" \
  --data-urlencode "BTS IP=${BTS_IP}" \
  --data-urlencode "CPE IP=${CPE_IP}" \
  --data-urlencode "Packet size=${PACKET_SIZE}" \
  --data-urlencode "TRex server IP=${TREX_SERVER}")"

if [[ "$HTTP" != "201" && "$HTTP" != "200" && "$HTTP" != "302" ]]; then
  echo "Trigger failed (HTTP ${HTTP})" >&2
  head -20 /tmp/trigger-shaping.out >&2
  exit 1
fi

QUEUE_URL="$(grep -i '^Location:' /tmp/trigger-shaping.hdr | awk '{print $2}' | tr -d '\r' || true)"
echo "[jenkins] Queued: ${QUEUE_URL:-'(see Jenkins UI)'}"

if [[ "$WAIT" != "true" ]]; then
  exit 0
fi

echo "[jenkins] Waiting for build to start..."
BUILD_NUM=""
for _ in $(seq 1 60); do
  sleep 2
  BUILD_NUM="$(curl -fsS -u "${JENKINS_USER}:${JENKINS_TOKEN}" \
    "${JENKINS_URL}/${JOB_PATH}/lastBuild/api/json?tree=number,building" | \
    python3 -c "import json,sys; d=json.load(sys.stdin); print(d['number'] if d.get('building') else '')" 2>/dev/null || true)"
  [[ -n "$BUILD_NUM" ]] && break
done

if [[ -z "$BUILD_NUM" ]]; then
  echo "[jenkins] Timed out waiting for build to start" >&2
  exit 1
fi

BUILD_API="${JENKINS_URL}/${JOB_PATH}/${BUILD_NUM}/"
echo "[jenkins] Build #${BUILD_NUM}: ${BUILD_API}"
while true; do
  BUILDING="$(curl -fsS -u "${JENKINS_USER}:${JENKINS_TOKEN}" \
    "${BUILD_API}api/json?tree=building,result" | \
    python3 -c "import json,sys; d=json.load(sys.stdin); print('yes' if d.get('building') else d.get('result',''))")"
  if [[ "$BUILDING" != "yes" ]]; then
    echo "[jenkins] Finished: ${BUILDING}"
    [[ "$BUILDING" == "SUCCESS" || "$BUILDING" == "UNSTABLE" ]] || exit 1
    exit 0
  fi
  sleep "$POLL_SECONDS"
done
