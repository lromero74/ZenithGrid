# Ephemeral isolated GitHub Actions runner for ZenithGrid (fedora.local).
# Single source of truth for every script in this directory.
# The runner executes untrusted CI workloads (PR diffs), so this file pins
# the isolation boundary: dedicated user, dedicated box, isolated HOME,
# own workdir, fixed self-hosted label. Nothing here may point at production.

# Dedicated unprivileged account that owns the runner. Never root, never louis.
RUNNER_USER="zg-runner"
# Distrobox that confines the runner (created with an isolated --home, so the
# shared login home — including the ~/ZenithGrid prod checkout — is invisible
# inside the box).
RUNNER_BOX="zg-ci-runner"
RUNNER_IMAGE="docker.io/library/fedora:latest"
# Isolated HOME for the box. Must NOT be /home/louis and must NOT be shared.
RUNNER_HOME="/home/${RUNNER_USER}/ci-home"
# Own workdir volume, wiped and re-created for every job.
RUNNER_WORKDIR="/home/${RUNNER_USER}/ci-work"
# Runner software inside the box (actions-runner tarball unpacked here at
# setup time; run-ephemeral.sh registers and runs directly from it, so no
# helper scripts are needed beside config.sh itself).
RUNNER_SW_DIR="/home/${RUNNER_USER}/ci-home/actions-runner"
# Self-hosted label that workflows targeting this runner must request.
RUNNER_LABEL="fedora-zg-build"
# Runner software version pinned at install time (see README.md).
RUNNER_VERSION="2.329.0"
# Least-privilege deps inside the box: build + test only, no server tooling.
# postgresql-server ships the initdb/postgres binaries the parity suite's
# ephemeral throwaway cluster runs on; no database server is ever started
# outside a job's temp dir. (No podman/redis: the box needs neither a
# container runtime nor a cache server to build and test.)
RUNNER_DEPS="python3 python3-pip git rsync postgresql-server"
# Pinned CI build tools (mirrored in .github/workflows/fedora-build.yml;
# bump both sides together).
ZIGLANG_VERSION="0.17.1"
CARGO_ZIGBUILD_VERSION="0.25.0"
