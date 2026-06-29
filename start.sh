#!/usr/bin/env bash
#
# Clarium - RegTech Compliance Module - one-command launcher
#
# Usage:
#   ./start.sh            Start the full stack (Docker Compose)
#   ./start.sh --down     Stop the stack
#   ./start.sh --down-v   Stop and wipe volumes
#   ./start.sh --logs     Tail logs
#   ./start.sh --test     Run the backend test suite locally (no Docker)
#
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

case "${1:-up}" in
  --down)   docker compose down ;;
  --down-v) docker compose down -v ;;
  --logs)   docker compose logs -f ;;
  --test)
    cd backend
    python3 -m venv .venv 2>/dev/null || true
    . .venv/bin/activate
    pip install -q -r requirements.txt aiosqlite
    pytest -q
    ;;
  up|*)
    echo "Starting Clarium..."
    docker compose up -d --build
    cat <<'MSG'

  Clarium is starting.
    API docs:    http://localhost:8000/docs
    Frontend:    http://localhost:3000
    Health:      http://localhost:8000/health

  Tail logs:  ./start.sh --logs
  Stop:       ./start.sh --down
MSG
    ;;
esac
