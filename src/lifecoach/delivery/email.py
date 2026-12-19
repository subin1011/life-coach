"""Email channel: plain text over SMTP, the sender injected so tests need no server."""

from __future__ import annotations

import logging
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid

from lifecoach.delivery.outcome import DeliveryOutcome
from lifecoach.reminders import ReminderChannel
from lifecoach.storage.dispatch import Claim

_LOG = logging.getLogger(__name__)
SUBJECT = "Life Coach reminder"
SmtpSend = Callable[[EmailMessage], None]


@dataclass(frozen=True)
class SmtpConfig:
    """Where and how to send; ``repr`` hides the password."""

    host: str
    port: int = 587
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    starttls: bool = True
    timeout: float = 10.0


def smtp_sender(config: SmtpConfig) -> SmtpSend:
    """A sender that opens one SMTP connection per message (reminders are low volume)."""

    def send(message: EmailMessage) -> None:
        with smtplib.SMTP(config.host, config.port, timeout=config.timeout) as smtp:
            if config.starttls:
                smtp.starttls(context=ssl.create_default_context())
            if config.username and config.password:
                smtp.login(config.username, config.password)
            smtp.send_message(message)

    return send


class EmailAdapter:
    """Emails the reminder text to the owner's address."""

    channel = ReminderChannel.EMAIL

    def __init__(self, send: SmtpSend, sender: str) -> None:
        """Send through ``send`` from the address ``sender``."""
        self._send = send
        self._sender = sender

    def deliver(self, claim: Claim) -> DeliveryOutcome:
        """Email ``claim.message``; header or transport problems become outcomes, never raises."""
        if not claim.email:
            return DeliveryOutcome.NO_DESTINATION
        if len(getaddresses([claim.email])) != 1:
            return DeliveryOutcome.REJECTED
        try:
            message = EmailMessage()
            message["From"] = self._sender
            message["To"] = claim.email
            message["Subject"] = SUBJECT
            message["Date"] = formatdate(claim.claimed_at.timestamp())
            message["Message-ID"] = make_msgid(domain="lifecoach.invalid")
            message.set_content(claim.message)
        except (ValueError, TypeError):
            return DeliveryOutcome.REJECTED
        try:
            self._send(message)
        except (OSError, smtplib.SMTPException) as error:
            _LOG.warning(
                "Email for reminder %s failed: %s.", claim.reminder_id, type(error).__name__
            )
            return DeliveryOutcome.FAILED
        return DeliveryOutcome.SENT
