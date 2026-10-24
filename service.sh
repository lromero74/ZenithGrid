#!/bin/bash

# ZenithGrid Trading Bot Manager
# Usage: ./bot.sh [start|stop|restart --dev --back-end|--front-end|--both|restart --prod [--force]|build|status|logs]

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Detect OS
OS_TYPE=$(uname -s)

# Directories and files
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$SCRIPT_DIR/backend"
FRONTEND_DIR="$SCRIPT_DIR/frontend"
BACKEND_PID_FILE="$SCRIPT_DIR/.backend.pid"
FRONTEND_PID_FILE="$SCRIPT_DIR/.frontend.pid"
BACKEND_LOG="$SCRIPT_DIR/backend.log"
FRONTEND_LOG="$SCRIPT_DIR/frontend.log"
REDIS_LOG="$SCRIPT_DIR/redis.log"

# Service status discovery is shared across systemd layouts (Fedora user units,
# Lightsail system units, and legacy local units).
source "$SCRIPT_DIR/deployment/service-status.sh"

# Service names (for systemd).
# On Linux, prefer the 'zenithgrid' unit (the Lightsail production name) if it
# exists — it is NOT the same as the local-dev 'trading-bot-backend' unit.
# This prevents ./bot.sh stop/restart from silently targeting the wrong service
# and leaving orphaned uvicorn processes running unmanaged.
if [ "$OS_TYPE" = "Linux" ] && systemctl cat zenithgrid.service >/dev/null 2>&1; then
    BACKEND_SERVICE="zenithgrid"
    FRONTEND_SERVICE=""   # no separate frontend unit on Lightsail
else
    BACKEND_SERVICE="trading-bot-backend"
    FRONTEND_SERVICE="trading-bot-frontend"
fi

# Ports
BACKEND_PORT=8100
FRONTEND_PORT=5173

# Sister-project port map (kept in sync across all testbot service.sh scripts).
# A start/restart aborts if BACKEND_PORT is held by a process we don't own.
SISTER_PORTS_DOC="\
  3001 = romero-tech-solutions
  3002 = funder-finder
  3003 = worship-setlist
  3004 = tampa-re-investor (Coastly)
  8100 = ZenithGrid (this project)"

# True if our backend port is held by a process that's NOT our systemd unit.
# Echoes the foreign PID on stdout when so.
foreign_holds_backend_port() {
    local our_pid
    our_pid=$(systemctl show "$BACKEND_SERVICE" --no-page -p MainPID --value 2>/dev/null || echo "0")
    local holders
    holders=$(sudo ss -tlnp 2>/dev/null | awk -v p=":${BACKEND_PORT}" '$4 ~ p' | grep -oE 'pid=[0-9]+' | grep -oE '[0-9]+' | sort -u)
    if [ -z "$holders" ]; then
        return 1
    fi
    for pid in $holders; do
        if [ "$pid" != "$our_pid" ]; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}


# Graceful shutdown timeout (seconds)
SHUTDOWN_TIMEOUT=60

# ── Nginx discovery ─────────────────────────────────────────────────

# Find the nginx config file for this application by searching standard
# nginx directories for a config that proxies to our backend port.
# Returns the path on stdout; returns 1 if not found.
find_nginx_conf() {
    find_zenithgrid_nginx_conf "${BACKEND_PORT}|8200" \
        /etc/nginx/conf.d /etc/nginx/sites-enabled
}

# Resolve and cache the nginx config path for this session.
# Prints the path on stdout; prints an error and returns 1 if not found.
NGINX_CONF=""
resolve_nginx_conf() {
    if [ -z "$NGINX_CONF" ]; then
        NGINX_CONF=$(find_nginx_conf) || true
    fi
    if [ -z "$NGINX_CONF" ]; then
        echo -e "${RED}Could not find nginx config for this app${NC}" >&2
        echo -e "${YELLOW}  Searched: /etc/nginx/conf.d," \
            "sites-enabled, sites-available${NC}" >&2
        echo -e "${YELLOW}  Looking for proxy_pass to" \
            "port ${BACKEND_PORT}${NC}" >&2
        return 1
    fi
    echo "$NGINX_CONF"
}

# ── Mode detection and switching ────────────────────────────────────

# Detect current deployment mode from nginx config (source of truth).
# Prints "dev", "prod", or "unknown".
get_current_mode() {
    local conf
    conf=$(resolve_nginx_conf 2>/dev/null) || {
        echo "unknown"
        return
    }
    # Check what the main "location / {" block proxies to
    local main_proxy
    main_proxy=$(grep -A3 'location / {' "$conf" \
        | grep proxy_pass | head -1 \
        | grep -o '[0-9]*;' | tr -d ';')
    if [ "$main_proxy" = "$FRONTEND_PORT" ]; then
        echo "dev"
    elif [ "$main_proxy" = "$BACKEND_PORT" ]; then
        echo "prod"
    else
        echo "unknown"
    fi
}

