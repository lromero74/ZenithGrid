#!/usr/bin/env bash
#
# contract-canary-alert.sh — run the third-party contract canaries and email the
# verdict via the app's own SES config.
#
# Same shape as steal-alert.sh: run the checker, then send ONE email per
# incident (a marker file suppresses repeats until a green run clears it). All
# mail settings are extracted from backend/.env with grep — never sourced (it
# holds a multi-line PEM).
#
#   BACKEND_ENV  path to backend/.env (required)
#   ALERT_TO     recipient (optional: without it the verdict is printed only)
#
# Exits with the canary runner's code, so the systemd unit is marked failed
# while the canaries are red — "we did not check" and "the check passed" must
# never look the same in `systemctl status`.
#
# Why this exists: Louis, 2026-10-12 — "unit-tests should confirm availability
# of 3rd party services and flag when it seems the contract has changed".
# See docs/CONTRACT_CANARIES.md.
set -euo pipefail

: "${BACKEND_ENV:?BACKEND_ENV required}"
ALERT_TO="${ALERT_TO:-}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_PY="${VENV_PY:-$REPO_ROOT/backend/venv/bin/python}"
MARKER="${CONTRACT_ALERT_MARKER:-/var/tmp/contract-canaries.alerted}"
JSON_OUT="${CONTRACT_JSON_OUT:-/var/tmp/contract-canaries.json}"
HOST="$(hostname -f 2>/dev/null || hostname)"

OUT="$(CONTRACT_LIVE=1 "$VENV_PY" "$REPO_ROOT/scripts/contract_canaries.py" \
    --host "$HOST" --json "$JSON_OUT" 2>&1)" && RC=0 || RC=$?
echo "$OUT"

if [ "$RC" -eq 0 ]; then
    rm -f "$MARKER"
    exit 0
fi

# Nonzero: the canaries failed, or refused to run (RC=2 — the live switch was
# unset, i.e. nothing was checked at all). Both are worth an email.
echo "CONTRACT-CANARIES RC=$RC on $HOST"
if [ -z "$ALERT_TO" ]; then
    echo "ALERT-SKIPPED: ALERT_TO not set (verdict printed above)"
    exit "$RC"
fi
if [ -f "$MARKER" ]; then
    echo "ALERT-SUPPRESSED: already alerted for this incident ($MARKER)"
    exit "$RC"
fi

get_env() { grep -i -m1 "^$1=" "$BACKEND_ENV" | cut -d= -f2- | tr -d '"' | xargs || true; }

AWS_KEY="$(get_env AWS_ACCESS_KEY_ID)"
AWS_SECRET="$(get_env AWS_SECRET_ACCESS_KEY)"
AWS_REGION="$(get_env AWS_REGION)"
AWS_REGION="${AWS_REGION:-us-east-1}"
SENDER="$(get_env SES_SENDER_EMAIL)"
SENDER="${SENDER:-noreply@romerotechsolutions.com}"

if [ -z "$AWS_KEY" ] || [ -z "$AWS_SECRET" ]; then
    echo "ALERT-SKIPPED: no SES credentials in $BACKEND_ENV (verdict printed above)"
    exit "$RC"
fi

export AWS_KEY AWS_SECRET AWS_REGION SENDER ALERT_TO HOST RC OUT JSON_OUT
"$VENV_PY" - <<'PYEOF'
import os, boto3

rc = os.environ["RC"]
verdict = "REFUSED (nothing was checked)" if rc == "2" else "FAILED"
body = (
    f"Host {os.environ['HOST']} is NOT OK on the third-party contract canaries: {verdict}.\n\n"
    f"{os.environ['OUT']}\n\n"
    "CONTRACT-CHANGED means an upstream responded in a shape our parsers no longer "
    "understand (the edge-tts v1->v2 migration is the precedent). UNAVAILABLE means "
    "the upstream did not answer (down, throttled or unreachable) and is usually "
    "transient.\n\n"
    f"Full JSON report: {os.environ['JSON_OUT']}\n"
    "Re-run by hand: CONTRACT_LIVE=1 python3 scripts/contract_canaries.py\n"
)
ses = boto3.client(
    "ses", region_name=os.environ["AWS_REGION"],
    aws_access_key_id=os.environ["AWS_KEY"],
    aws_secret_access_key=os.environ["AWS_SECRET"],
)
ses.send_email(
    Source=os.environ["SENDER"],
    Destination={"ToAddresses": [os.environ["ALERT_TO"]]},
    Message={"Subject": {"Data": f"[zenithgrid] third-party contract canaries {verdict} on {os.environ['HOST']}"},
             "Body": {"Text": {"Data": body}}},
)
print("ALERT-SENT")
PYEOF

touch "$MARKER"
exit "$RC"
