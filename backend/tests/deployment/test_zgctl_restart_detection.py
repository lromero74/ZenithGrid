"""zgctl deploy must restart the services that own the code a release changed.

Regression for the v3.58.10 incident: the documented deploy procedure is

    git checkout vX.Y.Z            # the host lands on the tag first
    deployment/zgctl.py deploy vX.Y.Z --yes

so inside deploy() ``git describe --tags --exact-match`` already returns the
TARGET tag.  The changed-file set was then ``git diff <tag>..<tag>`` — always
empty — so nothing was ever planned, "No service restarts." was printed and
"Deployed vX.Y.Z." followed, while the old uvicorn processes kept serving stale
code.  /api/health agreed with the deploy, because ``version`` is read from git
at REQUEST time: it reports the checked-out tag, never the code that is
actually running.  Health therefore CANNOT prove which code a process is
serving; only process identity evidence (MainPID / start timestamp) can, and
that is what these tests pin down.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("zgctl_restart_detection", ROOT / "deployment" / "zgctl.py")
zgctl = importlib.util.module_from_spec(_spec)
sys.modules["zgctl_restart_detection"] = zgctl  # dataclasses resolve annotations via sys.modules
_spec.loader.exec_module(zgctl)

BOX = zgctl.BOX


class FakeHost:
    """fedora.local in a box: records commands, models unit identities.

    ``identity`` maps a unit name to its (MainPID, start timestamp).  A real
    ``systemctl --user restart`` changes both; a failed or skipped restart
    leaves them alone, which is what these tests simulate.
    """

    def __init__(self, *, tag, targets, changed=(), healthy=True, releases=("v3.58.10",),
                 identity=None, restart_changes_identity=True, pinned_units=()):
        self.calls = []
        self.tag = tag
        self.targets = set(targets)
        self.changed = list(changed)
        self.healthy = healthy
        self.releases = set(releases)
        self.restart_changes_identity = restart_changes_identity
        # Units whose identity never changes, modelling services zgctl does
        # not restart (deploy="rust": released via ship-rust.sh).
        self.pinned_units = set(pinned_units)
        self.identity = identity if identity is not None else {
            "zenithgrid-web.service": (4100, "Mon 2026-10-01 09:00:00 UTC"),
            "zenithgrid-trader.service": (4200, "Mon 2026-10-01 09:00:00 UTC"),
            "zenithgrid-postgres.service": (4300, "Mon 2026-10-01 09:00:00 UTC"),
            "zenithgrid-redis.service": (4400, "Mon 2026-10-01 09:00:00 UTC"),
        }
        self._generation = 0
        self.clock = 1000.0

    def run(self, args, *, check=True):
        args = list(args)
        self.calls.append(args)
        bare = args[len(BOX):] if args[:len(BOX)] == BOX else args
        joined = " ".join(bare)

        if bare[:4] == ["git", "describe", "--tags", "--exact-match"]:
            # Hardened argv only: without the v-release --match, a commit
            # carrying both v and rust tags could report the rust tag.
            if "--match" not in bare or "v[0-9]*.[0-9]*.[0-9]*" not in bare:
                return self._fail(check)
            return (self.tag + "\n") if self.tag else self._fail(check)
        if bare[:3] == ["git", "checkout", "-q"]:
            self.tag = bare[3]
            return ""
        if bare[:3] == ["git", "diff", "--name-only"]:
            # Real git prints nothing for an empty diff (TAG..TAG).
            return "\n".join(self.changed) + ("\n" if self.changed else "")
        if bare[:2] == ["git", "tag"]:
            return "\n".join(sorted(self.targets)) + "\n"
        if bare[:2] == ["systemctl", "--user"] and bare[2] == "restart":
            if self.restart_changes_identity:
                self._generation += 1
            return ""
        if bare[:2] == ["systemctl", "--user"] and bare[2] == "show":
            unit = bare[bare.index("--property=MainPID") - 1]
            pid, started = self.identity.get(unit, (0, "unknown"))
            if self._generation and self.restart_changes_identity and unit not in self.pinned_units:
                pid, started = pid + self._generation, f"restart-{self._generation}"
            return f"MainPID={pid}\nActiveEnterTimestamp={started}\n"
        if bare[:2] == ["systemctl", "--user"]:
            return "active\n" if self.healthy else self._fail(check)
        if "pg_isready" in joined:
            return "" if self.healthy else self._fail(check)
        if "valkey-cli" in joined and "ping" in joined:
            return "PONG\n" if self.healthy else "\n"
        if "pip" in joined and "install" in joined:
            return "" if self.healthy else self._fail(check)
        if "pgrep" in joined:
            return "4242\n"
        if bare[:1] == ["ps"]:
            pids = bare[bare.index("-p") + 1].split(",")
            return "".join(f"{pid} 5\n" for pid in pids)
        if bare[:2] == ["test", "-f"]:
            release = bare[2].split("/releases/")[1].split("/")[0]
            return "" if release in self.releases else self._fail(check)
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
        return {"status": "ok", "process_role": role, "version": self.tag, "started_at": "old"}

    def sleep(self, seconds):
        self.clock += seconds

    def now(self):
        return self.clock

    def commands(self, needle):
        return [c for c in self.calls if needle in " ".join(c)]


@pytest.fixture(scope="module")
def graph():
    return zgctl.load_graph(ROOT / "deployment" / "services.toml")


@pytest.fixture
def state(tmp_path):
    """zgctl's record of the tag the running code came from."""
    return tmp_path / "deployed.json"


