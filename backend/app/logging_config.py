"""Central logging setup for ZenithGrid (P2b logging slice 1).

Provides the LOG_LEVEL / LOG_FORMAT env knobs, a trace_id log record field
backed by a contextvar (set per request by RequestIdMiddleware, "-" when
there is no request), and text/JSON formatters. JSON output uses stdlib
json (one object per line) so newlines/quotes in messages cannot forge
extra records. Never logs request bodies or sensitive headers — this
module logs nothing about requests at all.

Caveat (P1a/TECH_DEBT): contextvars are COPIED into tasks created during a
request, so a long-lived task first created inside a request keeps logging
that request's trace_id until it resets the token or exits. Long-lived
tasks must reset to "-" when they outlive the request that spawned them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from contextvars import ContextVar, Token

TRACE_DEFAULT = "-"

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")

_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_FORMATS = ("text", "json")
_MANAGED_ATTR = "_zenith_logging_managed"

_trace_id: ContextVar[str] = ContextVar("zenith_trace_id", default=TRACE_DEFAULT)

logger = logging.getLogger(__name__)
_CREDENTIAL_QUERY_PARAM = re.compile(
    r"([?&](?:access_token|refresh_token|token|api_key|apikey|password|secret|authorization|"
    r"mfa_token|dismiss_token|reset_token|verification_token|code)=)[^&\s\"#]*",
    re.IGNORECASE,
)


def is_valid_request_id(value: str) -> bool:
    """An incoming X-Request-ID is untrusted: accept only [A-Za-z0-9._-]{1,64}."""
    return _REQUEST_ID_RE.fullmatch(value) is not None


def new_trace_id() -> str:
    """Generate a fresh id (uuid4 hex always satisfies the request-id charset)."""
    return uuid.uuid4().hex


def resolve_request_id(raw: str | None) -> str:
    """Keep a valid incoming id, else generate one. Never logs the raw value."""
    if raw and is_valid_request_id(raw):
        return raw
    return new_trace_id()


def get_trace_id() -> str:
    """Current request's trace id, or "-" outside a request (background tasks)."""
    return _trace_id.get(TRACE_DEFAULT)


def set_trace_id(value: str) -> Token:
    """Bind a trace id for this request scope; caller must reset the token."""
    return _trace_id.set(value)


def reset_trace_id(token: Token) -> None:
    """End a request scope started by set_trace_id."""
    _trace_id.reset(token)


class TraceIdFilter(logging.Filter):
    """Stamp every record with the current trace_id ("-" with no request)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = get_trace_id()  # noqa: SLF001 - documented record attribute
        return True


class UvicornAccessRedactionFilter(logging.Filter):
    """Redact credential query values from every Uvicorn request-target log."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # A logging filter must never turn malformed log arguments into
            # an application failure; leave the original record available.
            return True
        redacted = _CREDENTIAL_QUERY_PARAM.sub(r"\1[REDACTED]", message)
        if redacted != message:
            # Uvicorn's access logger supplies the target as args[2], while
            # its WebSocket protocol logger formats the target into
            # ``uvicorn.error`` records. Redact the rendered message so both
            # logger paths are covered before any handler formats the record.
            record.msg = redacted
            record.args = ()
        return True


class _TraceIdSafeMixin:
    @staticmethod
    def _ensure_trace_id(record: logging.LogRecord) -> None:
        if not getattr(record, "trace_id", None):
            record.trace_id = get_trace_id()  # noqa: SLF001


class TextFormatter(_TraceIdSafeMixin, logging.Formatter):
    """Laptop default: human-readable single line with the trace id."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s [%(name)s] [trace=%(trace_id)s] %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        self._ensure_trace_id(record)
        return super().format(record)


class JsonFormatter(_TraceIdSafeMixin, logging.Formatter):
    """One JSON object per line via stdlib json (escapes newlines/quotes)."""

    def format(self, record: logging.LogRecord) -> str:
        self._ensure_trace_id(record)
        payload = {
            "ts": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": record.trace_id,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True)


def configure_logging(
    level: str | None = None, format: str | None = None
) -> tuple[str, str] | None:
    """Apply LOG_LEVEL/LOG_FORMAT (explicit args win over env), idempotently.

    C-055 B1: with neither knob set (and no explicit args) this is a no-op
    returning None — the root logger is left exactly as-is, so importing the
    app never changes production's effective logging. Configuration applies
    only when at least one knob is set. A level-only knob keeps the text
    format; a format-only knob preserves the current root verbosity (it never
    changes the level). Invalid values fall back (INFO/text) with exactly one
    warning per bad knob — startup never crashes. Returns the effective
    (level, format) when applied so callers/tests can assert them.
    """
    for logger_name in ("uvicorn.access", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(logger_name)
        if not any(isinstance(item, UvicornAccessRedactionFilter) for item in uvicorn_logger.filters):
            uvicorn_logger.addFilter(UvicornAccessRedactionFilter())

    want_level = level if level is not None else os.environ.get("LOG_LEVEL")
    want_format = format if format is not None else os.environ.get("LOG_FORMAT")
    if want_level is None and want_format is None:
        return None

    root = logging.getLogger()
    problems: list[str] = []
    if want_level is None:
        current_name = logging.getLevelName(root.level)
        effective_level = current_name if current_name in _LEVELS else "INFO"
    else:
        effective_level = want_level.upper()
        if effective_level not in _LEVELS:
            problems.append(f"Ignoring invalid LOG_LEVEL={want_level!r}; using INFO")
            effective_level = "INFO"
    if want_format is None:
        effective_format = "text"
    else:
        effective_format = want_format.lower()
        if effective_format not in _FORMATS:
            problems.append(f"Ignoring invalid LOG_FORMAT={want_format!r}; using text")
            effective_format = "text"

    for handler in [h for h in root.handlers if getattr(h, _MANAGED_ATTR, False)]:
        root.removeHandler(handler)
        handler.close()
    handler = logging.StreamHandler()
    setattr(handler, _MANAGED_ATTR, True)
    handler.setFormatter(JsonFormatter() if effective_format == "json" else TextFormatter())
    handler.addFilter(TraceIdFilter())
    root.addHandler(handler)
    root.setLevel(getattr(logging, effective_level))
    for problem in problems:
        logger.warning(problem)
    return effective_level, effective_format
