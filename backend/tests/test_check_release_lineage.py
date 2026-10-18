"""Tests for scripts/check_release_lineage.py (never merge main into release/v3.x)."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_release_lineage.py"
_spec = importlib.util.spec_from_file_location("check_release_lineage", SCRIPT)
lineage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lineage)


def git(repo, *args):
    out = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def commit(repo, name, msg):
    (repo / name).write_text(msg)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "release")
    commit(tmp_path, "base.txt", "base")
    git(tmp_path, "checkout", "-q", "-b", "main")
    commit(tmp_path, "m1.txt", "rust one")
    commit(tmp_path, "m2.txt", "rust two")
    git(tmp_path, "checkout", "-q", "release")
    return tmp_path


def check(repo, ref):
    return lineage.cli([ref, "--release", "release", "--main", "main", "--repo", str(repo)])


class TestPureLogic:
    def test_intersection_preserves_ref_order(self):
        assert lineage.main_only_commits(["c", "b", "a"], ["a", "c", "z"]) == ["c", "a"]

    def test_empty_when_disjoint(self):
        assert lineage.main_only_commits(["a"], ["b"]) == []


class TestCli:
    def test_feature_from_release_ok(self, repo, capsys):
        git(repo, "checkout", "-q", "-b", "feat")
        commit(repo, "f.txt", "fix")
        assert check(repo, "feat") == 0
        assert "lineage OK" in capsys.readouterr().out

    def test_feature_from_main_fails_listing_commits(self, repo, capsys):
        git(repo, "checkout", "-q", "-b", "feat", "main")
        commit(repo, "f.txt", "fix")
        assert check(repo, "feat") == 1
        out = capsys.readouterr().out
        assert "rust one" in out and "rust two" in out and "2 main-only" in out
        assert "cherry-pick" in out

    def test_cherry_pick_backport_ok(self, repo, capsys):
        git(repo, "checkout", "-q", "-b", "feat", "release")
        git(repo, "cherry-pick", "main")
        assert check(repo, "feat") == 0
        assert "lineage OK" in capsys.readouterr().out

    def test_unresolvable_ref_exit_2(self, repo, capsys):
        assert check(repo, "nope") == 2
        assert "does not resolve" in capsys.readouterr().err
