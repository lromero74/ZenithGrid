"""Tests for backend/app/logging_config.py (P2b logging slice 1).

Covers: LOG_LEVEL / LOG_FORMAT env knobs with safe fallbacks, trace_id in
every record via contextvar, and JSON-formatter injection safety (one object
per line, stdlib json escaping).
"""

import asyncio
import json
import logging
import re

import pytest

from app.logging_config import (
    JsonFormatter,
    TraceIdFilter,
    configure_logging,
    get_trace_id,
    is_valid_request_id,
    resolve_request_id,
    set_trace_id,
)

_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@pytest.fixture(autouse=True)
def _clean_logging(monkeypatch):
    """Each test starts from default env and re-applies laptop defaults after."""
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    configure_logging()
    yield
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    configure_logging()


class TestRequestIdValidation:
    def test_valid_ids_accepted(self):
        assert is_valid_request_id("abc-123_XY.z9")
        assert is_valid_request_id("a")

    @pytest.mark.parametrize("raw", [
        "has space",
        "line\nbreak",
        "line\rbreak",
        "\x1b[31mred",
        "x" * 65,  # overlong
        "tëst-unicode",
        '{"forged": true}',
        "<script>",
        "",
    ])
    def test_untrusted_ids_rejected(self, raw):
        assert not is_valid_request_id(raw)

    def test_resolve_keeps_valid(self):
        assert resolve_request_id("good-id_1.2") == "good-id_1.2"

    @pytest.mark.parametrize("raw", [None, "", "bad\nid", "x" * 65, "ünïcode"])
    def test_resolve_replaces_bad_with_valid_id(self, raw):
        resolved = resolve_request_id(raw)
        assert _VALID_ID.match(resolved)
        assert raw != resolved


class TestConfigureLogging:
    def test_laptop_defaults_are_text_info(self):
        level, fmt = configure_logging()
        assert (level, fmt) == ("INFO", "text")

    def test_log_level_env_honored(self, monkeypatch):
        monkeypatch.setenv("LOG_LEVEL", "debug")
        level, _ = configure_logging()
        assert level == "DEBUG"
        assert logging.getLogger().level == logging.DEBUG

    def test_log_format_json_honored(self, monkeypatch):
        monkeypatch.setenv("LOG_FORMAT", "JSON")
        _, fmt = configure_logging()
        assert fmt == "json"

    def test_invalid_level_falls_back_with_one_warning(self, monkeypatch, caplog):
        monkeypatch.setenv("LOG_LEVEL", "VERBOSE")
        with caplog.at_level(logging.WARNING):
            level, _ = configure_logging()
        assert level == "INFO"  # never crashes startup
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "LOG_LEVEL" in r.getMessage()]
        assert len(warnings) == 1

    def test_invalid_format_falls_back_with_one_warning(self, monkeypatch, caplog):
        monkeypatch.setenv("LOG_FORMAT", "yaml")
        with caplog.at_level(logging.WARNING):
            _, fmt = configure_logging()
        assert fmt == "text"
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "LOG_FORMAT" in r.getMessage()]
        assert len(warnings) == 1


class TestTraceId:
    def test_no_request_logs_dash(self, caplog):
        with caplog.at_level(logging.INFO):
            logging.getLogger("zenith.test").info("background hello")
        assert caplog.records, "expected the log record to be captured"
        assert getattr(caplog.records[-1], "trace_id", None) == "-"

    def test_trace_id_in_record(self, caplog):
        token = set_trace_id("req-123")
        try:
            with caplog.at_level(logging.INFO):
                logging.getLogger("zenith.test").info("hello")
        finally:
            from app.logging_config import reset_trace_id
            reset_trace_id(token)
        assert getattr(caplog.records[-1], "trace_id", None) == "req-123"

    def test_filter_sets_trace_id(self):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
        assert TraceIdFilter().filter(record) is True
        assert record.trace_id == get_trace_id() == "-"

    def test_propagates_across_tasks(self):
        async def _main():
            token = set_trace_id("concurrent-parent")
            try:
                async def _child(i):
                    await asyncio.sleep(0)
                    return get_trace_id(), i

                return await asyncio.gather(*[_child(i) for i in range(8)])
            finally:
                from app.logging_config import reset_trace_id
                reset_trace_id(token)

        results = asyncio.run(_main())
        assert all(trace == "concurrent-parent" for trace, _ in results)
        assert get_trace_id() == "-"  # reset after the request scope ends


class TestJsonFormatter:
    def _format(self, msg, trace="-"):
        record = logging.LogRecord("zenith.test", logging.INFO, __file__, 1, msg, None, None)
        record.trace_id = trace
        return JsonFormatter().format(record)

    def test_newline_in_message_cannot_forge_second_record(self):
        out = self._format('line one\n{"forged": true}\nline three')
        assert "\n" not in out  # exactly one object per line
        parsed = json.loads(out)
        assert "line one" in parsed["message"]
        assert parsed["message"].count("forged") == 1  # data, not structure

    def test_quotes_escaped(self):
        out = self._format('say "hi" \\ bye')
        assert json.loads(out)["message"] == 'say "hi" \\ bye'

    def test_trace_id_present(self):
        assert json.loads(self._format("m", trace="abc"))["trace_id"] == "abc"
