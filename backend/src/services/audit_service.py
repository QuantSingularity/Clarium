"""
Clarium Audit Trail Service

Append only compliance log with tamper evidence:
  * events are spread over CHAIN_COUNT independent hash chains, chosen by entity,
    so writers for different entities rarely wait for each other
  * every event carries an HMAC over its content and the previous event's hash
  * each chain has a head row holding its event count and last hash, itself HMAC'd
  * verification checks content, linkage and heads, so edits, insertions,
    reordering and deletions (including truncation) are reported

Limit: someone holding database write access and an old copy of the head rows
could roll the log back. Export the heads to external storage if that matters.
"""

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import AuditChainHead, AuditEvent

logger = logging.getLogger("clarium.audit")

# Fixed: changing it would move entities between chains.
CHAIN_COUNT = 16
VERIFY_BATCH = 1000


class AuditIntegrityError(RuntimeError):
    """Raised when a chain head is missing or has been altered."""


def chain_for(entity_type: str, entity_id: str) -> int:
    digest = hashlib.sha256(f"{entity_type}:{entity_id}".encode()).digest()
    return digest[0] % CHAIN_COUNT


def _mac(content: str) -> str:
    return hmac.new(
        settings.secret_key.encode(), content.encode(), hashlib.sha256
    ).hexdigest()


def _head_mac(chain_id: int, count: int, last_hash: Optional[str]) -> str:
    return _mac(f"head:{chain_id}:{count}:{last_hash or ''}")


def _compute_hash(
    entity_type: str,
    entity_id: str,
    event_type: str,
    actor_id: Optional[str],
    payload: Dict[str, Any],
    created_at: datetime,
    prev_hash: Optional[str],
    ip_address: Optional[str] = None,
) -> str:
    # SQLite returns naive datetimes; PostgreSQL may use another session zone.
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)

    content = json.dumps(
        {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "event_type": event_type,
            "actor_id": actor_id,
            "payload": payload,
            "created_at": created_at.astimezone(timezone.utc).isoformat(),
            "prev_hash": prev_hash or "",
            "ip_address": str(ip_address or ""),
        },
        sort_keys=True,
    )
    return _mac(content)


async def ensure_chain_heads(db: AsyncSession) -> None:
    """
    Create all heads for a brand new log. If any head or event already exists,
    nothing is created, so a deleted head stays visibly missing.
    """
    if await db.scalar(select(func.count(AuditEvent.id))):
        return
    if await db.scalar(select(func.count(AuditChainHead.id))):
        return
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    await db.execute(
        dialect.insert(AuditChainHead)
        .values(
            [
                {"id": i, "event_count": 0, "head_mac": _head_mac(i, 0, None)}
                for i in range(CHAIN_COUNT)
            ]
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )


async def log_event(
    db: AsyncSession,
    entity_type: str,
    entity_id: str,
    event_type: str,
    payload: Dict[str, Any],
    actor_id: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> AuditEvent:
    """
    Append an audit event inside the caller's transaction.

    The chain stays locked until commit, so call this last, and only once per
    transaction (two chains in one transaction could deadlock).
    """
    chain_id = chain_for(entity_type, entity_id)
    head_filter = AuditChainHead.id == chain_id
    row = (
        await db.execute(
            update(AuditChainHead)
            .where(head_filter)
            .values(event_count=AuditChainHead.event_count + 1)
            .returning(
                AuditChainHead.event_count,
                AuditChainHead.last_hash,
                AuditChainHead.head_mac,
            )
        )
    ).one_or_none()
    if row is None or not hmac.compare_digest(
        row.head_mac, _head_mac(chain_id, row.event_count - 1, row.last_hash)
    ):
        raise AuditIntegrityError("Audit chain head is missing or has been altered")

    created_at = datetime.now(timezone.utc)
    this_hash = _compute_hash(
        entity_type,
        entity_id,
        event_type,
        actor_id,
        payload,
        created_at,
        row.last_hash,
        ip_address,
    )
    event = AuditEvent(
        chain_id=chain_id,
        entity_type=entity_type,
        entity_id=entity_id,
        event_type=event_type,
        actor_id=actor_id,
        payload=payload,
        ip_address=ip_address,
        prev_hash=row.last_hash,
        this_hash=this_hash,
        created_at=created_at,
    )
    db.add(event)
    await db.execute(
        update(AuditChainHead)
        .where(head_filter)
        .values(
            last_hash=this_hash,
            head_mac=_head_mac(chain_id, row.event_count, this_hash),
        )
    )
    await db.flush()
    logger.info("Audit: [%s] entity=%s:%s", event_type, entity_type, entity_id)
    return event


async def verify_chain(db: AsyncSession) -> Dict[str, Any]:
    """
    Verify content, linkage and heads of the whole log without blocking writers.

    Must be the first use of the session: PostgreSQL reads one consistent
    snapshot for the whole scan.
    """
    if db.get_bind().dialect.name == "postgresql":
        await db.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    heads = {
        row.id: row
        for row in await db.execute(
            select(
                AuditChainHead.id,
                AuditChainHead.event_count,
                AuditChainHead.last_hash,
                AuditChainHead.head_mac,
            )
        )
    }
    violations = []
    counts = [0] * CHAIN_COUNT
    previous: list = [None] * CHAIN_COUNT
    checked = 0
    last_id = 0
    while True:
        batch = (
            (
                await db.execute(
                    select(AuditEvent)
                    .where(AuditEvent.id > last_id)
                    .order_by(AuditEvent.id)
                    .limit(VERIFY_BATCH)
                )
            )
            .scalars()
            .all()
        )
        if not batch:
            break
        for event in batch:
            chain_id = chain_for(event.entity_type, event.entity_id)
            if event.chain_id != chain_id:
                violations.append({"id": event.id, "reason": "wrong_chain"})
            if event.prev_hash != previous[chain_id]:
                violations.append({"id": event.id, "reason": "broken_link"})
            expected = _compute_hash(
                event.entity_type,
                event.entity_id,
                event.event_type,
                event.actor_id,
                event.payload,
                event.created_at,
                event.prev_hash,
                event.ip_address,
            )
            if expected != event.this_hash:
                violations.append({"id": event.id, "reason": "content_mismatch"})
            previous[chain_id] = event.this_hash
            counts[chain_id] += 1
            checked += 1
        last_id = batch[-1].id
        db.expunge_all()

    for chain_id in range(CHAIN_COUNT):
        head = heads.get(chain_id)
        if head is None:
            reason = "head_missing"
        elif head.head_mac != _head_mac(chain_id, head.event_count, head.last_hash):
            reason = "head_altered"
        elif (head.event_count, head.last_hash) != (
            counts[chain_id],
            previous[chain_id],
        ):
            reason = "events_missing_or_added"
        else:
            continue
        violations.append({"id": None, "chain": chain_id, "reason": reason})

    return {"valid": not violations, "checked": checked, "violations": violations}
