#!/usr/bin/env bash
set -euo pipefail
mkdir -p logs
appium --address 0.0.0.0 --port 4723 2>&1 | tee logs/ios-appium.log
