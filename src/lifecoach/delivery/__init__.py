"""Push delivery (T33): claim due reminders, send them over email or webhook."""

from lifecoach.delivery.email import EmailAdapter, SmtpConfig, smtp_sender
from lifecoach.delivery.outcome import ChannelAdapter, DeliveryOutcome
from lifecoach.delivery.webhook import UnsafeDestinationError, WebhookAdapter, sign
from lifecoach.delivery.worker import DeliveryReport, DeliveryWorker

__all__ = [
    "ChannelAdapter",
    "DeliveryOutcome",
    "DeliveryReport",
    "DeliveryWorker",
    "EmailAdapter",
    "SmtpConfig",
    "UnsafeDestinationError",
    "WebhookAdapter",
    "sign",
    "smtp_sender",
]
