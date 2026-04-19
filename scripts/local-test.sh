#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

NO_INSTALL="${NO_INSTALL:-0}"
CHECK_ONLY="${CHECK_ONLY:-0}"
RUN_IN_BACKGROUND="${RUN_IN_BACKGROUND:-0}"
SERVER_LOG="${SERVER_LOG:-/tmp/codex-feishu-stream-bridge.longconn.log}"

echo "[local-test] root=${ROOT_DIR}"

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
export FEISHU_STREAM_MODE="${FEISHU_STREAM_MODE:-cardkit}"
export FEISHU_REPLY_IN_THREAD="${FEISHU_REPLY_IN_THREAD:-true}"
export FEISHU_REQUIRE_MENTION="${FEISHU_REQUIRE_MENTION:-false}"
export FEISHU_ACK_REACTION="${FEISHU_ACK_REACTION:-OK}"
export CODEX_BIN="${CODEX_BIN:-codex}"
export CODEX_WORKDIR="${CODEX_WORKDIR:-${ROOT_DIR}}"
export LOG_LEVEL="${LOG_LEVEL:-INFO}"

if [[ -z "${CODEX_HOME:-}" ]]; then
  export CODEX_HOME="${ROOT_DIR}/.codex-home"
fi

if [[ ! -f "${CODEX_HOME}/auth.json" ]]; then
  if [[ ! -f "${HOME}/.codex/auth.json" ]]; then
    echo "[local-test] FAIL: missing ${HOME}/.codex/auth.json"
    exit 1
  fi
  mkdir -p "${CODEX_HOME}/sessions"
  cp -f "${HOME}/.codex/auth.json" "${CODEX_HOME}/auth.json"
  if [[ -f "${HOME}/.codex/config.toml" ]]; then
    cp -f "${HOME}/.codex/config.toml" "${CODEX_HOME}/config.toml"
  fi
  echo "[local-test] staged CODEX_HOME=${CODEX_HOME}"
fi

if command -v "${CODEX_BIN}" >/dev/null 2>&1; then
  if ! CODEX_HOME="${CODEX_HOME}" "${CODEX_BIN}" login status >/dev/null 2>&1; then
    echo "[local-test] FAIL: codex login status not ok with CODEX_HOME=${CODEX_HOME}"
    exit 1
  fi
else
  echo "[local-test] FAIL: ${CODEX_BIN} not found"
  exit 1
fi

echo "[local-test] running unit tests..."
PYTHONPATH="${ROOT_DIR}" "${PYTHON_BIN}" -m unittest tests.test_longconn_bridge -v

echo "[local-test] running syntax checks..."
PYTHONPYCACHEPREFIX=/tmp/pycache python3 -m py_compile app/*.py

if [[ "${CHECK_ONLY}" == "1" ]]; then
  echo "[local-test] PASS: preflight checks completed"
  exit 0
fi

echo "[local-test] starting Feishu long-connection runner..."
if [[ "${RUN_IN_BACKGROUND}" == "1" ]]; then
  nohup env CODEX_HOME="${CODEX_HOME}" "${PYTHON_BIN}" -m app.longconn_main >"${SERVER_LOG}" 2>&1 </dev/null &
  SERVER_PID=$!
  sleep 2
  if ! kill -0 "${SERVER_PID}" >/dev/null 2>&1; then
    echo "[local-test] FAIL: background runner exited early"
    tail -n 120 "${SERVER_LOG}" || true
    exit 1
  fi
  echo "[local-test] background pid=${SERVER_PID}"
  echo "[local-test] log=${SERVER_LOG}"
  exit 0
fi

echo "[local-test] foreground log=${SERVER_LOG}"
env CODEX_HOME="${CODEX_HOME}" "${PYTHON_BIN}" -m app.longconn_main 2>&1 | tee "${SERVER_LOG}"
