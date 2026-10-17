#!/usr/bin/env bash
# Prune old release directories. Shared by activate-frontend-release.sh and
# ship-rust.sh (the latter runs it ON the host from the uploaded release).
#
#   prune-releases.sh ROOT NAME_GLOB KEEP [PROTECTED_NAME...]
#
# Considers only direct child DIRECTORIES of ROOT (never symlinks) whose name
# matches NAME_GLOB (a bash glob, e.g. 'v[0-9]*'). Keeps the newest KEEP by
# `sort -V`, plus every PROTECTED_NAME (basenames, e.g. the active and
# previous release). Deletes the rest and prints each removal.
set -euo pipefail

ROOT="${1:?usage: prune-releases.sh ROOT NAME_GLOB KEEP [PROTECTED_NAME...]}"
GLOB="${2:?missing NAME_GLOB}"
KEEP="${3:?missing KEEP}"
shift 3
[[ "$KEEP" =~ ^[0-9]+$ ]] || { echo "ERROR: KEEP must be a non-negative integer: $KEEP" >&2; exit 1; }
[ -d "$ROOT" ] || exit 0

names=()
for path in "$ROOT"/$GLOB; do
    [ -d "$path" ] && [ ! -L "$path" ] && names+=("$(basename "$path")")
done
[ "${#names[@]}" -gt 0 ] || exit 0

total=${#names[@]}
sorted=$(printf '%s\n' "${names[@]}" | sort -V)
removed=0
idx=0
while IFS= read -r name; do
    idx=$((idx + 1))
    [ $((total - idx)) -lt "$KEEP" ] && continue   # within the newest KEEP
    protected=0
    for p in "$@"; do
        [ "$p" = "$name" ] && protected=1
    done
    [ "$protected" -eq 1 ] && continue
    rm -rf -- "${ROOT:?}/$name"
    echo "Pruned $ROOT/$name"
    removed=$((removed + 1))
done <<< "$sorted"
echo "Prune $ROOT: kept $((total - removed)) of $total"
