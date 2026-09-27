#!/usr/bin/env bash
# ZenithGrid web process (PROCESS_ROLE=web), run by zenithgrid-web.service in zenith-box.
set -euo pipefail
cd /home/louis/ZenithGrid/backend
set -a
source .env.banmonitor
set +a
export PROCESS_ROLE=web
exec venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100