# Check if nginx mode and service state are consistent.
# Returns 0 if consistent, 1 if mixed. Prints warnings on mismatch.
check_mode_consistency() {
    local nginx_mode
    nginx_mode=$(get_current_mode)
    local frontend_running=false
    if is_service_running "$FRONTEND_SERVICE"; then
        frontend_running=true
    fi

    local mixed=false

    if [ "$nginx_mode" = "dev" ] \
        && [ "$frontend_running" = false ]; then
        echo -e "${RED}Mixed mode detected:${NC}"
        echo -e "  Nginx is in DEV mode" \
            "(routing to Vite on ${FRONTEND_PORT})"
        echo -e "  But frontend service is" \
            "${RED}NOT RUNNING${NC}"
        echo -e "  Traffic will fail — nothing" \
            "listening on ${FRONTEND_PORT}"
        mixed=true
    fi

    if [ "$nginx_mode" = "prod" ] \
        && [ "$frontend_running" = true ]; then
        echo -e "${YELLOW}Mixed mode detected:${NC}"
        echo -e "  Nginx is in PROD mode" \
            "(routing to backend on ${BACKEND_PORT})"
        echo -e "  But frontend service is" \
            "${YELLOW}still running${NC}" \
            "(wasting resources)"
        mixed=true
    fi

    if [ "$mixed" = true ]; then
        echo ""
        echo -e "Choose a mode and restart with --force:"
        echo -e "  $0 restart --dev --force" \
            "  # Fix to dev mode"
        echo -e "  $0 restart --prod --force" \
            " # Fix to prod mode"
        return 1
    fi

    return 0
}

# Set the proxy_pass port for the first location block (location /)
set_nginx_main_proxy() {
    local port=$1
    local conf
    conf=$(resolve_nginx_conf) || return 1
    sudo sed -i \
        "0,/proxy_pass http:\/\/127.0.0.1:[0-9]*;/s|\
proxy_pass http://127.0.0.1:[0-9]*;|\
proxy_pass http://127.0.0.1:${port};|" "$conf"
}

# Ensure the /ws location block always points to the backend port
ensure_nginx_ws_backend() {
    local conf
    conf=$(resolve_nginx_conf) || return 1
    sudo sed -i '/location \/ws {/,/}/ s|proxy_pass \
http://127.0.0.1:[0-9]*;|proxy_pass \
http://127.0.0.1:'"${BACKEND_PORT}"';|' "$conf"
}

# Ensure ALL /api/ location blocks always point to the backend port.
# Only "location / {" should vary between dev (Vite) and prod (backend);
# /api/ routes must always reach the backend directly.
ensure_nginx_api_backend() {
    local conf
    conf=$(resolve_nginx_conf) || return 1
    # Match any "location /api" block and fix its proxy_pass
    sudo sed -i '/location \/api/,/}/ s|proxy_pass http://127.0.0.1:[0-9]*;|proxy_pass http://127.0.0.1:'"${BACKEND_PORT}"';|' "$conf"
}

# Validate nginx config and reload the service
reload_nginx() {
    if sudo nginx -t 2>&1; then
        sudo systemctl reload nginx
        return 0
    else
        echo -e "${RED}Nginx config test failed!${NC}"
        return 1
    fi
}

# Switch to DEV mode: nginx location / → Vite, frontend service enabled
switch_to_dev() {
    echo -e "${BLUE}Switching to DEV mode...${NC}"
    local changed=false

    # 1. Nginx: location / → FRONTEND_PORT (Vite dev server)
    local current_mode
    current_mode=$(get_current_mode)
    if [ "$current_mode" != "dev" ]; then
        echo -e "  Nginx: location / → ${FRONTEND_PORT}" \
            "(Vite dev server)"
        set_nginx_main_proxy "$FRONTEND_PORT"
        ensure_nginx_ws_backend
        changed=true
    else
        echo -e "  Nginx: already pointing to ${FRONTEND_PORT}"
    fi

    # Always ensure /api/ blocks point to backend (never Vite)
    ensure_nginx_api_backend

    # 2. Frontend service: enable + start
    if ! is_service_running "$FRONTEND_SERVICE"; then
        echo -e "  Frontend service: starting..."
        sudo systemctl enable "$FRONTEND_SERVICE" 2>/dev/null \
            || true
        sudo systemctl start "$FRONTEND_SERVICE"
        sleep 2
        if is_service_running "$FRONTEND_SERVICE"; then
            echo -e "  ${GREEN}Frontend service: running${NC}"
        else
            echo -e "  ${RED}Frontend service: failed to start${NC}"
            return 1
        fi
    else
        echo -e "  Frontend service: already running"
    fi

    # 3. Reload nginx if config changed
    if [ "$changed" = true ]; then
        echo -e "  Reloading nginx..."
        reload_nginx || return 1
    fi

    echo -e "${GREEN}DEV mode active${NC}"
    echo -e "  Nginx (443) → Vite (${FRONTEND_PORT})" \
        "→ proxies /api to backend (${BACKEND_PORT})"
    echo -e "  Nginx (443) → Backend (${BACKEND_PORT}) for /ws"
    echo -e "  HMR enabled — frontend changes apply instantly"
}

# Switch to PROD mode: build dist, nginx → backend, frontend disabled
switch_to_prod() {
    echo -e "${BLUE}Switching to PROD mode...${NC}"
    local changed=false

    # 1. Build frontend
    echo -e "  Building frontend..."
    (cd "$FRONTEND_DIR" && npm run build) || {
        echo -e "${RED}Frontend build failed${NC}"
        return 1
    }
    if [ ! -f "$FRONTEND_DIR/dist/index.html" ]; then
        echo -e "${RED}Build produced no dist/index.html${NC}"
        return 1
    fi
    echo -e "  ${GREEN}Frontend built → dist/${NC}"

    # 2. Stop + disable frontend service
    if is_service_running "$FRONTEND_SERVICE"; then
        echo -e "  Frontend service: stopping..."
        sudo systemctl stop "$FRONTEND_SERVICE"
    fi
    sudo systemctl disable "$FRONTEND_SERVICE" 2>/dev/null || true
    echo -e "  Frontend service: disabled"

    # 3. Nginx: location / → BACKEND_PORT (backend serves dist/)
    local current_mode
    current_mode=$(get_current_mode)
    if [ "$current_mode" != "prod" ]; then
        echo -e "  Nginx: location / → ${BACKEND_PORT}" \
            "(backend serves dist/)"
        set_nginx_main_proxy "$BACKEND_PORT"
        ensure_nginx_ws_backend
        changed=true
    else
        echo -e "  Nginx: already pointing to ${BACKEND_PORT}"
    fi

    # Always ensure /api/ blocks point to backend
    ensure_nginx_api_backend

    # 4. Reload nginx if config changed
    if [ "$changed" = true ]; then
        echo -e "  Reloading nginx..."
        reload_nginx || return 1
    fi

    echo -e "${GREEN}PROD mode active${NC}"
    echo -e "  Nginx (443) → Backend (${BACKEND_PORT})" \
        "→ serves API + dist/ + WebSocket"
    echo -e "  Frontend service: disabled"
    echo -e "  No HMR — frontend changes require rebuild + restart"
}

