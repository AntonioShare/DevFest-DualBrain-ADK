#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/.venv/bin/python}"
if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Creating virtualenv in .venv and installing dependencies..."
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
fi

export MCP_SERVER_PORT="${MCP_SERVER_PORT:-8001}"
export REMOTE_MCP_URL="${REMOTE_MCP_URL:-http://127.0.0.1:${MCP_SERVER_PORT}/mcp}"
export APP_PORT="${APP_PORT:-8080}"

cleanup() {
  if [[ -n "${MCP_PID:-}" ]]; then
    kill "$MCP_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

echo "▶ [1/2] Starting Enterprise MCP Server on http://127.0.0.1:${MCP_SERVER_PORT}/mcp ..."
"$PYTHON_BIN" -m mcp_server.server &
MCP_PID=$!

for _ in {1..30}; do
  if curl -fsS "http://127.0.0.1:${MCP_SERVER_PORT}/healthz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

echo "▶ [2/2] Starting Dual-Brain ADK 2.0 Console on http://127.0.0.1:${APP_PORT} ..."
exec "$PYTHON_BIN" -m app.main
