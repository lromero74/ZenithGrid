#!/usr/bin/env python3
"""Select (and optionally run) the critical-path tests for a change.

The selection is a code decision, not a judgment call: the modified files come
from git, backend Python is mapped to tests through the live import graph
(static imports plus mock.patch("app....") strings, including parent
packages) and, for the parity golden freshness tests, through the import
closure of each parity gen_*.py generator, and every other path through scripts/test_paths.toml. See
docs/CRITICAL_PATH_TESTING.md.

    python3 scripts/select_tests.py                  # vs origin/main, plus uncommitted work
    python3 scripts/select_tests.py --base v3.57.2   # what changed since a release
    python3 scripts/select_tests.py --files a.py b.ts
    python3 scripts/select_tests.py --run            # run the selection
    python3 scripts/select_tests.py --full --run     # everything, for assurance
                                                      # (--full runs backend/parity with `-n auto`;
                                                      # pass --serial for the timing-safe serial run)
    python3 scripts/select_tests.py --verify         # run the full suite once and report
                                                      # any failure the selection would miss

Exit status: 0 selected (and passed, with --run); 1 a selected suite failed
(or, with --verify, the selection missed a real failure); 2 a changed backend
module has no test reaching it (write one, or pass --allow-uncovered) or a
path matches no rule (extend test_paths.toml).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import re
import subprocess
import sys
import time
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = Path(__file__).resolve().parent / "test_paths.toml"
ALL = "all"
SUITE_DIRS = {"backend": "backend", "frontend": "frontend", "rust": "backend-rs", "parity": "parity"}
_APP_STRING = re.compile(r"^app(?:\.\w+)+$")

# Markers a backend/tests/**/test_*.py file trips when it asserts an invariant
# over the WHOLE tree (or a scanned subset of it) instead of importing the
# modules it depends on — the import graph can never select these on its own,
# because there is no import edge to follow. See tree_walking_test_files().
_TREE_WALK_MARKERS = (
    re.compile(r"\.rglob\("),
    re.compile(r"os\.walk\("),
    re.compile(r"glob\.glob\("),
    re.compile(r"\.iterdir\("),
    re.compile(r"walk_packages"),
    re.compile(r"app\.routes\b|app\.router\.routes\b"),
)


@dataclass
class Plan:
    suites: dict[str, list[str] | str] = field(default_factory=dict)
    uncovered: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)

    def add(self, suite: str, tests: list[str] | str) -> None:
        current = self.suites.get(suite)
        if current == ALL or tests == ALL:
            self.suites[suite] = ALL
            return
        self.suites[suite] = sorted(set(current or ()) | set(tests))


class ImportGraph:
    """Module -> modules it depends on, for backend/app and backend/tests."""

    def __init__(self, backend: Path):
        self.backend = backend
        self.paths: dict[str, Path] = {}
        for base in ("app", "tests"):
            for path in (backend / base).rglob("*.py"):
                self.paths[self.module_for(path)] = path
        self.reverse: dict[str, set[str]] = defaultdict(set)
        self.forward: dict[str, set[str]] = {}
        for module, path in self.paths.items():
            self.forward[module] = self._dependencies(module, path)
            for dependency in self.forward[module]:
                self.reverse[dependency].add(module)

    def module_for(self, path: Path) -> str:
        parts = list(path.relative_to(self.backend).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        return ".".join(parts)

    def _known(self, name: str) -> str | None:
        """The longest existing module prefix of a dotted name."""
        parts = name.split(".")
        while parts:
            candidate = ".".join(parts)
            if candidate in self.paths:
                return candidate
            parts.pop()
        return None

    def _dependencies(self, module: str, path: Path) -> set[str]:
        try:
            tree = ast.parse(path.read_text())
        except (SyntaxError, UnicodeDecodeError):
            return set()
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = package.split(".")[: len(package.split(".")) - node.level + 1]
                    base = ".".join(anchor + ([base] if base else []))
                names.add(base)
                names.update(f"{base}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _APP_STRING.match(node.value):
                names.add(node.value)  # mock.patch("app.x.y.attr") targets
        found = {known for name in names if (known := self._known(name))}
        # Importing a.b.c executes a and a.b too.
        for known in tuple(found):
            parts = known.split(".")
            found.update(".".join(parts[:i]) for i in range(1, len(parts)) if ".".join(parts[:i]) in self.paths)
        found.discard(module)
        return found

    def dependents(self, module: str) -> set[str]:
        seen, stack = set(), [module]
        while stack:
            for dependent in self.reverse.get(stack.pop(), ()):
                if dependent not in seen:
                    seen.add(dependent)
                    stack.append(dependent)
        return seen

    def test_files(self, modules: set[str]) -> list[str]:
        return sorted(
            str(self.paths[m].relative_to(self.backend))
            for m in modules
            if m in self.paths and m.startswith("tests") and self.paths[m].name.startswith("test_")
        )


def _imported_names(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, UnicodeDecodeError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _forward(graph: ImportGraph, module: str) -> set[str]:
    seen, stack = set(), [module]
    while stack:
        for dependency in graph.forward.get(stack.pop(), ()):
            if dependency not in seen:
                seen.add(dependency)
                stack.append(dependency)
    return seen


def script_closures(graph: ImportGraph, paths: dict[str, Path]) -> dict[str, set[str]]:
    """key -> transitive backend/app (and tests) module closure of that script:
    its own imports, imports of sibling scripts it imports (matched by stem),
    and everything those pull in. The one implementation shared by
    GoldenFreshness (parity generators) and ScriptReferences (tooling)."""
    by_stem = {path.stem: key for key, path in paths.items()}
    direct = {key: graph._dependencies("", path) for key, path in paths.items()}
    siblings = {
        key: {by_stem[n] for n in _imported_names(path) if n in by_stem and by_stem[n] != key}
        for key, path in paths.items()
    }
    closures: dict[str, set[str]] = {}
    forward_cache: dict[str, set[str]] = {}
    for key in paths:
        seen, stack, modules = {key}, [key], set()
        while stack:
            current = stack.pop()
            modules |= direct[current]
            stack.extend(sorted(siblings[current] - seen))
            seen |= siblings[current]
        closure = set(modules)
        for module in modules:
            if module not in forward_cache:
                forward_cache[module] = _forward(graph, module)
            closure |= forward_cache[module]
        closures[key] = closure
    return closures


_GENERATOR_REF = re.compile(r"\bgen_\w+\.py\b")


class GoldenFreshness:
    """Parity golden freshness tests, linked to backend/app by code.

    A parity/**/gen_*.py generator imports backend/app modules and a
    `test_*fixture*_current` test runs it through subprocess, so the backend
    import graph never links the two. Here each generator gets the transitive
    backend/app module closure (its own imports, imports of sibling generators
    it uses, and everything those pull in), and each parity test function that
    names a generator file ("gen_x.py" string) is tied to it."""

    def __init__(self, root: Path, graph: ImportGraph | None = None):
        graph = graph or ImportGraph(root / "backend")
        self.parity = root / "parity"
        paths = {f"{p.stem}.py": p for p in sorted(self.parity.rglob("gen_*.py"))}
        self.closures = script_closures(graph, paths)
        self.generators_by_test = self._tests_by_generator()

    def _tests_by_generator(self) -> dict[str, set[str]]:
        """pytest node id (relative to parity/) -> generator files it runs."""
        out: dict[str, set[str]] = {}
        for path in sorted(self.parity.rglob("test_*.py")):
            try:
                tree = ast.parse(path.read_text())
            except (SyntaxError, UnicodeDecodeError):
                continue
            rel = path.relative_to(self.parity).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                    refs = {m for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)
                            for m in _GENERATOR_REF.findall(c.value)}
                    if refs:
                        out[f"{rel}::{node.name}"] = refs
        return out

    def tests_for(self, module: str) -> list[str]:
        """Freshness tests whose generator's closure contains `module`."""
        return sorted(
            node_id for node_id, generators in self.generators_by_test.items()
            if any(module in self.closures.get(g, ()) for g in generators)
        )


