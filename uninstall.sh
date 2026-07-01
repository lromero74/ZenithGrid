#!/bin/bash
# ZenithGrid Uninstaller
#
# Stops services, removes service registrations, and cleans up runtime files.
# Does NOT delete application code, database, or .env unless --purge is given.
#
# Usage:
#   ./uninstall.sh            # Stop + deregister services, clean runtime files
#   ./uninstall.sh --purge    # Also remove venv, node_modules, and log files

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OS_TYPE=$(uname -s)
PURGE=false
for arg in "$@"; do [ "$arg" = "--purge" ] && PURGE=true; done

BACKEND_SERVICE="trading-bot-backend"
FRONTEND_SERVICE="trading-bot-frontend"
BACKEND_PID_FILE="$SCRIPT_DIR/.backend.pid"
FRONTEND_PID_FILE="$SCRIPT_DIR/.frontend.pid"
BACKEND_PORT=8100

say()  { echo -e "${BLUE}$*${NC}"; }
ok()   { echo -e "${GREEN}✅ $*${NC}"; }
warn() { echo -e "${YELLOW}⚠️  $*${NC}"; }
err()  { echo -e "${RED}❌ $*${NC}"; }

echo -e "${RED}======================================${NC}"
echo -e "${RED}  ZenithGrid Uninstaller${NC}"
[ "$PURGE" = true ] && echo -e "${RED}  (--purge: venv + node_modules too)${NC}"
echo -e "${RED}======================================${NC}"
echo ""

# ── 1. Stop services ────────────────────────────────────────────────

say "Stopping ZenithGrid services..."

if [ "$OS_TYPE" = "Darwin" ]; then
    for pf in "$BACKEND_PID_FILE" "$FRONTEND_PID_FILE"; do
        if [ -f "$pf" ]; then
            pid=$(cat "$pf")
            if ps -p "$pid" >/dev/null 2>&1; then
                kill "$pid" 2>/dev/null && ok "Stopped PID $pid"
            fi
            rm -f "$pf"
        fi
    done
else
    for svc in "$FRONTEND_SERVICE" "$BACKEND_SERVICE"; do
        if systemctl is-active --quiet "$svc" 2>/dev/null; then
            sudo systemctl stop "$svc" 2>/dev/null && ok "Stopped $svc"
        fi
    done
fi

# ── 2. Remove service registrations ─────────────────────────────────

say "Removing service registrations..."

if [ "$OS_TYPE" = "Darwin" ]; then
    # Remove any LaunchAgent plists we may have installed
    for domain in "$HOME/Library/LaunchAgents" /Library/LaunchAgents; do
        for plist in "$domain"/com.zenithgrid.*.plist \
                     "$domain"/zenithgrid.*.plist \
                     "$domain"/trading-bot-*.plist; do
            [ -f "$plist" ] || continue
            launchctl unload "$plist" 2>/dev/null || true
            rm -f "$plist"
            ok "Removed LaunchAgent: $plist"
        done
    done
    ok "No systemd on macOS — nothing else to remove"
else
    # Remove systemd unit files (system and user scope)
    unit_removed=false
    for scope in "/etc/systemd/system" "/usr/lib/systemd/system" \
                 "$HOME/.config/systemd/user"; do
        for svc in "$BACKEND_SERVICE" "$FRONTEND_SERVICE"; do
            unit="$scope/${svc}.service"
            [ -f "$unit" ] || continue
            sudo systemctl disable "$svc" 2>/dev/null || true
            sudo rm -f "$unit"
            ok "Removed $unit"
            unit_removed=true
        done
    done
    if [ "$unit_removed" = true ]; then
        sudo systemctl daemon-reload
        ok "systemd daemon reloaded"
    else
        warn "No ZenithGrid systemd unit files found"
    fi

    # Remove nginx config
    nginx_conf=""
    for dir in /etc/nginx/conf.d /etc/nginx/sites-enabled /etc/nginx/sites-available; do
        [ -d "$dir" ] || continue
        found=$(grep -rl "proxy_pass http://127.0.0.1:${BACKEND_PORT}" "$dir" 2>/dev/null | head -1)
        [ -n "$found" ] && nginx_conf="$found" && break
    done
    if [ -n "$nginx_conf" ]; then
        sudo rm -f "$nginx_conf"
        ok "Removed nginx config: $nginx_conf"
        # Remove the sites-enabled symlink if the file was in sites-available
        symlink="/etc/nginx/sites-enabled/$(basename "$nginx_conf")"
        [ -L "$symlink" ] && sudo rm -f "$symlink" && ok "Removed nginx symlink"
        sudo nginx -t 2>/dev/null && sudo systemctl reload nginx 2>/dev/null \
            && ok "nginx reloaded" || warn "Check nginx config manually before reloading"
    else
        warn "No nginx config found for port $BACKEND_PORT"
    fi
