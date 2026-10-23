#!/usr/bin/env bash
# stack.sh — thin presentation shim over zgctl.py.
#
# Presentation only: all validation, exit codes and execution belong to
# zgctl. This script renders human output, enforces the --yes gate with a
# dry-run hint, and polls `zgctl status` to a steady state after mutation.
# It performs zero config parsing and zero host control plane calls directly.
set -u

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null && pwd)
ZGCTL="$SCRIPT_DIR/zgctl.py"
POLL_INTERVAL=5
DEFAULT_TIMEOUT=240

usage() {
    cat <<'EOF'
Usage: stack.sh [--timeout N] <verb> [args]

Verbs (all execution via zgctl; exit codes propagate unmasked):
  up --yes                  start the full stack
  down [--with-data] --yes    stop the full stack
  restart SVC... --yes         restart services (and dependents)
  status                      show units, readiness and versions
  watch                       loop read-only `status` every 5s (Ctrl-C exits)

Every mutating verb requires --yes, otherwise nothing changes and a
dry-run hint is printed (exit 2). After a successful mutate, stack.sh
polls `zgctl status` until all target units reach steady state
(active after up/restart, inactive after down) or --timeout seconds
elapse (default 240); on timeout the units not ready are listed (exit 1).

TTY output uses in-place updating lines; pipes or NO_COLOR give plain logs.
EOF
}

is_tty() { [[ -t 1 && -z "${NO_COLOR:-}" ]]; }

# In-place redraw of a multi-line block (TTY only). Tracks drawn height.
_DRAWN=0
draw_block() {
    local text="$1" line n=0
    if (( _DRAWN > 0 )); then printf '\033[%dA' "$_DRAWN"; fi
    while IFS= read -r line; do printf '\r\033[K%s\n' "$line"; n=$((n + 1)); done <<< "$text"
    _DRAWN=$n
}

# Restartable unit services (deploy==restart with a unit file, sorted).
# Rust units stay inactive (not in zenithgrid.target Wants) and the frontend
# has no unit, so polling them after up would time out.
restart_units() {
    python3 "$ZGCTL" plan --json --all 2>/dev/null \
        | python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin)["restart_units"]))'
}

# Down poll targets: restart_units minus data services (postgres/valkey stay
# active after down unless --with-data), which would otherwise time out.
down_targets() {
    python3 "$ZGCTL" plan --json --all 2>/dev/null \
        | python3 -c 'import json,sys; d = json.load(sys.stdin); print(" ".join(sorted(set(d["restart_units"]) - set(d["data_services"]))))'
}

# Restart targets: named services plus their dependents (transitive per zgctl),
# intersected with restart_units (rust/frontend never pollable units).
restart_targets() {
    local svcs_json="$1"
    python3 "$ZGCTL" plan --json --all 2>/dev/null | python3 -c '
import json,sys
want = set(json.loads(sys.argv[1]))
d = json.load(sys.stdin)
allow, deps = set(d["restart_units"]), d["dependents"]
out = set()
for s in want:
    if s in allow:
        out.add(s)
        out.update(x for x in deps.get(s, []) if x in allow)
print(" ".join(sorted(out)))' "$svcs_json"
}

# Print services (argv list) whose status line is not in the wanted state.
# Status text arrives on stdin; service match on first field, state on third.
not_ready() {
    local want="$1"; shift
    python3 -c '
import sys
want, svcs = sys.argv[1], set(sys.argv[2:])
seen = {}
for line in sys.stdin:
    parts = line.split()
    if len(parts) >= 3 and parts[0] in svcs:
        seen[parts[0]] = parts[2]
bad = sorted(s for s in svcs if (seen.get(s) == "active") != (want == "active"))
print(" ".join(bad))' "$want" "$@"
}

