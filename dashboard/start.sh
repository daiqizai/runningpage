#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-8788}"
echo "Starting Runner OS Dashboard on http://localhost:${PORT} ..."
exec python3 server.py --host 0.0.0.0 --port "${PORT}"
