"""Regression tests: identity names, webhook queue, key scope and seed data."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from src.config import settings
from src.models import WebhookDelivery
from src.services import ocr, webhook_service
from src.workers import webhook_worker

from .conftest import ROOT, SERVICE_KEY
from .test_hardening import DECLARED, fixture, needs_tesseract
from .test_regressions import applicant

SERVICE = {"X-API-Key": SERVICE_KEY}

# Identity names


async def upload_card(client, name):
    body = applicant("u1", full_name=name, document_type="national_id")
    assert (await client.post("/kyc/submit", json=body)).status_code == 201
    files = {"file": ("x.png", fixture("card.png"), "image/png")}
    return (await client.post("/kyc/upload/u1", files=files)).json()


@needs_tesseract
@pytest.mark.parametrize(
    "name",
    ["Alice", "Johnson", "Identity Card", "Specimen Identity Card", "Name Alice"],
)
async def test_words_from_the_document_are_not_a_name(client, monkeypatch, name):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    assert (await upload_card(client, name))["status"] == "review"


@needs_tesseract
async def test_partial_name_cannot_dodge_pep_screening(client, monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    await client.post("/admin/pep", json={"full_name": "Alice Johnson"})
    result = await upload_card(client, "Alice")
    assert (result["status"], result["pep_match"]) == ("review", True)
    queued = (await client.get("/kyc/queue")).json()[0]
    assert queued["review_flags"] == ["name_not_confirmed", "pep_match"]

    # Still true if a reviewer approves: AML screens the name on the document.
    await client.patch("/kyc/review/u1", json={"status": "verified"})
    check = {"transaction_id": "t1", "user_id": "u1", "amount": 5}
    assert (await client.post("/aml/check", json=check)).json()["pep_match"]


@pytest.mark.parametrize(
    "lines",
    [
        ["Name ALICE JOHNSON"],
        ["Full name: Johnson, Alice"],
        ["Surname JOHNSON", "Given names ALICE"],
        ["Surname / Nom", "JOHNSON", "Given names / Prenoms", "ALICE"],
    ],
)
def test_labelled_name_layouts_are_read(lines):
    result = ocr.match_text(lines, 0.9, **DECLARED)
    assert result["extracted_name"] == "Alice Johnson"


@pytest.mark.parametrize(
    "lines",
    [
        ["ALICE JOHNSON"],
        ["Father's name ALICE JOHNSON"],
        ["Name of holder ALICE JOHNSON"],
        ["Name ALICE MARIA JOHNSON"],
        ["Surname JOHNSON"],
    ],
)
def test_other_text_is_not_taken_as_the_name(lines):
    assert ocr.match_text(lines, 0.9, **DECLARED)["extracted_name"] == ""


# Webhook queue


async def two_deliveries(client, sessions, monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        webhook_service.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(webhook_worker, "AsyncSessionLocal", sessions)
    for name in ("bad", "good"):
        hook = {"url": f"https://{name}.test/hook"}
        assert (await client.post("/webhooks/", json=hook)).status_code == 201
    await client.post("/aml/check", json={"transaction_id": "t", "amount": 20000})


async def deliveries(sessions):
    async with sessions() as db:
        query = select(WebhookDelivery).order_by(WebhookDelivery.webhook_id)
        return (await db.execute(query)).scalars().all()


async def test_nul_byte_in_a_reply_is_stored_safely(client, sessions, monkeypatch):
    def handler(request):
        return httpx.Response(200, content=b"a\x00b")

    await two_deliveries(client, sessions, monkeypatch, handler)
    await webhook_worker.process_pending()
    rows = await deliveries(sessions)
    assert [(r.status, r.response_body) for r in rows] == [("delivered", "ab")] * 2


async def test_unexpected_error_does_not_block_the_queue(client, sessions, monkeypatch):
    def handler(request):
        if request.url.host == "bad.test":
            raise RuntimeError("anything at all")
        return httpx.Response(200)

    await two_deliveries(client, sessions, monkeypatch, handler)
    await webhook_worker.process_pending()
    rows = await deliveries(sessions)
    assert [(r.status, r.attempts) for r in rows] == [
        ("retrying", 1),
        ("delivered", 1),
    ]


async def test_delivery_that_cannot_be_saved_is_counted(client, sessions, monkeypatch):
    real = webhook_worker.deliver_webhook

    async def deliver(db, delivery, webhook):
        if "bad.test" in webhook.url:
            delivery.event_type = None  # violates NOT NULL when committed
            return False
        return await real(db, delivery, webhook)

    monkeypatch.setattr(webhook_worker, "deliver_webhook", deliver)
    await two_deliveries(
        client, sessions, monkeypatch, lambda request: httpx.Response(200)
    )
    await webhook_worker.process_pending()
    rows = await deliveries(sessions)
    assert [(r.status, r.attempts) for r in rows] == [
        ("retrying", 1),
        ("delivered", 1),
    ]


@pytest.mark.parametrize("url", ["https://a.test/\x01", "https://a.test:99999/"])
async def test_urls_the_sender_cannot_use_are_refused(client, url):
    assert (await client.post("/webhooks/", json={"url": url})).status_code == 422


# Key scope


async def test_service_key_cannot_screen_a_hidden_customer(client):
    await client.post(
        "/kyc/submit", json=applicant("gb1"), headers={"X-Jurisdiction": "GB"}
    )
    check = {"transaction_id": "t1", "user_id": "gb1", "amount": 5}
    refused = await client.post("/aml/check", json=check, headers=SERVICE)
    assert refused.status_code == 403
    # Nor can it read the result of someone else's check by repeating it.
    assert (await client.post("/aml/check", json=check)).status_code == 201
    replayed = await client.post("/aml/check", json=check, headers=SERVICE)
    assert replayed.status_code == 403


# Seed data


def test_schema_loads_no_pep_entries():
    schema = Path(ROOT / "infra" / "postgres" / "init.sql").read_text()
    assert "INSERT INTO pep_list" not in schema
