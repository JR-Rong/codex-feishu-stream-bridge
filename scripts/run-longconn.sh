#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
CODEX_BIN="${CODEX_BIN:-codex}"
CODEX_HOME="${CODEX_HOME:-${ROOT_DIR}/.codex-home}"

if [[ ! -x "${PYTHON_BIN}" ]]; then
  echo "[run-longconn] FAIL: missing python runtime at ${PYTHON_BIN}"
  exit 1
fi

if [[ ! -f "${HOME}/.codex/auth.json" && ! -f "${CODEX_HOME}/auth.json" ]]; then
  echo "[run-longconn] FAIL: missing codex auth.json"
  exit 1
fi

if [[ ! -f "${CODEX_HOME}/auth.json" ]]; then
  mkdir -p "${CODEX_HOME}/sessions"
  cp -f "${HOME}/.codex/auth.json" "${CODEX_HOME}/auth.json"
  if [[ -f "${HOME}/.codex/config.toml" ]]; then
    cp -f "${HOME}/.codex/config.toml" "${CODEX_HOME}/config.toml"
  fi
fi

if ! command -v "${CODEX_BIN}" >/dev/null 2>&1; then
  echo "[run-longconn] FAIL: ${CODEX_BIN} not found"
  exit 1
fi

if ! CODEX_HOME="${CODEX_HOME}" "${CODEX_BIN}" login status >/dev/null 2>&1; then
  echo "[run-longconn] FAIL: codex login status failed"
  exit 1
fi

echo "[run-longconn] root=${ROOT_DIR}"
echo "[run-longconn] CODEX_HOME=${CODEX_HOME}"
exec env CODEX_HOME="${CODEX_HOME}" "${PYTHON_BIN}" -m app.longconn_main
