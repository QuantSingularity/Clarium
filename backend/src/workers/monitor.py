"""
Publishes gauges about stored state and re-verifies the audit log on a schedule.
Runs inside the webhook worker process.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone

from prometheus_client import Gauge
from sqlalchemy import func, select

from ..config import settings
from ..database import AsyncSessionLocal
from ..models import AMLCheck, KYCSubmission, WebhookDelivery
from ..services.audit_service import verify_chain
from ..services.rule_engine import get_rule_engine

logger = logging.getLogger("clarium.monitor")

COLLECT_SECONDS = 30
RETRY_FAILED_VERIFICATION_SECONDS = 60
OPEN_CASES = ("flagged", "under_review", "escalated", "blocked")

AUDIT_VALID = Gauge("clarium_audit_chain_valid", "1 if the audit log verifies")
AUDIT_VERIFIED_AT = Gauge(
    "clarium_audit_last_verified_timestamp_seconds", "When the log last verified"
)
WEBHOOKS = Gauge("clarium_webhook_deliveries", "Stored deliveries", ["status"])
KYC_REVIEW_BACKLOG = Gauge("clarium_kyc_pending_review", "Applications in review")
KYC_REVIEW_AGE = Gauge(
    "clarium_kyc_oldest_review_age_seconds", "Age of the oldest application in review"
)
AML_OPEN_CASES = Gauge("clarium_aml_open_cases", "Cases awaiting a decision")
RULES_UNAPPROVED = Gauge(
    "clarium_rules_unapproved", "Rule sets without a compliance approval"
)
# Unknown until the first check, so neither audit alert fires on startup.
AUDIT_VALID.set(float("nan"))
AUDIT_VERIFIED_AT.set_to_current_time()


async def verify_audit_log() -> bool:
    async with AsyncSessionLocal() as db:
        report = await verify_chain(db)
    AUDIT_VALID.set(1 if report["valid"] else 0)
    if report["valid"]:
        AUDIT_VERIFIED_AT.set_to_current_time()
    else:
        logger.critical("Audit log failed verification: %s", report["violations"][:5])
    return report["valid"]


async def collect() -> None:
    async with AsyncSessionLocal() as db:
        deliveries = dict(
            (
                await db.execute(
                    select(WebhookDelivery.status, func.count()).group_by(
                        WebhookDelivery.status
                    )
                )
            ).all()
        )
        for status in ("pending", "retrying", "failed", "delivered"):
            WEBHOOKS.labels(status).set(deliveries.get(status, 0))

        backlog, oldest = (
            await db.execute(
                select(func.count(), func.min(KYCSubmission.updated_at)).where(
                    KYCSubmission.status == "review"
                )
            )
        ).one()
        KYC_REVIEW_BACKLOG.set(backlog)
        age = 0.0
        if oldest:
            oldest = oldest.replace(tzinfo=oldest.tzinfo or timezone.utc)
            age = (datetime.now(timezone.utc) - oldest).total_seconds()
        KYC_REVIEW_AGE.set(age)

        AML_OPEN_CASES.set(
            await db.scalar(select(func.count()).where(AMLCheck.status.in_(OPEN_CASES)))
        )
    engine = get_rule_engine()
    engine.list_jurisdictions()  # picks up file changes
    RULES_UNAPPROVED.set(len(engine.unapproved))


async def run() -> None:
    next_verification = 0.0
    while True:
        try:
            await collect()
            if time.monotonic() >= next_verification:
                # A failure is rechecked soon, so a transient one clears quickly.
                wait = (
                    settings.audit_verify_interval_seconds
                    if await verify_audit_log()
                    else RETRY_FAILED_VERIFICATION_SECONDS
                )
                next_verification = time.monotonic() + wait
        except Exception:
            logger.exception("Monitoring failed")
        await asyncio.sleep(COLLECT_SECONDS)