def write_state(path, tag):
    path.write_text(json.dumps({"deployed": tag}))


def restarted(plan):
    return {service for layer in plan.restart for service in layer}


def systemctl_restarts(host):
    return [c[3:] for c in host.calls if c[:3] == ["systemctl", "--user", "restart"]]


PYTHON_ONLY = ["backend/app/exchange_clients/prop_guard.py",
               "backend/app/services/order_service.py"]


class TestChangedFilesReachTheOwningServices:
    """The regression: a Python-only release, deployed with the host already on
    the tag, must still restart web and trader."""

    def test_python_only_release_on_an_already_checked_out_tag_restarts_web_and_trader(self, graph, state):
        write_state(state, "v3.58.9")
        # The procedure in AGENTS.md: the host is checked out on the target tag
        # before `zgctl deploy` runs, so describe() returns the target.
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=PYTHON_ONLY, releases=())
        report = zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)

        assert systemctl_restarts(host) == [["zenithgrid-trader.service", "zenithgrid-web.service"]]
        assert any("Deployed v3.58.10." in line for line in report)
        assert not any("No service restarts." in line for line in report)

    def test_the_diff_is_taken_against_the_previously_deployed_tag(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        diffs = [c for c in host.calls if c[:3] == ["git", "diff", "--name-only"]]
        assert diffs, "no diff was computed"
        assert all("v3.58.9" in c[3] and "v3.58.10" in c[3] for c in diffs), diffs
        assert not any(c[3] == "v3.58.10..v3.58.10" for c in diffs), diffs

    def test_router_only_release_restarts_only_web(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=["backend/app/routers/telegram_router.py"], releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert systemctl_restarts(host) == [["zenithgrid-web.service"]]

    def test_frontend_release_activates_the_build_and_restarts_nothing(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=["frontend/src/pages/Admin.tsx"])
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert host.commands("activate-frontend-release.sh v3.58.10")
        assert systemctl_restarts(host) == []

    def test_docs_only_release_really_needs_no_restart(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=["CHANGELOG.md", "docs/DEPLOYMENT.md"])
        report = zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert systemctl_restarts(host) == []
        assert any("No service restarts." in line for line in report)

    def test_ownership_still_comes_from_services_toml(self, graph):
        """No parallel hardcoded ownership list in zgctl.py."""
        assert restarted(zgctl.plan_for_paths(graph, ["backend/app/main.py"])) == {"web", "trader"}
        assert zgctl.plan_for_paths(graph, ["backend/app/main.py"]).unowned == []


class TestAmbiguousBaselineFailsLoudly:
    def test_no_recorded_deployment_and_host_already_on_the_tag_is_an_error(self, graph, state):
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        with pytest.raises(zgctl.DeployError, match="--from"):
            zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert ["git", "checkout", "-q", "v3.58.10"] not in host.calls

    def test_explicit_from_overrides_everything(self, graph, state):
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state, from_ref="v3.58.9")
        assert systemctl_restarts(host) == [["zenithgrid-trader.service", "zenithgrid-web.service"]]

    def test_from_ref_must_be_a_real_tag(self, graph, state):
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        with pytest.raises(zgctl.DeployError, match="v0.0.0"):
            zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state, from_ref="v0.0.0")

    def test_a_host_behind_the_target_still_uses_its_own_checkout(self, graph, state):
        """Unchanged behaviour when the host is genuinely behind (no state file)."""
        host = FakeHost(tag="v3.58.9", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert systemctl_restarts(host) == [["zenithgrid-trader.service", "zenithgrid-web.service"]]

    def test_a_successful_deploy_records_the_tag_it_deployed(self, graph, state):
        host = FakeHost(tag="v3.58.9", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert json.loads(state.read_text())["deployed"] == "v3.58.10"


class TestHealthIsNotProofOfRunningCode:
    """`/api/health` reads the version from git at request time, so it happily
    reports the new tag while the old process still serves old code.  Deploy
    must rest on process identity instead."""

    def test_health_reporting_the_new_tag_does_not_hide_a_process_that_never_restarted(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY,
                        releases=(), restart_changes_identity=False)
        with pytest.raises(zgctl.DeployError, match="did not restart"):
            zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)

    def test_restart_evidence_is_a_real_systemctl_query(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"], changed=PYTHON_ONLY, releases=())
        zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        shown = [c for c in host.calls if c[:3] == ["systemctl", "--user", "show"]]
        assert shown, "deploy never asked systemd for process identity"
        assert all("--property=MainPID" in c for c in shown), shown
        assert {unit for c in shown for unit in c if unit.endswith(".service")} == {
            "zenithgrid-trader.service", "zenithgrid-web.service"}

    def test_a_docs_only_deploy_does_not_claim_a_restart_happened(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=["CHANGELOG.md"], releases=())
        report = zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert any("Deployed v3.58.10." in line for line in report)
        assert not [c for c in host.calls if c[:3] == ["systemctl", "--user", "show"]]


class TestCoverageAssertion:
    """A plan that does not cover every owner of a changed path is a bug, and
    must abort the deploy rather than report success."""

    def test_a_plan_that_misses_an_owner_is_rejected(self, graph):
        changed = ["backend/app/services/order_service.py"]
        incomplete = zgctl.Plan(restart=[["web"]], untouched=["trader"])
        with pytest.raises(zgctl.DeployError, match="trader"):
            zgctl.assert_plan_covers_changes(graph, incomplete, changed)

    def test_a_complete_plan_passes(self, graph):
        changed = ["backend/app/services/order_service.py"]
        plan = zgctl.plan_for_paths(graph, changed)
        zgctl.assert_plan_covers_changes(graph, plan, changed)

    def test_frontend_activation_counts_as_coverage(self, graph):
        changed = ["frontend/src/pages/Admin.tsx"]
        zgctl.assert_plan_covers_changes(graph, zgctl.plan_for_paths(graph, changed), changed)

    def test_ignored_paths_need_no_owner(self, graph):
        zgctl.assert_plan_covers_changes(graph, zgctl.Plan(), ["CHANGELOG.md"])

    def test_owners_are_derived_from_services_toml_not_hardcoded(self, graph):
        changed = ["backend/app/services/order_service.py"]
        assert set(zgctl.owners_of_changed_paths(graph, changed)) == {"web", "trader"}


class TestRustServicesAreExemptFromTheStaleCheck:
    """deploy="rust" services release via ship-rust.sh; execute() never
    restarts them, so their MainPID never changes during a zgctl deploy.
    The stale check must not treat that as a failed restart (v5.0.10:
    every deploy touching backend-rs/* raised "did not restart" for
    rust-web and the Deployed stamp was withheld forever).  Freshness of
    the Rust binary is ship-rust's activation proof, exactly as
    assert_plan_covers_changes already exempts rust services."""

    RUST_AND_PYTHON = ["backend-rs/src/routes/bots/sync_preview.rs",
                       "backend/app/services/order_service.py"]
    RUST_UNITS = ("zenithgrid-rs.service", "zenithgrid-stream-rs.service")

    def test_rust_service_with_unchanged_pid_does_not_block_the_stamp(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=self.RUST_AND_PYTHON, releases=(),
                        pinned_units=self.RUST_UNITS)
        report = zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        assert any("Deployed v3.58.10." in line for line in report)
        assert json.loads(state.read_text())["deployed"] == "v3.58.10"
        # The Python services still restarted for real.
        assert systemctl_restarts(host) == [["zenithgrid-trader.service", "zenithgrid-web.service"]]

    def test_python_service_with_unchanged_pid_still_blocks(self, graph, state):
        write_state(state, "v3.58.9")
        host = FakeHost(tag="v3.58.10", targets=["v3.58.9", "v3.58.10"],
                        changed=self.RUST_AND_PYTHON, releases=(),
                        pinned_units=self.RUST_UNITS,
                        restart_changes_identity=False)
        with pytest.raises(zgctl.DeployError, match="did not restart") as excinfo:
            zgctl.deploy(graph, "v3.58.10", host, yes=True, state_path=state)
        # Only the services zgctl restarts are named stale, never rust-web.
        assert "rust-web" not in str(excinfo.value)
        assert "web" in str(excinfo.value)


def test_source_documents_that_health_cannot_prove_the_running_code():
    source = (ROOT / "deployment" / "zgctl.py").read_text()
    assert "at request time" in source
    assert "MainPID" in source
