"""Tests for scripts/cut_release.py (guarded mechanical release cutter).

Temp git repos only (local bare remotes allowed); no network. Dry-run is
the default for EVERY mode: nothing is tagged or pushed without --execute,
enforced in the single publish() choke point. The script NEVER deploys.
"""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cut_release.py"


def load():
    spec = importlib.util.spec_from_file_location("cut_release", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def approve_all(room, task, sha):
    return 0


def deny_all(room, task, sha):
    return 1


def git(repo, *args):
    out = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "init.defaultBranch=release", *args],
        cwd=repo, check=True, capture_output=True, text=True)
    return out.stdout.strip()


def commit(repo, name, msg):
    (Path(repo) / name).write_text(msg)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "release/v3.x")
    # cut_release.py runs its own `git merge` here; a repo-local identity keeps that working on a
    # machine with no global one (the CI runner), instead of relying on auto-detection.
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@t")
    commit(tmp_path, "base.txt", "base")
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Changed\n\n- something\n\n"
        "## [v3.64.3] - 2026-11-02\n\n- old release\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "index.json").write_text('{"version": "v0.0.0"}\n')
    git(tmp_path, "add", "CHANGELOG.md", "docs/index.json")
    git(tmp_path, "commit", "-q", "-m", "changelog scaffold")
    git(tmp_path, "branch", "main", "release/v3.x")
    git(tmp_path, "checkout", "-q", "-b", "prep-x", "release/v3.x")
    commit(tmp_path, "feat.txt", "feature")
    git(tmp_path, "checkout", "-q", "release/v3.x")
    bare = tmp_path.parent / (tmp_path.name + "-remote.git")
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(tmp_path, "remote", "add", "origin", str(bare))
    git(tmp_path, "push", "-q", "origin", "release/v3.x", "main", "prep-x")
    return tmp_path


@pytest.fixture
def remote(repo, tmp_path):
    return tmp_path.parent / (tmp_path.name + "-remote.git")


def base_args(repo, tmp_path, version="v3.65.0"):
    notes_dir = tmp_path.parent / (tmp_path.name + "-notes")
    notes_dir.mkdir(exist_ok=True)
    notes = notes_dir / "notes.md"
    notes.write_text("- test release notes\n")
    return [version, "--branch", "prep-x", "--task", "T-cd-cut-release", "--repo", str(repo),
            "--notes-file", str(notes),
            "--release", "release/v3.x", "--main", "main",
            "--remote", "origin"]


