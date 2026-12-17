"""
File & function size ratchet (size-control-pass-2, item D).

Enforces the CLAUDE.md size limits so they can only improve:
1. No .py file under backend/app exceeds MAX_FILE_LINES (1200).
2. No function/method exceeds MAX_FUNCTION_LINES (300, AST-measured).

Thresholds are set AT the current worst offenders so the suite passes today
and catches regressions. Ratchet them DOWN as decomposition work lands —
never up. Exemptions are for pure-data modules only.
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"

# Ratcheted from 1200 after size-control pass-2 release 1: the worst
# non-exempt module is strategies/indicator_based.py at 1096 (deliberately
# unsplit — single cohesive class). Ratchet further as decomposition lands.
MAX_FILE_LINES = 1130
# Ratcheted from 300 after release 3 decomposed the god functions; current
# worst is ai_spot_opinion.evaluate at 205. Ratchet down, never up.
MAX_FUNCTION_LINES = 220

# Pure-data modules (tables/constants, no logic) — exempt from the file cap.
# Add entries sparingly.
FILE_EXEMPT: set = {
    # Fallback mirror of the seed's DEFAULT_CONTENT_SOURCES (two dicts and a
    # list, no logic); its size is set by the source catalog, not by code.
    "news_data/news_sources.py",
}


def _iter_py_files():
    for path in sorted(APP_DIR.rglob("*.py")):
        rel = path.relative_to(APP_DIR).as_posix()
        yield path, rel


class TestFileSizes:
    def test_no_file_exceeds_cap(self):
        """No app module may exceed the 1200-line cap (data modules exempt)."""
        offenders = []
        for path, rel in _iter_py_files():
            if rel in FILE_EXEMPT:
                continue
            n = len(path.read_text().splitlines())
            if n > MAX_FILE_LINES:
                offenders.append(f"{rel}: {n} lines (cap {MAX_FILE_LINES})")
        assert not offenders, (
            "File-size cap exceeded — split the file (see CLAUDE.md):\n"
            + "\n".join(offenders)
        )

    def test_no_function_exceeds_cap(self):
        """No function/method may exceed MAX_FUNCTION_LINES (AST span)."""
        offenders = []
        for path, rel in _iter_py_files():
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    span = node.end_lineno - node.lineno + 1
                    if span > MAX_FUNCTION_LINES:
                        offenders.append(
                            f"{rel}:{node.lineno} {node.name}: {span} lines "
                            f"(cap {MAX_FUNCTION_LINES})"
                        )
        assert not offenders, (
            "Function-size cap exceeded — decompose the function:\n"
            + "\n".join(offenders)
        )

    def test_exempt_list_is_minimal(self):
        """Every exemption must still exist and still need exempting."""
        stale = []
        for rel in FILE_EXEMPT:
            path = APP_DIR / rel
            if not path.exists():
                stale.append(f"{rel}: file no longer exists — remove from FILE_EXEMPT")
            elif len(path.read_text().splitlines()) <= MAX_FILE_LINES:
                stale.append(f"{rel}: now under the cap — remove from FILE_EXEMPT")
        assert not stale, "\n".join(stale)
