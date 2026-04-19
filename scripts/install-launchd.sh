#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.codex.feishu.stream.bridge"
SOURCE_PLIST="${ROOT_DIR}/launchd/${LABEL}.plist"
TARGET_PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
LOG_DIR="${HOME}/Library/Logs/codex-feishu-stream-bridge"

mkdir -p "${HOME}/Library/LaunchAgents" "${LOG_DIR}"

if [[ ! -f "${SOURCE_PLIST}" ]]; then
  echo "[install-launchd] FAIL: missing template plist at ${SOURCE_PLIST}"
  exit 1
fi

sed \
  -e "s|__PROJECT_DIR__|${ROOT_DIR}|g" \
  -e "s|__HOME__|${HOME}|g" \
  "${SOURCE_PLIST}" > "${TARGET_PLIST}"
plutil -lint "${TARGET_PLIST}" >/dev/null

launchctl unload "${TARGET_PLIST}" >/dev/null 2>&1 || true
launchctl load "${TARGET_PLIST}"
launchctl kickstart -k "gui/$(id -u)/${LABEL}"

echo "[install-launchd] installed ${TARGET_PLIST}"
echo "[install-launchd] logs:"
echo "  stdout -> ${LOG_DIR}/stdout.log"
echo "  stderr -> ${LOG_DIR}/stderr.log"
