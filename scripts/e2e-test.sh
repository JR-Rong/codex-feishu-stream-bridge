#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

HOST="${HOST:-127.0.0.1}"
APP_PORT="${APP_PORT:-18080}"
FAKE_PORT="${FAKE_PORT:-19090}"
NO_INSTALL="${NO_INSTALL:-0}"
MAX_WAIT_SEC="${MAX_WAIT_SEC:-240}"
APP_LOG="${APP_LOG:-/tmp/codex-feishu-stream-bridge.e2e.app.log}"
FAKE_LOG="${FAKE_LOG:-/tmp/codex-feishu-stream-bridge.e2e.fake.log}"

echo "[e2e] root=${ROOT_DIR}"
echo "[e2e] app=${HOST}:${APP_PORT} fake-feishu=${HOST}:${FAKE_PORT}"

if [[ ! -f "${HOME}/.codex/auth.json" ]]; then
  echo "[e2e] FAIL: missing ${HOME}/.codex/auth.json"
  exit 1
fi

if [[ ! -d .venv ]]; then
  echo "[e2e] creating virtualenv..."
  python3 -m venv .venv
fi

PYTHON_BIN=".venv/bin/python"
PIP_BIN=".venv/bin/pip"

if [[ "${NO_INSTALL}" != "1" ]]; then
  echo "[e2e] installing dependencies..."
  "${PIP_BIN}" install -r requirements.txt
else
  echo "[e2e] skip install because NO_INSTALL=1"
fi

mkdir -p .codex-home-e2e/sessions
cp -f "${HOME}/.codex/auth.json" .codex-home-e2e/auth.json
if [[ -f "${HOME}/.codex/config.toml" ]]; then
  cp -f "${HOME}/.codex/config.toml" .codex-home-e2e/config.toml
fi
export CODEX_HOME="${ROOT_DIR}/.codex-home-e2e"

if ! CODEX_HOME="${CODEX_HOME}" codex login status >/dev/null 2>&1; then
  echo "[e2e] FAIL: codex login status failed with CODEX_HOME=${CODEX_HOME}"
  exit 1
fi

echo "[e2e] starting fake feishu server..."
"${PYTHON_BIN}" scripts/fake_feishu_server.py "${FAKE_PORT}" >"${FAKE_LOG}" 2>&1 &
FAKE_PID=$!

cleanup() {
  if kill -0 "${APP_PID:-0}" >/dev/null 2>&1; then
    kill "${APP_PID}" >/dev/null 2>&1 || true
    wait "${APP_PID}" 2>/dev/null || true
  fi
  if kill -0 "${FAKE_PID:-0}" >/dev/null 2>&1; then
    kill "${FAKE_PID}" >/dev/null 2>&1 || true
    wait "${FAKE_PID}" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "[e2e] waiting fake-feishu /__health..."
for _ in $(seq 1 30); do
  if curl -sS "http://${HOST}:${FAKE_PORT}/__health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

FAKE_HEALTH="$(curl -sS "http://${HOST}:${FAKE_PORT}/__health")"
if [[ "${FAKE_HEALTH}" != *'"ok": true'* && "${FAKE_HEALTH}" != *'"ok":true'* ]]; then
  echo "[e2e] FAIL: fake feishu not healthy"
  echo "[e2e] fake log:"
  tail -n 60 "${FAKE_LOG}" || true
  exit 1
fi

echo "[e2e] starting bridge server..."
env \
  FEISHU_APP_ID="cli_e2e_app" \
  FEISHU_APP_SECRET="sec_e2e_secret" \
  FEISHU_DOMAIN="http://${HOST}:${FAKE_PORT}" \
  FEISHU_STREAM_MODE="cardkit" \
  FEISHU_REPLY_IN_THREAD="true" \
  FEISHU_REQUIRE_MENTION="false" \
  CODEX_BIN="${CODEX_BIN:-codex}" \
  CODEX_MODEL="${CODEX_MODEL:-}" \
  CODEX_WORKDIR="${ROOT_DIR}" \
  CODEX_HOME="${CODEX_HOME}" \
  LOG_LEVEL="${LOG_LEVEL:-INFO}" \
  "${PYTHON_BIN}" -m uvicorn app.main:app --host "${HOST}" --port "${APP_PORT}" >"${APP_LOG}" 2>&1 &
APP_PID=$!

echo "[e2e] waiting bridge /health ..."
for _ in $(seq 1 60); do
  if curl -sS "http://${HOST}:${APP_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

APP_HEALTH="$(curl -sS "http://${HOST}:${APP_PORT}/health")"
if [[ "${APP_HEALTH}" != *'"ok":true'* ]]; then
  echo "[e2e] FAIL: bridge health check failed"
  echo "[e2e] app log:"
  tail -n 120 "${APP_LOG}" || true
  exit 1
fi

echo "[e2e] challenge check..."
CHALLENGE_PAYLOAD='{"type":"url_verification","challenge":"e2e_challenge_ok"}'
CHALLENGE_RESP="$(curl -sS -X POST "http://${HOST}:${APP_PORT}/webhook/feishu/events" \
  -H 'Content-Type: application/json' \
  -d "${CHALLENGE_PAYLOAD}")"
if [[ "${CHALLENGE_RESP}" != *'"challenge":"e2e_challenge_ok"'* ]]; then
  echo "[e2e] FAIL: challenge check failed"
  echo "[e2e] response=${CHALLENGE_RESP}"
  exit 1
