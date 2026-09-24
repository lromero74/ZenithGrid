#!/usr/bin/env bash
#
# steal-alert.sh — email the steal-watch verdict via the app's own SES config.
#
# Runs steal-watch.sh; on STEAL-ALERT, sends one email per incident (a marker
# file suppresses repeats until a STEAL-RECOVERED clears it). All mail settings
# are extracted from backend/.env with grep — never sourced (multi-line PEM).
#
#   BACKEND_ENV  path to backend/.env (required)
#   ALERT_TO     recipient (required)
#
# Needs the backend venv (boto3) at ../backend/venv relative to this script's
# repo location, or VENV_PY pointing at a python with boto3.
set -euo pipefail

: "${BACKEND_ENV:?BACKEND_ENV required}"
: "${ALERT_TO:?ALERT_TO required}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_PY="${VENV_PY:-$REPO_ROOT/backend/venv/bin/python}"
MARKER="${STEAL_ALERT_MARKER:-/var/tmp/steal-watch.alerted}"

get_env() { grep -i -m1 "^$1=" "$BACKEND_ENV" | cut -d= -f2- | tr -d '"' | xargs; }

OUT="$(STEAL_THRESHOLD_PCT="${STEAL_THRESHOLD_PCT:-20}" \
  STEAL_BAD_RUNS="${STEAL_BAD_RUNS:-3}" \
  "$REPO_ROOT/scripts/steal-watch.sh")" && RC=0 || RC=$?
echo "$OUT"

if echo "$OUT" | grep -q STEAL-ALERT && [ ! -f "$MARKER" ]; then
    STEAL_LINE="$(echo "$OUT" | grep STEAL-ALERT)"
    AWS_KEY="$(get_env AWS_ACCESS_KEY_ID)"
    AWS_SECRET="$(get_env AWS_SECRET_ACCESS_KEY)"
    AWS_REGION="$(get_env AWS_REGION)"
    AWS_REGION="${AWS_REGION:-us-east-1}"
    SENDER="$(get_env SES_SENDER_EMAIL)"
    SENDER="${SENDER:-noreply@romerotechsolutions.com}"
    HOST="$(hostname -f 2>/dev/null || hostname)"
    export AWS_KEY AWS_SECRET AWS_REGION SENDER ALERT_TO STEAL_LINE HOST
    "$VENV_PY" - <<'PYEOF'
import os, boto3
ses = boto3.client(
    "ses", region_name=os.environ["AWS_REGION"],
    aws_access_key_id=os.environ["AWS_KEY"],
    aws_secret_access_key=os.environ["AWS_SECRET"],
)
body = (
    f"Host {os.environ['HOST']} reports sustained CPU steal: {os.environ['STEAL_LINE']}.\n\n"
    "High steal starves the trader event loop and breaks stream lease renewals.\n"
    "If it persists, stop/start the Lightsail instance to move physical hosts "
    "(see docs/DEPLOYMENT.md), or upsize the bundle.\n"
)
ses.send_email(
    Source=os.environ["SENDER"],
    Destination={"ToAddresses": [os.environ["ALERT_TO"]]},
    Message={"Subject": {"Data": f"[zenithgrid] CPU steal alert on {os.environ['HOST']}"},
             "Body": {"Text": {"Data": body}}},
)
print("ALERT-SENT")
PYEOF
    touch "$MARKER"
elif echo "$OUT" | grep -q STEAL-RECOVERED; then
    rm -f "$MARKER"
fi
