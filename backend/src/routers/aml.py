"""AML transaction screening and case review."""

import logging
from datetime import datetime, timezone
from typing import Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..database import advisory_lock, get_db
from ..models import AMLCheck, KYCSubmission
from ..schemas import AMLCheckRequest, AMLCheckResponse
from ..security.auth import Principal, require_admin, require_service
from ..services import metrics
from ..services.aml_service import run_aml_check
from ..services.audit_service import log_event
from ..services.currency import ensure_rates
from ..services.webhook_service import queue_event
from .dependencies import client_ip, resolve_jurisdictions, rules_for

router = APIRouter()
logger = logging.getLogger("clarium.aml")

# Current case status to the statuses an administrator may move it to.
CASE_TRANSITIONS = {
    "flagged": {"under_review", "escalated", "cleared"},
    "under_review": {"escalated", "cleared"},
    "escalated": {"under_review", "cleared"},
    "blocked": {"escalated"},
}

_REPLAY_FIELDS = (
    "user_id",
    "currency",
    "source_country",
    "destination_country",
    "sender_name",
    "counterparty_name",
)


def _replay(
    existing: AMLCheck, body: AMLCheckRequest, requested: Dict[str, Dict]
) -> AMLCheck:
    """Return the earlier result for an identical retry, otherwise conflict."""
    same = (
        all(getattr(existing, f) == getattr(body, f) for f in _REPLAY_FIELDS)
        and abs(float(existing.amount) - body.amount) < 0.0001
        and set(requested) <= set(existing.jurisdiction.split(","))
    )
    if not same:
        raise HTTPException(409, "transaction_id was already used for different data")
    return existing


@router.post("/check", response_model=AMLCheckResponse, status_code=201)
async def aml_check(
    body: AMLCheckRequest,
    request: Request,
    requested: Dict[str, Dict] = Depends(resolve_jurisdictions),
    principal: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """Screen a transaction. Retrying the same request returns the same result."""
    by_transaction = select(AMLCheck).where(
        AMLCheck.transaction_id == body.transaction_id
    )

    # Lock order: transaction, user, audit head.
    await advisory_lock(db, f"aml:txn:{body.transaction_id}")
    customer = None
    if body.user_id:
        customer = (
            await db.execute(
                select(KYCSubmission.jurisdiction, KYCSubmission.status).where(
                    KYCSubmission.user_id == body.user_id
                )
            )
        ).one_or_none()
    # A service key must not learn about, or act for, a customer it cannot see.
    # This runs before the replay check, which also returns results.
    if (
        principal.role == "service"
        and customer
        and customer.jurisdiction not in principal.jurisdictions
    ):
        raise HTTPException(
            403, "This API key cannot screen transactions for this customer"
        )
    existing = (await db.execute(by_transaction)).scalar_one_or_none()
    if existing:
        return _replay(existing, body, requested)
    if settings.aml_require_kyc and not body.user_id:
        raise HTTPException(422, "user_id is required")
    rulesets = dict(requested)
    kyc_status = "not found" if settings.aml_require_kyc else None
    if body.user_id:
        await advisory_lock(db, f"aml:user:{body.user_id}")
        # The customer's own rules always apply, whatever the caller asked for.
        if customer:
            if customer.jurisdiction not in rulesets:
                rulesets[customer.jurisdiction] = rules_for(customer.jurisdiction)
            if settings.aml_require_kyc:
                kyc_status = customer.status
    codes = ",".join(sorted(rulesets))
    await ensure_rates()

    result = await run_aml_check(
        db, rulesets=rulesets, kyc_status=kyc_status, **body.model_dump()
    )
    check = AMLCheck(
        **body.model_dump(),
        jurisdiction=codes,
        amount_usd=result.amount_usd,
        risk_score=result.risk_score,
        flagged=result.flagged,
        flag_reasons=result.flag_reasons,
        pep_match=result.pep_match,
        pep_match_details=result.pep_details,
        pep_screened=result.pep_screened,
        status=result.status,
        checked_at=datetime.now(timezone.utc),
    )
    db.add(check)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(by_transaction)).scalar_one()
        return _replay(existing, body, requested)

    if result.flagged:
        await queue_event(
            db,
            "aml.flagged",
            {
                "transaction_id": body.transaction_id,
                "user_id": body.user_id,
                "risk_score": result.risk_score,
                "status": result.status,
                "flag_reasons": result.flag_reasons,
            },
        )
    await log_event(
        db,
        entity_type="aml",
        entity_id=body.transaction_id,
        event_type=f"aml.{result.status}",
        payload={
            "jurisdiction": codes,
            "amount": body.amount,
            "currency": body.currency,
            "risk_score": result.risk_score,
            "flag_reasons": result.flag_reasons,
            "pep_match": result.pep_match,
            "pep_screened": result.pep_screened,
        },
        ip_address=client_ip(request),
    )
    await db.commit()
    metrics.AML_CHECKS.labels(result.status).inc()
    return check


def _serialize(check: AMLCheck) -> Dict:
    return {
        "id": check.id,
        "transaction_id": check.transaction_id,
        "user_id": check.user_id,
        "amount": float(check.amount),
        "currency": check.currency,
        "source_country": check.source_country,
        "destination_country": check.destination_country,
        "jurisdiction": check.jurisdiction,
        "risk_score": check.risk_score,
        "flagged": check.flagged,
        "flag_reasons": check.flag_reasons,
        "pep_match": check.pep_match,
        "pep_match_details": check.pep_match_details,
        "pep_screened": check.pep_screened,
        "status": check.status,
        "checked_at": check.checked_at,
        "reviewed_at": check.reviewed_at,
        "reviewer_id": check.reviewer_id,
    }


@router.get("/flags", dependencies=[Depends(require_admin)])
async def list_flags(
    flagged_only: bool = Query(True),
    user_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    query = select(AMLCheck).order_by(AMLCheck.checked_at.desc())
    if flagged_only:
        query = query.where(AMLCheck.flagged.is_(True))
    if user_id:
        query = query.where(AMLCheck.user_id == user_id)
    rows = (await db.execute(query.limit(limit).offset(offset))).scalars().all()
    return [_serialize(row) for row in rows]


@router.get("/flags/{check_id}", dependencies=[Depends(require_admin)])
async def get_flag(check_id: int, db: AsyncSession = Depends(get_db)):
    check = await db.get(AMLCheck, check_id)
    if not check:
        raise HTTPException(404, f"AML check #{check_id} not found")
    return _serialize(check)


@router.patch("/review/{check_id}")
async def review_flag(
    check_id: int,
    status: Literal["under_review", "escalated", "cleared"],
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check = await db.get(AMLCheck, check_id, with_for_update=True)
    if not check:
        raise HTTPException(404, f"AML check #{check_id} not found")
    old_status = check.status
    if status not in CASE_TRANSITIONS.get(old_status, set()):
        raise HTTPException(409, f"Invalid transition: {old_status} to {status}")

    check.status = status
    check.reviewer_id = admin.name
    check.reviewed_at = datetime.now(timezone.utc)
    if status == "cleared":
        await queue_event(db, "aml.cleared", {"transaction_id": check.transaction_id})
    await log_event(
        db,
        entity_type="aml",
        entity_id=check.transaction_id,
        event_type=f"aml.{status}",
        payload={"old_status": old_status, "new_status": status},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
    return {"transaction_id": check.transaction_id, "status": status}
