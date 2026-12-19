"""Webhook channel: a signed JSON POST to the user's https endpoint, guarded against SSRF.

The endpoint is user-supplied, so before sending we require https and no embedded credentials,
resolve the host and refuse unless *every* address is globally routable, then connect to the
validated IP itself (Host header and TLS server name kept), so DNS cannot change the answer
between the check and the connection. Redirects are never followed.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from lifecoach.delivery.outcome import DeliveryOutcome
from lifecoach.reminders import ReminderChannel
from lifecoach.storage.dispatch import Claim

HTTPS_PORT = 443
_LOG = logging.getLogger(__name__)
Resolver = Callable[[str, int], list[str]]


class UnsafeDestinationError(ValueError):
    """The webhook URL must not be called."""


def system_resolver(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to (A and AAAA)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise UnsafeDestinationError("host does not resolve") from None
    return sorted({str(info[4][0]) for info in infos})


MAX_ADDRESSES = 4


def pin_destination(url: str, resolve: Resolver) -> tuple[list[str], str, str]:
    """Validate ``url``; return ``(pinned_urls, host_header, tls_server_name)``.

    One pinned URL per validated address (IPv4 first, at most four), so a dead address can fall
    back to the next.
    """
    parts = urlsplit(url)
    try:
        port = parts.port if parts.port is not None else HTTPS_PORT
    except ValueError:
        raise UnsafeDestinationError("bad port") from None
    if port != HTTPS_PORT:
        raise UnsafeDestinationError("only port 443 is allowed")
    host = parts.hostname
    if parts.scheme != "https" or not host:
        raise UnsafeDestinationError("only https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise UnsafeDestinationError("credentials in the URL are not allowed")
    host = _ascii_host(host)
    addresses = [host] if _is_ip(host) else resolve(host, port)
    if not addresses:
        raise UnsafeDestinationError("host does not resolve")
    if not all(_is_public(address) for address in addresses):
        raise UnsafeDestinationError("host resolves to a non-public address")
    ordered = sorted(addresses, key=lambda address: (":" in address, address))[:MAX_ADDRESSES]
    pinned = [
        parts._replace(netloc=f"{f'[{a}]' if ':' in a else a}:{port}").geturl() for a in ordered
    ]
    hostport = f"[{host}]" if ":" in host else host
    return pinned, hostport, host


def _ascii_host(host: str) -> str:
    if _is_ip(host):
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise UnsafeDestinationError("invalid host name") from None


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


_EMBEDDING_V6 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))
_NEVER = (
    ipaddress.ip_network("fec0::/10"),  # deprecated site-local
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("192.88.99.0/24"),  # 6to4 relay anycast
)


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in net for net in _EMBEDDING_V6):  # NAT64 / IPv4-compatible: judge the IPv4
            return _is_public(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
    if any(ip in net for net in _NEVER if net.version == ip.version):
        return False
    return ip.is_global and not ip.is_multicast


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """``sha256=<hex>`` HMAC over ``timestamp + "." + body``."""
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


class WebhookAdapter:
    """POSTs ``{reminder_id, goal_id, channel, message, due_at, sent_at}`` as signed JSON."""

    channel = ReminderChannel.WEBHOOK

    def __init__(
        self,
        secret: str,
        timeout: float = 10.0,
        resolver: Resolver = system_resolver,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """``secret`` signs payloads; ``transport`` and ``resolver`` are injectable for tests."""
        self._secret = secret
        self._timeout = timeout
        self._resolve = resolver
        self._transport = transport

    def _post(self, url: str, body: bytes, headers: dict[str, str], server_name: str) -> int:
        with (
            httpx.Client(
                transport=self._transport,
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client,
            # Streamed and never read: a hostile endpoint cannot make us buffer its answer.
            client.stream(
                "POST",
                url,
                content=body,
                headers=headers,
                extensions={"sni_hostname": server_name},
            ) as response,
        ):
            return response.status_code

    def deliver(self, claim: Claim) -> DeliveryOutcome:
        """Send the signed payload; any non-2xx or transport error is ``FAILED``, never raised."""
        if not claim.webhook_url:
            return DeliveryOutcome.NO_DESTINATION
        try:
            pinned, host_header, server_name = pin_destination(claim.webhook_url, self._resolve)
        except UnsafeDestinationError as error:
            _LOG.warning("Webhook for reminder %s rejected: %s.", claim.reminder_id, error)
            return DeliveryOutcome.REJECTED
        body = json.dumps(_payload(claim), separators=(",", ":"), sort_keys=True).encode()
        timestamp = str(int(claim.claimed_at.timestamp()))
        headers = {
            "Host": host_header,
            "Content-Type": "application/json",
            "User-Agent": "lifecoach-delivery/1",
            "X-LifeCoach-Timestamp": timestamp,
            "X-LifeCoach-Signature": sign(self._secret, timestamp, body),
        }
        status = None
        for target in pinned:
            try:
                status = self._post(target, body, headers, server_name)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue  # nothing was sent: try the next validated address
            except httpx.HTTPError as error:
                _LOG.warning(
                    "Webhook for reminder %s failed: %s.", claim.reminder_id, type(error).__name__
                )
                return DeliveryOutcome.FAILED
            break
        if status is None:
            _LOG.warning(
                "Webhook for reminder %s: no address accepted a connection.", claim.reminder_id
            )
            return DeliveryOutcome.FAILED
        success = 200 <= status < 300  # noqa: PLR2004
        if not success:
            _LOG.warning("Webhook for reminder %s answered %s.", claim.reminder_id, status)
            return DeliveryOutcome.FAILED
        return DeliveryOutcome.SENT


def _payload(claim: Claim) -> dict[str, str | None]:
    return {
        "reminder_id": claim.reminder_id,
        "goal_id": claim.goal_id,
        "channel": claim.channel.value,
        "message": claim.message,
        "due_at": claim.due_at.isoformat(),
        "sent_at": claim.claimed_at.isoformat(),
    }
