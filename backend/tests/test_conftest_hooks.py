"""
Tests for the conftest-level aiosqlite teardown-race excepthook filter.

The filter must swallow ONLY the benign RuntimeError('Event loop is closed')
raised from aiosqlite's worker-thread delivery, and chain everything else to
the previous hook.
"""

import threading
import types
from unittest.mock import MagicMock

import pytest  # noqa: F401 (test module convention)

from tests.conftest import _is_aiosqlite_loop_closed_race, _thread_excepthook


def _make_tb(filename: str):
    """Build a one-frame traceback whose code object reports `filename`."""
    code = compile("raise RuntimeError('Event loop is closed')", filename, "exec")
    try:
        exec(code, {})
    except RuntimeError as e:
        return e.__traceback__.tb_next  # skip the exec frame itself
    raise AssertionError("unreachable")


def _args(exc_value, tb):
    return types.SimpleNamespace(
        exc_type=type(exc_value), exc_value=exc_value, exc_traceback=tb,
        thread=threading.current_thread(),
    )


class TestAiosqliteRaceFilter:
    def test_swallows_aiosqlite_loop_closed(self):
        """Happy path: the exact benign signature is recognized."""
        tb = _make_tb("/site-packages/aiosqlite/core.py")
        assert _is_aiosqlite_loop_closed_race(
            _args(RuntimeError("Event loop is closed"), tb)
        ) is True

    def test_other_runtime_errors_pass_through(self):
        """Failure case: same message but NOT from aiosqlite chains through."""
        tb = _make_tb("/app/somewhere/else.py")
        assert _is_aiosqlite_loop_closed_race(
            _args(RuntimeError("Event loop is closed"), tb)
        ) is False

    def test_other_exceptions_from_aiosqlite_pass_through(self):
        """Edge case: a different error inside aiosqlite is NOT swallowed."""
        tb = _make_tb("/site-packages/aiosqlite/core.py")
        assert _is_aiosqlite_loop_closed_race(
            _args(RuntimeError("something real broke"), tb)
        ) is False
        assert _is_aiosqlite_loop_closed_race(
            _args(ValueError("Event loop is closed"), tb)
        ) is False

    def test_hook_chains_non_matching_to_previous(self, monkeypatch):
        """The installed hook forwards non-matching exceptions to the prior hook."""
        import tests.conftest as c

        forwarded = MagicMock()
        monkeypatch.setattr(c, "_prev_thread_excepthook", forwarded)

        tb = _make_tb("/app/somewhere/else.py")
        args = _args(RuntimeError("Event loop is closed"), tb)
        _thread_excepthook(args)
        forwarded.assert_called_once_with(args)

        forwarded.reset_mock()
        benign = _args(
            RuntimeError("Event loop is closed"),
            _make_tb("/site-packages/aiosqlite/core.py"),
        )
        _thread_excepthook(benign)
        forwarded.assert_not_called()
