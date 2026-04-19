#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-18080}"
NO_INSTALL="${NO_INSTALL:-0}"
KEEP_SERVER="${KEEP_SERVER:-0}"
SKIP_MOCK_EVENT="${SKIP_MOCK_EVENT:-0}"
SERVER_LOG="${SERVER_LOG:-/tmp/codex-feishu-stream-bridge.local-test.log}"

echo "[local-test] root=${ROOT_DIR}"
echo "[local-test] host=${HOST} port=${PORT}"

if [[ ! -d .venv ]]; then
  echo "[local-test] creating virtualenv..."
  python3 -m venv .venv
fi

PYTHON_BIN=".venv/bin/python"
PIP_BIN=".venv/bin/pip"

if [[ "${NO_INSTALL}" != "1" ]]; then
  echo "[local-test] installing dependencies..."
  "${PIP_BIN}" install -r requirements.txt
else
  echo "[local-test] skip install because NO_INSTALL=1"
fi

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
  echo "[local-test] loaded .env"
fi

# Allow local startup without real credentials.
export FEISHU_APP_ID="${FEISHU_APP_ID:-cli_local_test}"
export FEISHU_APP_SECRET="${FEISHU_APP_SECRET:-sec_local_test}"
export FEISHU_STREAM_MODE="${FEISHU_STREAM_MODE:-patch}"
export FEISHU_REPLY_IN_THREAD="${FEISHU_REPLY_IN_THREAD:-true}"
export FEISHU_REQUIRE_MENTION="${FEISHU_REQUIRE_MENTION:-false}"
export CODEX_BIN="${CODEX_BIN:-codex}"
export CODEX_WORKDIR="${CODEX_WORKDIR:-${ROOT_DIR}}"
export LOG_LEVEL="${LOG_LEVEL:-INFO}"

if command -v "${CODEX_BIN}" >/dev/null 2>&1; then
  if ! "${CODEX_BIN}" login status >/dev/null 2>&1; then
    echo "[local-test] WARN: codex login status not ok; mock event may not produce model output."
  fi
else
  echo "[local-test] WARN: ${CODEX_BIN} not found; mock event may fail asynchronously."
fi

echo "[local-test] starting server..."
"${PYTHON_BIN}" -m uvicorn app.main:app --host "${HOST}" --port "${PORT}" >"${SERVER_LOG}" 2>&1 &
SERVER_PID=$!

cleanup() {
  if [[ "${KEEP_SERVER}" == "1" ]]; then
    echo "[local-test] KEEP_SERVER=1, server kept running (pid=${SERVER_PID})"
    echo "[local-test] log: ${SERVER_LOG}"
    return
  fi
  if kill -0 "${SERVER_PID}" >/dev/null 2>&1; then
    kill "${SERVER_PID}" >/dev/null 2>&1 || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "[local-test] waiting for /health ..."
for _ in $(seq 1 30); do
  if curl -sS "http://${HOST}:${PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

HEALTH_RESP="$(curl -sS "http://${HOST}:${PORT}/health")"
echo "[local-test] /health => ${HEALTH_RESP}"
if [[ "${HEALTH_RESP}" != *'"ok":true'* ]]; then
  echo "[local-test] health check failed"
  echo "[local-test] server log:"
  tail -n 80 "${SERVER_LOG}" || true
  exit 1
fi

CHALLENGE_PAYLOAD='{"type":"url_verification","challenge":"local_test_challenge_123"}'
CHALLENGE_RESP="$(curl -sS -X POST "http://${HOST}:${PORT}/webhook/feishu/events" \
  -H 'Content-Type: application/json' \
  -d "${CHALLENGE_PAYLOAD}")"
echo "[local-test] challenge => ${CHALLENGE_RESP}"
if [[ "${CHALLENGE_RESP}" != *'"challenge":"local_test_challenge_123"'* ]]; then
  echo "[local-test] challenge response check failed"
  echo "[local-test] server log:"
  tail -n 80 "${SERVER_LOG}" || true
  exit 1
fi

if [[ "${SKIP_MOCK_EVENT}" == "1" ]]; then
  echo "[local-test] skip mock event because SKIP_MOCK_EVENT=1"
  echo "[local-test] PASS"
  echo "[local-test] server log: ${SERVER_LOG}"
  echo "[local-test] tip: set KEEP_SERVER=1 to keep server alive for manual testing."
  exit 0
fi

MOCK_EVENT='{
  "header":{"event_type":"im.message.receive_v1"},
  "event":{
    "sender":{"sender_id":{"open_id":"ou_local_test_user"},"sender_type":"user"},
    "message":{
      "message_id":"om_local_test_001",
      "chat_id":"oc_local_test_chat",
      "chat_type":"p2p",
      "message_type":"text",
      "content":"{\"text\":\"请用一句话介绍这个桥接服务\"}",
      "mentions":[]
    }
  }
}'
MOCK_RESP="$(curl -sS -X POST "http://${HOST}:${PORT}/webhook/feishu/events" \
  -H 'Content-Type: application/json' \
  -d "${MOCK_EVENT}")"
echo "[local-test] mock event => ${MOCK_RESP}"
if [[ "${MOCK_RESP}" != *'"code":0'* ]]; then
  echo "[local-test] mock event callback failed"
  echo "[local-test] server log:"
  tail -n 120 "${SERVER_LOG}" || true
  exit 1
fi

# Give async worker a short window to run and log.
sleep 1

echo "[local-test] PASS"
echo "[local-test] server log: ${SERVER_LOG}"
echo "[local-test] tip: set KEEP_SERVER=1 to keep server alive for manual testing."
