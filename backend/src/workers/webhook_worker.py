"""
Clarium Webhook Worker

Polls for due deliveries. Rows are claimed with SKIP LOCKED, so several workers
can run without sending the same delivery twice.
"""

import asyncio
import logging
from datetime import datetime, timezone

from prometheus_client import start_http_server
from sqlalchemy import or_, select

from ..config import settings
from ..database import AsyncSessionLocal
from ..models import WebhookDelivery, WebhookRegistration
from ..services.webhook_service import deliver_webhook, record_failure
from . import monitor

logger = logging.getLogger("clarium.webhook-worker")

POLL_INTERVAL_SECONDS = 10
BATCH_SIZE = 50


async def _count_broken_attempt(delivery_id: int) -> None:
    """Record an attempt that could not be saved, so it cannot block the queue."""
    async with AsyncSessionLocal() as db:
        delivery = await db.get(WebhookDelivery, delivery_id, with_for_update=True)
        if delivery is None:
            return
        delivery.attempts = (delivery.attempts or 0) + 1
        record_failure(delivery)
        await db.commit()


async def process_one() -> bool:
    """Deliver one due webhook. Returns False when nothing is due."""
    async with AsyncSessionLocal() as db:
        delivery = (
            await db.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status.in_(["pending", "retrying"]),
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= datetime.now(timezone.utc),
                    ),
                )
                .order_by(WebhookDelivery.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if delivery is None:
            return False

        delivery_id = delivery.id
        try:
            webhook = await db.get(WebhookRegistration, delivery.webhook_id)
            if webhook is None or not webhook.is_active:
                delivery.status = "failed"
            else:
                await deliver_webhook(db, delivery, webhook)
            await db.commit()
        except Exception:
            logger.exception("Webhook delivery %s could not be processed", delivery_id)
            await db.rollback()
            await _count_broken_attempt(delivery_id)
        return True


async def process_pending() -> None:
    for _ in range(BATCH_SIZE):
        if not await process_one():
            break


async def run() -> None:
    logger.info("Clarium webhook worker started")
    start_http_server(settings.worker_metrics_port)
    monitoring = asyncio.create_task(monitor.run())
    while True:
        if monitoring.done():
            raise RuntimeError("Monitoring task stopped")
        try:
            await process_pending()
        except Exception:
            logger.exception("Webhook worker error")
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level="INFO")
    asyncio.run(run())
