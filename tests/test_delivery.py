"""Delivery adapters, SSRF guard, worker loop, wiring and CLI entry (no database needed)."""

from __future__ import annotations

import json
import logging
import smtplib
import threading
from collections.abc import Collection
from datetime import datetime, timezone
from email.message import EmailMessage

import httpx
import pytest

from lifecoach import cli
from lifecoach.delivery import (
    DeliveryOutcome,
    DeliveryWorker,
    EmailAdapter,
    SmtpConfig,
    UnsafeDestinationError,
    WebhookAdapter,
    sign,
    smtp_sender,
)
from lifecoach.delivery import build as build_module
from lifecoach.delivery import run as run_module
from lifecoach.delivery.build import NothingToDeliverError, build_worker, configured_adapters
from lifecoach.delivery.webhook import pin_destination, system_resolver
from lifecoach.reminders import ReminderChannel
from lifecoach.settings import Settings
from lifecoach.storage import RlsNotEnforcedError
from lifecoach.storage.dispatch import Claim, DispatchRepository

DUE = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 3, 1, 9, 5, tzinfo=timezone.utc)
PUBLIC = "93.184.216.34"


def claim(**overrides: object) -> Claim:
    fields: dict[str, object] = {
        "reminder_id": "r-1",
        "user_id": "u-1",
        "channel": ReminderChannel.EMAIL,
        "message": "Check in now.",
        "due_at": DUE,
        "claimed_at": NOW,
        "goal_id": "g-1",
        "email": "person@example.test",
        "webhook_url": "https://hooks.example.test/in",
    }
    return Claim(**{**fields, **overrides})  # type: ignore[arg-type]


# --- email -------------------------------------------------------------------------------------


def test_email_is_sent_with_the_template_text() -> None:
    sent: list[EmailMessage] = []
    adapter = EmailAdapter(sent.append, "coach@example.test")
    assert adapter.deliver(claim()) is DeliveryOutcome.SENT
    (message,) = sent
    assert message["To"] == "person@example.test"
    assert message["From"] == "coach@example.test"
    assert message["Subject"] == "Life Coach reminder"
    assert message.get_content().strip() == "Check in now."
    assert message["Date"]
    assert message["Message-ID"].endswith("@lifecoach.invalid>")


def test_email_to_several_addresses_is_rejected() -> None:
    adapter = EmailAdapter(lambda _: None, "coach@example.test")
    assert adapter.deliver(claim(email="a@example.test, b@example.test")) is (
        DeliveryOutcome.REJECTED
    )


def test_email_without_address_or_with_a_header_injection_is_not_sent() -> None:
    sent: list[EmailMessage] = []
    adapter = EmailAdapter(sent.append, "coach@example.test")
    assert adapter.deliver(claim(email=None)) is DeliveryOutcome.NO_DESTINATION
    assert adapter.deliver(claim(email="a@example.test\nBcc: x@example.test")) is (
        DeliveryOutcome.REJECTED
    )
    assert sent == []


@pytest.mark.parametrize("error", [smtplib.SMTPException("boom"), OSError("down")])
def test_email_transport_errors_become_failed(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_: EmailMessage) -> None:
        raise error

    adapter = EmailAdapter(broken, "coach@example.test")
    assert adapter.deliver(claim()) is DeliveryOutcome.FAILED
    assert "person@example.test" not in caplog.text
    assert "r-1" in caplog.text


class FakeSmtp:
    instances: list[FakeSmtp] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.args = (host, port, timeout)
        self.calls: list[str] = []
        FakeSmtp.instances.append(self)

    def __enter__(self) -> FakeSmtp:
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("quit")

    def starttls(self, context: object) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}")

    def send_message(self, message: EmailMessage) -> None:
        self.calls.append("send")


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (SmtpConfig("mail.example.test"), ["starttls", "send", "quit"]),
        (
            SmtpConfig("mail.example.test", 25, "me", "pw", starttls=False),
            ["login:me", "send", "quit"],
        ),
        (SmtpConfig("mail.example.test", username="me"), ["starttls", "send", "quit"]),
    ],
)
def test_smtp_sender_uses_starttls_and_login_as_configured(
    monkeypatch: pytest.MonkeyPatch, config: SmtpConfig, expected: list[str]
) -> None:
    FakeSmtp.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    smtp_sender(config)(EmailMessage())
    assert FakeSmtp.instances[0].calls == expected
    assert FakeSmtp.instances[0].args == ("mail.example.test", config.port, config.timeout)
    assert "pw" not in repr(config)