fi

# ── 3. Redis ─────────────────────────────────────────────────────────

say "Checking Redis..."

redis_stop_and_maybe_uninstall() {
    local clients=99
    # Try to count connected clients (minus internal redis itself)
    if command -v redis-cli >/dev/null 2>&1; then
        clients=$(redis-cli -p 6379 info clients 2>/dev/null \
            | grep connected_clients | grep -o '[0-9]*' || echo 99)
    fi

    if [ "$OS_TYPE" = "Darwin" ]; then
        if command -v brew >/dev/null 2>&1; then
            brew services stop redis 2>/dev/null || true
        fi
        # Kill any lingering redis-server process
        pkill -f "redis-server.*6379" 2>/dev/null || true
        ok "Redis stopped"

        # Offer to uninstall only if it looks like we're the only user
        if [ "${clients:-99}" -le 1 ]; then
            echo ""
            warn "Redis appears to have no other clients."
            read -r -p "  Uninstall Redis via brew? [y/N] " ans
            if [[ "$ans" =~ ^[Yy]$ ]]; then
                brew uninstall redis 2>/dev/null && ok "Redis uninstalled" \
                    || warn "brew uninstall redis failed — remove manually"
            else
                ok "Redis left installed (stopped)"
            fi
        else
            warn "Redis still has active connections — leaving it running"
            warn "  Stop manually when ready: brew services stop redis"
        fi
    else
        # Linux: ZenithGrid is unlikely to own the system Redis install; just stop it
        if systemctl is-active --quiet redis 2>/dev/null \
            || systemctl is-active --quiet redis-server 2>/dev/null; then
            if [ "${clients:-99}" -le 1 ]; then
                echo ""
                warn "Redis has no other clients."
                read -r -p "  Stop Redis systemd service? [y/N] " ans
                if [[ "$ans" =~ ^[Yy]$ ]]; then
                    sudo systemctl stop redis 2>/dev/null \
                        || sudo systemctl stop redis-server 2>/dev/null \
                        || warn "Could not stop Redis — stop manually"
                    ok "Redis stopped"
                fi
            else
                warn "Redis has $clients active connection(s) — leaving it running"
            fi
        else
            ok "Redis is not running"
        fi
    fi
}

# Only touch Redis if it's listening on our expected port
if (command -v lsof >/dev/null 2>&1 && lsof -tiTCP:6379 -sTCP:LISTEN >/dev/null 2>&1) \
    || (command -v ss >/dev/null 2>&1 && ss -tlnp 2>/dev/null | grep -q ':6379'); then
    redis_stop_and_maybe_uninstall
else
    ok "Redis is not running — nothing to do"
fi

# ── 4. Runtime file cleanup ──────────────────────────────────────────

say "Cleaning up runtime files..."
for f in "$BACKEND_PID_FILE" "$FRONTEND_PID_FILE" \
          "$SCRIPT_DIR/backend.log" "$SCRIPT_DIR/frontend.log" \
          "$SCRIPT_DIR/redis.log"; do
    [ -f "$f" ] || continue
    if [ "$PURGE" = true ] || [[ "$f" == *.pid ]]; then
        rm -f "$f" && ok "Removed $f"
    else
        warn "Log file left in place: $f (use --purge to remove)"
    fi
done

# ── 5. Optional purge ────────────────────────────────────────────────

if [ "$PURGE" = true ]; then
    say "Purging venv and node_modules..."
    [ -d "$SCRIPT_DIR/backend/venv" ] && rm -rf "$SCRIPT_DIR/backend/venv" \
        && ok "Removed backend/venv"
    [ -d "$SCRIPT_DIR/frontend/node_modules" ] && rm -rf "$SCRIPT_DIR/frontend/node_modules" \
        && ok "Removed frontend/node_modules"
    [ -d "$SCRIPT_DIR/frontend/dist" ] && rm -rf "$SCRIPT_DIR/frontend/dist" \
        && ok "Removed frontend/dist"
fi

# ── Done ─────────────────────────────────────────────────────────────

echo ""
echo -e "${GREEN}======================================${NC}"
echo -e "${GREEN}  ZenithGrid uninstalled${NC}"
echo -e "${GREEN}======================================${NC}"
echo ""
echo "  Application files, database, and .env have been left intact."
echo "  To fully remove: delete the project directory."
[ "$PURGE" = false ] && echo "  To also remove venv/node_modules: ./uninstall.sh --purge"
echo ""
