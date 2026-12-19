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
from typing import Final, TextIO

REDACTED: Final = "[REDACTED]"

#: Request id of the tool call being served; set by the guardrails, read by the log formatter.
request_id_var: ContextVar[str | None] = ContextVar("lifecoach_request_id", default=None)

_SENSITIVE_KEYS: Final = (
    r"authorization|proxy-authorization|cookie|set-cookie|password|passwd|secret|"
    r"(?:access|refresh|id|bearer|api)[_-]?(?:token|key)|token|client[_-]?secret|"
    r"notes?|content|body|description|title"
)

# Order matters: whole-token patterns first, then key/value pairs, then e-mail addresses.
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*"), REDACTED),  # JWT
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]+"), rf"\1 {REDACTED}"),
    (re.compile(r"(?i)(://[^/\s:@]+:)[^@\s/]+@"), rf"\1{REDACTED}@"),  # URL credentials
    (
        # key=value, key: value, "key": "value", 'key': 'value'
        re.compile(
            rf"""(?ix)(["']?\b(?:{_SENSITIVE_KEYS})["']?\s*[:=]\s*)"""
            r"""(?:"[^"]*"|'[^']*'|[^\s,;&}\])]+)"""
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


class RedactingFilter(logging.Filter):
    """Masks secrets in the rendered message, its traceback and any stack text of a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact ``record`` in place and let it through."""
        record.msg = redact(record.getMessage())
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
            "message": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id:
            entry["request_id"] = request_id
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            entry["exception"] = record.exc_text
        if record.stack_info:
            entry["stack"] = record.stack_info
        return json.dumps(entry, ensure_ascii=False)


_HANDLER_MARK: Final = "_lifecoach_handler"


def configure_logging(level: str = "INFO", stream: TextIO | None = None) -> logging.Handler:
    """Install the redacting JSON handler on the root logger; safe to call repeatedly.

    A previous handler of ours is replaced, so calling again only changes level or stream.
    The filter sits on the handler (not a logger) so every logger's records pass through it.
    """
    root = logging.getLogger()
    for existing in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(existing)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter())
    setattr(handler, _HANDLER_MARK, True)
    root.addHandler(handler)
    root.setLevel(level.upper())
    return handler