# --- webhook -----------------------------------------------------------------------------------


def resolver(*addresses: str):
    return lambda host, port: list(addresses)


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.test/in",
        "ftp://hooks.example.test/in",
        "https:///nohost",
        "https://user:pw@hooks.example.test/in",
        "https://user@hooks.example.test/in",
        "https://hooks.example.test:notaport/in",
        "https://127.0.0.1/in",
        "https://10.0.0.5/in",
        "https://169.254.169.254/latest",
        "https://[::1]/in",
        "https://[::ffff:127.0.0.1]/in",
        "https://0.0.0.0/in",
        "https://hooks.example.test:8443/in",
        "https://hooks.example.test:0/in",
        "https://[64:ff9b::a9fe:a9fe]/in",
        "https://[64:ff9b::7f00:1]/in",
        "https://[::7f00:1]/in",
        "https://[fec0::1]/in",
        "https://[2002:c000:204::1]/in",
        "https://192.88.99.1/in",
        "https://" + "a" * 70 + ".example/in",
    ],
)
def test_unsafe_urls_are_refused(url: str) -> None:
    with pytest.raises(UnsafeDestinationError):
        pin_destination(url, resolver(PUBLIC))


@pytest.mark.parametrize(
    "addresses",
    [["127.0.0.1"], [PUBLIC, "192.168.1.1"], ["fe80::1"], ["not-an-ip"], []],
)
def test_hosts_resolving_to_non_public_addresses_are_refused(addresses: list[str]) -> None:
    with pytest.raises(UnsafeDestinationError):
        pin_destination("https://hooks.example.test/in", resolver(*addresses))


def test_a_valid_url_is_pinned_to_the_validated_address() -> None:
    pinned, host_header, server_name = pin_destination(
        "https://hooks.example.test/in?x=1", resolver(PUBLIC)
    )
    assert pinned == [f"https://{PUBLIC}:443/in?x=1"]
    assert (host_header, server_name) == ("hooks.example.test", "hooks.example.test")
    pinned, host_header, _ = pin_destination("https://hooks.example.test:443/in", resolver(PUBLIC))
    assert pinned == [f"https://{PUBLIC}:443/in"]
    assert host_header == "hooks.example.test"
    _, _, server_name = pin_destination("https://bücher.example/in", resolver(PUBLIC))
    assert server_name == "xn--bcher-kva.example"
    pinned, _, _ = pin_destination("https://hooks.example.test/in", resolver("2606:4700::1111"))
    assert pinned == ["https://[2606:4700::1111]:443/in"]
    pinned, host_header, server_name = pin_destination("https://[2606:4700::1111]/in", resolver())
    assert pinned == ["https://[2606:4700::1111]:443/in"]
    assert host_header == "[2606:4700::1111]"
    assert server_name == "2606:4700::1111"


def test_addresses_are_ordered_ipv4_first_and_capped() -> None:
    pinned, _, _ = pin_destination(
        "https://hooks.example.test/in",
        resolver("2606:4700::1111", "93.184.216.35", PUBLIC, "93.184.216.36", "93.184.216.37"),
    )
    assert pinned == [f"https://93.184.216.{n}:443/in" for n in (34, 35, 36, 37)]


