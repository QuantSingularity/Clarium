"""Webhook queuing and HMAC signed delivery."""

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import WebhookDelivery, WebhookRegistration
from ..security.url_guard import validate_webhook_url

logger = logging.getLogger("clarium.webhook")


def _encode(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True).encode()


def _sign_payload(secret: str, payload: Dict[str, Any]) -> str:
    return hmac.new(secret.encode(), _encode(payload), hashlib.sha256).hexdigest()


def _storable(value: str) -> str:
    """A receiver controls this text. PostgreSQL rejects NUL and lone surrogates."""
    return value.encode("utf-8", "replace").decode("utf-8").replace("\x00", "")


def record_failure(delivery: WebhookDelivery) -> None:
    """Schedule the next attempt, or give up once the limit is reached."""
    if delivery.attempts >= settings.webhook_max_retries:
        delivery.status = "failed"
        return
    delay = settings.webhook_retry_backoff_seconds * 2 ** (delivery.attempts - 1)
    delivery.status = "retrying"
    delivery.next_retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)


async def queue_event(
    db: AsyncSession, event_type: str, payload: Dict[str, Any]
) -> int:
    """Queue a delivery for every active webhook subscribed to the event."""
    webhooks = (
        (
            await db.execute(
                select(WebhookRegistration).where(
                    WebhookRegistration.is_active.is_(True)
                )
            )
        )
        .scalars()
        .all()
    )
    queued = 0
    for webhook in webhooks:
        events = webhook.events or ["*"]
        if "*" in events or event_type in events:
            db.add(
                WebhookDelivery(
                    webhook_id=webhook.id,
                    event_type=event_type,
                    payload={
                        "event": event_type,
                        "data": payload,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    },
                    status="pending",
                )
            )
            queued += 1
    await db.flush()
    return queued


async def deliver_webhook(
    db: AsyncSession, delivery: WebhookDelivery, webhook: WebhookRegistration
) -> bool:
    """Make one delivery attempt and record the outcome on the delivery."""
    headers = {
        "Content-Type": "application/json",
        "X-Clarium-Event": delivery.event_type,
        "User-Agent": "Clarium-Webhook/0.2",
    }
    if webhook.secret:
        signature = _sign_payload(webhook.secret, delivery.payload)
        headers["X-Clarium-Signature"] = f"sha256={signature}"

    delivery.attempts = (delivery.attempts or 0) + 1
    try:
        await validate_webhook_url(webhook.url)
        async with httpx.AsyncClient(
            timeout=settings.webhook_timeout_seconds, follow_redirects=False
        ) as client:
            # Send exactly the bytes that were signed.
            response = await client.post(
                webhook.url, content=_encode(delivery.payload), headers=headers
            )
        delivery.response_code = response.status_code
        delivery.response_body = _storable(response.text[:500])
        if not response.is_success:
            raise ValueError(f"Non 2xx response: {response.status_code}")
    except Exception as error:  # no receiver may stop the queue
        logger.warning("Webhook delivery %s failed: %s", delivery.id, error)
        record_failure(delivery)
        return False

    delivery.status = "delivered"
    delivery.delivered_at = datetime.now(timezone.utc)
    return True
