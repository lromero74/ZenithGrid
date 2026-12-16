"""zgctl executor (deployment/zgctl.py): restarts, tag deploys and the
one-time layout switch, driven against a fake host that records commands."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("zgctl_exec", ROOT / "deployment" / "zgctl.py")
zgctl = importlib.util.module_from_spec(_spec)
sys.modules["zgctl_exec"] = zgctl
_spec.loader.exec_module(zgctl)

BOX = zgctl.BOX


class FakeHost:
    """Records commands; everything is healthy unless told otherwise.

    A unit's process identity (MainPID + start time) is modelled the way
    systemd does: a real `restart` produces a new one. ``restart_changes_
    identity=False`` models a restart that silently no-ops, which is what a
    stale-but-healthy uvicorn looks like to zgctl.
    """

    def __init__(self, *, tag="v3.56.1", changed=(), healthy=True, uvicorn_pids=None, releases=("v3.57.0",),
                 restart_changes_identity=True):
        self.calls = []
        self.tag = tag
        self.changed = list(changed)
        self.healthy = healthy
        self.uvicorn_pids = uvicorn_pids or {}
        self.releases = set(releases)
        self.restart_changes_identity = restart_changes_identity
        self.clock = 1000.0
        self._generation = 0

    def run(self, args, *, check=True):
        args = list(args)
        self.calls.append(args)
        if args[:len(BOX)] == BOX:
            args = args[len(BOX):]
        joined = " ".join(args)
        if args[:4] == ["git", "describe", "--tags", "--exact-match"]:
            # Hardened argv only: without the v-release --match, a commit
            # carrying both v and rust tags could report the rust tag.
            if "--match" not in args or "v[0-9]*.[0-9]*.[0-9]*" not in args:
                return self._fail(check)
            return (self.tag + "\n") if self.tag else self._fail(check)
        if args[:3] == ["git", "checkout", "-q"]:
            self.tag = args[3]
            return ""
        if args[:3] == ["git", "diff", "--name-only"]:
            # Real git prints nothing at all for an empty diff (TAG..TAG).
            return ("\n".join(self.changed) + "\n") if self.changed else ""
        if args[:2] == ["git", "tag"]:
            return "v3.56.1\nv3.57.0\n"
        if args[:3] == ["systemctl", "--user", "restart"]:
            if self.restart_changes_identity:
                self._generation += 1
            return ""
        if args[:3] == ["systemctl", "--user", "show"]:
            unit = args[args.index("--property=MainPID") - 1]
            pid = 5000 + abs(hash(unit)) % 1000 + self._generation
            return f"MainPID={pid}\nActiveEnterTimestamp=Mon 09:00:00 gen{self._generation}\n"
        if "pg_isready" in joined:
            return "" if self.healthy else self._fail(check)
        if "valkey-cli" in joined and "ping" in joined:
            return "PONG\n" if self.healthy else "\n"
        if "pip" in joined and "install" in joined:
            return "" if self.healthy else self._fail(check)
        if "pgrep" in joined:
            port = joined.split("--port ")[-1].split("'")[0].strip()
            return "".join(f"{pid}\n" for pid in self.uvicorn_pids.get(port, [4242]))
        if args[:1] == ["ps"]:
            # "PID ETIMES": pid 1 is old (orphan), others fresh.
            return "".join(f"{pid} {99999 if pid == "1" else 5}\n" for pid in args[args.index("-p") + 1].split(","))
        if args[:2] == ["test", "-f"]:
            release = args[2].split("/releases/")[1].split("/")[0]
            return "" if release in self.releases else self._fail(check)
        if "is-active" in args:
            return "active\n"
        return ""

    @staticmethod
    def _fail(check):
        if check:
            raise zgctl.CommandFailed("failed")
        return None

    def http_json(self, url):
        if not self.healthy:
            return None
        role = "web" if ":8100/" in url else "trader"
        return {"status": "ok", "process_role": role, "version": "v3.57.0"}

    def sleep(self, seconds):
        self.clock += seconds

    def now(self):
        return self.clock

    def commands(self, needle):
        return [c for c in self.calls if needle in " ".join(c)]


@pytest.fixture
def graph():
    return zgctl.load_graph(ROOT / "deployment" / "services.toml")


@pytest.fixture(autouse=True)
def isolated_deploy_state(tmp_path, monkeypatch):
    """Keep deploy()'s record of the last deployed tag out of the real
    ~/.zenithgrid, and give every test a deterministic empty baseline."""
    monkeypatch.setattr(zgctl, "DEPLOY_STATE", tmp_path / "zgctl-deploy.json")


def systemctl_restarts(host):
    return [c[3:] for c in host.calls if c[:3] == ["systemctl", "--user", "restart"]]


class TestRestart:
    def test_restarts_one_service_and_waits_for_its_gate(self, graph):
        host = FakeHost()
        zgctl.execute(graph, zgctl.plan_for_services(graph, ["web"]), host)
        assert systemctl_restarts(host) == [["zenithgrid-web.service"]]
        assert host.commands("pgrep")  # orphan check ran

    def test_parallel_layer_restarts_in_one_systemctl_call(self, graph):
        host = FakeHost()
        zgctl.execute(graph, zgctl.plan_for_services(graph, ["web", "trader"]), host)
        assert systemctl_restarts(host) == [["zenithgrid-trader.service", "zenithgrid-web.service"]]

    def test_dependents_of_a_data_service_restart_with_it_not_twice(self, graph):
        """PartOf= restarts web and trader when Postgres restarts; zgctl only gates them."""
        host = FakeHost()
        zgctl.execute(graph, zgctl.plan_for_services(graph, ["postgres"]), host)
        assert systemctl_restarts(host) == [["zenithgrid-postgres.service"]]
        assert host.commands("pg_isready")

    def test_rust_services_are_left_to_their_own_release_tool(self, graph):
        host = FakeHost()
        report = zgctl.execute(graph, zgctl.plan_for_services(graph, ["rust-stream"]), host)
        assert systemctl_restarts(host) == []
        assert any("ship-rust.sh" in line for line in report)

    def test_kills_a_uvicorn_orphan_older_than_the_restart(self, graph):
        host = FakeHost(uvicorn_pids={"8100": [1, 4242]})
        zgctl.execute(graph, zgctl.plan_for_services(graph, ["web"]), host)
        kills = host.commands("kill -KILL")
        assert kills and "1" in kills[0][-1].split() and "4242" not in kills[0][-1]

    def test_a_failed_gate_stops_the_plan(self, graph):
        host = FakeHost(healthy=False)
        with pytest.raises(zgctl.DeployError, match="postgres"):
            zgctl.execute(graph, zgctl.plan_for_services(graph, ["postgres"]), host, gate_timeout=10)
        assert systemctl_restarts(host) == [["zenithgrid-postgres.service"]]

    def test_a_failed_uvicorn_gate_names_the_service(self, graph):
        host = FakeHost(healthy=False)
        with pytest.raises(zgctl.DeployError, match="web"):
            zgctl.execute(graph, zgctl.plan_for_services(graph, ["web"]), host, gate_timeout=10)


class TestDeploy:
    def test_router_release_restarts_only_web_and_keeps_warmup(self, graph):
        host = FakeHost(changed=["backend/app/routers/friends_router.py"])
        report = zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert ["git", "checkout", "-q", "v3.57.0"] in host.calls
        assert systemctl_restarts(host) == [["zenithgrid-web.service"]]
        assert any("warmup survives" in line.lower() for line in report)

    def test_frontend_release_needs_the_uploaded_build_before_anything_changes(self, graph):
        host = FakeHost(changed=["frontend/src/pages/Admin.tsx"], releases=())
        with pytest.raises(zgctl.DeployError, match="frontend release"):
            zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert ["git", "checkout", "-q", "v3.57.0"] not in host.calls

    def test_frontend_release_activates_without_restarting(self, graph):
        host = FakeHost(changed=["frontend/src/pages/Admin.tsx"])
        zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert host.commands("activate-frontend-release.sh v3.57.0")
        assert systemctl_restarts(host) == []

    def test_dry_run_changes_nothing(self, graph):
        host = FakeHost(changed=["backend/app/services/x.py"])
        report = zgctl.deploy(graph, "v3.57.0", host, yes=False)
        assert not host.commands("checkout") and systemctl_restarts(host) == []
        assert any("dry run" in line.lower() for line in report)

    def test_refuses_releases_with_migrations(self, graph):
        host = FakeHost(changed=["backend/migrations/200_add_column.py"])
        with pytest.raises(zgctl.DeployError, match="migration"):
            zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert not host.commands("checkout")

    def test_refuses_when_the_host_is_not_on_a_tag(self, graph):
        host = FakeHost(tag="")
        with pytest.raises(zgctl.DeployError, match="tag"):
            zgctl.deploy(graph, "v3.57.0", host, yes=True)

    def test_refuses_unknown_tags(self, graph):
        host = FakeHost()
        with pytest.raises(zgctl.DeployError, match="v9.9.9"):
            zgctl.deploy(graph, "v9.9.9", host, yes=True)


class TestAdopt:
    def test_switches_from_the_combined_stack_to_per_service_units(self, graph):
        host = FakeHost()
        zgctl.adopt(graph, host)
        order = [" ".join(c) for c in host.calls]
        stop = next(i for i, c in enumerate(order) if "disable --now zenithgrid-local.service" in c)
        start = next(i for i, c in enumerate(order) if "start zenithgrid.target" in c)
        reload_ = next(i for i, c in enumerate(order) if "daemon-reload" in c)
        assert reload_ < stop < start
        assert any("enable" in c and "zenithgrid.target" in c for c in order)
        assert host.commands("pg_isready") and host.commands("valkey-cli")

    def test_rollback_returns_to_the_combined_stack(self, graph):
        host = FakeHost()
        zgctl.adopt(graph, host, rollback=True)
        order = [" ".join(c) for c in host.calls]
        stop = next(i for i, c in enumerate(order) if "disable --now zenithgrid.target" in c)
        start = next(i for i, c in enumerate(order) if "enable --now zenithgrid-local.service" in c)
        assert stop < start


class TestPipInstall:
    def test_requirements_changed_runs_pip_install_after_checkout_before_restarts(self, graph):
        """When backend/requirements.txt changes, plan shows install and execute runs it."""
        host = FakeHost(changed=["backend/requirements.txt", "backend/app/main.py"])
        report = zgctl.deploy(graph, "v3.57.0", host, yes=True)
        checkout_idx = next(i for i, c in enumerate(host.calls) if c[:3] == ["git", "checkout", "-q"])
        pip_idx = next(i for i, c in enumerate(host.calls) if "pip" in " ".join(c) and "install" in " ".join(c))
        restart_idx = next(i for i, c in enumerate(host.calls) if c[:3] == ["systemctl", "--user", "restart"])
        assert checkout_idx < pip_idx < restart_idx
        assert any("install python" in line.lower() for line in report)
        # RealHost runs argv without a shell: a "~" would never expand.
        assert not any(arg.startswith("~") for call in host.calls for arg in call), host.calls[pip_idx]

    def test_requirements_unchanged_skips_pip_install(self, graph):
        """When backend/requirements.txt does NOT change, no pip install."""
        host = FakeHost(changed=["backend/app/main.py"])
        zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert not host.commands("pip install")

    def test_pip_install_failure_aborts_deploy_no_restarts(self, graph):
        """If pip install fails, no services restart."""
        host = FakeHost(changed=["backend/requirements.txt"])
        # Make pip install fail
        original_run = host.run

        def run_with_pip_fail(args, *, check=True):
            if "pip" in " ".join(args) and "install" in " ".join(args):
                if check:
                    raise zgctl.CommandFailed("pip install failed")
                return None
            return original_run(args, check=check)
        host.run = run_with_pip_fail
        with pytest.raises(zgctl.CommandFailed, match="pip install failed"):
            zgctl.deploy(graph, "v3.57.0", host, yes=True)
        assert systemctl_restarts(host) == []

    def test_dry_run_shows_pip_install_step_but_doesnt_run_it(self, graph):
        """Dry run prints the install step without executing."""
        host = FakeHost(changed=["backend/requirements.txt"])
        report = zgctl.deploy(graph, "v3.57.0", host, yes=False)
        assert any("install python" in line.lower() for line in report)
        assert not host.commands("pip install")
