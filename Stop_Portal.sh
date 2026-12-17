#!/usr/bin/env bash
# Mobile Automation Portal — macOS / Linux stop (mirrors Stop_Portal.bat).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

echo "Stopping Mobile Automation Portal processes..."

_kill_pidfile() {
  local file="$1"
  if [[ -f "$file" ]]; then
    local pid
    pid="$(cat "$file" 2>/dev/null || true)"
    if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$file"
  fi
}

_kill_pidfile logs/frontend.pid
_kill_pidfile logs/backend.pid
# Only stop Appium if this portal started it (pid file present).
_kill_pidfile logs/appium.pid

# Best-effort: free portal ports if orphaned (do not kill unrelated Appium without pid file).
for port in 8000 5173; do
  if command -v lsof >/dev/null 2>&1; then
    pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
    if [[ -n "${pids:-}" ]]; then
      # shellcheck disable=SC2086
      kill $pids 2>/dev/null || true
    fi
  fi
done

echo "Done. Note: system Appium servers not started by this portal were left running."