# ── Service helper functions ────────────────────────────────────────

# Prepare for graceful shutdown (waits for in-flight orders)
prepare_graceful_shutdown() {
    echo -e "${BLUE}Preparing graceful shutdown" \
        "(waiting for in-flight orders)...${NC}"

    local result
    result=$(curl -s -X POST \
        "http://localhost:$BACKEND_PORT/api/system/\
prepare-shutdown?timeout=$SHUTDOWN_TIMEOUT" 2>/dev/null) || {
        echo -e "${YELLOW}Backend not responding" \
            "- proceeding with stop${NC}"
        return 0
    }

    local ready
    ready=$(echo "$result" | grep -o '"ready": *true' || true)
    local in_flight
    in_flight=$(echo "$result" \
        | grep -o '"in_flight_count": *[0-9]*' \
        | grep -o '[0-9]*' || echo "0")
    local message
    message=$(echo "$result" \
        | grep -o '"message": *"[^"]*"' \
        | sed 's/"message": *"\([^"]*\)"/\1/' || true)

    if [ -n "$ready" ]; then
        echo -e "${GREEN}$message${NC}"
    else
        echo -e "${YELLOW}Shutdown timeout:" \
            "$in_flight orders still in-flight${NC}"
        echo -e "${YELLOW}  Proceeding anyway" \
            "(orders will be reconciled on restart)${NC}"
    fi

    return 0
}

# Check if a process is running by PID file (macOS)
is_process_running() {
    local pid_file=$1
    if [ -f "$pid_file" ]; then
        local pid
        pid=$(cat "$pid_file")
        if ps -p "$pid" > /dev/null 2>&1; then
            return 0
        else
            rm -f "$pid_file"
            return 1
        fi
    fi
    return 1
}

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
            echo -e "${YELLOW}Port $port was still held after killing PID $pid — force-killed leftover process(es): $leftover${NC}"
        fi
    fi
}

# Check if a port is listening — works on both macOS (lsof) and Linux (ss)
port_listening() {
    if [ "$OS_TYPE" = "Darwin" ]; then
        lsof -tiTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
    else
        ss -tlnp 2>/dev/null | awk -v p=":$1" '$4 ~ p' | grep -q .
    fi
}

# Resolve the redis-server binary on macOS (Homebrew arm64 or x86)
redis_server_path() {
    command -v redis-server 2>/dev/null && return
    for p in /opt/homebrew/opt/redis/bin/redis-server \
              /usr/local/opt/redis/bin/redis-server; do
        [ -x "$p" ] && echo "$p" && return
    done
}

# Ensure Redis is running on macOS. Deterministic preference order so it's
# always clear (and consistent with ./uninstall.sh's detection) whether Redis
# will survive a reboot:
#   1. Already running — leave it exactly as it is.
#   2. Homebrew has the redis formula installed — always use `brew services`,
#      which registers Redis with launchd and auto-starts it on login/reboot.
#   3. Otherwise — a plain background process. Explicitly flagged as NOT
#      persistent so this doesn't turn into a "why isn't Redis running after
#      I rebooted" mystery later.
start_redis_mac() {
    if port_listening 6379; then
        echo -e "${GREEN}✅ Redis running on localhost:6379${NC}"
        return 0
    fi

    if command -v brew >/dev/null 2>&1 && brew list --formula redis >/dev/null 2>&1; then
        echo -e "${BLUE}Starting Redis via 'brew services' (auto-starts on login/reboot)...${NC}"
        brew services start redis >/dev/null 2>&1 || true
        sleep 1
        if port_listening 6379; then
            echo -e "${GREEN}✅ Redis started (brew services — persists across reboots)${NC}"
            return 0
        fi
        echo -e "${YELLOW}⚠️  'brew services start redis' didn't bring Redis up — falling back to a plain process.${NC}"
    fi

    local srv
    srv=$(redis_server_path)
    if [ -z "$srv" ]; then
        echo -e "${RED}❌ Redis is required but not installed.${NC}"
        echo "   Install with: brew install redis"
        return 1
    fi

    echo -e "${BLUE}Starting Redis as a plain background process...${NC}"
    nohup "$srv" --port 6379 > "$REDIS_LOG" 2>&1 &
    sleep 1
    if port_listening 6379; then
        echo -e "${GREEN}✅ Redis started${NC}"
        echo -e "${YELLOW}⚠️  Not managed by 'brew services' — this will NOT survive a reboot.${NC}"
        echo -e "${YELLOW}   Run 'brew install redis' for persistent auto-start.${NC}"
        return 0
    fi
    echo -e "${RED}❌ Redis did not start — check $REDIS_LOG${NC}"
    return 1
}