class ScriptReferences:
    """Tests that load a tooling script by path, linked to backend/app by code.

    A test that execs scripts/x.py (spec_from_file_location, subprocess, reading
    its text) has no import edge to the backend/app modules the script imports,
    so renaming one breaks the script and its test unseen. Each python file
    under scripts/, deployment/ and parity/ (not tests, conftests or gen_*
    generators, which GoldenFreshness owns) gets its transitive backend/app
    closure; every backend/parity test file with a string constant naming that
    file is tied to it."""

    TOOL_DIRS = ("scripts", "deployment", "parity")

    def __init__(self, root: Path, graph: ImportGraph | None = None):
        graph = graph or ImportGraph(root / "backend")
        paths: dict[str, Path] = {}
        for tool_dir in self.TOOL_DIRS:
            for path in sorted((root / tool_dir).rglob("*.py")):
                if path.name.startswith(("test_", "gen_")) or path.name == "conftest.py":
                    continue
                paths[path.relative_to(root).as_posix()] = path
        self.all_scripts = paths
        self.closures = {k: v for k, v in script_closures(graph, paths).items() if v}
        self.references = self._references(root, set(self.closures))

    @staticmethod
    def _references(root: Path, scripts: set[str]) -> dict[str, set[tuple[str, str]]]:
        """script -> {(suite, test path relative to that suite's dir)}."""
        patterns = {s: re.compile(rf"(?<![\w-]){re.escape(Path(s).name)}(?!\w)") for s in scripts}
        out: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for suite in ("backend", "parity"):
            base = root / suite
            tests = (base / "tests") if suite == "backend" else base
            for path in sorted(tests.rglob("test_*.py")) if tests.is_dir() else ():
                try:
                    text = path.read_text()
                    # Cheap pre-filter: only AST-parse files naming some script at all.
                    named = [sc for sc in patterns if Path(sc).name in text]
                    if not named:
                        continue
                    tree = ast.parse(text)
                except (SyntaxError, UnicodeDecodeError):
                    continue
                strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
                for script in named:
                    if any(patterns[script].search(v) for v in strings):
                        out[script].add((suite, path.relative_to(base).as_posix()))
        return out

    def tests_for(self, module: str) -> list[tuple[str, str]]:
        """(suite, test path) pairs for scripts whose closure contains `module`."""
        return sorted({
            ref for script, closure in self.closures.items() if module in closure
            for ref in self.references.get(script, ())
        })


