"""Isolation contract for the ephemeral self-hosted CI runner (fedora-zg-build).

The runner executes untrusted CI workloads (PR diffs) on fedora.local, so its
definition must prove it cannot reach production: no prod checkout path, no
prod credentials/env, no sudo at job runtime, no control over zenithgrid
services, and a workdir that is wiped per job.
"""
from __future__ import annotations

import re
from pathlib import Path

RUNNER_DIR = Path(__file__).resolve().parents[2] / "deployment" / "ci-runner"

REQUIRED_FILES = (
    "config.sh",
    "create-runner-box.sh",
    "run-ephemeral.sh",
    "zg-ci-runner.service",
    "README.md",
)

# Strings that must never appear in the runner definition: prod checkout,
# prod service control, prod credentials.
FORBIDDEN_PATTERNS = (
    r"~/ZenithGrid",
    r"/home/louis/ZenithGrid",
    r"zenithgrid-postgres",
    r"zenithgrid-web",
    r"zenithgrid-trader",
    r"zenithgrid\.target",
    r"\.env",
    r"COINBASE|coinbase.*key|PROD_|production.*cred",
)


def _read(name: str) -> str:
    return (RUNNER_DIR / name).read_text()


def _code(name: str) -> str:
    """Non-comment lines only: boundary prose in comments must not trip the
    guard, and a commented-out violation is not a violation."""
    out = []
    for line in _read(name).splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#") or stripped.startswith("["):
            continue
        cut = re.search(r"\s#", line)
        out.append(line[: cut.start()] if cut else line)
    return "\n".join(out)


def test_runner_files_exist():
    missing = [f for f in REQUIRED_FILES if not (RUNNER_DIR / f).exists()]
    assert not missing, f"missing runner definition files: {missing}"


def test_runner_definition_references_no_production():
    for name in ("config.sh", "create-runner-box.sh", "run-ephemeral.sh",
                 "zg-ci-runner.service"):
        body = _code(name)
        for pat in FORBIDDEN_PATTERNS:
            assert not re.search(pat, body, re.IGNORECASE), (
                f"{name} references production ({pat})"
            )


def test_runner_user_is_unprivileged():
    create = _read("create-runner-box.sh")
    assert "zg-runner" in _read("config.sh")
    # The bootstrap may create the user (useradd, no sudo grant); the runtime
    # path must never escalate.
    assert "sudo" not in _code("run-ephemeral.sh"), \
        "run-ephemeral.sh must never use sudo"
    assert re.search(r"useradd|--user", create), \
        "bootstrap must create the dedicated user"


def test_runner_home_does_not_share_prod_home():
    config = _read("config.sh")
    assert re.search(r"--home|ci-home", config + _read("create-runner-box.sh")), \
        "runner box must use an isolated HOME, not the shared login home"


def test_workdir_wiped_per_job():
    body = _read("run-ephemeral.sh")
    assert re.search(r"rm\s+-rf.*WORKDIR|rm\s+-rf.*workdir", body, re.IGNORECASE), \
        "run-ephemeral.sh must wipe the workdir"
    assert re.search(r"trap.*(cleanup|rm|wipe)", body, re.IGNORECASE), \
        "run-ephemeral.sh must clean up on exit (trap)"


def test_ephemeral_registration():
    body = _read("run-ephemeral.sh")
    assert re.search(r"--ephemeral|--jit|JIT_TOKEN|just-in-time", body, re.IGNORECASE), \
        "runner must register ephemerally (or via a per-job JIT token)"


def test_runner_label_pinned():
    assert "fedora-zg-build" in _read("config.sh"), \
        "config.sh must pin the runner label fedora-zg-build"


def test_no_dangling_helper_scripts():
    """Every ./<name>.sh referenced by the runner definition must exist.

    Regression: run-ephemeral.sh once invoked ./run-one-job.sh and
    ./remove-runner.sh, which were never shipped, so the supervisor could
    not run as written.
    """
    for name in ("config.sh", "create-runner-box.sh", "run-ephemeral.sh",
                 "zg-ci-runner.service"):
        for ref in re.findall(r"\./([A-Za-z0-9_.-]+\.sh)", _code(name)):
            assert (RUNNER_DIR / ref).is_file(), (
                f"{name} references ./{ref}, which does not exist"
            )


def test_workdir_mounted_into_box():
    """The job workdir must be explicitly mounted into the isolated box.

    Regression: the box was created with an isolated --home but no
    workdir mount, so the job workdir was invisible inside the box.
    """
    create = _code("create-runner-box.sh")
    assert "RUNNER_WORKDIR" in create, \
        "box creation must wire the job workdir into the box"
    assert re.search(r"--volume|additional-flags.*volume|mount", create), \
        "box creation must declare an explicit workdir mount"
