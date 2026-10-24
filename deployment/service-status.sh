#!/usr/bin/env bash

# Discover ZenithGrid services by role instead of assuming one host layout.
# Fedora uses user units; Lightsail uses system units; local installations may
# still have the combined or trading-bot units.
find_zenithgrid_nginx_conf() {
    local upstream_ports="$1" dir found
    shift
    for dir in "$@"; do
        [ -d "$dir" ] || continue
        found=$(find -L "$dir" -type f -exec grep -lE \
            "proxy_pass[[:space:]]+http://127\\.0\\.0\\.1:(${upstream_ports})(/|;|[[:space:]])" \
            {} + 2>/dev/null | head -1)
        if [ -n "$found" ]; then
            printf '%s\n' "$found"
            return 0
        fi
    done
    return 1
}

nginx_config_serves_static_frontend() {
    local config="$1"
    [ -f "$config" ] \
        && grep -Eq '^[[:space:]]*root[[:space:]]+[^;]+;' "$config" \
        && grep -Eq '^[[:space:]]*try_files[[:space:]].*index\.html' "$config"
}

zenithgrid_unit_state() {
    local scope="$1" unit="$2" load_state active_state
    local -a scope_args=()
    [ "$scope" = "user" ] && scope_args=(--user)

    load_state=$(systemctl "${scope_args[@]}" show -p LoadState --value "$unit" 2>/dev/null) || return 1
    [ -n "$load_state" ] && [ "$load_state" != "not-found" ] || return 1

    if systemctl "${scope_args[@]}" is-active --quiet "$unit" 2>/dev/null; then
        active_state="RUNNING"
    else
        active_state="STOPPED"
    fi
    printf '%s' "$active_state"
}

show_zenithgrid_role_status() {
    local label="$1" scope unit state found=false
    shift
    local -a units=("$@")
    for scope in system user; do
        for unit in "${units[@]}"; do
            state=$(zenithgrid_unit_state "$scope" "$unit") || continue
            printf '  %s: %s (%s unit %s)\n' "$label" "$state" "$scope" "$unit"
            found=true
        done
    done
    if [ "$found" = false ]; then
        printf '  %s: NOT INSTALLED\n' "$label"
    fi
}

show_zenithgrid_service_status() {
    echo "Detected service units (system and user managers):"
    show_zenithgrid_role_status "Python web" \
        zenithgrid-web.service trading-bot-backend.service zenithgrid.service zenithgrid-local.service
    show_zenithgrid_role_status "Python trader" \
        zenithgrid-trader.service zenithgrid.service zenithgrid-local.service
    show_zenithgrid_role_status "Rust web" zenithgrid-rs.service
    show_zenithgrid_role_status "Rust market stream" zenithgrid-stream-rs.service
    show_zenithgrid_role_status "Nginx ingress" nginx.service
}
