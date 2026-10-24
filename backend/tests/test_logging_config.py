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
    """Each test starts from default env with a snapshot root logger; the
    root handlers and level are restored after (a bare configure_logging()
    is a no-op, so there is nothing to re-apply)."""
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    root = logging.getLogger()
    saved_level = root.level
    saved_managed = {
        id(h) for h in root.handlers if getattr(h, "_zenith_logging_managed", False)
    }
    yield
    # Remove only managed handlers this test added; pytest's own handlers
    # (caplog) are left for their owners.
    for handler in list(root.handlers):
        if (
            getattr(handler, "_zenith_logging_managed", False)
            and id(handler) not in saved_managed
        ):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(saved_level)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.delenv("LOG_FORMAT", raising=False)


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
    def test_explicit_args_apply(self):
        assert configure_logging(level="debug", format="JSON") == ("DEBUG", "json")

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
    @pytest.fixture(autouse=True)
    def _apply_config(self):
        # Trace stamping needs an applied config (bare call is a no-op now).
        configure_logging(level="INFO")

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


class TestUntouchedByDefault:
    """C-055 B1: with neither knob set (and no explicit args),
    configure_logging() must leave the root logger exactly as it is today
    (no handler, no level change) so prod's effective logging is unchanged.
    Configuration applies only when at least one knob is set."""

    def test_bare_call_changes_nothing(self):
        root = logging.getLogger()
        before_handlers = list(root.handlers)
        before_level = root.level
        assert configure_logging() is None
        assert list(root.handlers) == before_handlers
        assert root.level == before_level

    def test_level_alone_applies_handler_and_level(self, monkeypatch):
        monkeypatch.setenv("LOG_LEVEL", "INFO")
        assert configure_logging() == ("INFO", "text")
        assert logging.getLogger().level == logging.INFO
        assert logging.getLogger().handlers

    def test_format_alone_preserves_root_level(self, monkeypatch):
        """Stated choice: a format-only knob never changes verbosity — the
        current root level is preserved, only the handler/format is added."""
        root = logging.getLogger()
        root.setLevel(logging.WARNING)
        monkeypatch.setenv("LOG_FORMAT", "json")
        level, fmt = configure_logging()
        assert fmt == "json"
        assert level == "WARNING"
        assert root.level == logging.WARNING

    def test_trace_context_needs_no_root_config(self):
        assert get_trace_id() == "-"
        from app.logging_config import reset_trace_id

        token = set_trace_id("abc")
        assert get_trace_id() == "abc"
        reset_trace_id(token)
        assert get_trace_id() == "-"


class TestUvicornInterop:
    """C-055 S1: with knobs set (root gains our handler), uvicorn.* lines
    must still print exactly once. uvicorn's default dictConfig (what
    `python -m uvicorn` applies — nothing passes --log-config and
    backend/log_config.json is unwired) sets propagate:false on its
    loggers, so root never sees them; app loggers deliver exactly once."""

    def test_no_double_delivery_with_uvicorn_defaults(self):
        import copy
        from logging.config import dictConfig

        from uvicorn.config import LOGGING_CONFIG

        root = logging.getLogger()
        saved_level = root.level
        uvicorn_loggers = [
            logging.getLogger(name)
            for name in ("uvicorn", "uvicorn.error", "uvicorn.access")
        ]
        saved_uv = [
            (lg, list(lg.handlers), lg.level, lg.propagate)
            for lg in uvicorn_loggers
        ]
        try:
            dictConfig(copy.deepcopy(LOGGING_CONFIG))
            configure_logging(level="INFO")
            seen = []

            class Cap(logging.Handler):
                def emit(self, record):
                    seen.append((record.name, record.getMessage()))

            cap = Cap()
            root.addHandler(cap)
            try:
                logging.getLogger("uvicorn").warning("uvicorn-line")
                logging.getLogger("zenith.app").warning("app-line")
            finally:
                root.removeHandler(cap)
            assert [message for _, message in seen] == ["app-line"]
        finally:
            for lg, handlers, level, propagate in saved_uv:
                lg.handlers = handlers
                lg.level = level
                lg.propagate = propagate
            root.setLevel(saved_level)


class TestUvicornAccessSecretRedaction:
    def test_secret_query_values_are_removed_before_access_logging(self):
        from app.logging_config import UvicornAccessRedactionFilter

        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1,
            '%s - "%s %s HTTP/%s" %s',
            ("127.0.0.1", "GET", "/ws?token=secret-value&client=web", "1.1", 101),
            None,
        )

        assert UvicornAccessRedactionFilter().filter(record) is True
        assert "secret-value" not in record.getMessage()
        assert "token=[REDACTED]" in record.getMessage()
        assert "client=web" in record.getMessage()

    def test_redacts_other_credential_query_names_case_insensitively(self):
        from app.logging_config import UvicornAccessRedactionFilter

        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %s',
            ("127.0.0.1", "GET", "/api?access_token=one&refresh_token=two&api_key=three&ok=1", "1.1", 200), None,
        )
        UvicornAccessRedactionFilter().filter(record)

        message = record.getMessage()
        assert all(secret not in message for secret in ("one", "two", "three"))
        assert message.count("[REDACTED]") == 3
        assert "ok=1" in message

    def test_websocket_protocol_log_redacts_token_from_uvicorn_error_logger(self):
        from app.logging_config import UvicornAccessRedactionFilter

        record = logging.LogRecord(
            "uvicorn.error", logging.INFO, __file__, 1,
            "WebSocket %s [accepted]", ("/ws?token=secret-value&client=web",), None,
        )

        assert UvicornAccessRedactionFilter().filter(record) is True
        message = record.getMessage()
        assert "secret-value" not in message
        assert "token=[REDACTED]" in message
        assert "client=web" in message

    def test_default_config_installs_redaction_without_changing_root(self):
        from app.logging_config import UvicornAccessRedactionFilter, configure_logging

        access_logger = logging.getLogger("uvicorn.access")
        error_logger = logging.getLogger("uvicorn.error")
        original_filters = list(access_logger.filters)
        original_error_filters = list(error_logger.filters)
        root = logging.getLogger()
        root_handlers = list(root.handlers)
        root_level = root.level
        try:
            access_logger.filters = []
            error_logger.filters = []
            assert configure_logging() is None
            assert any(isinstance(item, UvicornAccessRedactionFilter) for item in access_logger.filters)
            assert any(isinstance(item, UvicornAccessRedactionFilter) for item in error_logger.filters)
            assert root.handlers == root_handlers
            assert root.level == root_level
        finally:
            access_logger.filters = original_filters
            error_logger.filters = original_error_filters
