#!/usr/bin/env bash
# Per-job supervisor for the ephemeral isolated CI runner.
# Runs as the unprivileged RUNNER_USER (never root, never louis) via the
# zg-ci-runner.service user unit. Each job:
#   1. wipes and re-creates RUNNER_WORKDIR (no state leaks between jobs)
#   2. registers the runner ephemerally for exactly one job, then runs it:
#      preferred:  ./config.sh --ephemeral (runner auto-unregisters after 1 job)
#      fallback:   per-job just-in-time token exported as JIT_TOKEN
#   3. cleans up on exit (trap): unregisters, wipes the workdir again
# No sudo anywhere. No production paths, credentials, or service control.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
. ./config.sh

: "${JIT_TOKEN:?export a per-job just-in-time registration token as JIT_TOKEN}"
: "${REPO_URL:?export the repository URL as REPO_URL}"

WORKDIR="$RUNNER_WORKDIR"
BOX="$RUNNER_BOX"
LABEL="$RUNNER_LABEL"
SW_DIR="$RUNNER_SW_DIR"

cleanup() {
  # Best-effort unregister so a killed job never leaves a registration behind;
  # --ephemeral already auto-unregisters after one job on the happy path.
  distrobox enter "$BOX" -- "$SW_DIR/config.sh" remove --token "$JIT_TOKEN" 2>/dev/null || true
  rm -rf "$WORKDIR"
  mkdir -p "$WORKDIR"
  chmod 700 "$WORKDIR"
}
trap cleanup EXIT INT TERM

# Fresh workdir for this job: nothing from the previous job survives.
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"
chmod 700 "$WORKDIR"

# Ephemeral single-job run inside the isolated box. The box sees only
# RUNNER_HOME (mounted as its $HOME) and RUNNER_WORKDIR (mounted at the same
# path via --volume at box creation); the shared login home stays invisible.
# Registration is per-job: config.sh --ephemeral unregisters after one job.
JOB_NAME="zg-job-$(date +%s)-$$"
distrobox enter "$BOX" -- "$SW_DIR/config.sh" \
  --unattended \
  --ephemeral \
  --url "$REPO_URL" \
  --token "$JIT_TOKEN" \
  --name "$JOB_NAME" \
  --labels "$LABEL" \
  --work "$WORKDIR" \
  --replace
distrobox enter "$BOX" -- "$SW_DIR/run.sh"