def _load_toml(path: Path = RULES_PATH) -> dict:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _load_rules(path: Path = RULES_PATH) -> list[dict]:
    return _load_toml(path)["rule"]


def _load_aggregates(path: Path = RULES_PATH) -> list[dict]:
    return _load_toml(path).get("aggregate", [])


def tree_walking_test_files(backend: Path) -> set[str]:
    """backend/tests/**/test_*.py files tripping a _TREE_WALK_MARKERS marker,
    as paths relative to `backend` (e.g. "tests/test_file_sizes.py") — the
    same format [[aggregate]].tests and [exempt] keys use. Used by the
    discovery guard (backend/tests/test_select_tests.py) to make sure every
    such file is either declared under an [[aggregate]] or listed in
    [exempt] with a reason."""
    hits = set()
    for path in sorted((backend / "tests").rglob("test_*.py")):
        text = path.read_text(errors="ignore")
        is_scripts_spec = "spec_from_file_location" in text and '"scripts"' in text
        if is_scripts_spec or any(marker.search(text) for marker in _TREE_WALK_MARKERS):
            hits.add(str(path.relative_to(backend)))
    return hits


def _referencing_tests(root: Path, changed: str) -> list[str]:
    backend = root / "backend"
    needle = Path(changed).name
    stem = Path(changed).stem
    hits = []
    for path in (backend / "tests").rglob("test_*.py"):
        text = path.read_text(errors="ignore")
        if needle in text or (stem and re.search(rf"\b{re.escape(stem)}\b", text)):
            hits.append(str(path.relative_to(backend)))
    return sorted(hits)


