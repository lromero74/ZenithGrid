#!/bin/bash
# ZenithGrid Uninstaller
#
# Stops services, removes service registrations, and cleans up runtime files.
# Never deletes application code. venv/node_modules/dist/log files are only
# removed with --purge. Prompts interactively (default: keep) before touching
# backend/.env or backend/trading.db, so settings survive by default either way.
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
FRONTEND_PORT=5173

say()  { echo -e "${BLUE}$*${NC}"; }
ok()   { echo -e "${GREEN}✅ $*${NC}"; }
warn() { echo -e "${YELLOW}⚠️  $*${NC}"; }
err()  { echo -e "${RED}❌ $*${NC}"; }

# Kill a tracked PID *and* its children — `npm run dev` (frontend) forks the
# actual Vite server as a child process, so killing only the tracked PID can
# leave Vite still holding its port. Falls back to killing whatever is still
# bound to $port if the process tree kill didn't free it.
kill_pid_tree() {
    local pid="$1" port="$2"
    pkill -P "$pid" 2>/dev/null || true
    kill "$pid" 2>/dev/null || true
    sleep 0.5
    if [ -n "$port" ] && command -v lsof >/dev/null 2>&1; then
        local leftover
        leftover=$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)
        if [ -n "$leftover" ]; then
            kill $leftover 2>/dev/null || true
            warn "Port $port was still held after killing PID $pid — force-killed leftover process(es): $leftover"
        fi
    fi
}

echo -e "${RED}======================================${NC}"
echo -e "${RED}  ZenithGrid Uninstaller${NC}"
[ "$PURGE" = true ] && echo -e "${RED}  (--purge: venv + node_modules too)${NC}"
echo -e "${RED}======================================${NC}"
echo ""

# ── 1. Stop services ────────────────────────────────────────────────

say "Stopping ZenithGrid services..."

if [ "$OS_TYPE" = "Darwin" ]; then
    for entry in "$BACKEND_PID_FILE:$BACKEND_PORT" "$FRONTEND_PID_FILE:$FRONTEND_PORT"; do
        pf="${entry%%:*}"
        port="${entry##*:}"
        if [ -f "$pf" ]; then
            pid=$(cat "$pf")
            if ps -p "$pid" >/dev/null 2>&1; then
                kill_pid_tree "$pid" "$port"
                ok "Stopped PID $pid (port $port)"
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

    # Deterministically figure out HOW Redis is running before touching it, so
    # the message is always accurate instead of guessing/trying every method:
    #   - service-manager-managed (brew services / systemd) -> auto-starts on
    #     login/reboot; stop it the same way it was started.
    #   - a plain background process -> not persistent; a straight kill is
    #     the correct (and only) way to stop it.
    local managed_by=""
    if [ "$OS_TYPE" = "Darwin" ]; then
        if command -v brew >/dev/null 2>&1 \
            && brew services list 2>/dev/null | awk '$1=="redis"{print $2}' | grep -q '^started$'; then
            managed_by="brew"
        fi
    else
        if systemctl is-active --quiet redis 2>/dev/null; then
            managed_by="systemd:redis"
        elif systemctl is-active --quiet redis-server 2>/dev/null; then
            managed_by="systemd:redis-server"
        fi
    fi

    if [ "${clients:-99}" -gt 1 ]; then
        warn "Redis has $clients active connection(s) — leaving it running"
        [ -n "$managed_by" ] && warn "  (managed by $managed_by — stop manually when ready)"
        return 0
    fi

    if [ "$OS_TYPE" = "Darwin" ]; then
        if [ "$managed_by" = "brew" ]; then
            brew services stop redis 2>/dev/null || true
            sleep 1
            # `brew services stop` deregisters the LaunchAgent (confirmed: it no
            # longer auto-starts), but the already-running process doesn't
            # always die with it — verify and force-kill any survivor so
            # "stopped" is actually true, not just "won't come back next login".
            if command -v lsof >/dev/null 2>&1 && lsof -tiTCP:6379 -sTCP:LISTEN >/dev/null 2>&1; then
                pkill -f "redis-server.*6379" 2>/dev/null || true
            fi
            ok "Redis stopped (was managed by 'brew services' — auto-start on login is now off)"
        else
            pkill -f "redis-server.*6379" 2>/dev/null || true
            ok "Redis stopped (was a plain background process — nothing persistent to undo)"
        fi

        echo ""
        warn "Redis appears to have no other clients."
        read -r -p "  Uninstall Redis via brew? [y/N] " ans
        if [[ "$ans" =~ ^[Yy]$ ]]; then
            command -v brew >/dev/null 2>&1 && brew uninstall redis 2>/dev/null && ok "Redis uninstalled" \
                || warn "brew uninstall redis failed — remove manually"
        else
            ok "Redis left installed (stopped)"
        fi
    else
        if [ -n "$managed_by" ]; then
            echo ""
            warn "Redis has no other clients (managed by $managed_by)."
            read -r -p "  Stop Redis systemd service? [y/N] " ans
            if [[ "$ans" =~ ^[Yy]$ ]]; then
                sudo systemctl stop "${managed_by#systemd:}" 2>/dev/null \
                    && ok "Redis stopped (systemd — auto-start on boot is still enabled unless you also disable it)" \
                    || warn "Could not stop Redis — stop manually"
            fi
        else
            # Listening on 6379 but not owned by a systemd unit we recognize —
            # must be a plain process someone started by hand.
            echo ""
            warn "Redis has no other clients (running as a plain process, not a systemd service)."
            read -r -p "  Kill the Redis process? [y/N] " ans
            if [[ "$ans" =~ ^[Yy]$ ]]; then
                pkill -f "redis-server.*(:6379|--port 6379)" 2>/dev/null \
                    && ok "Redis stopped (was a plain process — nothing persistent to undo)" \
                    || warn "Could not find/kill the Redis process — stop manually"
            fi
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

# ── 6. Settings & database ───────────────────────────────────────────

CONFIG_FILE="$SCRIPT_DIR/backend/.env"
DB_FILE="$SCRIPT_DIR/backend/trading.db"
SETTINGS_KEPT=true

if [ -f "$CONFIG_FILE" ] || [ -f "$DB_FILE" ]; then
    echo ""
    say "Configuration & database found:"
    [ -f "$CONFIG_FILE" ] && echo "  - $CONFIG_FILE"
    [ -f "$DB_FILE" ] && echo "  - $DB_FILE"
    read -r -p "  Keep your .env and database? [Y/n] " ans
    if [[ "$ans" =~ ^[Nn]$ ]]; then
        SETTINGS_KEPT=false
        [ -f "$CONFIG_FILE" ] && rm -f "$CONFIG_FILE" && ok "Removed $CONFIG_FILE"
        [ -f "$DB_FILE" ] && rm -f "$DB_FILE" && ok "Removed $DB_FILE"
    else
        ok "Keeping .env and database"
    fi
else
    ok "No .env or database found — nothing to keep or remove"
fi

# ── Done ─────────────────────────────────────────────────────────────

echo ""
echo -e "${GREEN}======================================${NC}"
echo -e "${GREEN}  ZenithGrid uninstalled${NC}"
echo -e "${GREEN}======================================${NC}"
echo ""
if [ "$SETTINGS_KEPT" = true ]; then
    echo "  Application files, database, and .env have been left intact."
else
    echo "  Application files have been left intact; .env and database were removed."
fi
echo "  To fully remove: delete the project directory."
[ "$PURGE" = false ] && echo "  To also remove venv/node_modules: ./uninstall.sh --purge"
echo ""
