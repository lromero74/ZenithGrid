#!/bin/bash

# macOS Trading Bot Manager
# Usage: ./bot-macos.sh [start|stop|restart|status]

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Paths
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$SCRIPT_DIR/backend"
FRONTEND_DIR="$SCRIPT_DIR/frontend"
BACKEND_PID="$SCRIPT_DIR/.backend.pid"
FRONTEND_PID="$SCRIPT_DIR/.frontend.pid"
BACKEND_LOG="$SCRIPT_DIR/backend.log"
FRONTEND_LOG="$SCRIPT_DIR/frontend.log"
REDIS_LOG="$SCRIPT_DIR/redis.log"

# Check if process is running
is_running() {
    local pid_file=$1
    [ -f "$pid_file" ] && ps -p "$(cat "$pid_file")" > /dev/null 2>&1
}

port_listening() {
    local port=$1
    lsof -tiTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1
}

redis_installed() {
    [ -n "$(redis_server_path)" ]
}

redis_server_path() {
    if command -v redis-server >/dev/null 2>&1; then
        command -v redis-server
        return
    fi

    if [ -x "/opt/homebrew/opt/redis/bin/redis-server" ]; then
        echo "/opt/homebrew/opt/redis/bin/redis-server"
        return
    fi

    if [ -x "/usr/local/opt/redis/bin/redis-server" ]; then
        echo "/usr/local/opt/redis/bin/redis-server"
    fi
}

start_redis() {
    if port_listening 6379; then
        echo -e "${GREEN}✅ Redis running on localhost:6379${NC}"
        return 0
    fi

    if ! redis_installed; then
        echo -e "${RED}❌ Redis is required but is not installed.${NC}"
        echo "Install it with: brew install redis"
        return 1
    fi

    echo -e "${BLUE}Starting Redis...${NC}"
    if command -v brew >/dev/null 2>&1; then
        brew services start redis >/dev/null 2>&1 || true
    fi

    if ! port_listening 6379; then
        nohup "$(redis_server_path)" --port 6379 > "$REDIS_LOG" 2>&1 &
        sleep 1
    fi

    if port_listening 6379; then
        echo -e "${GREEN}✅ Redis started on localhost:6379${NC}"
        return 0
    fi

    echo -e "${RED}❌ Redis did not start on localhost:6379${NC}"
    show_log_tail "$REDIS_LOG"
    return 1
}

show_log_tail() {
    local log_file=$1
    if [ -f "$log_file" ]; then
        echo -e "${YELLOW}Last log lines from $log_file:${NC}"
        tail -20 "$log_file"
    else
        echo -e "${YELLOW}No log file found at $log_file${NC}"
    fi
}

wait_for_port() {
    local name=$1
    local pid_file=$2
    local port=$3
    local log_file=$4
    local attempts=30

    for _ in $(seq 1 "$attempts"); do
        if port_listening "$port"; then
            echo -e "${GREEN}✅ $name started (PID: $(cat "$pid_file"))${NC}"
            return 0
        fi
        if ! is_running "$pid_file"; then
            echo -e "${RED}❌ $name process exited before port $port opened${NC}"
            show_log_tail "$log_file"
            return 1
        fi
        sleep 1
    done

    echo -e "${RED}❌ $name did not open http://localhost:$port within ${attempts}s${NC}"
    show_log_tail "$log_file"
    return 1
}

# Start backend
start_backend() {
    # Kill any orphaned backend server processes on port 8100
    # Use -sTCP:LISTEN to only get the server process, not connected clients
    local orphaned=$(lsof -ti:8100 -sTCP:LISTEN 2>/dev/null)
    if [ -n "$orphaned" ]; then
        echo -e "${YELLOW}Killing orphaned backend server on port 8100...${NC}"
        kill -9 $orphaned 2>/dev/null
        sleep 1
    fi

    start_redis || return 1

    if is_running "$BACKEND_PID"; then
        echo -e "${YELLOW}Backend already running (PID: $(cat $BACKEND_PID))${NC}"
        return
    fi

    echo -e "${BLUE}Starting backend...${NC}"
    cd "$BACKEND_DIR"
    nohup ./venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8100 --reload > "$BACKEND_LOG" 2>&1 &
    echo $! > "$BACKEND_PID"
    cd "$SCRIPT_DIR"
    wait_for_port "Backend" "$BACKEND_PID" 8100 "$BACKEND_LOG"
}