# Wait up to 30 s for a port to open (macOS — Linux relies on systemd)
wait_for_port_mac() {
    local name=$1 pid_file=$2 port=$3 log_file=$4
    local i
    for i in $(seq 1 30); do
        if port_listening "$port"; then
            echo -e "${GREEN}✅ $name started (PID: $(cat "$pid_file"))${NC}"
            return 0
        fi
        if ! is_process_running "$pid_file"; then
            echo -e "${RED}❌ $name exited before port $port opened${NC}"
            [ -f "$log_file" ] && tail -20 "$log_file"
            return 1
        fi
        sleep 1
    done
    echo -e "${RED}❌ $name did not open port $port within 30s${NC}"
    [ -f "$log_file" ] && tail -20 "$log_file"
    return 1
}

# Check if a systemd service is running (Linux)
is_service_running() {
    local service=$1
    systemctl is-active --quiet "$service" 2>/dev/null
    return $?
}

# Clear Python bytecode cache
clear_python_cache() {
    echo -e "${BLUE}Clearing Python bytecode cache...${NC}"
    find "$BACKEND_DIR" -type d -name __pycache__ \
        -exec rm -rf {} + 2>/dev/null || true
    find "$BACKEND_DIR" -type f -name "*.pyc" \
        -delete 2>/dev/null || true
    echo -e "${GREEN}Python cache cleared${NC}"
}

# ── Service start/stop functions ────────────────────────────────────

start_backend() {
    echo -e "${BLUE}Starting backend...${NC}"

    clear_python_cache

    if [ "$OS_TYPE" = "Darwin" ]; then
        # Kill any orphaned listener on the backend port
        local orphaned
        orphaned=$(lsof -ti:${BACKEND_PORT} -sTCP:LISTEN 2>/dev/null || true)
        if [ -n "$orphaned" ]; then
            echo -e "${YELLOW}Killing orphaned process on port ${BACKEND_PORT}...${NC}"
            kill -9 $orphaned 2>/dev/null || true
            sleep 1
        fi

        start_redis_mac || return 1

        if is_process_running "$BACKEND_PID_FILE"; then
            echo -e "${YELLOW}Backend is already running" \
                "(PID: $(cat "$BACKEND_PID_FILE"))${NC}"
            return 0
        fi

        cd "$BACKEND_DIR"
        # Laptop gets INFO logs via the env knob (prod sets nothing, so its
        # logging behavior is unchanged until ops sets the knob explicitly).
        LOG_LEVEL=INFO nohup ./venv/bin/python -m uvicorn app.main:app \
            --host 127.0.0.1 --port $BACKEND_PORT --reload \
            > "$BACKEND_LOG" 2>&1 &
        local backend_pid=$!
        echo $backend_pid > "$BACKEND_PID_FILE"
        cd "$SCRIPT_DIR"
        wait_for_port_mac "Backend" "$BACKEND_PID_FILE" "$BACKEND_PORT" "$BACKEND_LOG"
        echo -e "${GREEN}  API: http://localhost:$BACKEND_PORT${NC}"
        echo -e "${GREEN}  Logs: tail -f $BACKEND_LOG${NC}"
        return $?
    else
        # Linux - use systemd
        if is_service_running "$BACKEND_SERVICE"; then
            echo -e "${YELLOW}Backend is already running${NC}"
            return 0
        fi

        local foreign_pid
        if foreign_pid=$(foreign_holds_backend_port); then
            echo -e "${RED}Port ${BACKEND_PORT} is held by foreign PID ${foreign_pid}.${NC}"
            echo -e "${YELLOW}Sister-project port map:${NC}"
            echo -e "$SISTER_PORTS_DOC"
            echo -e "${YELLOW}Refusing to start. Investigate: sudo ss -tlnp | grep :${BACKEND_PORT}${NC}"
            return 1
        fi

        sudo systemctl start "$BACKEND_SERVICE"
        sleep 2

        if is_service_running "$BACKEND_SERVICE"; then
            echo -e "${GREEN}Backend started${NC}"
            echo -e "${GREEN}  API:" \
                "http://localhost:${BACKEND_PORT}${NC}"
            echo -e "${GREEN}  Logs:" \
                "sudo journalctl -u $BACKEND_SERVICE -f${NC}"
            return 0
        else
            echo -e "${RED}Backend failed to start${NC}"
            echo -e "${YELLOW}Check logs:" \
                "sudo journalctl -u $BACKEND_SERVICE -n 50${NC}"
            return 1
        fi
    fi
}

start_frontend() {
    if [ "$OS_TYPE" = "Darwin" ]; then
        local orphaned
        orphaned=$(lsof -ti:${FRONTEND_PORT} -sTCP:LISTEN 2>/dev/null || true)
        if [ -n "$orphaned" ]; then
            echo -e "${YELLOW}Killing orphaned process on port ${FRONTEND_PORT}...${NC}"
            kill -9 $orphaned 2>/dev/null || true
            sleep 1
        fi
        if is_process_running "$FRONTEND_PID_FILE"; then
            echo -e "${YELLOW}Frontend already running" \
                "(PID: $(cat "$FRONTEND_PID_FILE"))${NC}"
            return 0
        fi
        echo -e "${BLUE}Starting frontend (dev mode)...${NC}"
        cd "$FRONTEND_DIR"
        nohup npm run dev > "$FRONTEND_LOG" 2>&1 &
        echo $! > "$FRONTEND_PID_FILE"
        cd "$SCRIPT_DIR"
        wait_for_port_mac "Frontend" "$FRONTEND_PID_FILE" "$FRONTEND_PORT" "$FRONTEND_LOG"
        echo -e "${GREEN}  URL: http://localhost:${FRONTEND_PORT}${NC}"
        echo -e "${GREEN}  Logs: tail -f $FRONTEND_LOG${NC}"
        return $?
    fi

    local mode
    mode=$(get_current_mode)
    if [ "$mode" = "prod" ]; then
        echo -e "${GREEN}Frontend served by backend" \
            "(production build)${NC}"
        echo -e "${GREEN}  URL:" \
            "http://localhost:$BACKEND_PORT${NC}"
        return 0
    fi

    echo -e "${BLUE}Starting frontend (dev mode)...${NC}"

    if is_service_running "$FRONTEND_SERVICE"; then
        echo -e "${YELLOW}Frontend is already running${NC}"
        return 0
    fi

    sudo systemctl start "$FRONTEND_SERVICE"
    sleep 2

    if is_service_running "$FRONTEND_SERVICE"; then
        echo -e "${GREEN}Frontend started (dev mode)${NC}"
        echo -e "${GREEN}  URL:" \
            "http://localhost:${FRONTEND_PORT}${NC}"
        echo -e "${GREEN}  Logs:" \
            "sudo journalctl -u $FRONTEND_SERVICE -f${NC}"
        return 0
    else
        echo -e "${RED}Frontend failed to start${NC}"
        echo -e "${YELLOW}Check logs:" \
            "sudo journalctl -u $FRONTEND_SERVICE -n 50${NC}"
        return 1
    fi
}