class TestPureHelpers:
    def test_bad_version_rejected(self):
        mod = load()
        for bad in ["1.2.3", "v1.2", "v1.2.3.4", "v1.2.x", "", "latest"]:
            with pytest.raises(mod.ReleaseError):
                mod.parse_version(bad)

    def test_good_version_accepted(self):
        assert load().parse_version("v3.65.0") == "v3.65.0"

    def test_no_bypass_flags(self):
        text = SCRIPT.read_text()
        assert "--skip-room-check" not in text
        assert "--room-log" not in text
        assert "--dry-run" not in text
        assert "--no-dry-run" not in text

    def test_single_publish_choke_point(self):
        text = SCRIPT.read_text()
        assert text.count('"push"') == 2, "only the two push steps may push"
        assert '"--force"' not in text and "--force " not in text

    def test_changelog_insert_above_previous_release(self):
        mod = load()
        text = "# Changelog\n\n## [Unreleased]\n\n- wip\n\n## [v3.64.3] - 2026-11-02\n\n- old\n"
        out = mod.insert_changelog_entry(text, "v3.65.0", "2026-11-08", "- new thing\n")
        assert out.index("## [v3.65.0] - 2026-11-08") < out.index("## [v3.64.3]")
        assert "- new thing" in out

    def test_duplicate_unreleased_refused(self):
        mod = load()
        with pytest.raises(mod.ReleaseError):
            mod.assert_single_unreleased("# C\n\n## [Unreleased]\n- a\n\n## [Unreleased]\n- b\n")
        mod.assert_single_unreleased("# C\n\n## [Unreleased]\n\n- a\n")

    def test_unreleased_both_changed_aborts(self):
        mod = load()
        base = "# C\n\n## [Unreleased]\n\n- w\n"
        main = "# C\n\n## [Unreleased]\n\n- w\n- trunk\n"
        release = "# C\n\n## [Unreleased]\n\n- w\n- prep\n"
        with pytest.raises(mod.ReleaseError) as exc:
            mod.resolve_changelog_forward_merge(main, release, base)
        assert "diff" in str(exc.value).lower() or "@@" in str(exc.value)

    def test_unreleased_one_sided_merges(self):
        mod = load()
        base = "# C\n\n## [Unreleased]\n\n- w\n"
        trunk = "# C\n\n## [Unreleased]\n\n- w\n- trunk\n"
        assert "- trunk" in mod.resolve_changelog_forward_merge(trunk, base, base)
        assert "- trunk" in mod.resolve_changelog_forward_merge(base, trunk, base)

    def test_shared_section_three_way(self):
        mod = load()
        base = "# C\n\n## [Unreleased]\n\n- w\n\n## [v3.64.3] - 2026-11-02\n\n- old\n"
        main_only = base.replace("- old", "- old + trunk edit")
        release_only = base.replace("- old", "- old + release fix")
        assert "- old + trunk edit" in mod.resolve_changelog_forward_merge(
            main_only, base, base)
        assert "- old + release fix" in mod.resolve_changelog_forward_merge(
            base, release_only, base)
        with pytest.raises(mod.ReleaseError):
            mod.resolve_changelog_forward_merge(main_only, release_only, base)

    def test_main_only_sections_survive(self):
        mod = load()
        main = ("# C\n\n## [Unreleased]\n\n- w\n\n"
                "## [v3.64.3] - 2026-11-02\n\n- old\n\n"
                "## [rust-9] - 2026-11-01\n\n- trunk\n")
        release = ("# C\n\n## [Unreleased]\n\n- w\n\n"
                   "## [v3.65.0] - 2026-11-08\n\n- new\n\n"
                   "## [v3.64.3] - 2026-11-02\n\n- old\n")
        base = ("# C\n\n## [Unreleased]\n\n- w\n\n"
                "## [v3.64.3] - 2026-11-02\n\n- old\n")
        out = mod.resolve_changelog_forward_merge(main, release, base)
        assert "## [rust-9]" in out and "- trunk" in out
        assert out.count("## [v3.64.3]") == 1
        assert out == mod.resolve_changelog_forward_merge(main, release, base)

    @staticmethod
    def _cl(*names):
        return "# C\n\n" + "".join(f"## [{n}]\n\n- {n}\n\n" for n in names)

    @staticmethod
    def _order(text):
        import re
        return re.findall(r"^## \[([^\]]+)\]", text, re.MULTILINE)

    def _merge(self, main, release, base=()):
        mod = load()
        return mod.resolve_changelog_forward_merge(
            self._cl(*main), self._cl(*release), self._cl(*base))

    def test_changelog_order_real_case_regression(self):
        main = ["Unreleased", "rust-0.9.46", "v3.64.5", "v3.64.4", "rust-0.9.45", "v3.64.3"]
        release = ["Unreleased", "v3.64.6", "v3.64.5", "v3.64.4", "v3.64.3"]
        out = self._merge(main, release, ["Unreleased", "v3.64.5", "v3.64.4", "v3.64.3"])
        assert self._order(out) == ["Unreleased", "rust-0.9.46", "v3.64.6", "v3.64.5",
                                    "v3.64.4", "rust-0.9.45", "v3.64.3"]

    def test_changelog_main_only_middle_sections_stay_put(self):
        main = ["Unreleased", "v2", "rust-a", "rust-b", "v1"]
        out = self._merge(main, ["Unreleased", "v2", "v1"])
        assert self._order(out) == main

    def test_changelog_two_new_release_sections_keep_relative_order(self):
        main = ["Unreleased", "rust-a", "v1"]
        release = ["Unreleased", "v3", "v2", "v1"]
        assert self._order(self._merge(main, release)) == ["Unreleased", "rust-a", "v3", "v2", "v1"]

    def test_changelog_release_only_between_main_only_neighbors(self):
        main = ["Unreleased", "rust-a", "rust-b", "v1"]
        release = ["Unreleased", "rust-a", "vnew", "rust-b", "v1"]
        # rust-a/rust-b exist in the (fake) release too, so vnew sits between them.
        assert self._order(self._merge(main, release)) == [
            "Unreleased", "rust-a", "vnew", "rust-b", "v1"]

    def test_changelog_release_only_falls_back_to_previous_neighbor(self):
        main = ["Unreleased", "v1", "rust-z"]
        release = ["Unreleased", "v1", "v0"]
        assert self._order(self._merge(main, release)) == ["Unreleased", "v1", "v0", "rust-z"]

    def test_changelog_release_only_with_no_neighbors_goes_after_unreleased(self):
        out = self._merge(["Unreleased", "rust-a"], ["Unreleased", "vnew"])
        assert self._order(out) == ["Unreleased", "vnew", "rust-a"]

    def test_changelog_merge_idempotent_and_unreleased_first(self):
        mod = load()
        main = self._cl("rust-a", "Unreleased", "v1")
        release = self._cl("Unreleased", "v2", "v1")
        once = mod.resolve_changelog_forward_merge(main, release, release)
        assert self._order(once)[0] == "Unreleased"
        assert once == mod.resolve_changelog_forward_merge(main, release, release)
        assert mod.resolve_changelog_forward_merge(once, release, release) == once

    def test_ship_command_never_deploys(self):
        mod = load()
        cmd = mod.ship_command("v3.65.0")
        assert "v3.65.0" in cmd
        for banned in ["--force", "deploy"]:
            assert banned not in cmd