# Poll `zgctl status` to steady state. $1 want(active|inactive), $2 timeout,
# rest = target services. Prints final status; exit 0 ready, 1 timeout/error.
wait_steady() {
    local want="$1" timeout="$2"; shift 2
    local -a targets=("$@")
    local deadline=$((SECONDS + timeout)) out rc=0 bad="" last_rc=0
    _DRAWN=0
    while :; do
        out=$(python3 "$ZGCTL" status 2>&1); rc=$?
        last_rc=$rc
        if (( rc == 0 )); then
            bad=$(printf '%s\n' "$out" | not_ready "$want" "${targets[@]}")
        else
            bad="(status command failed) ${targets[*]}"
        fi
        if [[ -z "$bad" ]]; then
            if is_tty; then draw_block "$out"; else printf '%s\n' "$out"; fi
            printf 'Steady state reached (all %d target unit(s) %s).\n' "${#targets[@]}" "$want" >&2
            return 0
        fi
        if (( SECONDS >= deadline )); then
            if is_tty; then draw_block "$out"; printf '\n'; else printf '%s\n' "$out"; fi
            printf 'Timeout after %ss: not %s: %s (last status exit %d).\n' \
                "$timeout" "$want" "$bad" "$last_rc" >&2
            return 1
        fi
        if is_tty; then
            draw_block "waiting for steady state (want: $want): $bad"$'\n'"$out"
        else
            printf 'waiting for steady state (want: %s): %s\n' "$want" "$bad"
        fi
        sleep "$POLL_INTERVAL"
    done
}

has_yes() { local a; for a in "$@"; do [[ "$a" == "--yes" ]] && return 0; done; return 1; }
has_with_data() { local a; for a in "$@"; do [[ "$a" == "--with-data" ]] && return 0; done; return 1; }

TIMEOUT=$DEFAULT_TIMEOUT
ARGS=()
while (( $# > 0 )); do
    case "$1" in
        --timeout)
            TIMEOUT="${2:-}"
            if ! [[ "$TIMEOUT" =~ ^[0-9]+$ ]] || (( TIMEOUT < 1 )); then
                printf 'stack.sh: --timeout needs a positive integer (got: %s).\n' "${2:-}" >&2
                exit 2
            fi
            shift 2 ;;
        --timeout=*)
            TIMEOUT="${1#--timeout=}"
            if ! [[ "$TIMEOUT" =~ ^[0-9]+$ ]] || (( TIMEOUT < 1 )); then
                printf 'stack.sh: --timeout needs a positive integer (got: %s).\n' "$TIMEOUT" >&2
                exit 2
            fi
            shift ;;
        *) ARGS+=("$1"); shift ;;
    esac
done
if (( ${#ARGS[@]} > 0 )); then set -- "${ARGS[@]}"; else set --; fi

if (( $# == 0 )); then usage >&2; exit 2; fi
case "$1" in
    -h|--help) usage; exit 0 ;;
esac
verb="$1"; shift

case "$verb" in
    status)
        python3 "$ZGCTL" status "$@"
        exit $? ;;
    watch)
        _DRAWN=0
        while :; do
            out=$(python3 "$ZGCTL" status 2>&1)
            if is_tty; then draw_block "$out"; else printf '%s\n' "$out"; fi
            sleep "$POLL_INTERVAL"
        done
        exit 0 ;;
    up|down|restart)
        if ! has_yes "$@"; then
            printf 'Dry run: nothing changed (pass --yes to %s).\n' "$verb" >&2
            exit 2
        fi
        python3 "$ZGCTL" "$verb" "$@"
        rc=$?
        (( rc != 0 )) && exit $rc
        if [[ "$verb" == "down" ]]; then
            want=inactive
            if has_with_data "$@"; then
                read -r -a targets < <(restart_units)
            else
                read -r -a targets < <(down_targets)
            fi
        elif [[ "$verb" == "up" ]]; then
            want=active
            read -r -a targets < <(restart_units)
        else
            want=active
            svc_list=$(printf '%s\n' "$@" | grep -v '^--' || true)
            read -r -a targets < <(restart_targets "$(printf '%s\n' "$svc_list" | python3 -c 'import json,sys; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')")
        fi
        if (( ${#targets[@]} == 0 )); then
            printf 'stack.sh: %s accepted but no target units found; not polling.\n' "$verb" >&2
            exit 0
        fi
        wait_steady "$want" "$TIMEOUT" "${targets[@]}"
        exit $? ;;
    *)
        printf 'stack.sh: unknown verb: %s\n' "$verb" >&2
        usage >&2
        exit 2 ;;
esac