def test_webhook_falls_back_to_the_next_address_only_when_nothing_was_sent() -> None:
    tried: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        if request.url.host == PUBLIC:
            raise httpx.ConnectError("unreachable", request=request)
        return httpx.Response(200)

    adapter = WebhookAdapter(
        "s" * 32,
        resolver=resolver("93.184.216.35", PUBLIC),
        transport=httpx.MockTransport(handle),
    )
    assert adapter.deliver(claim()) is DeliveryOutcome.SENT
    assert tried == [PUBLIC, "93.184.216.35"]

    def timeout(request: httpx.Request) -> httpx.Response:
        tried.append("read")
        raise httpx.ReadTimeout("slow", request=request)

    tried.clear()
    slow = WebhookAdapter(
        "s" * 32, resolver=resolver(PUBLIC, "93.184.216.35"), transport=httpx.MockTransport(timeout)
    )
    assert slow.deliver(claim()) is DeliveryOutcome.FAILED
    assert tried == ["read"]  # it may have been delivered: never send twice


def test_a_nat64_address_with_a_public_ipv4_is_allowed() -> None:
    pinned, _, _ = pin_destination("https://hooks.example.test/in", resolver("64:ff9b::5db8:d822"))
    assert pinned == ["https://[64:ff9b::5db8:d822]:443/in"]


def test_system_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    assert system_resolver("localhost", 443)  # resolves to loopback addresses
    with pytest.raises(UnsafeDestinationError):
        system_resolver("nonexistent.invalid", 443)


def webhook(handler: httpx.MockTransport | None = None, **kw: object) -> WebhookAdapter:
    return WebhookAdapter(
        "s" * 32,
        resolver=resolver(PUBLIC),
        transport=handler or ok_transport([]),
        **kw,  # type: ignore[arg-type]
    )


def ok_transport(seen: list[httpx.Request], status: int = 204) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    return httpx.MockTransport(handle)


def test_webhook_posts_a_signed_content_free_payload() -> None:
    seen: list[httpx.Request] = []
    adapter = webhook(ok_transport(seen))
    assert adapter.deliver(claim(channel=ReminderChannel.WEBHOOK)) is DeliveryOutcome.SENT
    (request,) = seen
    assert str(request.url) == f"https://{PUBLIC}/in"
    assert request.headers["host"] == "hooks.example.test"
    assert request.extensions["sni_hostname"] == "hooks.example.test"
    body = request.content
    assert json.loads(body) == {
        "reminder_id": "r-1",
        "goal_id": "g-1",
        "channel": "webhook",
        "message": "Check in now.",
        "due_at": "2026-03-01T09:00:00+00:00",
        "sent_at": "2026-03-01T09:05:00+00:00",
    }
    stamp = request.headers["x-lifecoach-timestamp"]
    assert stamp == str(int(NOW.timestamp()))
    assert request.headers["x-lifecoach-signature"] == sign("s" * 32, stamp, body)
    assert request.headers["x-lifecoach-signature"] != sign("t" * 32, stamp, body)


def test_webhook_outcomes() -> None:
    adapter = webhook()
    assert adapter.deliver(claim(webhook_url=None)) is DeliveryOutcome.NO_DESTINATION
    assert adapter.deliver(claim(webhook_url="https://127.0.0.1/x")) is DeliveryOutcome.REJECTED
    seen: list[httpx.Request] = []
    assert webhook(ok_transport(seen, 500)).deliver(claim()) is DeliveryOutcome.FAILED
    assert webhook(ok_transport(seen, 302)).deliver(claim()) is DeliveryOutcome.FAILED
    assert len(seen) == 2  # the redirect was not followed

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    assert webhook(httpx.MockTransport(refuse)).deliver(claim()) is DeliveryOutcome.FAILED


# --- worker ------------------------------------------------------------------------------------


class FakeRepository(DispatchRepository):
    def __init__(self, batches: list[list[Claim]]) -> None:
        self.batches = batches
        self.asked: list[tuple[set[ReminderChannel], int]] = []

    def claim_due(self, channels: Collection[ReminderChannel], limit: int) -> list[Claim]:
        self.asked.append((set(channels), limit))
        return self.batches.pop(0) if self.batches else []


