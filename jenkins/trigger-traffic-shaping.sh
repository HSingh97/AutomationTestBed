#!/usr/bin/env bash
# Trigger Jenkins: Automation Framework / Traffic Shaping
#
# Examples:
#   ./jenkins/trigger-traffic-shaping.sh --bandwidth HT20 --limits 10/10 --time 20
#   ./jenkins/trigger-traffic-shaping.sh --wait
#
# Auth: JENKINS_USER + ~/.jenkins-api-token (token is never placed in the URL)

set -euo pipefail

JENKINS_URL="${JENKINS_URL:-http://127.0.0.1:8081}"
JENKINS_USER="${JENKINS_USER:-harman}"
JOB_PATH="job/Automation%20Framework/job/Traffic%20Shaping"

CASES="${CASES:-}"
BANDWIDTH="${BANDWIDTH:-HT20}"
LIMITS="${LIMITS:-10/10}"
DURATION="${DURATION:-30}"
STABILITY="${STABILITY:-120}"
PACKET_SIZE="${PACKET_SIZE:-1500}"
SU_COUNT="${SU_COUNT:-1}"
TREX_SERVER="${TREX_SERVER:-192.168.1.2}"
BTS_IP="${BTS_IP:-192.168.3.20}"
CPE_IP="${CPE_IP:-192.168.3.21}"
WAIT="${WAIT:-false}"
POLL_SECONDS="${POLL_SECONDS:-20}"

usage() {
  cat <<'EOF'
Usage: trigger-traffic-shaping.sh [OPTIONS]

Options:
  --cases LIST        TS_05,TS_11 or lab or all (runs the plan instead of a custom sweep)
  --bandwidth LIST    HT20,HT40+,HT80 (default: HT20)
  --limits LIST       10/10,20/20,... or all (default: 10/10)
  --time SECONDS      Per-limit duration (default: 30)
  --stability-time SECONDS  TS_44 to TS_49 duration (default: 120)
  --packet-size N     Frame size bytes (default: 1500)
  --su-count N        Number of SUs (default: 1)
  --trex-server IP    TRex server (default: 192.168.1.2)
  --bts-ip IP         BTS (default: 192.168.3.20)
  --cpe-ip IP         CPE (default: 192.168.3.21)
  --wait              Poll until the build completes
  -h, --help          Show help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stand) echo "This job runs only on qa-lab-01" >&2; exit 1 ;;
    --cases) CASES="$2"; shift 2 ;;
    --bandwidth) BANDWIDTH="$2"; shift 2 ;;
    --limits) LIMITS="$2"; shift 2 ;;
    --time) DURATION="$2"; shift 2 ;;
    --stability-time) STABILITY="$2"; shift 2 ;;
    --packet-size) PACKET_SIZE="$2"; shift 2 ;;
    --su-count) SU_COUNT="$2"; shift 2 ;;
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

bw_key="$(printf '%s' "${BANDWIDTH}" | tr '[:lower:]' '[:upper:]' | tr -d ' ')"
if [[ -z "${bw_key}" || "${bw_key}" == "ALL" ]]; then
  bw_key="HT20,HT40+,HT80"
fi
BANDWIDTH=""
IFS=',' read -ra bw_items <<<"${bw_key}"
for item in "${bw_items[@]}"; do
  case "${item}" in
    HT20|HT80|HT160) norm="${item}" ;;
    HT40|HT40+) norm="HT40+" ;;
    *) echo "Unknown bandwidth: ${item}" >&2; exit 1 ;;
  esac
  BANDWIDTH="${BANDWIDTH:+${BANDWIDTH},}${norm}"
done

limit_key="$(printf '%s' "${LIMITS}" | tr -d ' ')"
if [[ -z "${limit_key}" || "${limit_key,,}" == "all" ]]; then
  LIMITS=""
  for n in 10 20 30 40 50 60 70 80 90 100; do
    LIMITS="${LIMITS:+${LIMITS},}${n}/${n}"
  done
else
  LIMITS=""
  IFS=',' read -ra limit_items <<<"${limit_key}"
  for item in "${limit_items[@]}"; do
    if [[ ! "${item}" =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]]; then
      echo "Unknown limit: ${item} (use 10/10)" >&2
      exit 1
    fi
    LIMITS="${LIMITS:+${LIMITS},}${item}"
  done
fi

CRUMB_JSON="$(curl -fsS -u "${JENKINS_USER}:${JENKINS_TOKEN}" "${JENKINS_URL}/crumbIssuer/api/json")"
CRUMB="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumb',''))" <<<"$CRUMB_JSON")"
CRUMB_FIELD="$(python3 -c "import json,sys; print(json.load(sys.stdin).get('crumbRequestField','Jenkins-Crumb'))" <<<"$CRUMB_JSON")"

POST_DATA=(
  --data-urlencode "CASES=${CASES}"
  --data-urlencode "BANDWIDTH=${BANDWIDTH}"
  --data-urlencode "LIMITS=${LIMITS}"
  --data-urlencode "BTS IP=${BTS_IP}"
  --data-urlencode "CPE IP=${CPE_IP}"
  --data-urlencode "Packet size=${PACKET_SIZE}"
  --data-urlencode "Seconds each=${DURATION}"
  --data-urlencode "Stability seconds=${STABILITY}"
  --data-urlencode "SU count=${SU_COUNT}"
  --data-urlencode "TRex server IP=${TREX_SERVER}"
)

if [[ -n "${CASES}" ]]; then
  CASES="$(python3 - <<PY
from traffic.shaping_cases import resolve_cases
print(",".join(case.case_id for case in resolve_cases("${CASES}")))
PY
)"
fi

echo "[jenkins] Triggering Traffic Shaping on qa-lab-01"
if [[ -n "${CASES}" ]]; then
  echo "[jenkins] Cases ${CASES}  ${DURATION}s"
else
  echo "[jenkins] Bandwidth ${BANDWIDTH}  Limits ${LIMITS}  ${DURATION}s"
fi
HTTP="$(curl -s -D /tmp/trigger-shaping.hdr -o /tmp/trigger-shaping.out -w "%{http_code}" \
  -u "${JENKINS_USER}:${JENKINS_TOKEN}" -X POST \
  -H "${CRUMB_FIELD}: ${CRUMB}" \
  "${JENKINS_URL}/${JOB_PATH}/buildWithParameters" \
  "${POST_DATA[@]}")"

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
