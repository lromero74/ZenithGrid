#!/usr/bin/env bash
# Test for .githooks/pre-commit PURPOSE.md guard.
# Creates a temp repo, installs the hook, and asserts:
#   1. staging PURPOSE.md makes the commit FAIL with the unstage message
#      (works without gitleaks: the guard runs before the secret scan);
#   2. a normal file still commits (with a stub gitleaks on PATH).
# Exit 0 on success, non-zero with a reason on failure.
set -euo pipefail

HOOK_SRC="$(cd "$(dirname "$0")/../.githooks" && pwd)/pre-commit"
[ -x "$HOOK_SRC" ] || { echo "FAIL: hook not found at $HOOK_SRC"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cd "$TMP"
git init -q
git config user.email "hook-test@example.com"
git config user.name "hook-test"
mkdir -p .githooks
cp "$HOOK_SRC" .githooks/pre-commit
chmod +x .githooks/pre-commit
git config core.hooksPath .githooks

# Stub gitleaks (exit 0) so the normal-file path does not depend on it.
mkdir -p bin
printf '#!/bin/sh\nexit 0\n' > bin/gitleaks
chmod +x bin/gitleaks
export PATH="$TMP/bin:$PATH"

# 1. PURPOSE.md staged (any case, any directory) -> commit must fail
# with the unstage message.
for p in PURPOSE.md purpose.md Purpose.md sub/dir/PURPOSE.md; do
    mkdir -p "$(dirname "$p")"
    echo "# scratch" > "$p"
    git add "$p"
    if git commit -qm "bad: commit $p" 2>err.txt; then
        echo "FAIL: commit with staged $p succeeded (guard missing?)"
        exit 1
    fi
    grep -q "PURPOSE.md must never be committed" err.txt \
        || { echo "FAIL: wrong error message for $p:"; cat err.txt; exit 1; }
    git rm --cached -q "$p"
    rm "$p"
done

# 2. Normal file still commits.
echo "hello" > normal.txt
git add normal.txt
git commit -qm "good: normal file" \
    || { echo "FAIL: normal commit failed"; exit 1; }
git log --oneline | grep -q "good: normal file" \
    || { echo "FAIL: normal commit missing from log"; exit 1; }

echo "PASS: PURPOSE.md guard rejects staged PURPOSE.md; normal commits work"