class TestCliGuards:
    def test_dry_run_default_changes_nothing(self, repo, tmp_path):
        mod = load()
        before = git(repo, "rev-parse", "HEAD")
        rc = mod.cli(base_args(repo, tmp_path), check_go=approve_all)
        assert rc == 0
        assert git(repo, "rev-parse", "HEAD") == before
        assert git(repo, "tag", "--list") == ""

    def test_dirty_worktree_refused(self, repo, tmp_path):
        mod = load()
        (repo / "dirty.txt").write_text("x")
        rc = mod.cli(base_args(repo, tmp_path), check_go=approve_all)
        assert rc != 0

    def test_wrong_branch_refused(self, repo, tmp_path):
        mod = load()
        git(repo, "checkout", "-q", "main")
        rc = mod.cli(base_args(repo, tmp_path), check_go=approve_all)
        assert rc != 0

    def test_prep_gate_denied_refused(self, repo, tmp_path):
        mod = load()
        rc = mod.cli(base_args(repo, tmp_path), check_go=deny_all)
        assert rc != 0

    def test_check_go_called_with_room_task_sha(self, repo, tmp_path):
        mod = load()
        seen = []

        def stub(room, task, sha):
            seen.append((room, task, sha))
            return 0
        rc = mod.cli(base_args(repo, tmp_path), check_go=stub)
        assert rc == 0
        assert seen, "check-go must be invoked"
        rooms, tasks, shas = zip(*seen)
        assert set(rooms) == {"zenithgrid"}
        assert all(len(s) == 40 for s in shas)


class TestPublishFlow:
    def test_resume_dry_run_default_publishes_nothing(self, repo, remote, tmp_path):
        mod = load()
        prep = git(repo, "rev-parse", "prep-x")
        calls = []

        def stub(room, task, sha):
            calls.append(sha)
            return 0 if sha == prep else 1
        # Build only: prep gate passes, final gate refuses.
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=stub)
        assert rc != 0
        assert git(repo, "tag", "--list") == ""
        # Resume in default dry-run with full approval: still publishes nothing.
        release_head = git(repo, "rev-parse", "release/v3.x")
        main_head = git(repo, "rev-parse", "main")
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume"], check_go=approve_all)
        assert rc == 0
        assert git(repo, "tag", "--list") == ""
        assert "v3.65.0" not in git(repo, "ls-remote", "origin", "refs/tags/v3.65.0")
        assert release_head != main_head

    def test_staged_prepare_review_publish_via_resume(self, repo, remote, tmp_path):
        mod = load()
        prep = git(repo, "rev-parse", "prep-x")

        def stub(room, task, sha):
            return 0 if sha == prep else 1
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=stub)
        assert rc != 0
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume", "--execute"],
                     check_go=approve_all)
        assert rc == 0
        assert git(repo, "tag", "--list") == "v3.65.0"
        git(repo, "merge-base", "--is-ancestor", "v3.65.0", "origin/main")

    def test_execute_full_run_pushes_all(self, repo, remote, tmp_path):
        mod = load()
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=approve_all)
        assert rc == 0
        assert git(repo, "tag", "--list") == "v3.65.0"
        changelog = (repo / "CHANGELOG.md").read_text()
        assert "## [v3.65.0]" in changelog
        git(repo, "merge-base", "--is-ancestor", "v3.65.0", "origin/main")

    def test_remote_tip_moved_refuses_push(self, repo, remote, tmp_path):
        mod = load()
        recorded = git(repo, "rev-parse", "origin/release/v3.x")
        clone = tmp_path.parent / (tmp_path.name + "-sneak")
        git(tmp_path, "clone", "-q", str(remote), str(clone))
        git(clone, "checkout", "-q", "release/v3.x")
        commit(clone, "sneak.txt", "sneak")
        git(clone, "push", "-q", "origin", "release/v3.x")
        with pytest.raises(mod.ReleaseError):
            mod._push_release(
                type("A", (), {"remote": "origin", "release": "release/v3.x"})(),
                repo, recorded)
        assert "v3.65.0" not in git(repo, "ls-remote", "origin", "refs/tags/v3.65.0")

    def test_unreleased_conflict_aborts_without_publish(self, repo, remote, tmp_path):
        mod = load()
        git(repo, "checkout", "-q", "main")
        changelog = repo / "CHANGELOG.md"
        changelog.write_text(changelog.read_text().replace(
            "- something\n", "- something\n- trunk wip\n"))
        git(repo, "add", "CHANGELOG.md")
        git(repo, "commit", "-q", "-m", "trunk wip")
        git(repo, "checkout", "-q", "prep-x")
        changelog.write_text(changelog.read_text().replace(
            "- something\n", "- something\n- prep wip\n"))
        git(repo, "add", "CHANGELOG.md")
        git(repo, "commit", "-q", "-m", "prep wip")
        git(repo, "checkout", "-q", "release/v3.x")
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=approve_all)
        assert rc != 0
        assert git(repo, "tag", "--list") == ""
        assert "v3.65.0" not in git(repo, "ls-remote", "origin", "refs/tags/v3.65.0")