stop_backend() {
    echo -e "${BLUE}Stopping backend...${NC}"

    if [ "$OS_TYPE" = "Darwin" ]; then
        if ! is_process_running "$BACKEND_PID_FILE"; then
            echo -e "${YELLOW}Backend is not running${NC}"
            return 0
        fi
        prepare_graceful_shutdown
        kill_pid_tree "$(cat "$BACKEND_PID_FILE")" "$BACKEND_PORT"
        rm -f "$BACKEND_PID_FILE"
        echo -e "${GREEN}Backend stopped${NC}"
        return 0
    fi

    if ! is_service_running "$BACKEND_SERVICE"; then
        echo -e "${YELLOW}Backend is not running${NC}"
        return 0
    fi

    # Graceful shutdown - wait for in-flight orders to complete
    prepare_graceful_shutdown

    sudo systemctl stop "$BACKEND_SERVICE"
    sleep 1

    if ! is_service_running "$BACKEND_SERVICE"; then
        echo -e "${GREEN}Backend stopped${NC}"
    else
        echo -e "${RED}Failed to stop backend${NC}"
        return 1
    fi
}

stop_frontend() {
    if [ "$OS_TYPE" = "Darwin" ]; then
        if is_process_running "$FRONTEND_PID_FILE"; then
            echo -e "${BLUE}Stopping frontend...${NC}"
            kill_pid_tree "$(cat "$FRONTEND_PID_FILE")" "$FRONTEND_PORT"
            rm -f "$FRONTEND_PID_FILE"
            echo -e "${GREEN}Frontend stopped${NC}"
        else
            echo -e "${YELLOW}Frontend is not running${NC}"
        fi
        return 0
    fi

    local mode
    mode=$(get_current_mode)
    if [ "$mode" = "prod" ]; then
        echo -e "${YELLOW}Frontend served by backend" \
            "(no separate service to stop)${NC}"
        return 0
    fi

    echo -e "${BLUE}Stopping frontend...${NC}"

    if ! is_service_running "$FRONTEND_SERVICE"; then
        echo -e "${YELLOW}Frontend is not running${NC}"
        return 0
    fi

    sudo systemctl stop "$FRONTEND_SERVICE"
    sleep 1

    if ! is_service_running "$FRONTEND_SERVICE"; then
        echo -e "${GREEN}Frontend stopped${NC}"
    else
        echo -e "${RED}Failed to stop frontend${NC}"
        return 1
    fi
}

# ── Display functions ───────────────────────────────────────────────

show_status() {
    echo -e "${BLUE}=== ZenithGrid Service Status ===${NC}"
    echo ""

    if [ "$OS_TYPE" = "Darwin" ]; then
        echo -n "Redis:    "
        if port_listening 6379; then
            echo -e "${GREEN}RUNNING${NC} — redis://localhost:6379/0"
        else
            echo -e "${RED}STOPPED${NC} (brew install redis)"
        fi

        echo -n "Backend:  "
        if is_process_running "$BACKEND_PID_FILE" && port_listening $BACKEND_PORT; then
            echo -e "${GREEN}RUNNING${NC} (PID: $(cat "$BACKEND_PID_FILE")) — http://localhost:$BACKEND_PORT"
        elif is_process_running "$BACKEND_PID_FILE"; then
            echo -e "${YELLOW}PROCESS UP, PORT NOT LISTENING${NC} — check $BACKEND_LOG"
        else
            echo -e "${RED}STOPPED${NC}"
        fi

        echo -n "Frontend: "
        if is_process_running "$FRONTEND_PID_FILE" && port_listening $FRONTEND_PORT; then
            echo -e "${GREEN}RUNNING${NC} (PID: $(cat "$FRONTEND_PID_FILE")) — http://localhost:$FRONTEND_PORT"
        elif is_process_running "$FRONTEND_PID_FILE"; then
            echo -e "${YELLOW}PROCESS UP, PORT NOT LISTENING${NC} — check $FRONTEND_LOG"
        else
            echo -e "${RED}STOPPED${NC}"
        fi
        return 0
    fi

    show_zenithgrid_service_status

    local mode conf
    mode=$(get_current_mode)
    conf=$(resolve_nginx_conf 2>/dev/null) || conf="(not found)"
    echo ""
    if [ "$mode" = "dev" ]; then
        echo "Nginx routing: DEV (frontend port ${FRONTEND_PORT})"
        if port_listening "$FRONTEND_PORT"; then
            echo "Frontend: RUNNING (Vite dev server on :${FRONTEND_PORT})"
        else
            echo "Frontend: STOPPED (no listener on :${FRONTEND_PORT})"
        fi
    elif [ "$mode" = "prod" ]; then
        echo "Nginx routing: production (backend port ${BACKEND_PORT})"
        echo "Frontend: production build served through the backend"
    elif nginx_config_serves_static_frontend "$conf"; then
        echo "Nginx routing: static frontend with route-based API upstreams"
        if systemctl is-active --quiet nginx.service 2>/dev/null \
            || systemctl --user is-active --quiet nginx.service 2>/dev/null; then
            echo "Frontend: RUNNING (static release served by nginx)"
        else
            echo "Frontend: STOPPED (nginx is not active)"
        fi
    else
        echo "Nginx routing: unknown from the detected config; service status above is independent"
        echo "Frontend: routing mode unknown; check the active nginx config above"
    fi

    # Nginx config location
    echo ""
    echo -e "Nginx:    $conf"

    echo ""
    echo -e "${BLUE}Unit details:${NC}"
    echo "Use systemctl status <unit> or systemctl --user status <unit> for logs and full unit details."
}

