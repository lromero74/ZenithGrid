#!/usr/bin/env python3
"""zgctl: show ZenithGrid's service graph and plan minimal restarts.

    deployment/zgctl.py graph [--dot]           dependency graph
    deployment/zgctl.py plan FROM_REF TO_REF    minimal restart plan for a release
    deployment/zgctl.py paths PATH...           plan for explicit changed paths
    deployment/zgctl.py plan --all              full restart, dependency order

  On fedora.local (acts only with --yes; otherwise prints what it would do):
    deployment/zgctl.py status                  units, readiness and versions
    deployment/zgctl.py restart SERVICE...      restart services (+ dependents)
    deployment/zgctl.py deploy TAG              check out TAG, minimal restarts
    deployment/zgctl.py adopt [--rollback]      switch combined <-> per-service units

The graph lives in deployment/services.toml (docs/MODULAR_SERVICES.md,
stage A). Planning is pure; the executor talks to systemd through a small
Host interface. Stdlib only (runs on the Mac and on fedora.local).

Two rules that a deploy must never break:

* The changed-file set is diffed against the tag the RUNNING code came from,
  not against the host's current checkout.  The deploy procedure checks the tag
  out first, so ``git describe --tags --exact-match`` already names the target
  and ``TAG..TAG`` is empty -- that empty diff is what made v3.58.10 report
  "No service restarts." while stale uvicorn processes kept serving old code.
  zgctl records the tag it deployed in DEPLOY_STATE; ``--from`` overrides.
* ``/api/health`` reads its version from git at REQUEST time, so it reports the
  checked-out tag even when the process predates that tag.  Health can never
  prove which code is running.  A deploy therefore proves restarts with systemd
  process identity (MainPID + ActiveEnterTimestamp, before and after), and
  refuses to print "Deployed" if a service that owns changed code did not
  actually get a new process.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
import time
import tomllib
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

GRAPH_FILE = Path(__file__).resolve().with_name("services.toml")
REPO = GRAPH_FILE.parents[1]
DEPLOY_KINDS = {"restart", "rust", "frontend"}
BOX = ["/usr/bin/distrobox", "enter", "--name", "zenith-box", "--"]
PG_DATA = "/home/louis/zenithgrid-postgres-data"
UVICORN_PORTS = {"web": 8100, "trader": 8101}
FEDORA_UNITS = ("zenithgrid-postgres.service", "zenithgrid-redis.service",
                "zenithgrid-web.service", "zenithgrid-trader.service")
STACK_TARGET = "zenithgrid.target"
COMBINED_UNIT = "zenithgrid-local.service"
# The tag the running code came from. The host checkout cannot supply this: by
# the time `deploy` runs, it is already on the target tag.
DEPLOY_STATE = Path.home() / ".zenithgrid" / "zgctl-deploy.json"


class CommandFailed(RuntimeError):
    """A host command exited non-zero."""


class DeployError(RuntimeError):
    """The plan cannot continue; earlier steps are left as they are."""


@dataclass
class Service:
    unit: str
    after: list[str]
    owns: list[str]
    ready: str
    deploy: str = "restart"
    exclude: list[str] = field(default_factory=list)  # owned-pattern carve-outs

    def owns_path(self, path: str) -> bool:
        return _matches(path, self.owns) and not _matches(path, self.exclude)


@dataclass
class Graph:
    services: dict[str, Service]
    default: list[str]
    ignore: list[str]
    migrations: list[str]
    warmup: str | None = None


@dataclass
class Plan:
    restart: list[list[str]] = field(default_factory=list)  # layers, start order
    untouched: list[str] = field(default_factory=list)  # services that keep running
    activate_frontend: bool = False
    migrate: bool = False
    install_pip: bool = False  # install backend/requirements.txt
    unowned: list[str] = field(default_factory=list)
    reasons: dict[str, list[str]] = field(default_factory=dict)


def load_graph(path: Path = GRAPH_FILE) -> Graph:
    data = tomllib.loads(Path(path).read_text())
    services = {
        name: Service(
            unit=spec.get("unit", ""),
            after=list(spec.get("after", [])),
            owns=list(spec.get("owns", [])),
            ready=spec.get("ready", ""),
            deploy=spec.get("deploy", "restart"),
            exclude=list(spec.get("exclude", [])),
        )
        for name, spec in data.get("service", {}).items()
    }
    return Graph(services, list(data.get("default", [])), list(data.get("ignore", [])),
                 list(data.get("migrations", [])), data.get("warmup"))


def validate(graph: Graph) -> list[str]:
    errors = []
    for name, s in graph.services.items():
        errors += [f"{name}: unknown dependency {dep!r}" for dep in s.after if dep not in graph.services]
        if s.deploy not in DEPLOY_KINDS:
            errors.append(f"{name}: unknown deploy kind {s.deploy!r}")
        if s.unit and not s.ready:
            errors.append(f"{name}: unit {s.unit} has no readiness gate")
    errors += [f"default service {d!r} is not defined" for d in graph.default if d not in graph.services]
    if graph.warmup and graph.warmup not in graph.services:
        errors.append(f"warmup service {graph.warmup!r} is not defined")
    try:
        _topological_layers(graph, set(graph.services))
    except ValueError as exc:
        errors.append(str(exc))
    return errors


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def _dependents(graph: Graph, roots: set[str]) -> set[str]:
    """roots plus everything that transitively depends on them."""
    found = set(roots)
    changed = True
    while changed:
        changed = False
        for name, s in graph.services.items():
            if name not in found and found & set(s.after):
                found.add(name)
                changed = True
    return found


def _topological_layers(graph: Graph, names: set[str]) -> list[list[str]]:
    """Group `names` into start-order layers (dependencies first; layers sorted)."""
    remaining = set(names)
    layers = []
    while remaining:
        ready = sorted(n for n in remaining if not (set(graph.services[n].after) & remaining))
        if not ready:
            raise ValueError(f"dependency cycle among: {', '.join(sorted(remaining))}")
        layers.append(ready)
        remaining -= set(ready)
    return layers


def _plan(graph: Graph, direct: set[str], reasons: dict[str, list[str]]) -> Plan:
    frontend = {n for n in direct if graph.services[n].deploy == "frontend"}
    restart = _dependents(graph, direct - frontend)
    restart = {n for n in restart if graph.services[n].deploy != "frontend"}
    running = sorted(n for n, s in graph.services.items() if s.unit and n not in restart)
    return Plan(
        restart=_topological_layers(graph, restart),
        untouched=running,
        activate_frontend=bool(frontend),
        reasons={k: v for k, v in sorted(reasons.items())},
    )


def plan_for_paths(graph: Graph, paths: list[str]) -> Plan:
    direct: set[str] = set()
    reasons: dict[str, list[str]] = {}
    unowned = []
    for path in sorted(set(paths)):
        owners = [n for n, s in graph.services.items() if s.owns_path(path)]
        if not owners:
            if _matches(path, graph.ignore) and not _matches(path, graph.migrations):
                continue
            owners = list(graph.default)
            if not _matches(path, graph.migrations):
                unowned.append(path)
        for n in owners:
            direct.add(n)
            reasons.setdefault(n, []).append(path)
    plan = _plan(graph, direct, reasons)
    plan.migrate = any(_matches(p, graph.migrations) for p in paths)
    plan.install_pip = "backend/requirements.txt" in paths
    plan.unowned = unowned
    return plan


def plan_all(graph: Graph) -> Plan:
    units = {n for n, s in graph.services.items() if s.unit}
    plan = _plan(graph, units, {n: ["--all"] for n in units})
    plan.activate_frontend = True
    return plan


def changed_paths(from_ref: str, to_ref: str, repo: Path | None = None) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{from_ref}..{to_ref}"],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def owners_of_changed_paths(graph: Graph, paths: list[str]) -> dict[str, list[str]]:
    """Map each service to the changed paths it owns.

    Ownership comes from services.toml (`owns`/`exclude`) and nowhere else; a
    path no service owns falls back to the graph's `default` services, exactly
    as plan_for_paths does, so the two can never disagree.
    """
    owners: dict[str, list[str]] = {}
    for path in sorted(set(paths)):
        matched = [n for n, s in graph.services.items() if s.owns_path(path)]
        if not matched:
            if _matches(path, graph.ignore) and not _matches(path, graph.migrations):
                continue
            matched = list(graph.default)
        for name in matched:
            owners.setdefault(name, []).append(path)
    return owners


def assert_plan_covers_changes(graph: Graph, plan: Plan, paths: list[str]) -> None:
    """Refuse to deploy when the plan does not account for every owner of a
    changed path. An owner counts as covered if it is in the restart plan, or --
    for deploy kinds that publish rather than restart (a frontend build) -- if
    the plan says to activate it. Anything else is a planner gap that would
    otherwise ship as a silent "Deployed"."""
    restarting = {n for layer in plan.restart for n in layer}
    covered = set(restarting)
    if plan.activate_frontend:
        covered |= {n for n, s in graph.services.items() if s.deploy == "frontend"}
    missing = {
        name: owned for name, owned in owners_of_changed_paths(graph, paths).items()
        if name not in covered and graph.services[name].deploy != "rust"
    }
    if missing:
        detail = "; ".join(f"{name} owns {', '.join(p[:3])}" for name, p in sorted(missing.items()))
        raise DeployError(f"the restart plan does not cover changed code: {detail}. "
                          "Fix `owns` in deployment/services.toml (or the planner) and redeploy.")


def _read_state(path: Path) -> str | None:
    try:
        return json.loads(Path(path).read_text()).get("deployed") or None
    except (OSError, ValueError):
        return None


def _write_state(path: Path, tag: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"deployed": tag}) + "\n")


def _unit_identity(host, unit: str) -> tuple[str, str]:
    """(MainPID, ActiveEnterTimestamp) for a unit: proof of which process is
    serving, unlike /api/health, whose version is read from git at request
    time and therefore only proves what is CHECKED OUT."""
    out = host.run(["systemctl", "--user", "show", unit,
                    "--property=MainPID", "--property=ActiveEnterTimestamp"], check=False) or ""
    fields = {}
    for line in out.splitlines():
        key, _, value = line.partition("=")
        if value:
            fields[key.strip()] = value.strip()
    return fields.get("MainPID", ""), fields.get("ActiveEnterTimestamp", "")


def render_graph(graph: Graph) -> str:
    lines = ["ZenithGrid services (arrows: starts after)", ""]
    for layer in _topological_layers(graph, set(graph.services)):
        for name in layer:
            s = graph.services[name]
            unit = s.unit or f"({s.deploy})"
            deps = f"  <- {', '.join(s.after)}" if s.after else ""
            warm = "  [holds quote warmup]" if name == graph.warmup else ""
            lines.append(f"  {name:<12} {unit:<30}{deps}{warm}")
    return "\n".join(lines)


def render_dot(graph: Graph) -> str:
    lines = ["digraph zenithgrid {", "  rankdir=LR;"]
    for name, s in sorted(graph.services.items()):
        shape = "box" if s.unit else "note"
        lines.append(f'  "{name}" [shape={shape}];')
    for name, s in sorted(graph.services.items()):
        lines += [f'  "{dep}" -> "{name}";' for dep in s.after]
    lines.append("}")
    return "\n".join(lines)


def render_plan(graph: Graph, plan: Plan) -> str:
    lines = []
    if plan.migrate:
        lines.append("Migrations: dump, stop schema consumers, migrate, restart them.")
    if plan.install_pip:
        lines.append("Install Python requirements (backend/requirements.txt changed).")
    if plan.restart:
        lines.append("Restart, in order (services on one line restart in parallel):")
        lines += [f"  {i}. {'  '.join(layer)}" for i, layer in enumerate(plan.restart, 1)]
    else:
        lines.append("No service restarts.")
    if plan.activate_frontend:
        lines.append("Frontend: build and activate the release (no restart).")
    if plan.untouched:
        lines.append(f"Keeps running: {', '.join(plan.untouched)}")
    if graph.warmup:
        restarting = graph.warmup in {s for layer in plan.restart for s in layer}
        lines.append("Quote warmup restarts (the trader restarts)." if restarting else "Quote warmup survives.")
    if plan.unowned:
        lines.append("Not covered by services.toml (restarting the defaults to be safe):")
        lines += [f"  {p}" for p in plan.unowned]
    if plan.reasons:
        lines.append("Why:")
        for service, paths in plan.reasons.items():
            shown = ", ".join(paths[:4]) + (f" (+{len(paths) - 4} more)" if len(paths) > 4 else "")
            lines.append(f"  {service}: {shown}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Executor (fedora.local)
# --------------------------------------------------------------------------


class RealHost:
    """Runs commands on fedora.local from the repo checkout."""

    def __init__(self, repo: Path = REPO) -> None:
        self.repo = repo

    def run(self, args, *, check: bool = True):
        result = subprocess.run(list(args), cwd=self.repo, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            if check:
                raise CommandFailed(f"{' '.join(args)}: {(result.stderr or result.stdout).strip()}")
            return None
        return result.stdout

    def http_json(self, url: str):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return json.loads(response.read())
        except Exception:
            return None

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> float:
        return time.monotonic()


def plan_for_services(graph: Graph, names: list[str]) -> Plan:
    unknown = [n for n in names if n not in graph.services]
    if unknown:
        raise DeployError(f"unknown service(s): {', '.join(unknown)}")
    return _plan(graph, set(names), {n: ["requested"] for n in names})


def _ready(graph: Graph, name: str, host) -> bool:
    gate = graph.services[name].ready
    if gate == "postgres":
        return host.run([*BOX, "/usr/pgsql-16/bin/pg_isready", "-h", "127.0.0.1", "-p", "5433", "-q"],
                        check=False) is not None
    if gate == "valkey":
        out = host.run([*BOX, "/usr/bin/valkey-cli", "-h", "127.0.0.1", "-p", "6379", "ping"], check=False)
        return (out or "").strip() == "PONG"
    if gate in UVICORN_PORTS:
        health = host.http_json(f"http://127.0.0.1:{UVICORN_PORTS[gate]}/api/health")
        return bool(health) and health.get("status") == "ok" and health.get("process_role") == gate
    raise DeployError(f"{name}: no executor for readiness gate {gate!r}")


def _wait_ready(graph: Graph, name: str, host, timeout: float) -> None:
    deadline = host.now() + timeout
    while not _ready(graph, name, host):
        if host.now() >= deadline:
            raise DeployError(f"{name} did not become ready within {timeout:.0f}s; later steps were not run")
        host.sleep(2)


def _kill_uvicorn_orphans(port: int, restarted_at: float, host) -> list[str]:
    """distrobox stop can leave the old uvicorn alive: kill instances older
    than this restart (the combined stack's documented orphan problem)."""
    pattern = f"[u]vicorn app.main:app --host 127.0.0.1 --port {port}"
    pids = (host.run([*BOX, "pgrep", "-f", pattern], check=False) or "").split()
    if len(pids) <= 1:
        return []
    age_limit = host.now() - restarted_at + 5
    listing = host.run([*BOX, "ps", "-o", "pid=,etimes=", "-p", ",".join(pids)], check=False) or ""
    orphans = [pid for pid, etimes in (line.split() for line in listing.splitlines() if line.strip())
               if float(etimes) > age_limit]
    if orphans:
        host.run([*BOX, "kill", "-KILL", *orphans], check=False)
    return orphans


def execute(graph: Graph, plan: Plan, host, *, gate_timeout: float = 240) -> list[str]:
    """Restart plan layers in order; each service must pass its gate first."""
    report = []
    restarted: set[str] = set()
    for layer in plan.restart:
        units = [n for n in layer if graph.services[n].deploy == "restart"]
        for n in layer:
            if graph.services[n].deploy == "rust":
                report.append(f"{n}: released separately (deployment/rust/ship-rust.sh)")
        # PartOf= already restarted dependents of a restarted data service.
        explicit = [n for n in units if not set(graph.services[n].after) & restarted]
        started = host.now()
        if explicit:
            host.run(["systemctl", "--user", "restart", *(graph.services[n].unit for n in explicit)])
        for name in units:
            _wait_ready(graph, name, host, gate_timeout)
            if name in UVICORN_PORTS:
                killed = _kill_uvicorn_orphans(UVICORN_PORTS[name], started, host)
                if killed:
                    report.append(f"{name}: killed orphaned uvicorn {', '.join(killed)}")
                    _wait_ready(graph, name, host, gate_timeout)
            report.append(f"{name}: restarted and ready")
        restarted.update(layer)
    return report


def _deploy_baseline(graph: Graph, tag: str, host, *, from_ref: str | None,
                     state_path: Path) -> tuple[str, str]:
    """The ref the release must be diffed against: the tag the running code
    came from. Returns (baseline, how-it-was-determined)."""
    known = set((host.run(["git", "tag", "--list"]) or "").split())
    if from_ref:
        if from_ref not in known:
            raise DeployError(f"unknown tag {from_ref} (passed as --from)")
        return from_ref, "--from"
    recorded = _read_state(state_path)
    if recorded and recorded in known and recorded != tag:
        return recorded, f"last deploy recorded in {state_path}"
    checkout = (host.run(["git", "describe", "--tags", "--exact-match"], check=False) or "").strip()
    if checkout and checkout != tag and checkout in known:
        return checkout, "the tag the host checkout is on"
    raise DeployError(
        f"cannot tell which tag the running code came from: the host checkout is already on "
        f"{tag}, so there is nothing to diff. Pass the previous release explicitly "
        f"(deploy {tag} --from vX.Y.Z) or seed {state_path} with "
        '{"deployed": "vX.Y.Z"} and retry. Refusing to deploy blind: without a baseline '
        "zgctl cannot know which services own the changed code."
    )


def deploy(graph: Graph, tag: str, host, *, yes: bool, from_ref: str | None = None,
           state_path: Path | None = None) -> list[str]:
    """Move fedora from its current release tag to `tag` with minimal restarts."""
    state_path = DEPLOY_STATE if state_path is None else Path(state_path)
    host.run(["git", "fetch", "-q", "--tags", "origin"])
    if tag not in (host.run(["git", "tag", "--list", tag]) or "").split():
        raise DeployError(f"unknown tag {tag}")
    baseline, source = _deploy_baseline(graph, tag, host, from_ref=from_ref, state_path=state_path)
    paths = [p for p in host.run(["git", "diff", "--name-only", f"{baseline}..{tag}"]).splitlines() if p]
    plan = plan_for_paths(graph, paths)
    # Never let a planner gap ship as a silent success: every service that owns
    # a changed path must be restarted (or, for frontend, republished).
    assert_plan_covers_changes(graph, plan, paths)
    report = [f"{baseline} -> {tag}  (baseline from {source})", *render_plan(graph, plan).splitlines()]
    if plan.migrate:
        raise DeployError("release contains migrations: follow the migration procedure in docs/DEPLOYMENT.md "
                          "(dump, stop consumers, migrate); zgctl does not run migrations")
    if plan.activate_frontend and host.run(["test", "-f", f"frontend/releases/{tag}/index.html"], check=False) is None:
        raise DeployError(f"frontend release {tag} is not uploaded (build it off-host into frontend/releases/{tag})")
    if not yes:
        return [*report, "Dry run: nothing changed (pass --yes to deploy)."]
    # Process identity BEFORE the checkout, so a stale process is provable even
    # if the restart silently no-ops. Health cannot do this job: it reads the
    # version from git at request time.
    before = {n: _unit_identity(host, graph.services[n].unit)
              for n in sorted({n for layer in plan.restart for n in layer}) if graph.services[n].unit}
    host.run(["git", "checkout", "-q", tag])
    if (host.run(["git", "describe", "--tags", "--exact-match"]) or "").strip() != tag:
        raise DeployError(f"checkout did not land on {tag}")
    if plan.install_pip:
        host.run([*BOX, "backend/venv/bin/python3", "-m", "pip", "install", "-q", "-r",
                  "backend/requirements.txt"])
        report.append("python: requirements installed")
    if plan.activate_frontend:
        host.run(["bash", "deployment/activate-frontend-release.sh", tag])
        report.append(f"frontend: activated {tag}")
    report += execute(graph, plan, host)
    stale = [n for n, unit in ((n, graph.services[n].unit) for n in before)
             if _unit_identity(host, unit) == before[n]]
    if stale:
        raise DeployError(
            f"{', '.join(sorted(stale))} did not restart: MainPID and start time are unchanged, so the "
            f"process still serving predates {tag} (health reports {tag} either way, because it reads the "
            "version from git at request time). Run `zgctl.py restart "
            f"{' '.join(sorted(stale))} --yes` and investigate before calling this deploy done.")
    for role, port in UVICORN_PORTS.items():
        health = host.http_json(f"http://127.0.0.1:{port}/api/health") or {}
        if health.get("version") != tag:
            raise DeployError(f"{role} reports {health.get('version')!r}, expected {tag}")
        report.append(f"{role}: new process, reports {tag} "
                      f"(start {health.get('started_at', 'unknown')}; the restart itself was proved by PID)")
    _write_state(state_path, tag)
    report.append(f"Deployed {tag}.")
    return report


def _sweep_stack_processes(host) -> None:
    """Stop anything either layout left running inside zenith-box."""
    host.run([*BOX, "bash", "-c",
              "pkill -TERM -f '[u]vicorn app.main:app --host 127.0.0.1 --port 810' ; sleep 3; "
              "pkill -KILL -f '[u]vicorn app.main:app --host 127.0.0.1 --port 810' ; "
              f"/usr/pgsql-16/bin/pg_ctl -D {PG_DATA} status >/dev/null 2>&1 && "
              f"/usr/pgsql-16/bin/pg_ctl -D {PG_DATA} stop -m fast -t 60 ; "
              "/usr/bin/valkey-cli -h 127.0.0.1 -p 6379 shutdown save 2>/dev/null ; true"], check=False)


def adopt(graph: Graph, host, *, rollback: bool = False, unit_dir: Path | None = None) -> list[str]:
    """Switch fedora between the combined unit and the per-service units."""
    unit_dir = unit_dir or Path.home() / ".config" / "systemd" / "user"
    if rollback:
        host.run(["systemctl", "--user", "disable", "--now", STACK_TARGET])
        host.run(["systemctl", "--user", "disable", *FEDORA_UNITS], check=False)
        _sweep_stack_processes(host)
        host.run(["systemctl", "--user", "enable", "--now", COMBINED_UNIT])
        for name in ("web", "trader"):
            _wait_ready(graph, name, host, 300)
        return ["Rolled back to the combined zenithgrid-local.service."]
    for filename in (*FEDORA_UNITS, STACK_TARGET):
        host.run(["install", "-m", "0644", f"deployment/fedora/{filename}", str(unit_dir / filename)])
    host.run(["systemctl", "--user", "daemon-reload"])
    host.run(["systemctl", "--user", "disable", "--now", COMBINED_UNIT])
    _sweep_stack_processes(host)
    host.run(["systemctl", "--user", "enable", *FEDORA_UNITS, STACK_TARGET])
    host.run(["systemctl", "--user", "start", STACK_TARGET])
    for name in ("postgres", "valkey", "web", "trader"):
        _wait_ready(graph, name, host, 300)
    return ["Per-service units active (zenithgrid.target); rollback: zgctl adopt --rollback --yes"]


def status(graph: Graph, host) -> list[str]:
    split = host.run(["systemctl", "--user", "is-enabled", "--quiet", STACK_TARGET], check=False) is not None
    lines = [f"Layout: {'per-service (zenithgrid.target)' if split else 'combined (zenithgrid-local.service)'}"]
    for name, s in graph.services.items():
        if not s.unit:
            continue
        state = (host.run(["systemctl", "--user", "is-active", s.unit], check=False) or "inactive").strip()
        extra = ""
        if name in UVICORN_PORTS:
            health = host.http_json(f"http://127.0.0.1:{UVICORN_PORTS[name]}/api/health") or {}
            extra = f"  version={health.get('version')} role={health.get('process_role')}"
        lines.append(f"  {name:<12} {s.unit:<30} {state}{extra}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zgctl", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("graph", help="show the service dependency graph")
    g.add_argument("--dot", action="store_true", help="Graphviz output")
    p = sub.add_parser("plan", help="minimal restart plan between two git refs")
    p.add_argument("refs", nargs="*", metavar="REF")
    p.add_argument("--all", action="store_true", help="full restart in dependency order")
    x = sub.add_parser("paths", help="plan for explicit changed paths")
    x.add_argument("paths", nargs="+")
    sub.add_parser("status", help="(fedora) units, readiness and versions")
    r = sub.add_parser("restart", help="(fedora) restart services and their dependents")
    r.add_argument("services", nargs="+")
    r.add_argument("--yes", action="store_true")
    d = sub.add_parser("deploy", help="(fedora) check out TAG and restart only what changed")
    d.add_argument("tag")
    d.add_argument("--from", dest="from_ref", metavar="REF",
                   help="tag the running code came from (default: the last tag zgctl deployed, "
                        "recorded in ~/.zenithgrid/zgctl-deploy.json; required when the host checkout "
                        "is already on TAG, because then the diff would be empty)")
    d.add_argument("--yes", action="store_true")
    a = sub.add_parser("adopt", help="(fedora) switch to per-service units, or back with --rollback")
    a.add_argument("--rollback", action="store_true")
    a.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    graph = load_graph()
    errors = validate(graph)
    if errors:
        print("services.toml is invalid:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 2
    host = RealHost()
    try:
        if args.command == "status":
            print("\n".join(status(graph, host)))
            return 0
        if args.command == "restart":
            plan = plan_for_services(graph, args.services)
            print(render_plan(graph, plan))
            if args.yes:
                print("\n".join(execute(graph, plan, host)))
            else:
                print("Dry run: nothing changed (pass --yes to restart).")
            return 0
        if args.command == "deploy":
            print("\n".join(deploy(graph, args.tag, host, yes=args.yes, from_ref=args.from_ref)))
            return 0
        if args.command == "adopt":
            if not args.yes:
                target = "the combined zenithgrid-local.service" if args.rollback else "per-service units"
                print(f"Would switch fedora to {target} (a full stack restart). Pass --yes to proceed.")
                return 0
            print("\n".join(adopt(graph, host, rollback=args.rollback)))
            return 0
    except (DeployError, CommandFailed) as exc:
        print(f"zgctl: {exc}", file=sys.stderr)
        return 1
    if args.command == "graph":
        print(render_dot(graph) if args.dot else render_graph(graph))
    elif args.command == "paths":
        print(render_plan(graph, plan_for_paths(graph, args.paths)))
    elif args.all:
        print(render_plan(graph, plan_all(graph)))
    else:
        if len(args.refs) != 2:
            parser.error("plan needs FROM_REF TO_REF (or --all)")
        print(render_plan(graph, plan_for_paths(graph, changed_paths(*args.refs))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