class TestFailClosedGuards:
    """Regression tests for the T-cd-cut-release review findings (#11485, #11497, #11499)."""

    def test_duplicate_heading_refuses_instead_of_losing_a_body(self):
        mod = load()
        dup = "# Changelog\n\n## [Unreleased]\n\n- a\n\n## [v1.0.1]\n\n- first\n\n## [v1.0.1]\n\n- second\n"
        with pytest.raises(mod.ReleaseError, match="duplicate"):
            mod.resolve_changelog_forward_merge(dup, dup, dup)

    def test_release_only_unreleased_entry_survives_forward_merge(self):
        mod = load()
        base = "# Changelog\n\n## [Unreleased]\n\n## [v1.0.0]\n\n- old\n"
        release = "# Changelog\n\n## [Unreleased]\n\n- release-only fix\n\n## [v1.0.0]\n\n- old\n"
        main = base
        out = mod.resolve_changelog_forward_merge(main, release, base)
        assert "- release-only fix" in out
        assert out.count("## [Unreleased]") == 1

    def test_missing_room_sh_fails_closed(self, tmp_path, monkeypatch):
        mod = load()
        monkeypatch.setenv("HOME", str(tmp_path))
        with pytest.raises(mod.ReleaseError, match="room.sh not found"):
            mod.run_check_go("zenithgrid", "T-x", "a" * 40)

    def test_task_is_required(self, repo, tmp_path):
        mod = load()
        args = base_args(repo, tmp_path)
        args = [a for i, a in enumerate(args) if a != "--task" and (i == 0 or args[i - 1] != "--task")]
        with pytest.raises(SystemExit):
            mod.cli(args, check_go=approve_all)

    def test_resume_refuses_a_head_that_is_not_the_reviewed_build(self, repo, remote, tmp_path):
        mod = load()
        # HEAD on release/v3.x is not a "release vX: changelog + version bump" commit.
        git(repo, "checkout", "-q", "release/v3.x")
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume"], check_go=approve_all)
        assert rc != 0
        assert git(repo, "tag", "--list") == ""

    def test_resume_refuses_version_already_tagged_at_another_commit(self, repo, remote, tmp_path):
        mod = load()
        prep = git(repo, "rev-parse", "prep-x")
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"],
                     check_go=lambda room, task, sha: 0 if sha == prep else 1)
        assert rc != 0
        git(repo, "tag", "v3.65.0", "main")  # a different commit already carries the tag
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume"], check_go=approve_all)
        assert rc != 0

    def test_resume_refuses_divergent_main_version(self, repo, remote, tmp_path):
        mod = load()
        prep = git(repo, "rev-parse", "prep-x")
        mod.cli(base_args(repo, tmp_path) + ["--execute"],
                check_go=lambda room, task, sha: 0 if sha == prep else 1)
        # Main is forward-merged but then carries a different version: must refuse.
        git(repo, "checkout", "-q", "main")
        index = next(p for p in ("docs/architecture/index.json", "docs/index.json") if (repo / p).exists())
        (repo / index).write_text('{"version": "v9.9.9"}\n', encoding="utf-8")
        git(repo, "commit", "-q", "-am", "diverge main version")
        git(repo, "checkout", "-q", "release/v3.x")
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume"], check_go=approve_all)
        assert rc != 0
        assert git(repo, "tag", "--list") == ""


