"""Critical-path test selection (scripts/select_tests.py): the tests to run for
a change are derived by code from the modified files, never chosen by hand."""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SELECTOR_PATH = REPO_ROOT / "scripts" / "select_tests.py"


def _load():
    spec = importlib.util.spec_from_file_location("_select_tests", SELECTOR_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sel():
    return _load()


@pytest.fixture
def repo(tmp_path):
    """A tiny repo: leaf <- mid <- (test_mid), leaf <- test_leaf, other <- test_other,
    plus a test that reaches `patched` only through a mock.patch string."""
    files = {
        "backend/app/__init__.py": "",
        "backend/app/leaf.py": "X = 1\n",
        "backend/app/mid.py": "from app.leaf import X\n",
        "backend/app/pkg/__init__.py": "",
        "backend/app/pkg/rel.py": "from . import sibling\n",
        "backend/app/pkg/sibling.py": "",
        "backend/app/other.py": "",
        "backend/app/patched.py": "",
        "backend/app/uncovered.py": "",
        "backend/tests/conftest.py": "",
        "backend/tests/test_mid.py": "from app import mid\n",
        "backend/tests/test_leaf.py": "import app.leaf\n",
        "backend/tests/test_other.py": "from app.other import *\n",
        "backend/tests/test_rel.py": "from app.pkg import rel\n",
        "backend/tests/test_patch.py": "from unittest.mock import patch\n"
                                       "P = patch('app.patched.thing')\n",
        "backend/tests/helpers.py": "from app.other import *\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    return tmp_path


def backend_tests(plan):
    return sorted(plan.suites.get("backend", ()))


class TestBackendSelection:
    """Pure import-graph mechanics: aggregates=[] so these don't also pick up
    whatever [[aggregate]] entries the real test_paths.toml happens to declare
    for backend/app/** (that behavior has its own tests in TestAggregateRules)."""

    def test_leaf_change_selects_every_transitive_dependent_test(self, sel, repo):
        plan = sel.plan_for(["backend/app/leaf.py"], root=repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_leaf.py", "tests/test_mid.py"]
        assert plan.uncovered == []

    def test_unrelated_tests_are_not_selected(self, sel, repo):
        plan = sel.plan_for(["backend/app/other.py"], root=repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_other.py"]

    def test_relative_imports_are_followed(self, sel, repo):
        plan = sel.plan_for(["backend/app/pkg/sibling.py"], root=repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_rel.py"]

    def test_mock_patch_strings_count_as_dependencies(self, sel, repo):
        plan = sel.plan_for(["backend/app/patched.py"], root=repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_patch.py"]

    def test_a_changed_test_file_runs_itself(self, sel, repo):
        plan = sel.plan_for(["backend/tests/test_other.py"], root=repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_other.py"]

    def test_conftest_change_runs_the_whole_backend_suite(self, sel, repo):
        plan = sel.plan_for(["backend/tests/conftest.py"], root=repo, aggregates=[])
        assert plan.suites["backend"] == sel.ALL

    def test_changed_module_without_any_test_is_reported_uncovered(self, sel, repo):
        plan = sel.plan_for(["backend/app/uncovered.py"], root=repo, aggregates=[])
        assert plan.uncovered == ["backend/app/uncovered.py"]
        assert "backend" not in plan.suites

    def test_deleted_module_falls_back_to_the_whole_backend_suite(self, sel, repo):
        plan = sel.plan_for(["backend/app/removed.py"], root=repo, aggregates=[])
        assert plan.suites["backend"] == sel.ALL


class TestPathRules:
    def test_docs_only_change_selects_nothing(self, sel, repo):
        plan = sel.plan_for(["docs/ARCHITECTURE.md", "CHANGELOG.md"], root=repo)
        assert plan.suites == {} and plan.uncovered == []

    def test_frontend_change_selects_related_vitest_files(self, sel, repo):
        plan = sel.plan_for(["frontend/src/utils/newsHelpers.ts"], root=repo)
        assert plan.suites["frontend"] == [
            "src/test/fileSizes.test.ts",
            "src/utils/newsHelpers.ts",
        ]

    def test_frontend_source_change_selects_size_test(self, sel, repo):
        # The size test walks the tree instead of importing it, so `vitest
        # related` can never select it on its own: any frontend source
        # change must add it explicitly.
        plan = sel.plan_for(["frontend/src/pages/Reports.tsx"], root=repo)
        assert "src/test/fileSizes.test.ts" in plan.suites["frontend"]

    def test_rust_change_selects_the_cargo_suite(self, sel, repo):
        plan = sel.plan_for(["backend-rs/src/stream/pipeline.rs"], root=repo)
        assert plan.suites["rust"] == sel.ALL

    def test_deployment_change_selects_deployment_tests(self, sel, repo):
        plan = sel.plan_for(["deployment/zgctl.py"], root=repo)
        assert "tests/deployment" in plan.suites["backend"]

    def test_unmapped_path_is_reported_so_the_rules_get_extended(self, sel, repo):
        plan = sel.plan_for(["mystery/thing.bin"], root=repo)
        assert plan.unmapped == ["mystery/thing.bin"]


class TestCommands:
    def test_commands_run_only_the_selected_suites(self, sel, repo):
        plan = sel.plan_for(["backend/app/leaf.py", "frontend/src/a.ts"], root=repo, aggregates=[])
        commands = sel.commands(plan)
        assert commands[0][0] == "backend"
        assert commands[0][1][-2:] == ["tests/test_leaf.py", "tests/test_mid.py"]
        assert commands[1] == ("frontend", ["npx", "tsc", "--noEmit"])
        assert commands[2] == ("frontend", ["npx", "vitest", "related", "--run", "src/a.ts"])

    def test_frontend_selection_always_runs_the_tsc_gate_first(self, sel, repo):
        plan = sel.plan_for(["frontend/src/a.ts"], root=repo, aggregates=[])
        frontend_cmds = [cmd for name, cmd in sel.commands(plan) if name == "frontend"]
        assert frontend_cmds[0] == ["npx", "tsc", "--noEmit"]
        assert frontend_cmds[1][:3] == ["npx", "vitest", "related"]

    def test_rust_runs_every_test_binary_even_after_a_failure(self, sel):
        argv = dict(sel.commands(sel.full_plan()))["rust"]
        assert "--no-fail-fast" in argv

    def test_rust_selection_runs_the_ship_rust_gates_first(self, sel):
        # ship-rust.sh gates on fmt + clippy + test; the rust suite must run
        # the same gates in the same order, or a tree CI calls green aborts
        # the Rust ship (rust-0.9.88 shipped 6 rustfmt diffs this way).
        rust_cmds = [cmd for name, cmd in sel.commands(sel.full_plan()) if name == "rust"]
        assert rust_cmds[0] == ["cargo", "fmt", "--check"]
        assert rust_cmds[1] == ["cargo", "clippy", "--all-targets", "--", "-D", "warnings"]
        assert rust_cmds[2][:2] == ["cargo", "test"]

    def test_only_narrows_to_one_suite(self, sel):
        plan = sel.full_plan()
        assert {name for name, _cmd in sel.commands(plan, only="rust")} == {"rust"}

    def test_only_a_suite_the_plan_skips_yields_nothing(self, sel, repo):
        plan = sel.plan_for(["frontend/src/a.ts"], root=repo, aggregates=[])
        assert sel.commands(plan, only="backend") == []

    def test_full_flag_runs_everything(self, sel, repo):
        plan = sel.full_plan()
        assert {name for name, _cmd in sel.commands(plan)} == {"backend", "frontend", "rust", "parity"}


class TestTimingReport:
    def test_line_goes_to_the_job_summary_when_running_in_actions(self, sel, tmp_path, monkeypatch, capsys):
        summary = tmp_path / "summary.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
        sel._report_timing("rust", 0, 125.0)
        sel._report_timing("parity", 1, 30.0)
        assert summary.read_text() == "- rust: ok in 2.1 min\n- parity: FAILED (exit 1) in 0.5 min\n"
        assert "== rust: ok in 2.1 min" in capsys.readouterr().out

    def test_no_summary_file_outside_actions(self, sel, monkeypatch, capsys):
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        sel._report_timing("backend", 0, 60.0)
        assert "== backend: ok in 1.0 min" in capsys.readouterr().out


def test_changed_files_ignores_untracked_symlinks(sel, tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("")
    subprocess.run(["git", "add", "a.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
                   cwd=tmp_path, check=True)
    (tmp_path / "new.py").write_text("")
    (tmp_path / "venv").symlink_to(tmp_path)
    assert sel.changed_files("HEAD", root=tmp_path) == ["new.py"]


def test_real_repo_repair_coordination_selects_a_narrow_critical_path(sel):
    """Against this repository: a market-stream leaf selects its own area, not the suite."""
    plan = sel.plan_for(["backend/app/market_stream/repair_coordination.py"], root=REPO_ROOT)
    selected = backend_tests(plan)
    assert "tests/market_stream/test_repair_coordination.py" in selected
    # Budget tracks hub fan-out, not the suite: repair_coordination feeds
    # paper_trading_client (imported across services/routers) and the
    # supervisor->app.main chain, so the conservative import-graph closure is
    # ~150 tests (~1% of the suite). It was already 142 before the v3.61
    # forward-merge; hub-aware precision (excluding pure import fan-out) is
    # follow-up work, not a reason to keep a stale pin red.
    assert 0 < len(selected) < 220  # +4 script-loading tests (ScriptReferences)


def test_real_repo_research_change_stays_narrow(sel):
    """Against this repository: a quant-research change selects only its own
    tests. Generic words like "loader"/"sim" would otherwise match dozens
    of unrelated backend tests through the scripts/** referencing rule."""
    plan = sel.plan_for([
        "scripts/research/quant/sim.py",
        "scripts/research/quant/loader.py",
        "scripts/research/quant/repro.py",
        "backend/tests/research/test_quant_sim.py",
    ], root=REPO_ROOT)
    selected = backend_tests(plan)
    assert "tests/research/test_quant_sim.py" in selected
    assert selected, "research change must select its own tests"
    for t in selected:
        assert t == "tests/test_script_app_imports.py" or t.startswith("tests/research/"), t
    assert plan.suites.get("parity", ()) == ()
    assert plan.suites.get("rust", ()) == ()


def test_real_repo_backend_change_selects_the_declared_aggregates(sel):
    """A backend/app change must also pull in the tree-wide aggregate tests
    (file-size ratchet, import-graph guard, symbol-registry snapshot) — these
    check every module, not just ones the import graph can trace back to."""
    plan = sel.plan_for(["backend/app/market_stream/warmup.py"], root=REPO_ROOT)
    selected = backend_tests(plan)
    for expected in ("tests/test_file_sizes.py", "tests/test_import_graph.py",
                     "tests/test_symbol_registry.py"):
        assert expected in selected, f"{expected} missing from: {selected}"


class TestAggregateRules:
    """[[aggregate]] entries in test_paths.toml add tests on top of whatever
    the import graph/rules already picked, for any changed path matching
    their globs — including backend/app python, which today only goes
    through the import graph."""

    def test_matching_aggregate_adds_its_tests(self, sel, repo):
        aggregates = [{"globs": ["backend/app/**"], "tests": ["tests/test_tree_wide.py"]}]
        plan = sel.plan_for(["backend/app/leaf.py"], root=repo, aggregates=aggregates)
        selected = backend_tests(plan)
        # Both the import-graph pick and the declared aggregate must be present.
        assert "tests/test_leaf.py" in selected
        assert "tests/test_mid.py" in selected
        assert "tests/test_tree_wide.py" in selected

    def test_non_matching_aggregate_is_not_added(self, sel, repo):
        aggregates = [{"globs": ["docs/**"], "tests": ["tests/test_tree_wide.py"]}]
        plan = sel.plan_for(["backend/app/leaf.py"], root=repo, aggregates=aggregates)
        assert "tests/test_tree_wide.py" not in backend_tests(plan)

    def test_aggregate_applies_to_non_backend_paths_too(self, sel, repo):
        aggregates = [{"globs": ["scripts/symbol_registry.py"], "tests": ["tests/test_symbol_registry.py"]}]
        plan = sel.plan_for(["scripts/symbol_registry.py"], root=repo, aggregates=aggregates)
        # scripts/** also matches the "referencing" rule from the real test_paths.toml;
        # the aggregate's test must be present regardless of what that rule finds.
        assert "tests/test_symbol_registry.py" in backend_tests(plan)


class TestDiscoveryGuard:
    """backend/tests/**/test_*.py files that walk the tree (rglob, os.walk,
    glob.glob, iterdir, walk_packages, loading a scripts/ file by path, or
    iterating app.routes) must each be declared under an [[aggregate]] or
    listed in [exempt] with a reason — otherwise a future one could silently
    slip through the selector the same way these did."""

    def test_every_tree_walking_test_is_declared_or_exempt(self, sel):
        found = sel.tree_walking_test_files(REPO_ROOT / "backend")
        toml = sel._load_toml()
        declared = {t for agg in toml.get("aggregate", []) for t in agg["tests"]}
        exempt = set(toml.get("exempt", {}).keys())
        missing = sorted(found - declared - exempt)
        assert not missing, (
            "tree-walking test(s) neither declared under [[aggregate]] nor "
            f"listed in [exempt] with a reason: {missing}"
        )

    def test_exempt_entries_all_have_a_non_empty_reason(self, sel):
        toml = sel._load_toml()
        bad = [k for k, v in toml.get("exempt", {}).items() if not isinstance(v, str) or not v.strip()]
        assert not bad, f"exempt entries missing a reason: {bad}"

    def test_declared_and_exempt_paths_actually_exist(self, sel):
        """Catches stale entries left after a rename/delete."""
        toml = sel._load_toml()
        backend = REPO_ROOT / "backend"
        missing = []
        for agg in toml.get("aggregate", []):
            root = REPO_ROOT / sel.SUITE_DIRS.get(agg.get("suite", "backend"), "backend")
            for t in agg["tests"]:
                if not (root / t).exists():
                    missing.append(t)
        for t in toml.get("exempt", {}):
            if not (backend / t).exists():
                missing.append(t)
        assert not missing, f"declared/exempt test path(s) no longer exist: {missing}"


class TestVerifyFlag:
    """--verify computes, without ever running pytest itself in these tests,
    which failing test files a given selection would have missed."""

    def test_parses_failed_files_from_pytest_rf_output(self, sel):
        output = (
            "FAILED tests/test_a.py::test_x - AssertionError: boom\n"
            "FAILED tests/routers/test_b.py::TestC::test_y - ValueError\n"
            "1 passed, 2 failed in 0.12s\n"
        )
        assert sel._parse_failed_files(output) == {"tests/test_a.py", "tests/routers/test_b.py"}

    def test_parses_no_failures(self, sel):
        assert sel._parse_failed_files("5 passed in 0.10s\n") == set()

    def test_missed_tests_reports_failures_outside_the_selection(self, sel):
        plan = sel.Plan(suites={"backend": ["tests/test_a.py"]})
        missed = sel.missed_tests(plan, {"tests/test_a.py", "tests/test_b.py"})
        assert missed == ["tests/test_b.py"]

    def test_missed_tests_empty_when_selection_covers_everything(self, sel):
        plan = sel.Plan(suites={"backend": ["tests/test_a.py", "tests/test_b.py"]})
        assert sel.missed_tests(plan, {"tests/test_a.py"}) == []

    def test_missed_tests_empty_when_selection_is_full_suite(self, sel):
        plan = sel.Plan(suites={"backend": sel.ALL})
        assert sel.missed_tests(plan, {"tests/test_a.py"}) == []


class TestPurposeMdRefusal:
    """PURPOSE.md must never be committed in any branch: the selector fails
    closed (exit 1) when it is changed or tracked, instead of printing
    'no tests needed' and letting the gate through."""

    @staticmethod
    def _git_repo(tmp_path, tracked):
        import subprocess

        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp_path, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
        for path in tracked:
            full = tmp_path / path
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text("scratch\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-qm", "x"], cwd=tmp_path, check=True)
        return tmp_path

    def test_changed_purpose_md_is_refused(self, sel, tmp_path):
        assert sel.find_purpose_md(["PURPOSE.md"], root=tmp_path) == ["PURPOSE.md"]

    def test_nested_purpose_md_is_refused(self, sel, tmp_path):
        hits = sel.find_purpose_md(["docs/PURPOSE.md", "a/b/PURPOSE.md"], root=tmp_path)
        assert hits == ["a/b/PURPOSE.md", "docs/PURPOSE.md"]

    def test_case_variants_are_refused(self, sel, tmp_path):
        hits = sel.find_purpose_md(
            ["purpose.md", "Purpose.md", "sub/dir/purpose.md", "PURPOSE.MD"],
            root=tmp_path,
        )
        assert sorted(hits) == [
            "PURPOSE.MD",
            "Purpose.md",
            "purpose.md",
            "sub/dir/purpose.md",
        ]

    def test_tracked_case_variant_is_refused(self, sel, tmp_path):
        repo = self._git_repo(tmp_path, ["Purpose.md", "other.txt"])
        assert sel.find_purpose_md([], root=repo) == ["Purpose.md"]

    def test_tracked_but_unchanged_is_refused(self, sel, tmp_path):
        repo = self._git_repo(tmp_path, ["PURPOSE.md", "other.txt"])
        assert sel.find_purpose_md([], root=repo) == ["PURPOSE.md"]

    def test_normal_change_is_unaffected(self, sel, tmp_path):
        assert sel.find_purpose_md(["backend/app/x.py", "docs/NOTES.md"], root=tmp_path) == []

    def test_main_exits_1_on_purpose_md(self, sel, capsys):
        assert sel.main(["--files", "PURPOSE.md"]) == 1
        assert "PURPOSE.md" in capsys.readouterr().out

    def test_main_unaffected_for_normal_files(self, sel):
        assert sel.main(["--files", "scripts/test_paths.toml"]) == 0


GOLDEN_TEST = '''
import subprocess, sys
from pathlib import Path

def test_alpha_fixture_is_current():
    subprocess.run([sys.executable, str(Path("golden") / "gen_alpha.py")])

def _assert_gz(name, generator):
    pass

def test_beta_fixture_is_current():
    _assert_gz("beta.json.gz", "gen_beta.py")

def test_unrelated_is_not_golden():
    assert True
'''


@pytest.fixture
def golden_repo(repo):
    """`repo` plus parity generators: gen_alpha imports app.mid (-> app.leaf) and
    app.pkg.rel; gen_beta imports app.other and the sibling generator gen_alpha."""
    files = {
        "parity/golden/gen_alpha.py": "import sys\nsys.path.insert(0, 'backend')\n"
                                      "from app.mid import X\nimport app.pkg.rel\nimport app.goldenonly\n",
        "parity/golden/gen_beta.py": "from gen_alpha import X\nfrom app import other\n",
        "backend/app/goldenonly.py": "",
        "parity/golden/gen_orphan.py": "from app import uncovered\n",
        "parity/test_golden_fixtures.py": GOLDEN_TEST,
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    return repo


def parity_tests(plan):
    return sorted(plan.suites.get("parity", ()))


class TestGoldenFreshnessSelection:
    ALPHA = "test_golden_fixtures.py::test_alpha_fixture_is_current"
    BETA = "test_golden_fixtures.py::test_beta_fixture_is_current"

    def test_module_imported_only_by_a_generator_selects_its_golden_test(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/pkg/rel.py"], root=golden_repo, aggregates=[])
        assert parity_tests(plan) == [self.ALPHA, self.BETA]  # beta imports gen_alpha

    def test_transitive_import_of_a_generator_is_found(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/leaf.py"], root=golden_repo, aggregates=[])
        assert self.ALPHA in parity_tests(plan)

    def test_unrelated_generator_test_is_not_selected(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/other.py"], root=golden_repo, aggregates=[])
        assert parity_tests(plan) == [self.BETA]

    def test_module_in_no_generator_closure_selects_no_parity(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/patched.py"], root=golden_repo, aggregates=[])
        assert "parity" not in plan.suites

    def test_module_reached_only_by_a_golden_test_is_not_uncovered(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/goldenonly.py"], root=golden_repo, aggregates=[])
        assert plan.uncovered == []
        assert parity_tests(plan) == [self.ALPHA, self.BETA]

    def test_module_reached_only_by_an_untested_generator_stays_uncovered(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/uncovered.py"], root=golden_repo, aggregates=[])
        assert plan.uncovered == ["backend/app/uncovered.py"]

    def test_changed_generator_keeps_the_run_everything_rule(self, sel, golden_repo):
        rules = [{"globs": ["parity/**"], "suites": {"parity": "all"}}]
        plan = sel.plan_for(["parity/golden/gen_alpha.py"], root=golden_repo, rules=rules, aggregates=[])
        assert plan.suites["parity"] == "all"

    def test_parity_subset_command_uses_node_ids_relative_to_parity(self, sel, golden_repo):
        plan = sel.plan_for(["backend/app/other.py"], root=golden_repo, aggregates=[])
        argv = dict(sel.commands(plan))["parity"]
        assert argv[-1] == self.BETA
        assert argv[:4] == ["../backend/venv/bin/python3", "-m", "pytest", "-q"]
        assert (golden_repo / "parity" / argv[-1].split("::")[0]).is_file()


def test_real_repo_finalizer_change_selects_the_stream_finalizer_golden(sel):
    """Regression for the v3.64.6 incident: close_finalizer.py changed, the
    finalizer fixture went stale and no gate selected its freshness test."""
    plan = sel.plan_for(["backend/app/market_stream/close_finalizer.py"], root=REPO_ROOT)
    assert "test_golden_fixtures.py::test_stream_finalizer_fixture_is_current" in plan.suites["parity"]


def test_real_repo_every_generator_has_a_freshness_test(sel):
    goldens = sel.GoldenFreshness(REPO_ROOT)
    tested = {g for gens in goldens.generators_by_test.values() for g in gens}
    missing = sorted(set(goldens.closures) - tested)
    assert missing == [], f"generators with no freshness test: {missing}"


RESTORE_TEST = '''
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "restore_tool.py"

def test_restore_loads():
    spec = importlib.util.spec_from_file_location("restore_tool", SCRIPT)
    assert spec
'''

SUBPROCESS_TEST = '''
import subprocess, sys

def test_runs_by_name():
    subprocess.run([sys.executable, "scripts/other_tool.py"])
'''

PARITY_SCRIPT_TEST = '''
def test_names_script():
    assert "deployment/deploy_tool.py"
'''


@pytest.fixture
def script_repo(repo):
    """`repo` plus tooling scripts that import backend/app and tests that load
    them by path: restore_tool -> app.mid (-> app.leaf) and app.pkg.rel, via a
    helper script; other_tool -> app.other; deploy_tool -> app.patched."""
    files = {
        "scripts/restore_tool.py": "import sys\nsys.path.insert(0, 'backend')\n"
                                   "from app.mid import X\nimport helper_tool\n",
        "scripts/helper_tool.py": "from app.pkg import rel\nimport app.scriptonly\n",
        "backend/app/scriptonly.py": "",
        "scripts/other_tool.py": "from app import other\n",
        "deployment/deploy_tool.py": "from app.patched import thing\n",
        "scripts/untested_tool.py": "from app import uncovered\n",
        "backend/tests/deployment/test_restore_tool.py": RESTORE_TEST,
        "backend/tests/test_other_tool.py": SUBPROCESS_TEST,
        "parity/test_deploy_tool.py": PARITY_SCRIPT_TEST,
    }
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    return repo


class TestScriptReferenceSelection:
    RESTORE = "tests/deployment/test_restore_tool.py"

    def test_module_imported_only_by_a_script_selects_the_test_loading_it_by_path(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/scriptonly.py"], root=script_repo, aggregates=[])
        assert backend_tests(plan) == [self.RESTORE]  # reached through helper_tool, not directly
        assert plan.uncovered == []

    def test_transitive_import_of_a_script_is_found(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/leaf.py"], root=script_repo, aggregates=[])
        assert self.RESTORE in backend_tests(plan)

    def test_unrelated_script_test_is_not_selected(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/leaf.py"], root=script_repo, aggregates=[])
        assert "tests/test_other_tool.py" not in backend_tests(plan)

    def test_module_in_no_script_closure_selects_nothing_extra(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/patched.py"], root=script_repo, aggregates=[])
        assert backend_tests(plan) == ["tests/test_patch.py"]

    def test_filename_string_and_spec_from_file_location_patterns_both_detected(self, sel, script_repo):
        refs = sel.ScriptReferences(script_repo).references
        assert refs["scripts/restore_tool.py"] == {("backend", self.RESTORE)}  # ROOT / "scripts" / "x.py"
        assert refs["scripts/other_tool.py"] == {("backend", "tests/test_other_tool.py")}  # "scripts/x.py"

    def test_script_in_parity_suite_selects_a_parity_path(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/patched.py"], root=script_repo, aggregates=[])
        assert parity_tests(plan) == ["test_deploy_tool.py"]

    def test_filename_match_requires_a_whole_name(self, sel, script_repo):
        (script_repo / "backend/tests/test_lookalike.py").write_text('X = "my_other_tool.py"\n')
        refs = sel.ScriptReferences(script_repo).references
        assert ("backend", "tests/test_lookalike.py") not in refs["scripts/other_tool.py"]

    def test_script_with_no_test_stays_uncovered(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/uncovered.py"], root=script_repo, aggregates=[])
        assert plan.uncovered == ["backend/app/uncovered.py"]

    def test_commands_are_valid_for_script_selected_tests(self, sel, script_repo):
        plan = sel.plan_for(["backend/app/scriptonly.py"], root=script_repo, aggregates=[])
        argv = dict(sel.commands(plan))["backend"]
        assert argv[-1] == self.RESTORE
        assert (script_repo / "backend" / argv[-1]).is_file()


def test_real_repo_script_closure_change_selects_the_test_loading_that_script(sel):
    """scripts/exercise_stream_recovery.py imports app.market_stream.recovery_exercise
    and tests/deployment/test_stream_recovery_exercise.py loads the script by path."""
    refs = sel.ScriptReferences(REPO_ROOT)
    pair = ("backend", "tests/deployment/test_stream_recovery_exercise.py")
    assert pair in refs.references["scripts/exercise_stream_recovery.py"]
    assert pair in refs.tests_for("app.market_stream.recovery_exercise")
    plan = sel.plan_for(["backend/app/market_stream/recovery_exercise.py"], root=REPO_ROOT)
    assert pair[1] in backend_tests(plan)


def test_real_repo_app_change_selects_the_tooling_import_integrity_test(sel):
    for changed in ("backend/app/market_stream/candle_history_store.py", "scripts/purge_account.py"):
        plan = sel.plan_for([changed], root=REPO_ROOT)
        assert "tests/test_script_app_imports.py" in backend_tests(plan), changed
