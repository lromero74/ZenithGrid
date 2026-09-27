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
    def test_leaf_change_selects_every_transitive_dependent_test(self, sel, repo):
        plan = sel.plan_for(["backend/app/leaf.py"], root=repo)
        assert backend_tests(plan) == ["tests/test_leaf.py", "tests/test_mid.py"]
        assert plan.uncovered == []

    def test_unrelated_tests_are_not_selected(self, sel, repo):
        plan = sel.plan_for(["backend/app/other.py"], root=repo)
        assert backend_tests(plan) == ["tests/test_other.py"]

    def test_relative_imports_are_followed(self, sel, repo):
        plan = sel.plan_for(["backend/app/pkg/sibling.py"], root=repo)
        assert backend_tests(plan) == ["tests/test_rel.py"]

    def test_mock_patch_strings_count_as_dependencies(self, sel, repo):
        plan = sel.plan_for(["backend/app/patched.py"], root=repo)
        assert backend_tests(plan) == ["tests/test_patch.py"]

    def test_a_changed_test_file_runs_itself(self, sel, repo):
        plan = sel.plan_for(["backend/tests/test_other.py"], root=repo)
        assert backend_tests(plan) == ["tests/test_other.py"]

    def test_conftest_change_runs_the_whole_backend_suite(self, sel, repo):
        plan = sel.plan_for(["backend/tests/conftest.py"], root=repo)
        assert plan.suites["backend"] == sel.ALL

    def test_changed_module_without_any_test_is_reported_uncovered(self, sel, repo):
        plan = sel.plan_for(["backend/app/uncovered.py"], root=repo)
        assert plan.uncovered == ["backend/app/uncovered.py"]
        assert "backend" not in plan.suites

    def test_deleted_module_falls_back_to_the_whole_backend_suite(self, sel, repo):
        plan = sel.plan_for(["backend/app/removed.py"], root=repo)
        assert plan.suites["backend"] == sel.ALL


class TestPathRules:
    def test_docs_only_change_selects_nothing(self, sel, repo):
        plan = sel.plan_for(["docs/ARCHITECTURE.md", "CHANGELOG.md"], root=repo)
        assert plan.suites == {} and plan.uncovered == []

    def test_frontend_change_selects_related_vitest_files(self, sel, repo):
        plan = sel.plan_for(["frontend/src/utils/newsHelpers.ts"], root=repo)
        assert plan.suites["frontend"] == ["src/utils/newsHelpers.ts"]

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
        plan = sel.plan_for(["backend/app/leaf.py", "frontend/src/a.ts"], root=repo)
        commands = sel.commands(plan)
        assert commands[0][0] == "backend"
        assert commands[0][1][-2:] == ["tests/test_leaf.py", "tests/test_mid.py"]
        assert commands[1] == ("frontend", ["npx", "vitest", "related", "--run", "src/a.ts"])

    def test_full_flag_runs_everything(self, sel, repo):
        plan = sel.full_plan()
        assert {name for name, _cmd in sel.commands(plan)} == {"backend", "frontend", "rust", "parity"}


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
    assert 0 < len(selected) < 60
