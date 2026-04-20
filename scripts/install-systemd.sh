#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="codex-feishu-stream-bridge.service"
SOURCE_UNIT="${ROOT_DIR}/systemd/${SERVICE_NAME}"
TARGET_DIR="${HOME}/.config/systemd/user"
TARGET_UNIT="${TARGET_DIR}/${SERVICE_NAME}"
CODEX_BIN="${CODEX_BIN:-codex}"

if [[ ! -f "${SOURCE_UNIT}" ]]; then
  echo "[install-systemd] FAIL: missing unit template at ${SOURCE_UNIT}"
  exit 1
fi

if ! command -v systemctl >/dev/null 2>&1; then
  echo "[install-systemd] FAIL: systemctl not found"
  exit 1
fi

mkdir -p "${TARGET_DIR}"

sed \
  -e "s|__PROJECT_DIR__|${ROOT_DIR}|g" \
  -e "s|__HOME__|${HOME}|g" \
  -e "s|__CODEX_BIN__|${CODEX_BIN}|g" \
  "${SOURCE_UNIT}" > "${TARGET_UNIT}"

systemctl --user daemon-reload
systemctl --user enable --now "${SERVICE_NAME}"

echo "[install-systemd] installed ${TARGET_UNIT}"
echo "[install-systemd] status:"
systemctl --user --no-pager status "${SERVICE_NAME}"
echo "[install-systemd] logs:"
echo "  journalctl --user -u ${SERVICE_NAME} -f"