# Start frontend
start_frontend() {
    # Kill any orphaned frontend server processes on port 5173
    # Use -sTCP:LISTEN to only get the server process, not connected clients (browsers)
    local orphaned=$(lsof -ti:5173 -sTCP:LISTEN 2>/dev/null)
    if [ -n "$orphaned" ]; then
        echo -e "${YELLOW}Killing orphaned frontend server on port 5173...${NC}"
        kill -9 $orphaned 2>/dev/null
        sleep 1
    fi

    if is_running "$FRONTEND_PID"; then
        echo -e "${YELLOW}Frontend already running (PID: $(cat $FRONTEND_PID))${NC}"
        return
    fi

    echo -e "${BLUE}Starting frontend...${NC}"
    cd "$FRONTEND_DIR"
    nohup npm run dev > "$FRONTEND_LOG" 2>&1 &
    echo $! > "$FRONTEND_PID"
    cd "$SCRIPT_DIR"
    wait_for_port "Frontend" "$FRONTEND_PID" 5173 "$FRONTEND_LOG"
}

# Stop backend
stop_backend() {
    if is_running "$BACKEND_PID"; then
        echo -e "${BLUE}Stopping backend...${NC}"
        kill $(cat "$BACKEND_PID")
        rm -f "$BACKEND_PID"
        echo -e "${GREEN}✅ Backend stopped${NC}"
    else
        echo -e "${YELLOW}Backend not running${NC}"
    fi
}

# Stop frontend
stop_frontend() {
    if is_running "$FRONTEND_PID"; then
        echo -e "${BLUE}Stopping frontend...${NC}"
        kill $(cat "$FRONTEND_PID")
        rm -f "$FRONTEND_PID"
        echo -e "${GREEN}✅ Frontend stopped${NC}"
    else
        echo -e "${YELLOW}Frontend not running${NC}"
    fi
}

# Show status
show_status() {
    echo -e "${BLUE}=== Trading Bot Status ===${NC}"
    echo ""
    echo -n "App:      "
    if port_listening 5173; then
        echo -e "${GREEN}http://localhost:5173${NC}"
    else
        echo -e "${RED}not reachable${NC}"
    fi

    echo -n "Redis:    "
    if port_listening 6379; then
        echo -e "${GREEN}RUNNING${NC}"
        echo "          redis://localhost:6379/0"
    else
        echo -e "${RED}STOPPED${NC}"
        echo "          Install/start with: brew install redis"
    fi

    echo -n "Backend:  "
    if is_running "$BACKEND_PID" && port_listening 8100; then
        echo -e "${GREEN}RUNNING${NC} (PID: $(cat $BACKEND_PID))"
        echo "          API: http://localhost:8100"
    elif is_running "$BACKEND_PID"; then
        echo -e "${YELLOW}PROCESS UP, PORT NOT LISTENING${NC} (PID: $(cat "$BACKEND_PID"))"
        echo "          Check $BACKEND_LOG"
    else
        echo -e "${RED}STOPPED${NC}"
    fi

    echo -n "Frontend: "
    if is_running "$FRONTEND_PID" && port_listening 5173; then
        echo -e "${GREEN}RUNNING${NC} (PID: $(cat $FRONTEND_PID))"
        echo "          App: http://localhost:5173"
    elif is_running "$FRONTEND_PID"; then
        echo -e "${YELLOW}PROCESS UP, PORT NOT LISTENING${NC} (PID: $(cat "$FRONTEND_PID"))"
        echo "          Check $FRONTEND_LOG"
    else
        echo -e "${RED}STOPPED${NC}"
    fi
}

# Main
case "${1:-}" in
    start)
        start_backend
        start_frontend
        ;;
    stop)
        stop_frontend
        stop_backend
        ;;
    restart)
        stop_frontend
        stop_backend
        sleep 2
        start_backend
        start_frontend
        ;;
    status)
        show_status
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
