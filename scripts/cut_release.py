#!/usr/bin/env python3
"""Guarded mechanical release cutter (T-cd-cut-release).

Automates the orchestrator's hand-run release steps WITH guards. Dry-run is
the default for EVERY mode: nothing is tagged or pushed unless --execute is
passed, enforced in the single publish() choke point. NEVER deploys, never
force-pushes, refuses on any ambiguity.

Room gates go through the authoritative 'room.sh check-go' (handles
withdrawals and NO-GOs); supplied message text can never satisfy them.
"""
import argparse
import difflib
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

VERSION_RE = re.compile(r"^v\d+\.\d+\.\d+$")
INDEX_CANDIDATES = ("docs/architecture/index.json", "docs/index.json")


class ReleaseError(Exception):
    """Any guard refusal or step failure."""


def parse_version(raw: str) -> str:
    if not VERSION_RE.match(raw or ""):
        raise ReleaseError(f"version must look like vX.Y.Z, got {raw!r}")
    return raw


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


def _git_ok(repo: Path, *args: str) -> str:
    r = _git(repo, *args)
    if r.returncode != 0:
        raise ReleaseError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


def run_check_go(room: str, task: str, sha: str) -> int:
    """Authoritative room gate: exit 0 only on GO (non-author) + GATEPASS."""
    room_sh = Path.home() / ".claude" / "skills" / "agent-bridge" / "room.sh"
    if not room_sh.exists():
        raise ReleaseError(f"room.sh not found at {room_sh}; cannot verify the room gate")
    r = subprocess.run([str(room_sh), "check-go", room, task, sha],
                       capture_output=True, text=True)
    return r.returncode


def require_check_go(runner, room: str, task: str, sha: str, what: str) -> None:
    if runner(room, task, sha) != 0:
        raise ReleaseError(
            f"room check-go failed for {what} {sha} "
            f"(need reviewer GO + GATEPASS; see room {room} task {task})")


def assert_single_unreleased(text: str) -> None:
    """Refuse when CHANGELOG.md does not have exactly one Unreleased header."""
    found = len(re.findall(r"^## \[Unreleased\]", text, re.MULTILINE))
    if found != 1:
        raise ReleaseError(
            f"CHANGELOG.md has {found} '## [Unreleased]' headers, need exactly 1")


def insert_changelog_entry(text: str, version: str, day: str, notes: str) -> str:
    """Insert '## [version] - day' + notes above the previous release."""
    if re.search(rf"^## \[{re.escape(version)}\]", text, re.MULTILINE):
        raise ReleaseError(f"CHANGELOG already has {version}")
    prev = re.search(r"^## \[v\d+\.\d+\.\d+\]", text, re.MULTILINE)
    if not prev:
        raise ReleaseError("CHANGELOG has no previous release heading to insert above")
    entry = f"## [{version}] - {day}\n\n{notes.rstrip()}\n\n"
    return text[: prev.start()] + entry + text[prev.start():]


