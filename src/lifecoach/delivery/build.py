"""Wire a :class:`DeliveryWorker` from settings (adapters for the channels that are configured)."""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session, sessionmaker

from lifecoach.delivery.email import EmailAdapter, SmtpConfig, smtp_sender
from lifecoach.delivery.outcome import ChannelAdapter
from lifecoach.delivery.webhook import WebhookAdapter
from lifecoach.delivery.worker import DeliveryWorker
from lifecoach.settings import Settings
from lifecoach.storage.isolation import verify_rls_enforced
from lifecoach.storage.postgres_dispatch import DISPATCHER_ROLE, PostgresDispatchRepository


class NothingToDeliverError(RuntimeError):
    """Neither email nor webhook delivery is configured."""


def configured_adapters(settings: Settings) -> list[ChannelAdapter]:
    """Adapters for the channels ``settings`` configures."""
    adapters: list[ChannelAdapter] = []
    if settings.smtp_host and settings.mail_from:
        config = SmtpConfig(
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_username,
            settings.smtp_password,
            settings.smtp_starttls,
            settings.delivery_timeout_seconds,
        )
        adapters.append(EmailAdapter(smtp_sender(config), settings.mail_from))
    if settings.webhook_signing_secret:
        adapters.append(
            WebhookAdapter(settings.webhook_signing_secret, settings.delivery_timeout_seconds)
        )
    return adapters


def build_worker(settings: Settings, sessions: sessionmaker[Session]) -> DeliveryWorker:
    """The production worker; refuses to start unless the dispatcher role is properly bound.

    Raises :class:`NothingToDeliverError` without any channel and
    :class:`~lifecoach.storage.RlsNotEnforcedError` if the database would not confine the role.
    """
    # httpx logs every request URL at INFO, and webhook URLs may carry secret tokens.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    adapters = configured_adapters(settings)
    if not adapters:
        raise NothingToDeliverError(
            "Configure LIFECOACH_SMTP_HOST + LIFECOACH_MAIL_FROM and/or "
            "LIFECOACH_WEBHOOK_SIGNING_SECRET."
        )
    verify_rls_enforced(sessions, DISPATCHER_ROLE)
    logging.getLogger(__name__).info(
        "Delivering channels: %s.", ", ".join(sorted(a.channel.value for a in adapters))
    )
    return DeliveryWorker(
        PostgresDispatchRepository(sessions), adapters, settings.delivery_batch_size
    )
