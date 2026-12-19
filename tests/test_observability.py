"""Log redaction, JSON formatting, request-id correlation and logging configuration."""

from __future__ import annotations

import io
import json
import logging
import sys

import pytest

from lifecoach.api import create_app
from lifecoach.audit import InMemoryAuditSink
from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.errors import RateLimitedError
from lifecoach.mcp import local
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.observability import (
    REDACTED,
    JsonFormatter,
    RedactingFilter,
    configure_logging,
    redact,
    request_id_var,
)
from lifecoach.ratelimit import SlidingWindowRateLimiter
from lifecoach.settings import Settings

JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1MSJ9.c2lnbmF0dXJl"


@pytest.fixture(autouse=True)
def _restore_root_logger():
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.parametrize(
    "text",
    [
        f"token {JWT} rejected",
        "Authorization: Bearer abc.def-123",
        "connect postgresql://app:s3cretpw@db:5432/x failed",
        "password=hunter2 next",
        '{"note": "my private note", "ok": 1}',
        "{'title': 'quit my job'}",
        "refresh_token=abc123&x=1",
        "mail alice@example.com now",
        "DB_PASSWORD=abc and AWS_SECRET_ACCESS_KEY=abc private_key=abc",
        "password: my secret phrase here",
        "notes: buy a house in Goa",
        "Authorization: Token abc",
        "Cookie: sid=abc; other=1",
        'password="a\\"b c"',
        "redis://:pw@h:6379",
        "key sk-ant-abcdefghijklmnop1234 ghp_abcdefghijklmnop1234 AKIAABCDEFGHIJKLMNOP",
        "truncated eyJhbGciOiJSUzI1NiJ9.eyJzdWIi",
    ],
)
def test_redact_masks_secrets(text):
    out = redact(text)
    assert REDACTED in out
    leaks = (
        JWT, "abc.def-123", "s3cretpw", "hunter2", "private note", "quit my job", "phrase",
        "Goa", "Token abc", "other=1", "b c", "pw", "sk-ant", "ghp_", "AKIA", "eyJ",
    )  # fmt: skip
    for leaked in leaks:
        assert leaked not in out
    assert "alice@example.com" not in out
    assert "abc123" not in out


def test_malformed_log_call_never_raises():
    stream = io.StringIO()
    configure_logging("INFO", stream)
    logging.getLogger("t53").warning("bad %d", "x")
    assert "bad %d" in json.loads(stream.getvalue())["message"]


def test_named_logger_handler_and_uvicorn_are_redacted():
    seen = io.StringIO()
    named = logging.getLogger("t53.own")
    handler = logging.StreamHandler(seen)
    named.addHandler(handler)
    stream = io.StringIO()
    uv = logging.getLogger("uvicorn.error")
    uv.addHandler(logging.StreamHandler(io.StringIO()))
    uv.propagate = False
    configure_logging("INFO", stream)
    try:
        named.warning("password=abc")
        uv.warning("token=zzz")
    finally:
        named.removeHandler(handler)
    assert "abc" not in seen.getvalue()
    assert "zzz" not in stream.getvalue()
    assert "uvicorn.error" in stream.getvalue()


def test_request_id_is_reset_after_the_call():
    sink = InMemoryAuditSink()

    def boom() -> None:
        raise ValueError("x")

    caller = principal_scope(Principal("u1", frozenset(), AuthMethod.TOKEN))
    with caller, pytest.raises(ValueError, match="x"):
        Guardrails(audit=sink).wrap(boom)()
    assert request_id_var.get() is None


def test_request_id_is_reset_when_rate_limited():
    limiter = SlidingWindowRateLimiter(1, 60)
    guarded = Guardrails(limiter=limiter).wrap(lambda: "ok")
    with principal_scope(Principal("u1", frozenset(), AuthMethod.TOKEN)):
        guarded()
        with pytest.raises(RateLimitedError):
            guarded()
    assert request_id_var.get() is None


def test_redact_leaves_plain_text_alone():
    assert redact("Goal 42 saved for user u1") == "Goal 42 saved for user u1"


def test_filter_redacts_args_traceback_and_stack():
    stream = io.StringIO()
    configure_logging("INFO", stream)
    log = logging.getLogger("t53.sub")
    try:
        raise ValueError("bad password=hunter2")
    except ValueError:
        log.exception("failed for %s", "bob@example.com", stack_info=True)
    data = json.loads(stream.getvalue())
    assert data["message"] == f"failed for {REDACTED}"
    assert "hunter2" not in data["exception"]
    assert REDACTED in data["exception"]
    assert "stack" in data
    assert "hunter2" not in stream.getvalue()


def test_json_line_has_request_id_only_when_bound():
    stream = io.StringIO()
    configure_logging("INFO", stream)
    log = logging.getLogger("t53")
    token = request_id_var.set("req-1")
    try:
        log.info("with id")
    finally:
        request_id_var.reset(token)
    log.info("without id")
    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert first["request_id"] == "req-1"
    assert first["logger"] == "t53"
    assert first["level"] == "INFO"
    assert first["time"].endswith("+00:00")
    assert "request_id" not in second


def test_formatter_formats_unfiltered_exception_record():
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = logging.LogRecord("n", logging.ERROR, "f", 1, "m", None, sys.exc_info())
    assert RedactingFilter().filter(record) is True
    assert "RuntimeError: boom" in record.exc_text
    assert "RuntimeError: boom" in json.loads(JsonFormatter().format(record))["exception"]


def test_formatter_formats_exception_not_yet_filtered():
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = logging.LogRecord("n", logging.ERROR, "f", 1, "m", None, sys.exc_info())
    assert "RuntimeError: boom" in json.loads(JsonFormatter().format(record))["exception"]


def test_configure_logging_is_idempotent_and_sets_level():
    root = logging.getLogger()
    configure_logging("WARNING", io.StringIO())
    configure_logging("debug", io.StringIO())
    ours = [h for h in root.handlers if getattr(h, "_lifecoach_handler", False)]
    assert len(ours) == 1
    assert root.level == logging.DEBUG


def test_configure_logging_defaults_to_stderr(capsys):
    configure_logging()
    logging.getLogger("t53").warning("hello")
    assert json.loads(capsys.readouterr().err)["message"] == "hello"


def test_guardrails_bind_request_id_matching_audit_event():
    sink = InMemoryAuditSink()
    seen: list[str | None] = []

    def tool() -> str:
        seen.append(request_id_var.get())
        return "ok"

    with principal_scope(Principal("u1", frozenset(), AuthMethod.TOKEN)):
        Guardrails(audit=sink).wrap(tool)()
    assert seen == [sink.events[0].request_id]


def test_create_app_configures_logging():
    create_app(Settings(mcp_auth_disabled=True, log_level="WARNING"))
    assert logging.getLogger().level == logging.WARNING


def test_settings_rejects_unknown_log_level():
    with pytest.raises(ValueError, match="log_level"):
        Settings(log_level="LOUD")


def test_log_level_is_case_insensitive():
    assert Settings(log_level=" debug ").log_level == "DEBUG"


def test_local_stdio_server_configures_logging(monkeypatch):
    calls = []
    monkeypatch.setattr(local, "configure_logging", calls.append)
    monkeypatch.setattr(
        local, "build_server", lambda *a, **k: type("S", (), {"run": lambda *a, **k: None})()
    )
    monkeypatch.setattr(local, "register_combined_tools", lambda *a, **k: None)
    local.main()
    assert calls == [Settings().log_level]
