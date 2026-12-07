#!/usr/bin/env bash
set -e
if [ -d "venv" ]; then
  source venv/bin/activate
fi
export HOST="${HOST:-0.0.0.0}"
export PORT="${PORT:-8000}"
exec uvicorn server:app --host "$HOST" --port "$PORT"
