#!/bin/bash
# /home/louis/zenith-update-wrapper.sh (installed on fedora.local host)
# Runs the full host-update prevention procedure around dnf update.
set -euo pipefail

# The stack is zenithgrid.target (per-service units) or zenithgrid-local.service.
# shellcheck source=fedora/stack-unit.sh
source "$HOME/ZenithGrid/deployment/fedora/stack-unit.sh"
stack=$(zenithgrid_stack_unit)

echo "=== ZenithGrid host-update wrapper ==="
echo "1. Stopping $stack..."
systemctl --user stop "$stack" || true

echo "2. Stopping zenith-box distrobox..."
distrobox stop zenith-box 2>/dev/null || echo "zenith-box not running (ok)"

echo "3. Checking sibling containers before update..."
distrobox list 2>/dev/null || echo "No distrobox list available"

echo "4. Running dnf update..."
dnf update -y "$@"

echo "5. Post-update: start zenith-box..."
distrobox start zenith-box 2>/dev/null || echo "start failed"
sleep 3

echo "6. Verify distrobox enter works..."
distrobox enter zenith-box -- echo "ENTER_OK" || echo "ENTER_FAIL — manual fix required"

echo "7. Verify valkey (redis) listener inside box..."
distrobox enter zenith-box -- bash -c "ss -tlnp | grep 6379 || echo NO_6379" || echo "ss check skipped"

echo "8. Verify real HTTP health probes..."
for url in http://127.0.0.1:8100/api/health http://127.0.0.1:8101/api/health; do
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "$url" || echo 000)
    echo "  $url -> $code"
done

echo "9. Restarting $stack..."
systemctl --user reset-failed "$stack" 2>/dev/null || true
systemctl --user restart "$stack" || echo "service restart failed"

echo "10. Enable watchdog timer (auto-catch future desync)..."
systemctl --user enable --now ~/ZenithGrid/deployment/zenithgrid-watchdog.timer 2>/dev/null || echo "timer enable skipped"

echo "=== Update complete. Check health codes above (must be 200). ==="