def plan_for(changed: list[str], *, root: Path = REPO_ROOT, rules: list[dict] | None = None,
             aggregates: list[dict] | None = None) -> Plan:
    plan = Plan()
    rules = rules if rules is not None else _load_rules()
    aggregates = aggregates if aggregates is not None else _load_aggregates()
    graph: ImportGraph | None = None
    goldens: GoldenFreshness | None = None
    scripts: ScriptReferences | None = None
    for path in sorted(set(changed)):
        for aggregate in aggregates:
            if any(fnmatch.fnmatchcase(path, glob) for glob in aggregate["globs"]):
                plan.add(aggregate.get("suite", "backend"), list(aggregate["tests"]))
        is_backend_python = path.endswith(".py") and path.startswith(("backend/app/", "backend/tests/"))
        if is_backend_python and path != "backend/tests/conftest.py":
            graph = graph or ImportGraph(root / "backend")
            file = root / path
            if not file.exists():
                plan.add("backend", ALL)  # a deleted module: anything may have used it
                continue
            module = graph.module_for(file)
            tests = graph.test_files(graph.dependents(module) | {module})
            golden_tests: list[str] = []
            if path.startswith("backend/app/"):
                if (root / "parity").is_dir():
                    goldens = goldens or GoldenFreshness(root, graph)
                    golden_tests = goldens.tests_for(module)
                scripts = scripts or ScriptReferences(root, graph)
                for suite, test in scripts.tests_for(module):
                    if suite == "backend":
                        tests = sorted(set(tests) | {test})
                    else:
                        golden_tests = sorted(set(golden_tests) | {test})
            if tests:
                plan.add("backend", tests)
            if golden_tests:
                plan.add("parity", golden_tests)
            if not tests and not golden_tests and path.startswith("backend/app/"):
                plan.uncovered.append(path)
            continue
        rule = next((r for r in rules if any(fnmatch.fnmatchcase(path, g) for g in r["globs"])), None)
        if rule is None:
            plan.unmapped.append(path)
            continue
        for suite, target in rule["suites"].items():
            if target == "related":
                plan.add(suite, [path.removeprefix(f"{SUITE_DIRS[suite]}/")])
            elif target == "referencing":
                tests = _referencing_tests(root, path)
                if tests:
                    plan.add(suite, tests)
                else:
                    plan.uncovered.append(path)
            else:
                plan.add(suite, target)
    return plan


def full_plan() -> Plan:
    return Plan(suites={suite: ALL for suite in SUITE_DIRS})


