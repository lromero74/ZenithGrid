"""Central logging setup for ZenithGrid (P2b logging slice 1).

Provides the LOG_LEVEL / LOG_FORMAT env knobs, a trace_id log record field
backed by a contextvar (set per request by RequestIdMiddleware, "-" when
there is no request), and text/JSON formatters. JSON output uses stdlib
json (one object per line) so newlines/quotes in messages cannot forge
extra records. Never logs request bodies or sensitive headers — this
module logs nothing about requests at all.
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


def configure_logging(level: str | None = None, format: str | None = None) -> tuple[str, str]:
    """Apply LOG_LEVEL/LOG_FORMAT (explicit args win over env), idempotently.

    Laptop defaults: INFO + text, no .env needed. Invalid values fall back
    (INFO/text) with exactly one warning per bad knob — startup never crashes.
    Returns the effective (level, format) so callers/tests can assert them.
    """
    raw_level = level if level is not None else os.environ.get("LOG_LEVEL", "INFO")
    raw_format = format if format is not None else os.environ.get("LOG_FORMAT", "text")
    problems: list[str] = []
    effective_level = raw_level.upper()
    if effective_level not in _LEVELS:
        problems.append(f"Ignoring invalid LOG_LEVEL={raw_level!r}; using INFO")
        effective_level = "INFO"
    effective_format = raw_format.lower()
    if effective_format not in _FORMATS:
        problems.append(f"Ignoring invalid LOG_FORMAT={raw_format!r}; using text")
        effective_format = "text"

    root = logging.getLogger()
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