def bump_architecture_index(text: str, version: str, day: str) -> str:
    """Bump the version (and updated date when present) in index.json text."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"index.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or "version" not in data:
        raise ReleaseError("index.json has no version key")
    data["version"] = version
    if "updated" in data:
        data["updated"] = day
    return json.dumps(data, indent=2) + "\n"


def _split_sections(text: str):
    heading = re.compile(r"^## \[(?P<name>[^\]]+)\]", re.MULTILINE)
    parts = heading.split(text)
    header, rest = parts[0], parts[1:]
    sections: dict = {}
    order: list = []
    for i in range(0, len(rest), 2):
        name, body = rest[i], rest[i + 1] if i + 1 < len(rest) else ""
        if name in sections:
            # A dict would silently keep only the LAST body: fail closed.
            raise ReleaseError(f"CHANGELOG has a duplicate [{name}] heading; refusing to merge")
        order.append(name)
        # Normalized: trailing blank lines depend on what follows the
        # section, not on its content; compare normalized forms.
        sections[name] = f"## [{name}]{body}".rstrip() + "\n"
    return header, sections, order


def _pick_side(name: str, main: str, release: str, base: str,
               keep_release: frozenset) -> str:
    """Three-way pick for one section body. Raises ReleaseError on true conflict."""
    if name in keep_release:
        return release
    if main == release:
        return release
    if base == release:
        return main
    if base == main:
        return release
    diff = "".join(difflib.unified_diff(
        main.splitlines(keepends=True), release.splitlines(keepends=True),
        fromfile=f"main:[{name}]", tofile=f"release:[{name}]"))
    raise ReleaseError(
        f"CHANGELOG section [{name}] changed on both sides; aborting:\n{diff}")


def _merged_section_order(main_order: list, release_order: list) -> list:
    """Main's section order is the backbone; Unreleased is always first.

    Release-only sections are inserted, in release order, immediately above
    the next release section already placed, else immediately below the
    previous one, else right after Unreleased.
    """
    merged = ["Unreleased"] + [n for n in main_order if n != "Unreleased"]
    if "Unreleased" not in main_order and "Unreleased" not in release_order:
        merged.pop(0)
    in_main = set(main_order)
    for i, name in enumerate(release_order):
        if name in in_main or name == "Unreleased":
            continue
        after = next((n for n in release_order[i + 1:] if n in merged), None)
        before = next((n for n in reversed(release_order[:i]) if n in merged), None)
        if after is not None:
            merged.insert(merged.index(after), name)
        elif before is not None:
            merged.insert(merged.index(before) + 1, name)
        else:
            merged.insert(1 if "Unreleased" in merged else 0, name)
    return merged


def resolve_changelog_forward_merge(
    main_text: str,
    release_text: str,
    base_text: str = "",
    keep_release: frozenset = frozenset(),
) -> str:
    """Deterministically merge the release CHANGELOG into main's, by name.

    Unreleased and version sections alike resolve three-way against
    base_text: one-sided changes merge, identical sections appear once,
    names in keep_release take the release text — and a section changed on
    BOTH sides aborts instead of picking a side. Pure; repeated runs agree.
    """
    header, main_sections, main_order = _split_sections(main_text)
    _rheader, release_sections, release_order = _split_sections(release_text)
    if not header.strip():
        header = _rheader
    _, base_sections, _ = _split_sections(base_text)
    out = [header.rstrip() + "\n"]
    for name in _merged_section_order(main_order, release_order):
        out.append(_pick_side(
            name,
            main_sections.get(name, ""),
            release_sections.get(name, ""),
            base_sections.get(name, ""),
            keep_release).rstrip() + "\n")
    return "\n".join(out)


def check_versions_agree(changelog_text: str, index_text: str, expected: str) -> None:
    """Same semantics as check_version_consistency.py --expected, minus cwd coupling."""
    match = re.search(r"^## \[(v\d+\.\d+\.\d+)\]", changelog_text, re.MULTILINE)
    if not match:
        raise ReleaseError("CHANGELOG has no version heading")
    try:
        index_version = json.loads(index_text)["version"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise ReleaseError(f"index.json unreadable: {exc}") from exc
    versions = {"CHANGELOG.md": match.group(1),
                "docs/architecture/index.json": index_version,
                "--expected": expected}
    if len(set(versions.values())) != 1:
        raise ReleaseError(f"version mismatch: {versions}")


def publish(execute: bool, steps) -> None:
    """THE single choke point: every tag/push runs through here.

    steps is a list of ("description", callable). With execute=False the
    callables never run. There is no other publish path in this module.
    """
    for description, _fn in steps:
        if not execute:
            print(f"dry-run: would {description}")
            continue
        _fn()


def ship_command(version: str) -> str:
    """Print, never run: the human ship step after push (no auto flags)."""
    return f"ship: verify health, then run ship-lightsail.sh for {version} (manual)"


def cli(argv=None, repo: Path | None = None, check_go=run_check_go) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("--branch", required=True, help="prep branch to merge --no-ff")
    parser.add_argument("--notes-file", default=None)
    parser.add_argument("--room", default="zenithgrid")
    parser.add_argument("--task", required=True, help="room task whose GO/GATEPASS gates the release")
    parser.add_argument("--repo", default=None, help="repo root (default: cwd)")
    parser.add_argument("--release", default="release/v3.x")
    parser.add_argument("--main", default="main")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--execute", action="store_true",
                        help="actually tag and push (default is dry-run)")
    parser.add_argument("--resume", action="store_true",
                        help="publish a locally-built release without rebuilding")
    args = parser.parse_args(argv)
    root = Path(repo) if repo else (Path(args.repo) if args.repo else Path.cwd())
    try:
        return _run(args, root, check_go)
    except ReleaseError as exc:
        print(f"cut_release: REFUSED: {exc}", file=sys.stderr)
        return 1


def _remote_relation(root: Path, local: str, remote: str) -> str:
    """equal | behind | ahead | diverged, comparing two refs."""
    if _git_ok(root, "rev-parse", local) == _git_ok(root, "rev-parse", remote):
        return "equal"
    if _git(root, "merge-base", "--is-ancestor", local, remote).returncode == 0:
        return "behind"
    if _git(root, "merge-base", "--is-ancestor", remote, local).returncode == 0:
        return "ahead"
    return "diverged"


def _unpublished_refusal(root: Path, branch: str, remote_ref: str, relation: str) -> ReleaseError:
    listing = _git_ok(root, "log", "--oneline", "-5", f"{remote_ref}..{branch}")
    safe = branch.replace("/", "-")
    return ReleaseError(
        f"local {branch} is {relation} {remote_ref}; unpublished commits:\n{listing}\n"
        "If these are this tool's own unpublished release build, re-run with --resume. "
        f"Otherwise move them aside deliberately: git branch backup/{safe} {branch} "
        f"&& git checkout -B {branch} {remote_ref}")


def _checked_out_at(root: Path, branch: str) -> str | None:
    """Path of the worktree that has `branch` checked out, if any."""
    path = None
    for line in _git_ok(root, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def sync_with_remote(args, root: Path, current: str, execute: bool) -> None:
    """Fetch, then make local release/main agree with the remote (never reset).

    behind -> fast-forward (dry-run only reports); ahead/diverged -> refuse
    (except --resume tolerates ahead, which is its own unpublished build).
    """
    _git_ok(root, "fetch", args.remote, "--tags")
    for branch in (args.release, args.main):
        remote_ref = f"{args.remote}/{branch}"
        relation = _remote_relation(root, branch, remote_ref)
        if relation == "equal":
            continue
        if relation == "diverged" or (relation == "ahead" and not args.resume):
            raise _unpublished_refusal(root, branch, remote_ref, relation)
        if relation == "ahead":
            continue
        count = _git_ok(root, "rev-list", "--count", f"{branch}..{remote_ref}")
        if args.resume:
            # --resume publishes the tool's own local build; a merely-behind branch is left alone here and the
            # resume checks (HEAD subject, tag, version sources) fail naturally if that build is not present.
            continue
        if not execute:
            print(f"dry-run: would fast-forward {branch} {count} commits")
            continue
        if branch == current:
            _git_ok(root, "merge", "--ff-only", remote_ref)
        else:
            elsewhere = _checked_out_at(root, branch)
            if elsewhere:
                raise ReleaseError(
                    f"{branch} is checked out at {elsewhere} and is behind {remote_ref}; fast-forward it there: "
                    f"git -C {elsewhere} merge --ff-only {remote_ref}")
            _git_ok(root, "branch", "-f", branch, remote_ref)
        print(f"fast-forwarded {branch} {count} commits to {remote_ref}")


def _room_gate(args, check_go, sha: str, what: str) -> None:
    require_check_go(check_go, args.room, args.task, sha, what)


def _run(args, root: Path, check_go) -> int:
    version = parse_version(args.version)
    day = date.today().isoformat()

    current = _git_ok(root, "branch", "--show-current")
    if current != args.release:
        raise ReleaseError(f"must run on {args.release}, currently on {current!r}")
    if _git(root, "status", "--porcelain").stdout.strip():
        raise ReleaseError("worktree is dirty")
    sync_with_remote(args, root, current, args.execute)

    if args.resume:
        return _resume(args, root, version, check_go)

    prep_tip = _git_ok(root, "rev-parse", "--verify", f"{args.branch}^{{commit}}")
    _room_gate(args, check_go, prep_tip, "prep tip")

    notes = (Path(args.notes_file).read_text(encoding="utf-8")
             if args.notes_file else "- release\n")
    changelog_path = root / "CHANGELOG.md"
    index_candidates = [root / rel for rel in INDEX_CANDIDATES]
    index_path = next((p for p in index_candidates if p.exists()), None)
    if not changelog_path.exists() or index_path is None:
        raise ReleaseError("CHANGELOG.md or architecture index.json missing")

    lineage = Path(__file__).resolve().parent / "check_release_lineage.py"
    r = subprocess.run([sys.executable, str(lineage), args.branch,
                        "--release", args.release, "--main", args.main,
                        "--repo", str(root)], capture_output=True, text=True)
    if r.returncode != 0:
        raise ReleaseError(f"release lineage check failed for {args.branch}")

    remote_tip_before = _git_ok(root, "rev-parse", f"{args.remote}/{args.release}")

    if not args.execute:
        print(f"dry-run: gated prep tip {prep_tip} (default; pass --execute to publish)")
        print(f"dry-run: would merge --no-ff {args.branch} into {args.release}")
        print(f"dry-run: would write {version} entry to CHANGELOG.md")
        print(f"dry-run: would bump the architecture index to {version}")
        print(f"dry-run: would tag {version} (lightweight)")
        print(f"dry-run: would push {args.release} + tag if remote tip unchanged")
        print(f"dry-run: would forward-merge into {args.main} and push it")
        print(ship_command(version))
        return 0

    _git_ok(root, "merge", "--no-ff", "-m", f"release {version}", args.branch)

    # Transform AFTER the merge: pre-merge text would silently overwrite
    # prep-branch edits to these files. The merge brought them in; read back.
    changelog_text = changelog_path.read_text(encoding="utf-8")
    assert_single_unreleased(changelog_text)
    new_changelog = insert_changelog_entry(changelog_text, version, day, notes)
    new_index = bump_architecture_index(
        index_path.read_text(encoding="utf-8"), version, day)
    changelog_path.write_text(new_changelog, encoding="utf-8")
    index_path.write_text(new_index, encoding="utf-8")
    _git_ok(root, "add", str(changelog_path), str(index_path))
    _git_ok(root, "commit", "-q", "-m", f"release {version}: changelog + version bump")
    release_head = _git_ok(root, "rev-parse", "HEAD")

    check_versions_agree(
        changelog_path.read_text(encoding="utf-8"),
        index_path.read_text(encoding="utf-8"),
        version)

    _git_ok(root, "checkout", "-q", args.main)
    try:
        r = _git(root, "merge", "--no-ff", "-m", f"forward-merge {version}", args.release)
        if r.returncode != 0:
            conflicts = _git(root, "diff", "--name-only", "--diff-filter=U").stdout.split()
            if conflicts != ["CHANGELOG.md"]:
                _git(root, "merge", "--abort")
                raise ReleaseError(f"forward-merge conflicts beyond CHANGELOG: {conflicts}")
            _git_ok(root, "checkout", "--theirs", "--", "CHANGELOG.md")
            merged = _git_ok(root, "show", f"{args.release}:CHANGELOG.md")
            current_main = _git(root, "show", "HEAD:CHANGELOG.md").stdout
            base_sha = _git_ok(root, "merge-base", "HEAD", args.release)
            base_changelog = _git(root, "show", f"{base_sha}:CHANGELOG.md").stdout
            try:
                resolved = resolve_changelog_forward_merge(
                    current_main, merged, base_changelog,
                    keep_release=frozenset({version}))
            except ReleaseError:
                _git(root, "merge", "--abort")
                raise
            changelog_path.write_text(resolved, encoding="utf-8")
            _git_ok(root, "add", "CHANGELOG.md")
            _git_ok(root, "commit", "-q", "--no-edit")
        main_head = _git_ok(root, "rev-parse", "HEAD")
    finally:
        _git_ok(root, "checkout", "-q", args.release)

    # Exact-final-SHA gate BEFORE anything is published: authoritative
    # check-go on both locally-built heads. Nothing is tagged or pushed
    # until both pass.
    _room_gate(args, check_go, release_head, "final release HEAD")
    _room_gate(args, check_go, main_head, "final main HEAD")
    print(f"final gate passed for release {release_head} + main {main_head}")

    _publish(args, root, version, remote_tip_before)
    print(ship_command(version))
    return 0


def _resume(args, root: Path, version: str, check_go) -> int:
    """Publish a previously built (but ungated) release without rebuilding.

    Re-resolves the built heads — release HEAD and main HEAD — verifies the
    forward-merge is in place and nothing is tagged yet, runs the
    authoritative check-go on those stable SHAs, then publishes through the
    same choke point. A rebuild would mint new SHAs and could NOT publish
    reviewed ones.
    """
    release_head = _git_ok(root, "rev-parse", "HEAD")
    subject = _git_ok(root, "log", "-1", "--format=%s", release_head)
    if subject != f"release {version}: changelog + version bump":
        raise ReleaseError(
            f"HEAD is not the reviewed build of {version} (subject: {subject!r}); refusing to tag it")
    tagged = _git(root, "tag", "--points-at", release_head, "--list", version).stdout.strip()
    if _git(root, "tag", "--list", version).stdout.strip() and not tagged:
        raise ReleaseError(f"{version} already exists at another commit; refusing to resume")
    if _git(root, "tag", "--list", version).stdout.strip() and tagged:
        raise ReleaseError(f"{version} is already tagged; nothing to resume")
    index_rel = next((rel for rel in INDEX_CANDIDATES
                      if _git(root, "cat-file", "-e", f"{release_head}:{rel}").returncode == 0), None)
    if index_rel is None:
        raise ReleaseError("release HEAD has no architecture index to verify")
    check_versions_agree(
        _git_ok(root, "show", f"{release_head}:CHANGELOG.md"),
        _git_ok(root, "show", f"{release_head}:{index_rel}"),
        version)
    main_head = _git_ok(root, "rev-parse", "--verify", f"{args.main}^{{commit}}")
    if _git(root, "merge-base", "--is-ancestor", release_head, main_head).returncode != 0:
        raise ReleaseError(
            f"no forward-merge of {release_head} into {args.main}; "
            "run without --resume to build first")
    # The forward-merged main must carry the same version as the release (codex #11519).
    main_index = next((rel for rel in INDEX_CANDIDATES
                       if _git(root, "cat-file", "-e", f"{main_head}:{rel}").returncode == 0), None)
    if main_index is None:
        raise ReleaseError("main HEAD has no architecture index to verify")
    check_versions_agree(
        _git_ok(root, "show", f"{main_head}:CHANGELOG.md"),
        _git_ok(root, "show", f"{main_head}:{main_index}"),
        version)
    _git_ok(root, "fetch", args.remote)
    remote_tip_before = _git_ok(root, "rev-parse", f"{args.remote}/{args.release}")
    _room_gate(args, check_go, release_head, "final release HEAD")
    _room_gate(args, check_go, main_head, "final main HEAD")
    print(f"final gate passed for release {release_head} + main {main_head}")
    _publish(args, root, version, remote_tip_before)
    print(ship_command(version))
    return 0


def _publish(args, root: Path, version: str, remote_tip_before: str) -> None:
    publish(args.execute, [
        (f"tag {version} (lightweight)",
         lambda: _git_ok(root, "tag", version)),
        ("push release + tag if remote tip unchanged",
         lambda: _push_release(args, root, remote_tip_before)),
        ("push main",
         lambda: _git_ok(root, "push", args.remote, args.main)),
    ])


def _push_release(args, root: Path, remote_tip_before: str) -> None:
    """Fetch, then push release + tag only when the remote tip has not moved."""
    _git_ok(root, "fetch", args.remote)
    now_tip = _git_ok(root, "rev-parse", f"{args.remote}/{args.release}")
    if now_tip != remote_tip_before:
        raise ReleaseError("remote tip moved during release; push refused")
    tag = _git_ok(root, "tag", "--list", "--points-at", "HEAD")
    _git_ok(root, "push", args.remote, args.release, *tag.split())


if __name__ == "__main__":
    raise SystemExit(cli())
