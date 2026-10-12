#!/usr/bin/env bash
# ZenithGrid third-party contract canaries, run by
# zenithgrid-contract-canaries.service in zenith-box.
#
# Sources the host-only .env.banmonitor (SES credentials live there, not in
# git) exactly like run-web.sh, so the alert is sent through the app's own
# mail configuration. The canaries themselves are read-only public GETs.
set -euo pipefail
cd /home/louis/ZenithGrid
set -a
source backend/.env.banmonitor
set +a
export BACKEND_ENV="${BACKEND_ENV:-/home/louis/ZenithGrid/backend/.env}"
exec bash /home/louis/ZenithGrid/scripts/contract-canary-alert.sh
