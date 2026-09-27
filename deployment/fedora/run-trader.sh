#!/usr/bin/env bash
# ZenithGrid trader process (PROCESS_ROLE=trader), run by zenithgrid-trader.service in zenith-box.
set -euo pipefail
cd /home/louis/ZenithGrid/backend
set -a
source .env.banmonitor
set +a
export PROCESS_ROLE=trader
exec venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8101
