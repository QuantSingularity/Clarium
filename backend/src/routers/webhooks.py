"""Webhook registration. Administrators only."""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models import WebhookDelivery, WebhookRegistration
from ..schemas import WebhookCreateRequest, WebhookDeliveryResponse, WebhookResponse
from ..security.auth import Principal, require_admin
from ..security.url_guard import validate_webhook_url
from ..services.audit_service import log_event
from .dependencies import client_ip

router = APIRouter(dependencies=[Depends(require_admin)])


@router.post("/", response_model=WebhookResponse, status_code=201)
async def register_webhook(
    body: WebhookCreateRequest,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        await validate_webhook_url(body.url)
    except ValueError as error:
        raise HTTPException(422, str(error))
    webhook = WebhookRegistration(**body.model_dump())
    db.add(webhook)
    await db.flush()
    await log_event(
        db,
        entity_type="webhook",
        entity_id=str(webhook.id),
        event_type="webhook.registered",
        payload={"url": webhook.url, "events": webhook.events},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()
    await db.refresh(webhook)
    return webhook


@router.get("/", response_model=list[WebhookResponse])
async def list_webhooks(db: AsyncSession = Depends(get_db)):
    query = select(WebhookRegistration).order_by(WebhookRegistration.created_at.desc())
    return (await db.execute(query)).scalars().all()


@router.delete("/{webhook_id}", status_code=204)
async def delete_webhook(
    webhook_id: int,
    request: Request,
    admin: Principal = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    webhook = await db.get(WebhookRegistration, webhook_id)
    if not webhook:
        raise HTTPException(404, "Webhook not found")
    await db.execute(
        delete(WebhookDelivery).where(WebhookDelivery.webhook_id == webhook_id)
    )
    await db.delete(webhook)
    await log_event(
        db,
        entity_type="webhook",
        entity_id=str(webhook_id),
        event_type="webhook.deleted",
        payload={"url": webhook.url},
        actor_id=admin.name,
        ip_address=client_ip(request),
    )
    await db.commit()


@router.get("/{webhook_id}/deliveries", response_model=list[WebhookDeliveryResponse])
async def list_deliveries(webhook_id: int, db: AsyncSession = Depends(get_db)):
    query = (
        select(WebhookDelivery)
        .where(WebhookDelivery.webhook_id == webhook_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(100)
    )
    return (await db.execute(query)).scalars().all()
