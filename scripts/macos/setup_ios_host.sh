#!/usr/bin/env bash
set -euo pipefail

echo "Mobile Automation Portal - macOS iOS execution host setup"
echo "This host runs Appium + XCUITest for physical iPhones."

if ! command -v brew >/dev/null 2>&1; then
  echo "Install Homebrew first: https://brew.sh"
  exit 1
fi

if ! command -v node >/dev/null 2>&1; then
  brew install node@20
fi

if ! command -v python3 >/dev/null 2>&1; then
  brew install python@3.11
fi

# Reuse Appium if present; only install when missing
if ! command -v appium >/dev/null 2>&1; then
  npm install -g appium@2.11.5
fi

if ! appium driver list --installed 2>/dev/null | grep -qi xcuitest; then
  appium driver install xcuitest
fi

echo
echo "Manual requirements (not automated):"
echo "  1. Install Xcode + command line tools"
echo "  2. Sign WebDriverAgent with your Apple developer team"
echo "  3. Trust the developer profile on the physical iPhone"
echo "  4. Start Appium: appium --address 0.0.0.0 --port 4723"
echo "  5. Set IOS_APPIUM_URL in the Windows portal data/config/.env to this Mac's IP"
echo
echo "Never claim iOS readiness until a physical device session can retrieve page source + screenshot."
