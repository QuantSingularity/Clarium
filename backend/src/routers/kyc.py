"""KYC pipeline: submit, upload, status, review and queue."""

import hashlib
import hmac
import logging
import os
import uuid
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from cryptography.fernet import InvalidToken
from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..database import advisory_lock, get_db
from ..models import KYCSubmission
from ..schemas import KYCReviewRequest, KYCStatusResponse, KYCSubmitRequest
from ..security.auth import Principal, require_admin, require_service
from ..security.crypto import decrypt_bytes, encrypt_bytes
from ..services import metrics
from ..services.audit_service import log_event
from ..services.fraud import file_signals
from ..services.kyc_service import (
    age_on,
    compute_identity_score,
    decide_status,
    is_valid_transition,
    minimum_age_for,
)
from ..services.ocr import OCRUnavailable, UnreadableDocument, run_ocr
from ..services.rule_engine import get_rule_engine
from ..services.sanctions import (
    CLEAR,
    POSSIBLE_MATCH,
    audit_summary,
    screen_applicant,
)
from ..services.screening import screen_names
from ..services.webhook_service import queue_event
from .dependencies import client_ip, resolve_jurisdictions

router = APIRouter()
logger = logging.getLogger("clarium.kyc")

# File signature to extension. The client supplied type and name are not trusted.
SIGNATURES = {
    b"\xff\xd8\xff": ("image/jpeg", ".jpg"),
    b"\x89PNG\r\n\x1a\n": ("image/png", ".png"),
    b"%PDF-": ("application/pdf", ".pdf"),
}


async def _get_submission(
    db: AsyncSession,
    user_id: str,
    principal: Optional[Principal] = None,
    *,
    for_update: bool = False,
) -> KYCSubmission:
    """Service keys only see customers in their own jurisdictions."""
    query = select(KYCSubmission).where(KYCSubmission.user_id == user_id)
    if for_update:
        query = query.with_for_update()
    submission = (await db.execute(query)).scalar_one_or_none()
    hidden = (
        submission is not None
        and principal is not None
        and principal.role == "service"
        and submission.jurisdiction not in principal.jurisdictions
    )
    if not submission or hidden:
        raise HTTPException(404, f"KYC submission not found for user '{user_id}'")
    return submission


def _is_underage(submission: KYCSubmission) -> bool:
    rules = get_rule_engine().get(submission.jurisdiction) or {}
    return age_on(submission.date_of_birth) < minimum_age_for(rules)


def _digest(value: bytes) -> str:
    """Keyed fingerprint, so reuse can be detected without storing plaintext."""
    return hmac.new(settings.secret_key.encode(), value, hashlib.sha256).hexdigest()


def _document_fingerprint(number: str) -> str:
    normalised = "".join(c for c in number.upper() if c.isalnum())
    return _digest(f"document:{normalised}".encode())


async def _reuse_signals(
    db: AsyncSession, submission: KYCSubmission, file_digest: str
) -> List[str]:
    """Has another customer presented this document number or this exact file?"""
    await advisory_lock(db, f"kyc:document:{submission.document_fingerprint}")
    signals = []
    for column, value, signal in (
        (
            KYCSubmission.document_fingerprint,
            submission.document_fingerprint,
            "document_number_reused",
        ),
        (KYCSubmission.file_digest, file_digest, "file_reused"),
    ):
        other = await db.scalar(
            select(KYCSubmission.id)
            .where(column == value, KYCSubmission.id != submission.id)
            .limit(1)
        )
        if other:
            signals.append(signal)
    return signals


def _record_screening(submission: KYCSubmission, screening: Dict) -> None:
    submission.sanctions_status = screening["status"]
    submission.sanctions_list_version = screening["list_version"]
    submission.sanctions_screening = screening


def _stamp(submission: KYCSubmission, status: str) -> None:
    now = datetime.now(timezone.utc)
    submission.status = status
    submission.updated_at = now
    if status == "verified":
        submission.verified_at = now
    elif status == "rejected":
        submission.rejected_at = now


