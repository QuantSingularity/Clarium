"""
Admin Router
GET /admin/stats     - Dashboard summary counts
GET /admin/sanctions - Whether the sanctions list is usable
GET /admin/pep/list  - View PEP list
POST /admin/pep      - Add PEP entry
"""

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models import AMLCheck, AuditEvent, KYCSubmission, PEPEntry
from ..schemas import PEPCreateRequest
from ..security.auth import Principal, require_admin
from ..services.audit_service import log_event
from ..services.sanctions import POSSIBLE_MATCH, list_status
from .dependencies import client_ip

router = APIRouter(dependencies=[Depends(require_admin)])


@router.get("/stats")
async def get_stats(db: AsyncSession = Depends(get_db)):
    """
    Dashboard summary: KYC counts by status, AML flag counts,
    recent audit events count, 24h activity.
    """
    # KYC counts by status
    kyc_result = await db.execute(
        select(
            KYCSubmission.status, func.count(KYCSubmission.id).label("count")
        ).group_by(KYCSubmission.status)
    )
    kyc_counts = {row.status: row.count for row in kyc_result}

    sanctions_review = await db.scalar(
        select(func.count(KYCSubmission.id)).where(
            KYCSubmission.status == "review",
            KYCSubmission.sanctions_status == POSSIBLE_MATCH,
        )
    )

    # AML counts
    aml_total = await db.execute(select(func.count(AMLCheck.id)))
    aml_flag = await db.execute(
        select(func.count(AMLCheck.id)).where(AMLCheck.flagged.is_(True))
    )
    aml_pep = await db.execute(
        select(func.count(AMLCheck.id)).where(AMLCheck.pep_match.is_(True))
    )

    # Audit events in last 24h
    since_24h = datetime.now(timezone.utc) - timedelta(hours=24)
    audit_24h = await db.execute(
        select(func.count(AuditEvent.id)).where(AuditEvent.created_at >= since_24h)
    )

    return {
        "kyc": {
            "total": sum(kyc_counts.values()),
            "by_status": kyc_counts,
            "pending": kyc_counts.get("pending", 0),
            "review": kyc_counts.get("review", 0),
            "verified": kyc_counts.get("verified", 0),
            "rejected": kyc_counts.get("rejected", 0),
            "sanctions_review": sanctions_review,
        },
        "aml": {
            "total": aml_total.scalar_one(),
            "flagged": aml_flag.scalar_one(),
            "pep_matches": aml_pep.scalar_one(),
        },
        "audit": {
            "events_last_24h": audit_24h.scalar_one(),
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/sanctions")
async def sanctions_list_status():
    """Version, age and size of the sanctions list, or why it cannot be used."""
    return await asyncio.to_thread(list_status)


@router.get("/pep/list")
async def list_pep(
    limit: int = Query(100, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """View the current PEP (Politically Exposed Persons) list."""
    result = await db.execute(
        select(PEPEntry).order_by(PEPEntry.added_at.desc()).limit(limit)
    )
    entries = result.scalars().all()
    return [
        {
            "id": e.id,
            "full_name": e.full_name,
            "aliases": e.aliases,
            "country": e.country,
            "position": e.position,
            "risk_level": e.risk_level,
            "source": e.source,
            "added_at": e.added_at,
        }
        for e in entries
    ]


@router.post("/pep", status_code=201)
async def add_pep_entry(
    body: PEPCreateRequest,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Add an entry to the PEP list."""
    entry = PEPEntry(**body.model_dump())
    db.add(entry)
    await db.flush()
    await log_event(
        db,
        entity_type="admin",
        entity_id=f"pep:{entry.id}",
        event_type="pep.added",
        payload={"full_name": entry.full_name},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
    return {"id": entry.id, "full_name": entry.full_name, "status": "added"}


@router.delete("/pep/{pep_id}", status_code=204)
async def remove_pep_entry(
    pep_id: int,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    entry = await db.get(PEPEntry, pep_id)
    if not entry:
        raise HTTPException(404, f"PEP entry #{pep_id} not found")
    await db.delete(entry)
    await log_event(
        db,
        entity_type="admin",
        entity_id=f"pep:{pep_id}",
        event_type="pep.removed",
        payload={"full_name": entry.full_name},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
