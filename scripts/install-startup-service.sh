#!/usr/bin/env bash
set -euo pipefail

PLATFORM="${1:-auto}"

case "${PLATFORM}" in
  auto)
    case "$(uname -s)" in
      Darwin)
        exec "${0%/*}/install-launchd.sh"
        ;;
      Linux)
        exec "${0%/*}/install-systemd.sh"
        ;;
      *)
        echo "[install-startup-service] FAIL: unsupported OS $(uname -s)"
        exit 1
        ;;
    esac
    ;;
  launchd|launchctl|mac|darwin)
    exec "${0%/*}/install-launchd.sh"
    ;;
  systemd|linux)
    exec "${0%/*}/install-systemd.sh"
    ;;
  *)
    echo "[install-startup-service] FAIL: unknown target '${PLATFORM}'"
    echo "  usage: $0 [auto|launchd|systemd]"
    exit 1
    ;;
esac