class TestRemoteSync:
    """Local release/main must agree with the remote before any guard reads them."""

    def _advance_remote(self, remote, tmp_path, branches=("release/v3.x", "main")):
        clone = tmp_path.parent / (tmp_path.name + "-clone")
        git(tmp_path, "clone", "-q", str(remote), str(clone))
        git(clone, "config", "user.name", "t")
        git(clone, "config", "user.email", "t@t")
        for b in branches:
            git(clone, "checkout", "-q", "-B", b, f"origin/{b}")
            commit(clone, f"up-{b.replace('/', '-')}.txt", f"remote {b}")
            git(clone, "push", "-q", "origin", b)

    def test_behind_fast_forwarded_in_execute_mode(self, repo, remote, tmp_path, capsys):
        mod = load()
        self._advance_remote(remote, tmp_path)
        old_main = git(repo, "rev-parse", "main")
        # Fails later (room gate denied); the sync step runs first and is what we check.
        mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=deny_all)
        assert git(repo, "rev-parse", "release/v3.x") == git(repo, "rev-parse", "origin/release/v3.x")
        assert git(repo, "rev-parse", "main") == git(repo, "rev-parse", "origin/main") != old_main
        assert "fast-forwarded" in capsys.readouterr().out

    def test_behind_main_checked_out_in_another_worktree_gets_an_actionable_error(
            self, repo, remote, tmp_path, capsys):
        mod = load()
        self._advance_remote(remote, tmp_path)
        elsewhere = tmp_path.parent / (tmp_path.name + "-main-wt")
        git(repo, "worktree", "add", "-q", str(elsewhere), "main")
        rc = mod.cli(base_args(repo, tmp_path) + ["--execute"], check_go=deny_all)
        message = capsys.readouterr().err
        assert rc != 0
        assert "main is checked out at" in message and elsewhere.name in message
        assert "merge --ff-only origin/main" in message

    def test_behind_only_reported_in_dry_run(self, repo, remote, tmp_path, capsys):
        mod = load()
        self._advance_remote(remote, tmp_path)
        before = (git(repo, "rev-parse", "release/v3.x"), git(repo, "rev-parse", "main"))
        mod.cli(base_args(repo, tmp_path), check_go=approve_all)
        assert (git(repo, "rev-parse", "release/v3.x"), git(repo, "rev-parse", "main")) == before
        out = capsys.readouterr().out
        assert "dry-run: would fast-forward release/v3.x 1 commits" in out
        assert "dry-run: would fast-forward main 1 commits" in out

    def test_equal_is_noop(self, repo, tmp_path, capsys):
        mod = load()
        assert mod.cli(base_args(repo, tmp_path), check_go=approve_all) == 0
        assert "fast-forward" not in capsys.readouterr().out

    def test_ahead_main_refused_and_untouched(self, repo, tmp_path, capsys):
        mod = load()
        git(repo, "checkout", "-q", "main")
        commit(repo, "local-only.txt", "local only")
        git(repo, "checkout", "-q", "release/v3.x")
        before = git(repo, "rev-parse", "main")
        rc = mod.cli(base_args(repo, tmp_path), check_go=approve_all)
        err = capsys.readouterr().err
        assert rc != 0
        assert "local only" in err and "--resume" in err and "backup/main" in err
        assert git(repo, "rev-parse", "main") == before

    def test_diverged_refused_and_untouched(self, repo, remote, tmp_path, capsys):
        mod = load()
        self._advance_remote(remote, tmp_path, branches=("release/v3.x",))
        commit(repo, "local-only.txt", "local only")
        before = git(repo, "rev-parse", "HEAD")
        for extra in ([], ["--execute"], ["--resume"]):
            rc = mod.cli(base_args(repo, tmp_path) + extra, check_go=approve_all)
            assert rc != 0
        assert "diverged" in capsys.readouterr().err
        assert git(repo, "rev-parse", "HEAD") == before

    def test_resume_tolerates_ahead_local_build(self, repo, tmp_path, capsys):
        mod = load()
        commit(repo, "local-only.txt", "local build")
        rc = mod.cli(base_args(repo, tmp_path) + ["--resume"], check_go=approve_all)
        # Passes the sync step; refused later because HEAD is not a release build.
        err = capsys.readouterr().err
        assert rc != 0
        assert "not the reviewed build" in err
