"""Aware datetime inputs must become naive UTC before touching naive columns.

The app stores naive UTC everywhere (app.utils.timeutil.utcnow). pydantic
parses "...Z", "+02:00" and bare Unix timestamps as timezone-AWARE datetimes;
comparing those with naive values raised TypeError, and binding them to
`timestamp without time zone` columns failed in asyncpg -- both surfaced as
500s (e.g. GET /api/bots/{id}/logs?since=1756800000).
"""

import inspect
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import TypeAdapter

from app.utils.timeutil import NaiveUtcDatetime, to_naive_utc


def test_to_naive_utc_converts_aware_and_keeps_naive():
    aware = datetime(2026, 9, 1, 13, 0, tzinfo=timezone(timedelta(hours=2)))
    assert to_naive_utc(aware) == datetime(2026, 9, 1, 11, 0)
    assert to_naive_utc(aware).tzinfo is None
    naive = datetime(2026, 9, 1, 11, 0)
    assert to_naive_utc(naive) is naive
    assert to_naive_utc(None) is None


@pytest.mark.parametrize("raw,expected", [
    ("2026-09-01T11:00:00Z", datetime(2026, 9, 1, 11, 0)),
    ("2026-09-01T13:00:00+02:00", datetime(2026, 9, 1, 11, 0)),
    ("1756800000", datetime(2025, 9, 2, 8, 0)),
    ("2026-09-02", datetime(2026, 9, 2, 0, 0)),
    ("2026-09-01T11:00:00", datetime(2026, 9, 1, 11, 0)),
])
def test_naive_utc_datetime_type(raw, expected):
    value = TypeAdapter(NaiveUtcDatetime).validate_python(raw)
    assert value == expected and value.tzinfo is None


@pytest.mark.parametrize("module,handler", [
    ("app.bot_routers.bot_ai_logs_router", "get_ai_bot_logs"),
    ("app.bot_routers.bot_ai_logs_router", "get_unified_decision_logs"),
    ("app.bot_routers.bot_scanner_logs_router", None),
    ("app.bot_routers.bot_indicator_logs_router", None),
])
def test_log_routes_normalize_since(module, handler):
    import importlib

    mod = importlib.import_module(module)
    funcs = [getattr(mod, handler)] if handler else [
        f for _, f in inspect.getmembers(mod, inspect.iscoroutinefunction)
        if "since" in inspect.signature(f).parameters
    ]
    assert funcs
    for func in funcs:
        annotation = inspect.signature(func).parameters["since"].annotation
        value = TypeAdapter(annotation).validate_python("1756800000")
        assert value.tzinfo is None, f"{module}.{func.__name__} keeps aware `since`"