def commands(plan: Plan, only: str | None = None, *, parallel: bool = False,
             workers: str = "auto") -> list[tuple[str, list[str]]]:
    """(suite, argv) pairs; each argv runs from REPO_ROOT / SUITE_DIRS[suite].
    `only` narrows to one suite (CI runs each suite as its own step).
    `parallel` adds `-n <workers>` (pytest-xdist) to the backend and parity
    pytest argv; every other suite ignores it. Serial stays the default: the
    timing-sensitive tests (TTL sleeps, budget-bound stalls) are only safe in
    parallel because each worker is an isolated process — the per-module
    SQLite file DB lives under tmp_path_factory (a per-worker directory, so
    no file is shared across workers), the market-stream redis fixture uses
    a unique unix socket per test, and the per-test network guard installs
    itself per worker — but a shared TEST_DATABASE_URL PostgreSQL DB is NOT
    worker-safe (per-test create_all/drop_all on one database), so main()
    falls back to serial there. Callers selecting a hand-picked subset should
    pass parallel=False (the default) unless they have checked the subset."""
    out = []
    for suite in SUITE_DIRS:
        target = plan.suites.get(suite)
        if target is None or (only and suite != only):
            continue
        if suite == "backend":
            out.append((suite, ["./venv/bin/python3", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                *([] if target == ALL else target)]
                        + (["-n", workers] if parallel else [])))
        elif suite == "frontend":
            # The mandated `npx tsc --noEmit` gate (AGENTS.md/CLAUDE.md "Lint
            # everything") runs before vitest on every frontend selection, so
            # CI and local gates typecheck; keep both tuples under one suite
            # name so --only frontend still runs the whole gate.
            out.append((suite, ["npx", "tsc", "--noEmit"]))
            out.append((suite, ["npx", "vitest", "run"] if target == ALL
                        else ["npx", "vitest", "related", "--run", *target]))
        elif suite == "rust":
            # Mirror ship-rust.sh's gates (fmt, clippy, test) so a tree that
            # would abort the Rust ship fails here first.  rust-0.9.88
            # shipped with 6 rustfmt diffs because this suite ran only
            # `cargo test`, and ship-rust then refused at `cargo fmt --check`.
            out.append((suite, ["cargo", "fmt", "--check"]))
            out.append((suite, ["cargo", "clippy", "--all-targets", "--", "-D", "warnings"]))
            out.append((suite, ["cargo", "test", "--quiet", "--no-fail-fast"]))
        elif suite == "parity":
            out.append((suite, ["../backend/venv/bin/python3", "-m", "pytest", "-q",
                                *([] if target == ALL else target)]
                        + (["-n", workers] if parallel else [])))
    return out


def _parse_failed_files(output: str) -> set[str]:
    """Test files with a failure, from pytest's `-rf` short summary lines
    ("FAILED tests/test_a.py::test_x - AssertionError: ..."). Order/reason
    text after the node id is ignored."""
    failed = set()
    for line in output.splitlines():
        if line.startswith("FAILED "):
            node_id = line[len("FAILED "):].split(" ", 1)[0]
            failed.add(node_id.split("::", 1)[0])
    return failed


def missed_tests(plan: Plan, failing_files: set[str]) -> list[str]:
    """Failing backend test files that `plan`'s selection would not have run.
    Empty when the selection is the full suite (nothing can be missed)."""
    target = plan.suites.get("backend")
    if target == ALL:
        return []
    selected = set(target or ())
    return sorted(failing_files - selected)


def _run_full_backend_and_get_failures(root: Path = REPO_ROOT) -> set[str]:
    """Run the whole backend suite once and return the set of test files
    (relative to backend/) that had at least one failure."""
    result = subprocess.run(
        ["./venv/bin/python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf"],
        cwd=root / "backend", capture_output=True, text=True,
    )
    print(result.stdout[-4000:])
    return _parse_failed_files(result.stdout)


def find_purpose_md(changed: list[str], *, root: Path = REPO_ROOT) -> list[str]:
    """PURPOSE.md paths that must fail the gate closed: any changed file
    named PURPOSE.md (any directory), plus any PURPOSE.md tracked in HEAD.

    The coder contract says PURPOSE.md is never committed; the selector runs
    in every gate, so a branch carrying it can never get a GATEPASS."""
    hits = {p for p in changed if Path(p).name.lower() == "purpose.md"}
    try:
        result = subprocess.run(
            ["git", "ls-files"], cwd=root, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        hits.update(
            p for p in result.stdout.splitlines() if Path(p).name.lower() == "purpose.md"
        )
    return sorted(hits)


def changed_files(base: str, root: Path = REPO_ROOT) -> list[str]:
    def git(*args: str) -> list[str]:
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True)
        return [line for line in result.stdout.splitlines() if line]

    # Untracked symlinks are worktree plumbing (a linked venv or node_modules),
    # never part of a change.
    untracked = [p for p in git("ls-files", "--others", "--exclude-standard") if not (root / p).is_symlink()]
    return sorted(set(
        git("diff", "--name-only", f"{base}...HEAD")
        + git("diff", "--name-only", "HEAD")
        + untracked
    ))