show_logs() {
    echo -e "${BLUE}=== Recent Logs ===${NC}"
    echo ""

    if [ "$OS_TYPE" = "Darwin" ]; then
        echo -e "${YELLOW}Backend (last 20 lines):${NC}"
        [ -f "$BACKEND_LOG" ] && tail -20 "$BACKEND_LOG" || echo "(no log yet)"
        echo ""
        echo -e "${YELLOW}Frontend (last 20 lines):${NC}"
        [ -f "$FRONTEND_LOG" ] && tail -20 "$FRONTEND_LOG" || echo "(no log yet)"
        echo ""
        echo -e "${BLUE}To follow logs in real-time:${NC}"
        echo "  Backend:  tail -f $BACKEND_LOG"
        echo "  Frontend: tail -f $FRONTEND_LOG"
        return 0
    fi

    echo -e "${YELLOW}Backend (last 20 lines):${NC}"
    sudo journalctl -u "$BACKEND_SERVICE" -n 20 --no-pager
    echo ""

    local mode
    mode=$(get_current_mode)
    if [ "$mode" != "prod" ]; then
        echo -e "${YELLOW}Frontend (last 20 lines):${NC}"
        sudo journalctl -u "$FRONTEND_SERVICE" -n 20 --no-pager
        echo ""
    fi

    echo -e "${BLUE}To follow logs in real-time:${NC}"
    echo "  Backend:  sudo journalctl -u $BACKEND_SERVICE -f"
    if [ "$mode" != "prod" ]; then
        echo "  Frontend: sudo journalctl -u $FRONTEND_SERVICE -f"
    fi
}

# ── Main script logic ──────────────────────────────────────────────

