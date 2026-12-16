# Ephemeral isolated CI runner (`fedora-zg-build`)

A GitHub Actions self-hosted runner on fedora.local for untrusted CI
workloads (PR diffs), confined so a malicious or buggy job cannot reach
production.

## Isolation boundary

| Item | Value | Proof |
|---|---|---|
| OS user | `zg-runner`, locked password, **no sudo** | `id zg-runner`, `sudo -l -U zg-runner` |
| Container | own distrobox `zg-ci-runner` (fedora image) | `distrobox list` as `zg-runner` |
| HOME | `/home/zg-runner/ci-home`, **not** the shared login home | `distrobox enter zg-ci-runner -- echo $HOME` |
| Prod checkout | invisible inside the box | `distrobox enter zg-ci-runner -- ls ~/ZenithGrid` fails |
| Prod credentials/env | never copied, never mounted | `grep -ri coinbase /home/zg-runner` empty |
| Services | runner unit is owned by `zg-runner`; cannot touch other users' units | `systemctl --user --machine=...` unavailable across users |
| Workdir | `/home/zg-runner/ci-work`, wiped before **and** after every job | `run-ephemeral.sh` (`rm -rf` + `trap cleanup`) |
| Registration | ephemeral: one job per registration, then auto-unregister | `--ephemeral` / per-job `JIT_TOKEN` |

## Setup (one time, on fedora.local, as louis)

```bash
cd ~/ZenithGrid   # or wherever this repo is checked out on the host
bash deployment/ci-runner/create-runner-box.sh
# inside the box: download actions-runner RUNNER_VERSION, unpack to
# ~/ci-home/actions-runner (RUNNER_SW_DIR in config.sh)
# register once to verify, then remove (per-job JIT tokens take over after)
sudo -u zg-runner mkdir -p /home/zg-runner/.config/systemd/user
sudo cp deployment/ci-runner/zg-ci-runner.service \
  /home/zg-runner/.config/systemd/user/
sudo chown zg-runner:zg-runner \
  /home/zg-runner/.config/systemd/user/zg-ci-runner.service
```

Deliberately **not** done by this change (needs Louis's go-ahead on the host):

- downloading the runner tarball, registering it against GitHub (needs an
  admin token), writing `/home/zg-runner/ci-runner-job.vars` (`REPO_URL`,
  per-job `JIT_TOKEN`), enabling the user unit. Until then nothing here is
  deployed or activated — it is definition only.

## Dispatching a job (manual until wired into a workflow)

```bash
printf 'REPO_URL=https://github.com/<org>/<repo>\nJIT_TOKEN=<jit>\n' \
  | sudo tee /home/zg-runner/ci-runner-job.vars >/dev/null
sudo -u zg-runner XDG_RUNTIME_DIR=/run/user/$(id -u zg-runner) \
  systemctl --user start zg-ci-runner.service
```

`run-ephemeral.sh` wipes the workdir, runs exactly one job with
`--ephemeral`, then unregisters and wipes again.

> Boxes created before the explicit workdir mount must be recreated
> (`distrobox rm zg-ci-runner`, then re-run `create-runner-box.sh`) so the
> job workdir is visible at the same path inside the box.

## Contract test

`backend/tests/test_ci_runner_isolation.py` fails the suite if this
directory ever references the prod checkout, prod services, credentials,
sudo at runtime, a shared home, or loses the per-job wipe / ephemeral
registration.
