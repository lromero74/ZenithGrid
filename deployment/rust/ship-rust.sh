#!/usr/bin/env bash
# Build, gate, upload, and activate a Rust backend release (run on the Mac).
#
#   bash deployment/rust/ship-rust.sh rust-X.Y.Z
#
# Requires: clean tree with HEAD exactly at tag rust-X.Y.Z (on the v4 line),
# cargo-zigbuild. Gates: cargo fmt/clippy/test, full parity suite (which also
# enforces the no-live-trading safety guards). Nothing ships if a gate fails.
set -euo pipefail
TAG="${1:?usage: ship-rust.sh rust-X.Y.Z}"
[[ "$TAG" =~ ^rust-[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "tag must look like rust-X.Y.Z"; exit 1; }
ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
[ -z "$(git status --porcelain)" ] || { echo "working tree not clean"; exit 1; }
[ "$(git describe --tags --exact-match --match 'rust-[0-9]*.[0-9]*.[0-9]*' 2>/dev/null)" = "$TAG" ] || { echo "HEAD is not at $TAG"; exit 1; }
export PATH="$HOME/.cargo/bin:$PATH"
SSH_TARGET="${SSH_TARGET:-fedora.local}"

echo "== gates"
(cd backend-rs && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test --quiet)
(cd parity && ../backend/venv/bin/python3 -m pytest -q)

echo "== build (x86_64 linux, static musl)"
# ZENITH_RELEASE is baked into the binaries (zenith-stream reports it in its health doc).
(cd backend-rs && ZENITH_RELEASE="$TAG" cargo zigbuild --release --target x86_64-unknown-linux-musl)

echo "== build-warnings gate"
ZENITH_RELEASE="$TAG" bash deployment/rust/check-build-warnings.sh

STAGE=$(mktemp -d)
cp backend-rs/target/x86_64-unknown-linux-musl/release/zenith-server \
    backend-rs/target/x86_64-unknown-linux-musl/release/zenith-stream "$STAGE/"
cp parity/route_ledger.json deployment/rust/zenithgrid-rs.service deployment/rust/zenithgrid-stream-rs.service \
    deployment/rust/nginx-zenithgrid-fedora.conf "$STAGE/"
python3 deployment/rust/nginx_rust_map.py parity/route_ledger.json > "$STAGE/rust-routes.conf"
cp deployment/prune-releases.sh deployment/rust/activate-rust-release.sh deployment/rust/bench_routes.py deployment/rust/live_parity.py \
    deployment/rust/hostauth.py deployment/rust/compare_stream.py "$STAGE/"

echo "== upload"
ssh "$SSH_TARGET" "mkdir -p ~/ZenithGrid-rs/releases/$TAG"
rsync -az "$STAGE/" "$SSH_TARGET:ZenithGrid-rs/releases/$TAG/"
rm -rf "$STAGE"

echo "== activate"
ssh "$SSH_TARGET" "bash ~/ZenithGrid-rs/releases/$TAG/activate-rust-release.sh $TAG"

echo "== prune old releases (newest ${RUST_RELEASES_KEEP:-5} + current + previous; tmp/ older than 1 day)"
ssh "$SSH_TARGET" "B=\$HOME/ZenithGrid-rs; bash \$B/releases/$TAG/prune-releases.sh \$B/releases 'rust-[0-9]*' ${RUST_RELEASES_KEEP:-5} \
    \$(basename \"\$(readlink \$B/current)\") \$(basename \"\$(readlink \$B/previous 2>/dev/null || echo none)\"); \
    [ -d \$B/tmp ] && find \$B/tmp -mindepth 1 -maxdepth 1 -mtime +1 -exec rm -rf -- {} + || true" \
    || echo "WARNING: release prune failed (activation already succeeded)"

echo "== benchmark (Python baseline vs Rust, on the prod host)"
ssh "$SSH_TARGET" "python3 ~/ZenithGrid-rs/releases/$TAG/bench_routes.py ~/ZenithGrid-rs/releases/$TAG/route_ledger.json --tag $TAG" \
    > "docs/rust_perf/$TAG.json"
# Fail loudly on an empty or mistagged bench file (a silent gap here is how
# past tags shipped without benchmark records). set -e already aborts on a
# failed ssh, but a zero-byte redirect target would slip through.
python3 - "$TAG" <<'EOF'
import json
import sys

tag = sys.argv[1]
path = f"docs/rust_perf/{tag}.json"
doc = json.load(open(path))
assert doc.get("tag") == tag, f"bench tag mismatch in {path}: {doc.get('tag')!r}"
assert doc.get("routes"), f"bench has no routes in {path}"
print(f"bench {tag}: {len(doc['routes'])} routes recorded")
EOF
python3 deployment/rust/perf_report.py
# The manual tail ("commit the bench files later") is how past tags lost
# their records. Auto-commit on a bench branch when HEAD is detached (the
# normal ship-worktree state); on a live branch, leave history alone and
# print the manual instruction instead.
if git symbolic-ref -q HEAD >/dev/null; then
    echo "On a branch; not auto-committing bench files."
    echo "Commit docs/rust_perf/$TAG.json and docs/RUST_PERF.md on a branch and merge to main."
else
    git checkout -b "bench/$TAG"
    git add "docs/rust_perf/$TAG.json" docs/RUST_PERF.md
    git commit -m "bench: $TAG benchmark results (ship-rust.sh)"
    git push origin "HEAD:bench/$TAG"
    echo "Pushed bench/$TAG; merge it to main to record the benchmark."
fi