case "${1:-}" in
    start)
        echo -e "${GREEN}========================================${NC}"
        echo -e "${GREEN}  Starting Trading Bot${NC}"
        echo -e "${GREEN}========================================${NC}"
        echo ""

        start_backend
        backend_ok=$?

        echo ""

        start_frontend
        frontend_ok=$?

        echo ""
        echo -e "${GREEN}========================================${NC}"

        if [ $backend_ok -eq 0 ] && [ $frontend_ok -eq 0 ]; then
            echo -e "${GREEN}Trading Bot started successfully!${NC}"
            echo ""
            local_mode=$(get_current_mode)
            echo -e "${YELLOW}Next steps:${NC}"
            if [ "$local_mode" = "prod" ]; then
                echo "  1. Open http://localhost:$BACKEND_PORT"
            else
                echo "  1. Open http://localhost:${FRONTEND_PORT}"
            fi
            echo "  2. Add your Coinbase API credentials" \
                "in Settings"
            echo "  3. Click 'Start Bot' to begin monitoring"
            echo ""
            echo "  View logs:    ./bot.sh logs"
            echo "  Check status: ./bot.sh status"
            echo "  Stop bot:     ./bot.sh stop"
        else
            echo -e "${RED}Some services failed to start${NC}"
            echo -e "${YELLOW}Check logs: ./bot.sh logs${NC}"
        fi
        echo -e "${GREEN}========================================${NC}"
        ;;

    stop)
        echo -e "${RED}========================================${NC}"
        echo -e "${RED}  Stopping Trading Bot${NC}"
        echo -e "${RED}========================================${NC}"
        echo ""

        stop_frontend
        echo ""
        stop_backend

        echo ""
        echo -e "${RED}========================================${NC}"
        echo -e "${GREEN}Trading Bot stopped${NC}"
        echo -e "${RED}========================================${NC}"
        ;;

    restart)
        # Parse restart flags from remaining args
        shift  # remove "restart"
        TARGET_MODE=""
        SERVICE_TARGET=""
        FORCE=false
        for arg in "$@"; do
            case "$arg" in
                --dev)       TARGET_MODE="dev" ;;
                --prod)      TARGET_MODE="prod" ;;
                --back-end)  SERVICE_TARGET="backend" ;;
                --front-end) SERVICE_TARGET="frontend" ;;
                --both)      SERVICE_TARGET="both" ;;
                --force)     FORCE=true ;;
                *)
                    echo -e "${RED}Unknown flag: $arg${NC}"
                    exit 1
                    ;;
            esac
        done

        # Require --dev or --prod
        if [ -z "$TARGET_MODE" ]; then
            echo -e "${RED}restart requires" \
                "--dev or --prod flag${NC}"
            echo ""
            echo "Usage:"
            echo "  $0 restart --dev --back-end  " \
                "# Restart backend only (dev mode)"
            echo "  $0 restart --dev --front-end " \
                "# Restart frontend only (dev mode)"
            echo "  $0 restart --dev --both      " \
                "# Restart both services (dev mode)"
            echo "  $0 restart --prod            " \
                "# Rebuild + restart (prod mode)"
            echo ""
            echo "Current mode: $(get_current_mode)"
            exit 1
        fi

        # In dev mode, require a service qualifier
        if [ "$TARGET_MODE" = "dev" ] \
            && [ -z "$SERVICE_TARGET" ]; then
            echo -e "${RED}--dev restart requires a" \
                "service qualifier${NC}"
            echo ""
            echo "Usage:"
            echo "  $0 restart --dev --back-end  " \
                "# Backend only (Python changes)"
            echo "  $0 restart --dev --front-end " \
                "# Frontend only (Vite dev server)"
            echo "  $0 restart --dev --both      " \
                "# Both services"
            echo ""
            exit 1
        fi

        # In prod mode, service qualifier is ignored (only backend)
        if [ "$TARGET_MODE" = "prod" ]; then
            SERVICE_TARGET="both"
        fi

        # macOS: no nginx, no systemd — skip mode-switching and use direct process management
        if [ "$OS_TYPE" = "Darwin" ]; then
            mac_label="$TARGET_MODE"
            [ "$TARGET_MODE" = "dev" ] && mac_label="$TARGET_MODE / $SERVICE_TARGET"
            echo -e "${YELLOW}========================================${NC}"
            echo -e "${YELLOW}  Restarting Trading Bot (${mac_label})${NC}"
            echo -e "${YELLOW}========================================${NC}"
            echo ""
            if [ "$SERVICE_TARGET" = "backend" ] || [ "$SERVICE_TARGET" = "both" ]; then
                clear_python_cache; echo ""
            fi
            if [ "$TARGET_MODE" = "prod" ]; then
                echo -e "${BLUE}Building frontend...${NC}"
                (cd "$FRONTEND_DIR" && npm run build) || { echo -e "${RED}Build failed${NC}"; exit 1; }
                echo ""
            fi
            if [ "$SERVICE_TARGET" = "backend" ] || [ "$SERVICE_TARGET" = "both" ]; then
                stop_backend; echo ""; start_backend; echo ""
            fi
            if [ "$TARGET_MODE" = "dev" ]; then
                if [ "$SERVICE_TARGET" = "frontend" ] || [ "$SERVICE_TARGET" = "both" ]; then
                    stop_frontend; echo ""; start_frontend; echo ""
                fi
            fi
            echo -e "${YELLOW}========================================${NC}"
            echo -e "${GREEN}Trading Bot restarted (${mac_label})${NC}"
            echo -e "${YELLOW}========================================${NC}"
            exit 0
        fi

        CURRENT_MODE=$(get_current_mode)

        # Guard: warn if switching deployment modes
        if [ "$CURRENT_MODE" != "unknown" ] \
            && [ "$CURRENT_MODE" != "$TARGET_MODE" ]; then
            if [ "$FORCE" != true ]; then
                echo -e "${YELLOW}========================================${NC}"
                echo -e "${YELLOW}  Mode change detected${NC}"
                echo -e "${YELLOW}========================================${NC}"
                echo ""
                echo -e "Currently running in" \
                    "${GREEN}${CURRENT_MODE^^}${NC} mode."
                echo -e "Did you mean to switch to" \
                    "${BLUE}${TARGET_MODE^^}${NC} deployment?"
                echo ""
                echo -e "If yes, re-run with --force:"
                echo -e "  $0 restart --${TARGET_MODE} --force"
                echo ""
                exit 1
            fi
            echo -e "${YELLOW}Switching from" \
                "${CURRENT_MODE^^} → ${TARGET_MODE^^}" \
                "(--force)${NC}"
            echo ""
        fi

        # Guard: warn if infrastructure is in a mixed state
        if [ "$FORCE" != true ]; then
            if ! check_mode_consistency; then
                exit 1
            fi
        fi

        # Build restart label
        RESTART_LABEL="$TARGET_MODE"
        if [ "$TARGET_MODE" = "dev" ]; then
            RESTART_LABEL="$TARGET_MODE / $SERVICE_TARGET"
        fi

        echo -e "${YELLOW}========================================${NC}"
        echo -e "${YELLOW}  Restarting Trading Bot" \
            "(${RESTART_LABEL})${NC}"
        echo -e "${YELLOW}========================================${NC}"
        echo ""

        # Clear bytecode cache if restarting backend
        if [ "$SERVICE_TARGET" = "backend" ] \
            || [ "$SERVICE_TARGET" = "both" ]; then
            clear_python_cache
            echo ""
        fi

        # Graceful shutdown if restarting backend
        if [ "$SERVICE_TARGET" = "backend" ] \
            || [ "$SERVICE_TARGET" = "both" ]; then
            if is_service_running "$BACKEND_SERVICE"; then
                prepare_graceful_shutdown
            fi
            echo ""
        fi

        # Switch mode (handles nginx config + frontend service)
        if [ "$TARGET_MODE" = "dev" ]; then
            switch_to_dev
        else
            switch_to_prod
        fi
        echo ""

        # Restart backend if requested
        if [ "$SERVICE_TARGET" = "backend" ] \
            || [ "$SERVICE_TARGET" = "both" ]; then
            # Force cleanup of stale uvicorn processes (mirrors RTS commit
            # 62f9a08). Distrobox + user-systemd sometimes leaves a podman
            # exec wrapper holding port 8100 after the unit "stopped",
            # causing the next start to die with "address already in use".
            # Killing inside the box first ensures a clean rebind.
            if [ "$(hostname)" = "fedora" ]; then
                echo -e "${BLUE}Cleaning up stale uvicorn processes in zenith-box...${NC}"
                distrobox enter zenith-box -- pkill -f uvicorn || true
                sleep 1
            fi
            echo -e "${BLUE}Restarting backend...${NC}"
            sudo systemctl restart "$BACKEND_SERVICE"
            sleep 2
            if is_service_running "$BACKEND_SERVICE"; then
                echo -e "${GREEN}Backend restarted${NC}"
            else
                echo -e "${RED}Backend failed to restart${NC}"
                echo -e "${YELLOW}Check logs:" \
                    "sudo journalctl -u $BACKEND_SERVICE" \
                    "-n 50${NC}"
            fi
        fi

        # Restart frontend if requested (dev mode only)
        if [ "$TARGET_MODE" = "dev" ]; then
            if [ "$SERVICE_TARGET" = "frontend" ] \
                || [ "$SERVICE_TARGET" = "both" ]; then
                echo ""
                echo -e "${BLUE}Restarting frontend...${NC}"
                sudo systemctl restart "$FRONTEND_SERVICE"
                sleep 2
                if is_service_running "$FRONTEND_SERVICE"; then
                    echo -e "${GREEN}Frontend restarted${NC}"
                else
                    echo -e "${RED}Frontend failed to restart${NC}"
                    echo -e "${YELLOW}Check logs:" \
                        "sudo journalctl -u" \
                        "$FRONTEND_SERVICE -n 50${NC}"
                fi
            fi
        fi

        echo ""
        echo -e "${YELLOW}========================================${NC}"
        echo -e "${GREEN}Trading Bot restarted" \
            "(${RESTART_LABEL})${NC}"
        echo -e "${YELLOW}========================================${NC}"
        ;;

    build)
        # Rebuild frontend dist/ without restarting any services.
        # In prod mode the backend serves dist/ from disk, so new
        # files are picked up on the next browser request.
        echo -e "${YELLOW}========================================${NC}"
        echo -e "${YELLOW}  Rebuilding Frontend${NC}"
        echo -e "${YELLOW}========================================${NC}"
        echo ""

        if [ "$OS_TYPE" = "Darwin" ]; then
            CURRENT_MODE="dev"
        else
            CURRENT_MODE=$(get_current_mode)
        fi
        if [ "$CURRENT_MODE" != "prod" ]; then
            echo -e "${YELLOW}Note: Currently in DEV mode." \
                "HMR picks up changes automatically.${NC}"
            echo -e "${YELLOW}This command is intended for" \
                "PROD mode.${NC}"
            echo ""
        fi

        echo -e "${BLUE}Building frontend...${NC}"
        (cd "$FRONTEND_DIR" && npm run build) || {
            echo -e "${RED}Frontend build failed${NC}"
            exit 1
        }

        if [ ! -f "$FRONTEND_DIR/dist/index.html" ]; then
            echo -e "${RED}Build produced no dist/index.html${NC}"
            exit 1
        fi

        echo ""
        echo -e "${YELLOW}========================================${NC}"
        echo -e "${GREEN}Frontend rebuilt → dist/${NC}"
        if [ "$CURRENT_MODE" = "prod" ]; then
            echo -e "${GREEN}Live now — no restart needed${NC}"
        fi
        echo -e "${YELLOW}========================================${NC}"
        ;;

    status)
        show_status
        ;;

    logs)
        show_logs
        ;;

    *)
        echo -e "${BLUE}ZenithGrid Trading Bot Manager${NC}"
        echo ""
        echo "Usage: $0 [command]"
        echo ""
        echo "Commands:"
        echo "  start                        Start backend" \
            "and frontend"
        echo "  stop                         Gracefully" \
            "stop all services"
        echo "  restart --dev --back-end     Restart backend" \
            "only (dev mode)"
        echo "  restart --dev --front-end    Restart frontend" \
            "only (dev mode)"
        echo "  restart --dev --both         Restart both" \
            "services (dev mode)"
        echo "  restart --prod               Rebuild + restart" \
            "(prod mode)"
        echo "  build                        Rebuild frontend" \
            "only (no restart)"
        echo "  status                       Show mode," \
            "services, and nginx"
        echo "  logs                         Show recent logs"
        echo ""
        echo "Modes:"
        echo "  --dev   Nginx routes to Vite dev server" \
            "(port ${FRONTEND_PORT}) for HMR."
        echo "          Frontend service runs alongside" \
            "backend."
        echo "  --prod  Builds frontend to dist/. Nginx" \
            "routes to backend (port ${BACKEND_PORT})."
        echo "          Backend serves static files." \
            "Frontend service disabled."
        echo ""
        echo "Service qualifiers (required for --dev):"
        echo "  --back-end    Restart backend only" \
            "(Python changes)"
        echo "  --front-end   Restart frontend only" \
            "(Vite dev server)"
        echo "  --both        Restart both services"
        echo ""
        echo "  --force is required when switching between" \
            "modes (e.g., dev → prod)."
        echo "  Without --force, the script warns and" \
            "exits to prevent accidental mode changes."
        echo ""
        echo "Examples:"
        echo "  $0 start" \
            "                       # Start services"
        echo "  $0 restart --dev --back-end" \
            "        # Backend only"
        echo "  $0 restart --dev --front-end" \
            "       # Frontend only"
        echo "  $0 restart --dev --both" \
            "            # Both services"
        echo "  $0 restart --prod" \
            "                  # Rebuild + restart"
        echo "  $0 restart --prod --force" \
            "            # Switch dev → prod"
        echo "  $0 status" \
            "                        # Check mode"
        echo "  $0 stop" \
            "                          # Stop the bot"
        echo ""
        exit 1
        ;;
esac
