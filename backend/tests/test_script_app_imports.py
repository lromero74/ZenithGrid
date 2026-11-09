"""Import integrity of tooling: every `from app.x import name` / `import app.x`
in scripts/, deployment/ and parity/ must still resolve. A rename in backend/app
(v3.64.10: _to_record -> _to_row) otherwise breaks a script nothing selects."""

import ast
import importlib
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL_ROOTS = [REPO_ROOT / "scripts", REPO_ROOT / "deployment", REPO_ROOT / "parity"]


def _app_imports(path: Path) -> list[tuple[str, str | None]]:
    """(module, name-or-None) for each absolute app import in a python file."""
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, UnicodeDecodeError):
        return []
    found: list[tuple[str, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(a.name, None) for a in node.names if a.name == "app" or a.name.startswith("app.")]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "app" or node.module.startswith("app."):
                found += [(node.module, a.name) for a in node.names if a.name != "*"]
    return found


def _problem(module: str, name: str | None) -> str | None:
    try:
        imported = importlib.import_module(module)
    except Exception as exc:  # a script import that cannot even load is a breakage
        return f"module cannot be imported ({type(exc).__name__}: {exc})"
    if name is None or hasattr(imported, name):
        return None
    try:
        if importlib.util.find_spec(f"{module}.{name}") is not None:
            return None
    except (ImportError, ValueError):
        pass
    return "name not found"


def find_broken_app_imports(roots: list[Path], repo_root: Path = REPO_ROOT) -> list[str]:
    """One line per breakage: 'script: module.name -> reason'."""
    wanted: dict[tuple[str, str | None], list[str]] = {}
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            for key in _app_imports(path):
                wanted.setdefault(key, []).append(_display(path, repo_root))
    broken = []
    for (module, name), scripts in sorted(wanted.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        problem = _problem(module, name)
        if problem:
            broken += [f"{s}: {module}{'.' + name if name else ''} -> {problem}" for s in sorted(set(scripts))]
    return broken


def _display(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)


def test_tooling_app_imports_all_resolve():
    broken = find_broken_app_imports(TOOL_ROOTS)
    assert broken == [], "tooling imports of backend/app that no longer resolve:\n" + "\n".join(broken)


def test_scanner_catches_a_renamed_app_name(tmp_path):
    (tmp_path / "restore.py").write_text(
        "from app.market_stream.candle_history_store import _to_record_gone\n"
        "from app.market_stream import candle_history_store\n"
        "import app.nonexistent_module\n"
    )
    broken = find_broken_app_imports([tmp_path], repo_root=tmp_path)
    assert any(b.startswith("restore.py: app.market_stream.candle_history_store._to_record_gone") for b in broken)
    assert any("app.nonexistent_module" in b for b in broken)
    assert len(broken) == 2  # the valid submodule import is not flagged


def test_scanner_passes_valid_imports(tmp_path):
    (tmp_path / "ok.py").write_text("from app.market_stream import candle_history_store\nimport app.config\n")
    assert find_broken_app_imports([tmp_path], repo_root=tmp_path) == []