def _report_timing(suite: str, returncode: int, seconds: float) -> None:
    """One result line per suite, also appended to the Actions job summary when running there,
    so a suite that turns into a bottleneck shows up run over run."""
    line = f"{suite}: {'ok' if returncode == 0 else f'FAILED (exit {returncode})'} in {seconds / 60:.1f} min"
    print(f"== {line}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(f"- {line}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="origin/main", help="git ref the change is measured from")
    parser.add_argument("--files", nargs="+", help="changed files (instead of asking git)")
    parser.add_argument("--full", action="store_true", help="every suite, for assurance")
    parser.add_argument("--run", action="store_true", help="run the selected suites")
    parser.add_argument("--only", choices=list(SUITE_DIRS), help="with --run, run just this suite "
                        "(CI gives each suite its own step for per-suite status and timing)")
    parser.add_argument("--parallel", action="store_true",
                        help="run backend/parity pytest with '-n <workers>' (pytest-xdist); "
                             "implied by --full unless --serial is passed")
    parser.add_argument("--serial", action="store_true",
                        help="force serial pytest even with --full (safe default for "
                             "timing-sensitive runs)")
    parser.add_argument("--workers", default="auto",
                        help="xdist worker count for --parallel (default: auto)")
    parser.add_argument("--allow-uncovered", action="store_true", help="do not fail on untested changes")
    parser.add_argument("--verify", action="store_true",
                        help="run the full backend suite once and report any failure the "
                             "selection for this change would have missed (exit 1 if any)")
    args = parser.parse_args(argv)

    if args.full:
        plan = full_plan()
        changed: list[str] = args.files or []
    else:
        files = args.files if args.files else changed_files(args.base)
        print(f"{len(files)} changed file(s)")
        changed = files
        plan = plan_for(files)
    violations = find_purpose_md(changed)
    if violations:
        print("REFUSED: PURPOSE.md must never be committed in any branch:")
        for path in violations:
            print(f"  {path}")
        print("Remove it from the change (git reset HEAD <path>) and make sure it is untracked.")
        return 1
    if args.verify:
        failing = _run_full_backend_and_get_failures()
        missed = missed_tests(plan, failing)
        for path in missed:
            print(f"MISSED: {path}")
        if not missed:
            print("verify: full suite failures (if any) were all within the selection")
        return 1 if missed else 0
    for suite, target in plan.suites.items():
        if target == ALL:
            shown = "ALL"
        else:
            shown = f"{len(target)}: " + " ".join(target[:12]) + (" ..." if len(target) > 12 else "")
        print(f"  {suite}: {shown}")
    if not plan.suites:
        print("  no tests needed")
    for path in plan.uncovered:
        print(f"UNCOVERED (no test reaches it): {path}")
    for path in plan.unmapped:
        print(f"UNMAPPED (add a rule to scripts/test_paths.toml): {path}")
    if plan.unmapped or (plan.uncovered and not args.allow_uncovered):
        return 2
    if not args.run:
        return 0
    parallel = (args.parallel or args.full) and not args.serial
    if parallel and os.environ.get("TEST_DATABASE_URL", ""):
        # Per-test create_all/drop_all on one shared PostgreSQL DB is not
        # worker-safe: one worker drops tables another is using. Fall back.
        print("TEST_DATABASE_URL is set (shared PostgreSQL): forcing serial run")
        parallel = False
    if parallel:
        print(f"parallel pytest: -n {args.workers} (override with --serial or --workers N)")
    failed = False
    for suite, argv_ in commands(plan, only=args.only, parallel=parallel, workers=args.workers):
        print(f"== {suite}: {' '.join(argv_[:8])}{' ...' if len(argv_) > 8 else ''}", flush=True)
        started = time.monotonic()
        rc = subprocess.run(argv_, cwd=REPO_ROOT / SUITE_DIRS[suite]).returncode
        _report_timing(suite, rc, time.monotonic() - started)
        failed |= rc != 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