@router.post("/submit", response_model=KYCStatusResponse, status_code=201)
async def submit_kyc(
    body: KYCSubmitRequest,
    request: Request,
    applicable: Dict[str, Dict] = Depends(resolve_jurisdictions),
    db: AsyncSession = Depends(get_db),
):
    if len(applicable) != 1:
        raise HTTPException(422, "Name the customer's jurisdiction in X-Jurisdiction")
    code = next(iter(applicable))
    duplicate = HTTPException(409, f"KYC already submitted for user '{body.user_id}'")
    existing = await db.scalar(
        select(KYCSubmission.id).where(KYCSubmission.user_id == body.user_id)
    )
    if existing:
        raise duplicate

    submission = KYCSubmission(
        **body.model_dump(),
        jurisdiction=code,
        status="pending",
        document_fingerprint=_document_fingerprint(body.document_number),
    )
    db.add(submission)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise duplicate

    await queue_event(db, "kyc.submitted", {"user_id": body.user_id})
    # The log is permanent, so it holds no date of birth or raw document number.
    document_digest = hmac.new(
        settings.secret_key.encode(), body.document_number.encode(), hashlib.sha256
    ).hexdigest()
    await log_event(
        db,
        entity_type="kyc",
        entity_id=body.user_id,
        event_type="kyc.submitted",
        payload={
            "jurisdiction": code,
            "document_type": body.document_type,
            "document_number_hmac": document_digest,
        },
        ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(submission)
    return submission


@router.post("/upload/{user_id}")
async def upload_document(
    user_id: str,
    request: Request,
    file: UploadFile = File(...),
    principal: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """Upload the identity document for a pending application and score it."""
    submission = await _get_submission(db, user_id, principal, for_update=True)
    if submission.status != "pending":
        raise HTTPException(
            400, f"Cannot upload document in status '{submission.status}'"
        )

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, f"File too large. Max {settings.max_upload_size_mb}MB")
    detected = next(
        (kind for magic, kind in SIGNATURES.items() if content.startswith(magic)), None
    )
    if not detected or file.content_type != detected[0]:
        raise HTTPException(415, "Upload must be a real JPEG, PNG or PDF file")

    os.makedirs(settings.upload_dir, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{detected[1]}"
    path = os.path.join(settings.upload_dir, filename)
    with open(path, "wb") as handle:
        handle.write(encrypt_bytes(content))

    committed = False
    try:
        # External work happens before the audit lock is taken.
        try:
            ocr = await run_ocr(
                content,
                detected[0],
                document_type=submission.document_type,
                full_name=submission.full_name,
                document_number=submission.document_number,
                date_of_birth=submission.date_of_birth,
                nationality=submission.nationality,
            )
        except UnreadableDocument as error:
            metrics.OCR_FAILURES.labels("unreadable").inc()
            # Status stays pending, so a clearer image can be uploaded.
            raise HTTPException(422, str(error))
        except OCRUnavailable as error:
            metrics.OCR_FAILURES.labels("unavailable").inc()
            logger.error("OCR failed for %s: %s", user_id, error)
            raise HTTPException(502, "Document processing is unavailable")

        score, breakdown = compute_identity_score(
            ocr,
            submission.full_name,
            submission.document_number,
            submission.date_of_birth,
        )
        underage = _is_underage(submission)
        read_birth = ocr.get("extracted_date_of_birth")
        if ocr.get("mrz_verified") and read_birth:
            rules = get_rule_engine().get(submission.jurisdiction) or {}
            if age_on(date.fromisoformat(read_birth)) < minimum_age_for(rules):
                underage = True
        # Screen what the document says too, not only what the applicant typed.
        read_names = [
            ocr.get("extracted_name"),
            *ocr.get("document_names", []),
            *ocr.pop("document_lines", []),
        ]
        pep_match = bool(
            await screen_names(
                db,
                [submission.full_name, *(n for n in read_names if isinstance(n, str))],
            )
        )
        births = [submission.date_of_birth]
        if ocr.get("mrz_verified") and read_birth:
            births.append(date.fromisoformat(read_birth))
        screening = await screen_applicant(
            submission.full_name, [n for n in read_names if n], births
        )
        file_digest = _digest(content)
        signals = sorted(
            {
                *ocr.get("fraud_signals", []),
                *file_signals(content),
                *await _reuse_signals(db, submission, file_digest),
            }
        )
        status = decide_status(
            score,
            underage=underage,
            name_match=breakdown["name_match"],
            number_match=breakdown["document_number_match"],
            dob_match=breakdown["date_of_birth_match"],
            pep_match=pep_match,
            suspicious=bool(signals),
            sanctions=screening["status"] if screening else None,
        )
        possible_match = bool(screening) and screening["status"] == POSSIBLE_MATCH
        not_screened = bool(screening) and screening["status"] not in (
            CLEAR,
            POSSIBLE_MATCH,
        )

        # Tells the reviewer why an application needs a decision.
        ocr["review_flags"] = [
            flag
            for flag, raised in (
                ("name_not_confirmed", not breakdown["name_match"]),
                ("pep_match", pep_match),
                ("sanctions_possible_match", possible_match),
                ("sanctions_not_screened", not_screened),
            )
            if raised
        ]

        submission.document_uri = path
        submission.file_digest = file_digest
        submission.fraud_signals = signals
        submission.ocr_raw = ocr
        submission.ocr_confidence = breakdown["ocr_confidence"]
        submission.identity_score = score
        if screening:
            _record_screening(submission, screening)
        _stamp(submission, status)

        await queue_event(
            db,
            f"kyc.{status}",
            {"user_id": user_id, "status": status, "identity_score": score},
        )
        await log_event(
            db,
            entity_type="kyc",
            entity_id=user_id,
            event_type=f"kyc.{status}",
            payload={
                "identity_score": score,
                "score_breakdown": breakdown,
                "underage": underage,
                "pep_match": pep_match,
                "fraud_signals": signals,
                "filename": filename,
                "size_bytes": len(content),
                **({"sanctions": audit_summary(screening)} if screening else {}),
            },
            ip_address=client_ip(request),
        )
        await db.commit()
        committed = True
        metrics.KYC_DECISIONS.labels(status).inc()
        for signal in signals:
            metrics.FRAUD_SIGNALS.labels(signal).inc()
    finally:
        if not committed and os.path.exists(path):
            os.remove(path)

    return {
        "user_id": user_id,
        "status": status,
        "identity_score": score,
        "ocr_confidence": breakdown["ocr_confidence"],
        "pep_match": pep_match,
        "fraud_signals": signals,
        "message": f"Document processed. Status: {status}",
    }


@router.get("/status/{user_id}", response_model=KYCStatusResponse)
async def get_kyc_status(
    user_id: str,
    principal: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    submission = await _get_submission(db, user_id, principal)
    response = KYCStatusResponse.model_validate(submission)
    # Notes on a screening case could tell the applicant that they matched.
    if principal.role != "admin" and submission.sanctions_status not in (None, CLEAR):
        response.reviewer_notes = None
    return response


@router.get("/document/{user_id}")
async def get_document(
    user_id: str,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Decrypt the uploaded document for a reviewer. Every access is logged."""
    submission = await _get_submission(db, user_id)
    path = submission.document_uri
    if not path or not os.path.exists(path):
        raise HTTPException(404, "No document on file")
    with open(path, "rb") as handle:
        stored = handle.read()
    try:
        content = decrypt_bytes(stored)
    except InvalidToken:
        raise HTTPException(500, "Document cannot be decrypted with current keys")
    media_type = next(
        (k[0] for magic, k in SIGNATURES.items() if content.startswith(magic)),
        "application/octet-stream",
    )
    await log_event(
        db,
        entity_type="kyc",
        entity_id=user_id,
        event_type="kyc.document_viewed",
        payload={},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
    return Response(
        content,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


async def _rescreen(submission: KYCSubmission) -> Optional[Dict]:
    """Screen again using the declared name and the names read at upload."""
    ocr = submission.ocr_raw or {}
    births = [submission.date_of_birth]
    if ocr.get("mrz_verified") and ocr.get("extracted_date_of_birth"):
        births.append(date.fromisoformat(ocr["extracted_date_of_birth"]))
    return await screen_applicant(
        submission.full_name,
        [n for n in [ocr.get("extracted_name"), *ocr.get("document_names", [])] if n],
        births,
    )


def _unseen_matches(recorded: Optional[Dict], current: Dict) -> bool:
    seen = {m["ent_num"] for m in (recorded or {}).get("matches", [])}
    return any(m["ent_num"] not in seen for m in current["matches"])


@router.patch("/review/{user_id}", response_model=KYCStatusResponse)
async def review_kyc(
    user_id: str,
    body: KYCReviewRequest,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """
    Manual decision on an application that is in review.

    Verifying screens the applicant again with the current list. A match the
    reviewer has not seen stops the decision. Verifying over a possible match, or
    without a completed screening, needs reviewer notes.
    """
    submission = await _get_submission(db, user_id, for_update=True)
    old_status = submission.status
    if old_status != "review" or not is_valid_transition(old_status, body.status):
        raise HTTPException(400, f"Invalid transition: {old_status} to {body.status}")
    if body.status == "verified" and _is_underage(submission):
        raise HTTPException(400, "Underage applicants cannot be verified")

    recorded = submission.sanctions_screening
    current = None
    if body.status == "verified":
        current = await _rescreen(submission)
        if current and _unseen_matches(recorded, current):
            _record_screening(submission, current)
            await log_event(
                db,
                entity_type="kyc",
                entity_id=user_id,
                event_type="kyc.screened",
                payload={"sanctions": audit_summary(current)},
                actor_id=admin.name,
                ip_address=client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                409,
                "Screening found a possible sanctions match that was not shown "
                "before. Reload the application and check it.",
            )
        # The latest screening counts, and a match once found is never forgotten.
        latest = current or recorded
        flagged = (latest and latest["status"] != CLEAR) or (
            recorded and recorded["status"] == POSSIBLE_MATCH
        )
        if flagged and not (body.reviewer_notes or "").strip():
            raise HTTPException(
                400,
                "Reviewer notes are required: say how the sanctions match or the "
                "missing screening was checked",
            )
        # An earlier match stays on record even if the list no longer has it.
        if current and submission.sanctions_status != POSSIBLE_MATCH:
            _record_screening(submission, current)

    _stamp(submission, body.status)
    if body.reviewer_notes:
        submission.reviewer_notes = body.reviewer_notes

    await queue_event(
        db, f"kyc.{body.status}", {"user_id": user_id, "status": body.status}
    )
    await log_event(
        db,
        entity_type="kyc",
        entity_id=user_id,
        event_type=f"kyc.{body.status}",
        payload={
            "old_status": old_status,
            "new_status": body.status,
            "has_reviewer_notes": bool(body.reviewer_notes),
            **({"sanctions_on_file": audit_summary(recorded)} if recorded else {}),
            **({"sanctions_at_decision": audit_summary(current)} if current else {}),
        },
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(submission)
    return submission


@router.get("/queue", dependencies=[Depends(require_admin)])
async def kyc_queue(
    status: Optional[str] = Query(None, description="Filter by status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    query = select(KYCSubmission).order_by(KYCSubmission.submitted_at.desc())
    if status:
        query = query.where(KYCSubmission.status == status)
    rows = (await db.execute(query.limit(limit).offset(offset))).scalars().all()
    return [
        {
            "user_id": r.user_id,
            "status": r.status,
            "full_name": r.full_name,
            "identity_score": r.identity_score,
            "fraud_signals": r.fraud_signals or [],
            "review_flags": (r.ocr_raw or {}).get("review_flags", []),
            "date_of_birth": r.date_of_birth,
            "sanctions": r.sanctions_screening,
            "submitted_at": r.submitted_at,
            "updated_at": r.updated_at,
        }
        for r in rows
    ]
