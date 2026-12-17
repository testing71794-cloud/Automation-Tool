#!/usr/bin/env bash
# Full portal host setup on dedicated macOS (Android + iOS local USB execution).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

echo "Mobile Automation Portal — macOS portal host setup"
echo "Target: local ADB + Appium + Xcode/XCUITest/WDA for multi-device Android and iOS."
echo

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "This script is intended for macOS (Darwin). Detected: $(uname -s)"
  exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
  echo "Install Homebrew first: https://brew.sh"
  exit 1
fi

echo "==> Core toolchain"
brew install python@3.11 node@20 2>/dev/null || brew install python@3.11 node
# Android platform-tools (adb)
if ! command -v adb >/dev/null 2>&1; then
  brew install --cask android-platform-tools || brew install android-platform-tools || true
fi

echo "==> Python venv + backend deps"
if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
if [[ -f backend/requirements.txt ]]; then
  pip install -r backend/requirements.txt
fi

echo "==> Frontend deps"
if [[ -d frontend ]]; then
  (cd frontend && npm install)
fi

echo "==> Appium + drivers"
if ! command -v appium >/dev/null 2>&1; then
  npm install -g appium@2.11.5
fi
if ! appium driver list --installed 2>/dev/null | grep -qi uiautomator2; then
  appium driver install uiautomator2 || true
fi
if ! appium driver list --installed 2>/dev/null | grep -qi xcuitest; then
  appium driver install xcuitest || true
fi

echo "==> Optional libimobiledevice (USB UDID listing)"
brew install libimobiledevice ideviceinstaller 2>/dev/null || true

mkdir -p logs data/config data/backups data/apps data/wda_derived
if [[ ! -f data/config/.env && -f data/config/.env.example ]]; then
  cp data/config/.env.example data/config/.env
fi

chmod +x Start_Portal.sh Stop_Portal.sh scripts/macos/*.sh 2>/dev/null || true

echo
echo "Manual requirements (not automated):"
echo "  1. Install Xcode from the App Store + Command Line Tools: xcode-select --install"
echo "  2. Open Xcode once; accept license; sign into your Apple Developer team"
echo "  3. Sign WebDriverAgent (XCUITest) with your development team; trust profile on each iPhone"
echo "  4. Enable USB debugging on Android devices; trust this Mac"
echo "  5. Start portal: ./Start_Portal.sh"
echo "  6. Settings → iOS Appium Host: leave empty or http://127.0.0.1:4723 (no remote Mac URL required)"
echo
echo "Migration: copy data/portal.db and data/ assets from Windows before first start — see docs/MAC_MIGRATION_CHECKLIST.md"
echo "Never claim device readiness until physical Android and iOS sessions retrieve page source + screenshot."