fi

send_event() {
  local msg_id="$1"
  local msg_text="$2"
  local payload
  payload="$(python3 - "$msg_id" "$msg_text" <<'PY'
import json
import sys

message_id = sys.argv[1]
message_text = sys.argv[2]
event = {
    "header": {"event_type": "im.message.receive_v1"},
    "event": {
        "sender": {"sender_id": {"open_id": "ou_e2e_user"}, "sender_type": "user"},
        "message": {
            "message_id": message_id,
            "chat_id": "oc_e2e_chat",
            "chat_type": "p2p",
            "message_type": "text",
            "content": json.dumps({"text": message_text}, ensure_ascii=False),
            "mentions": [],
        },
    },
}
print(json.dumps(event, ensure_ascii=False))
PY
)"
  curl -sS -X POST "http://${HOST}:${APP_PORT}/webhook/feishu/events" \
    -H 'Content-Type: application/json' \
    -d "${payload}"
}

echo "[e2e] sending first message..."
FIRST_RESP="$(send_event "om_e2e_001" "请只回复: ALPHA42")"
if [[ "${FIRST_RESP}" != *'"code":0'* ]]; then
  echo "[e2e] FAIL: first event callback failed"
  echo "[e2e] response=${FIRST_RESP}"
  exit 1
fi

echo "[e2e] waiting first stream completion..."
deadline=$((SECONDS + MAX_WAIT_SEC))
while (( SECONDS < deadline )); do
  STATE_RAW="$(curl -sS "http://${HOST}:${FAKE_PORT}/__state" || true)"
  if STATE="${STATE_RAW}" python3 - <<'PY'
import json
import os
import sys

raw = os.environ.get("STATE", "")
if not raw:
    sys.exit(1)
obj = json.loads(raw)
state = obj.get("state") or {}
if len(state.get("close_updates", [])) >= 1 and len(state.get("note_updates", [])) >= 1:
    sys.exit(0)
sys.exit(1)
PY
  then
    break
  fi
  sleep 1
done

STATE_RAW="$(curl -sS "http://${HOST}:${FAKE_PORT}/__state")"
if ! STATE="${STATE_RAW}" python3 - <<'PY'
import json
import os
import sys

obj = json.loads(os.environ["STATE"])
state = obj["state"]
ok = len(state.get("create_cards", [])) >= 1 and len(state.get("close_updates", [])) >= 1
sys.exit(0 if ok else 1)
PY
then
  echo "[e2e] FAIL: first message did not complete card stream"
  echo "[e2e] app log:"
  tail -n 200 "${APP_LOG}" || true
  echo "[e2e] fake log:"
  tail -n 120 "${FAKE_LOG}" || true
  exit 1
fi

THREAD_FILE="${ROOT_DIR}/.codex-feishu-thread-store.json"
if [[ ! -f "${THREAD_FILE}" ]]; then
  echo "[e2e] FAIL: thread store file missing: ${THREAD_FILE}"
  exit 1
fi

THREAD_ID_1="$(python3 - "${THREAD_FILE}" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, "r", encoding="utf-8") as f:
    obj = json.load(f)
print(obj.get("p2p:oc_e2e_chat", ""))
PY
)"
if [[ -z "${THREAD_ID_1}" ]]; then
  echo "[e2e] FAIL: thread id missing after first message"
  exit 1
fi
echo "[e2e] first thread id=${THREAD_ID_1}"

echo "[e2e] sending second message (resume same chat)..."
SECOND_RESP="$(send_event "om_e2e_002" "请只回复: SECOND")"
if [[ "${SECOND_RESP}" != *'"code":0'* ]]; then
  echo "[e2e] FAIL: second event callback failed"
  echo "[e2e] response=${SECOND_RESP}"
  exit 1
fi

echo "[e2e] waiting second stream completion..."
deadline=$((SECONDS + MAX_WAIT_SEC))
while (( SECONDS < deadline )); do
  STATE_RAW="$(curl -sS "http://${HOST}:${FAKE_PORT}/__state" || true)"
  if STATE="${STATE_RAW}" python3 - <<'PY'
import json
import os
import sys

raw = os.environ.get("STATE", "")
if not raw:
    sys.exit(1)
obj = json.loads(raw)
state = obj.get("state") or {}
if len(state.get("close_updates", [])) >= 2:
    sys.exit(0)
sys.exit(1)
PY
  then
    break
  fi
  sleep 1
done

THREAD_ID_2="$(python3 - "${THREAD_FILE}" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, "r", encoding="utf-8") as f:
    obj = json.load(f)
print(obj.get("p2p:oc_e2e_chat", ""))
PY
)"
if [[ -z "${THREAD_ID_2}" ]]; then
  echo "[e2e] FAIL: thread id missing after second message"
  exit 1
fi
if [[ "${THREAD_ID_1}" != "${THREAD_ID_2}" ]]; then
  echo "[e2e] FAIL: thread id changed unexpectedly (${THREAD_ID_1} -> ${THREAD_ID_2})"
  exit 1
fi

echo "[e2e] PASS"
echo "[e2e] thread_id=${THREAD_ID_2}"
echo "[e2e] app log=${APP_LOG}"
echo "[e2e] fake log=${FAKE_LOG}"
