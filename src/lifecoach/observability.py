"""Structured JSON logging with secret and PII redaction, correlated by request id.

Policy: code never logs tool arguments, goal content or check-in notes. Redaction is the safety
net behind that policy, so a token or e-mail address that slips into a message, a ``%`` argument
or a traceback is masked before any handler writes it.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Final, TextIO

REDACTED: Final = "[REDACTED]"

#: Request id of the tool call being served; set by the guardrails, read by the log formatter.
request_id_var: ContextVar[str | None] = ContextVar("lifecoach_request_id", default=None)

_SENSITIVE_WORDS: Final = (
    r"password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential|"
    r"authorization|cookie|notes?|content|body|description|title"
)

# Order matters: whole-token patterns first, then key/value pairs, then e-mail addresses.
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"eyJ[\w-]+(?:\.[\w-]*){0,2}"), REDACTED),  # JWT, even if truncated
    (re.compile(r"\b(?:sk|pk|ghp|gho|ghs|xox[abp])[-_][A-Za-z0-9_-]{16,}"), REDACTED),  # API keys
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),  # AWS access key id
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"(?i)(\b\w+://)[^/\s]*@"), rf"\1{REDACTED}@"),  # URL credentials
    (
        # key=value, key: value, "key": "value" (escapes allowed), 'key': 'value'. An unquoted
        # value runs to the end of the line, so free text and "Authorization: Token abc" are
        # masked whole; over-redaction is the safe failure.
        re.compile(
            rf"""(?ix)((?<![A-Za-z0-9])["']?[\w-]*(?:{_SENSITIVE_WORDS})[\w-]*["']?\s*[:=]\s*)"""
            r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\r\n]*)"""
        ),
        rf"\1{REDACTED}",
    ),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), REDACTED),  # e-mail address
)


def redact(text: str) -> str:
    """``text`` with tokens, credentials, e-mail addresses and sensitive key values masked."""
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _safe_message(record: logging.LogRecord) -> str:
    """The rendered message; a malformed ``%`` call falls back to the raw text, never raises."""
    try:
        return record.getMessage()
    except Exception:  # a logging typo must not fail the caller
        return str(record.msg)


class RedactingFilter(logging.Filter):
    """Masks secrets in the rendered message, its traceback and any stack text of a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact ``record`` in place and let it through."""
        record.msg = redact(_safe_message(record))
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: time, level, logger, message, request id and traceback."""

    def format(self, record: logging.LogRecord) -> str:
        """Render ``record`` as a single JSON line."""
        entry: dict[str, str] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(_safe_message(record)),
        }
        request_id = request_id_var.get()
        if request_id:
            entry["request_id"] = request_id
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            entry["exception"] = redact(record.exc_text)
        if record.stack_info:
            entry["stack"] = redact(record.stack_info)
        return json.dumps(entry, ensure_ascii=False)


_HANDLER_MARK: Final = "_lifecoach_handler"
_FACTORY_MARK: Final = "_lifecoach_factory"
_FRAMEWORK_LOGGERS: Final = ("uvicorn", "uvicorn.error", "uvicorn.access")


def _install_record_factory() -> None:
    """Redact every record at creation, so no handler (ours, a named logger's, caplog) sees raw."""
    current = logging.getLogRecordFactory()
    if getattr(current, _FACTORY_MARK, False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        record.msg = redact(_safe_message(record))
        record.args = None
        return record

    setattr(factory, _FACTORY_MARK, True)
    logging.setLogRecordFactory(factory)


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> logging.Handler:
    """Install the redacting JSON handler on the root logger; safe to call repeatedly.

    A previous handler of ours is replaced, so calling again only changes level or stream.
    Messages are redacted when the record is created (a log-record factory) and tracebacks by the
    handler's filter and formatter, so a logger with its own handler is covered too. Uvicorn's
    loggers are rerouted here. ``extra=`` fields are not rendered (they cannot leak).
    """
    root = logging.getLogger()
    _install_record_factory()
    for existing in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(existing)
        existing.close()
    for name in _FRAMEWORK_LOGGERS:  # uvicorn's own handlers would bypass our JSON formatting
        framework = logging.getLogger(name)
        framework.handlers.clear()
        framework.propagate = True
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter())
    setattr(handler, _HANDLER_MARK, True)
    root.addHandler(handler)
    root.setLevel(level.upper())
    return handler
