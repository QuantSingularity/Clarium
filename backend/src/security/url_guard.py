"""
Reject webhook targets that point inside the network.

Hosts listed in WEBHOOK_ALLOWED_PRIVATE_HOSTS are trusted. A DNS answer can
still change between this check and the request (rebinding), so production
deployments should also restrict egress at the network level.
"""

import asyncio
import ipaddress
import socket
from typing import List
from urllib.parse import urlsplit

import httpx

from ..config import settings


async def resolve_host(host: str) -> List[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, None, type=socket.SOCK_STREAM
    )
    return [info[4][0] for info in infos]


async def validate_webhook_url(url: str) -> None:
    """Raise ValueError if the URL is not a safe delivery target."""
    if not url.isprintable():
        raise ValueError("Webhook URL must not contain control characters")
    try:
        httpx.URL(url)  # the client that will deliver must accept it
    except httpx.InvalidURL as error:
        raise ValueError(f"Invalid webhook URL: {error}") from error
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Webhook URL must be an absolute http or https URL")
    _ = parts.port  # raises ValueError when out of range
    if parts.username or parts.password:
        raise ValueError("Webhook URL must not contain credentials")
    host = parts.hostname.lower()
    if host in settings.private_webhook_hosts:
        return
    try:
        addresses = await resolve_host(host)
    except OSError as error:
        raise ValueError(f"Cannot resolve webhook host {host}") from error
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise ValueError("Webhook URL resolves to a private or reserved address")