class FakeAdapter:
    def __init__(self, channel: ReminderChannel, outcome: DeliveryOutcome | Exception) -> None:
        self.channel = channel
        self.outcome = outcome
        self.delivered: list[str] = []

    def deliver(self, item: Claim) -> DeliveryOutcome:
        self.delivered.append(item.reminder_id)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_worker_routes_each_claim_to_its_channel_and_counts_outcomes() -> None:
    email = FakeAdapter(ReminderChannel.EMAIL, DeliveryOutcome.SENT)
    hook = FakeAdapter(ReminderChannel.WEBHOOK, DeliveryOutcome.NO_DESTINATION)
    repository = FakeRepository(
        [
            [
                claim(reminder_id="a"),
                claim(reminder_id="b", channel=ReminderChannel.WEBHOOK),
                claim(reminder_id="c"),
            ]
        ]
    )
    report = DeliveryWorker(repository, [email, hook], batch_size=7).run_once()
    assert repository.asked == [({ReminderChannel.EMAIL, ReminderChannel.WEBHOOK}, 7)]
    assert (email.delivered, hook.delivered) == (["a", "c"], ["b"])
    assert report.claimed == 3
    assert report.count(DeliveryOutcome.SENT) == 2
    assert report.count(DeliveryOutcome.NO_DESTINATION) == 1
    assert report.count(DeliveryOutcome.FAILED) == 0


def test_stopping_mid_batch_sends_nothing_further() -> None:
    adapter = FakeAdapter(ReminderChannel.EMAIL, DeliveryOutcome.SENT)
    stop = threading.Event()
    stop.set()
    repository = FakeRepository([[claim(reminder_id="a")]])
    report = DeliveryWorker(repository, [adapter]).run_once(stop)
    assert adapter.delivered == []
    assert report.failed == 1


def test_a_crashing_adapter_does_not_stop_the_batch() -> None:
    crashing = FakeAdapter(ReminderChannel.EMAIL, RuntimeError("bug"))
    repository = FakeRepository([[claim(reminder_id="a"), claim(reminder_id="b")]])
    report = DeliveryWorker(repository, [crashing]).run_once()
    assert crashing.delivered == ["a", "b"]
    assert report.count(DeliveryOutcome.FAILED) == 2


def test_run_forever_polls_until_stopped_and_survives_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stop = threading.Event()
    adapter = FakeAdapter(ReminderChannel.EMAIL, DeliveryOutcome.SENT)

    class Flaky(FakeRepository):
        calls = 0

        def claim_due(self, channels: Collection[ReminderChannel], limit: int) -> list[Claim]:
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("database blip")
            if Flaky.calls == 2:
                return [claim(reminder_id="a"), claim(reminder_id="b")]  # full batch: no sleep
            if Flaky.calls == 3:
                return []
            stop.set()
            return []

    waits: list[float] = []
    stop.wait = lambda timeout=None: waits.append(timeout) or False  # type: ignore[method-assign,assignment]
    DeliveryWorker(Flaky([]), [adapter], batch_size=2).run_forever(5, stop)
    assert Flaky.calls == 4
    assert waits == [5, 5, 5]  # not after the full batch
    assert "Delivery pass failed" in caplog.text
    assert adapter.delivered == ["a", "b"]


# --- wiring ------------------------------------------------------------------------------------


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_adapters_follow_the_configuration() -> None:
    assert configured_adapters(settings()) == []
    both = configured_adapters(
        settings(
            smtp_host="mail.example.test",
            mail_from="c@example.test",
            webhook_signing_secret="k" * 16,
        )
    )
    assert {a.channel for a in both} == {ReminderChannel.EMAIL, ReminderChannel.WEBHOOK}
    only_hook = configured_adapters(settings(webhook_signing_secret="k" * 16))
    assert [a.channel for a in only_hook] == [ReminderChannel.WEBHOOK]


