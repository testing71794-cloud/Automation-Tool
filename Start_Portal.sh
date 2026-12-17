#!/usr/bin/env bash
# Mobile Automation Portal — macOS / Linux start (mirrors Start_Portal.bat).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Virtual environment missing. Run scripts/macos/setup_portal_host.sh first (or python3 -m venv .venv && pip install -r backend/requirements.txt)."
  exit 1
fi

mkdir -p logs
if [[ ! -f "data/config/.env" && -f "data/config/.env.example" ]]; then
  cp "data/config/.env.example" "data/config/.env"
  echo "Seeded data/config/.env from .env.example"
fi

echo "Starting Mobile Automation Portal..."
echo "Backend : http://127.0.0.1:8000"
echo "Frontend: http://127.0.0.1:5173"

if command -v appium >/dev/null 2>&1; then
  if curl -fsS --max-time 2 "http://127.0.0.1:4723/status" >/dev/null 2>&1; then
    echo "Reusing existing Appium on 4723"
  else
    echo "Starting local Appium on 4723..."
    nohup appium --address 127.0.0.1 --port 4723 >logs/appium.log 2>&1 &
    echo $! >logs/appium.pid
  fi
else
  echo "[WARN] Appium not found on PATH. Execution will fail preflight until Appium is available."
fi

echo "Starting backend..."
nohup .venv/bin/python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 >logs/backend.log 2>&1 &
echo $! >logs/backend.pid

echo "Waiting for backend health on http://127.0.0.1:8000/api/health ..."
ok=0
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "http://127.0.0.1:8000/api/health" >/dev/null 2>&1; then
    ok=1
    break
  fi
  sleep 0.5
done
if [[ "$ok" -ne 1 ]]; then
  echo "[ERROR] Backend did not respond on :8000. Check logs/backend.log"
  tail -n 20 logs/backend.log 2>/dev/null || true
  exit 1
fi
echo "[OK] Backend healthy on http://127.0.0.1:8000"

echo "Starting frontend (Vite)..."
(
  cd frontend
  nohup npm run dev >../logs/frontend.log 2>&1 &
  echo $! >../logs/frontend.pid
)

sleep 2
echo "Portal launch complete. Use ./Stop_Portal.sh to stop services."
echo "Open http://127.0.0.1:5173"
if command -v open >/dev/null 2>&1; then
  open "http://127.0.0.1:5173" >/dev/null 2>&1 || true
fi
