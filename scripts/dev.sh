#!/usr/bin/env bash
# One-command local dev. Starts mocks, API, and web in parallel.
set -euo pipefail

cd "$(dirname "$0")/.."

mkdir -p logs
echo "[portage] starting mock server on :8081"
uv run uvicorn apps.mocks.main:app --host 127.0.0.1 --port 8081 --reload > logs/mocks.log 2>&1 &
MOCKS_PID=$!

echo "[portage] starting api on :8080"
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8080 --reload > logs/api.log 2>&1 &
API_PID=$!

if [ -d apps/web/node_modules ]; then
  echo "[portage] starting web on :5173"
  (cd apps/web && npm run dev) &
  WEB_PID=$!
else
  echo "[portage] skipping web (run: cd apps/web && npm install)"
  WEB_PID=""
fi

cleanup() {
  echo
  echo "[portage] shutting down"
  kill $MOCKS_PID $API_PID ${WEB_PID:-} 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo
echo "[portage] mocks:  http://127.0.0.1:8081/health"
echo "[portage] api:    http://127.0.0.1:8080/health"
echo "[portage] web:    http://127.0.0.1:5173"
echo
echo "logs: logs/mocks.log, logs/api.log"
echo "Ctrl+C to stop."
wait
