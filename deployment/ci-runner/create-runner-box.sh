#!/usr/bin/env bash
# One-time host bootstrap for the ephemeral isolated CI runner (fedora.local).
# Run ONCE as louis (sudo is used ONLY here, to create the dedicated user).
# This script never touches the prod checkout and never grants privileges:
#   - creates the unprivileged RUNNER_USER with no sudo rights, locked password
#   - enables linger so its user manager runs without a login session
#   - creates the distrobox with an isolated --home (shared login home, and
#     with it the prod checkout, stays invisible inside the box)
#   - installs least-privilege build deps inside the box
# Idempotent: safe to re-run; existing user/box are reused.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck source=config.sh
. ./config.sh

if [ "$(id -un)" = "$RUNNER_USER" ]; then
  echo "ERROR: run this bootstrap as louis, not as $RUNNER_USER." >&2
  exit 1
fi

if ! id "$RUNNER_USER" >/dev/null 2>&1; then
  sudo useradd -m -s /bin/bash "$RUNNER_USER"
  sudo passwd -l "$RUNNER_USER" >/dev/null
  echo "created user $RUNNER_USER (locked password, no sudo grant)"
else
  echo "user $RUNNER_USER already exists"
fi
sudo loginctl enable-linger "$RUNNER_USER"

sudo -u "$RUNNER_USER" mkdir -p "$RUNNER_HOME" "$RUNNER_WORKDIR"
chmod 700 "/home/${RUNNER_USER}"
# Install an immutable-at-runtime copy of this directory for the unit to run.
sudo rm -rf "/home/${RUNNER_USER}/ci-runner"
sudo cp -r "$(pwd)" "/home/${RUNNER_USER}/ci-runner"
sudo chown -R "${RUNNER_USER}:${RUNNER_USER}" "/home/${RUNNER_USER}/ci-runner"

if ! sudo -u "$RUNNER_USER" distrobox list 2>/dev/null | grep -q "$RUNNER_BOX"; then
  sudo -u "$RUNNER_USER" distrobox create \
    --name "$RUNNER_BOX" \
    --image "$RUNNER_IMAGE" \
    --home "$RUNNER_HOME" \
    --volume "$RUNNER_WORKDIR:$RUNNER_WORKDIR" \
    --yes
  echo "created box $RUNNER_BOX (home: $RUNNER_HOME, work: $RUNNER_WORKDIR)"
else
  echo "box $RUNNER_BOX already exists"
  echo "NOTE: boxes created before the explicit workdir mount need a recreate"
  echo "('distrobox rm $RUNNER_BOX', then re-run this script) so the job"
  echo "workdir is visible at the same path inside the box."
fi

# Least-privilege build deps only: compilers/interpreters, VCS, sync tools,
# plus the PostgreSQL binaries the parity suite's ephemeral throwaway cluster
# runs on (initdb/postgres; no server is ever started outside a job temp dir).
# No web server, no cache server, no container runtime, no credential material.
# (The sudo below is container-local bootstrap during this one-time setup as
# louis; job runtime in run-ephemeral.sh never escalates.)
# shellcheck disable=SC2086
sudo -u "$RUNNER_USER" distrobox enter "$RUNNER_BOX" -- \
  sudo dnf install -y $RUNNER_DEPS

echo "OK: isolated runner box ready. Next (manual, see README.md):"
echo "  1. download the actions-runner tarball of RUNNER_VERSION into the box"
echo "  2. register it once with a JIT-per-job supervisor (run-ephemeral.sh)"
echo "  3. enable the zg-ci-runner.service user unit as $RUNNER_USER"