def test_smtp_settings_must_be_complete_and_safe() -> None:
    with pytest.raises(ValueError, match="mail_from"):
        settings(smtp_host="mail.example.test")
    with pytest.raises(ValueError, match="mail_from"):
        settings(mail_from="c@example.test")
    with pytest.raises(ValueError, match="smtp_password"):
        settings(smtp_username="me")
    with pytest.raises(ValueError, match="STARTTLS"):
        settings(smtp_username="me", smtp_password="pw", smtp_starttls=False)
    with pytest.raises(ValueError, match="webhook_signing_secret"):
        settings(webhook_signing_secret="short")
    assert "k" * 16 not in repr(settings(webhook_signing_secret="k" * 16))


def test_build_worker_needs_a_channel_and_a_confined_role(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(NothingToDeliverError):
        build_worker(settings(), object())  # type: ignore[arg-type]
    checked: list[str] = []
    monkeypatch.setattr(build_module, "verify_rls_enforced", lambda s, role: checked.append(role))
    worker = build_worker(settings(webhook_signing_secret="k" * 16), object())  # type: ignore[arg-type]
    assert checked == ["lifecoach_dispatcher"]
    assert isinstance(worker, DeliveryWorker)

    def refuse(*_: object) -> None:
        raise RlsNotEnforcedError("role is a bypass role")

    monkeypatch.setattr(build_module, "verify_rls_enforced", refuse)
    with pytest.raises(RlsNotEnforcedError):
        build_worker(settings(webhook_signing_secret="k" * 16), object())  # type: ignore[arg-type]


def test_building_the_worker_silences_http_client_url_logging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logging.getLogger("httpx").setLevel(logging.INFO)
    monkeypatch.setattr(build_module, "verify_rls_enforced", lambda s, role: None)
    build_worker(settings(webhook_signing_secret="k" * 16), object())  # type: ignore[arg-type]
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


class StubWorker:
    def __init__(self) -> None:
        self.interval: float | None = None
        self.interrupt = False

    failed = 0

    def run_once(self) -> object:
        return type(
            "Report",
            (),
            {"claimed": 3, "failed": self.failed, "outcomes": {DeliveryOutcome.SENT: 3}},
        )()

    def run_forever(self, interval: float, stop: threading.Event) -> None:
        self.interval = interval
        if self.interrupt:
            raise KeyboardInterrupt


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> StubWorker:
    worker = StubWorker()
    monkeypatch.setattr(run_module, "make_engine", lambda s: object())
    monkeypatch.setattr(run_module, "make_session_factory", lambda e: object())
    monkeypatch.setattr(run_module, "build_worker", lambda s, f: worker)
    monkeypatch.setattr(run_module.signal, "signal", lambda *a: None)
    return worker


def test_deliver_reminders_once_and_forever(
    stub: StubWorker, capsys: pytest.CaptureFixture[str]
) -> None:
    config = settings(delivery_interval_seconds=7)
    assert run_module.deliver_reminders(once=True, settings=config) == 0
    assert "Claimed 3 reminder(s): sent=3." in capsys.readouterr().out
    stub.failed = 1
    assert run_module.deliver_reminders(once=True, settings=config) == 1  # cron can see failures
    stub.failed = 0
    assert run_module.deliver_reminders(once=False, settings=config) == 0
    assert stub.interval == 7
    stub.interrupt = True
    assert run_module.deliver_reminders(once=False, settings=config) == 0


def test_deliver_reminders_reports_configuration_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_module, "make_engine", lambda s: object())
    monkeypatch.setattr(run_module, "make_session_factory", lambda e: object())
    assert run_module.deliver_reminders(once=True, settings=settings()) == 1
    assert "LIFECOACH_SMTP_HOST" in capsys.readouterr().err


def test_the_default_settings_are_used_when_none_are_given(
    monkeypatch: pytest.MonkeyPatch, stub: StubWorker
) -> None:
    monkeypatch.setattr(run_module, "get_settings", settings)
    assert run_module.deliver_reminders(once=True) == 0


def test_the_cli_command_runs_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(cli, "deliver_reminders", lambda once: calls.append(once) or 0)
    assert cli.main(["deliver-reminders", "--once"]) == 0
    assert cli.main(["deliver-reminders"]) == 0
    assert calls == [True, False]
