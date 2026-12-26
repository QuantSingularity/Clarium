"""Jurisdiction binding, key expiry, audit chains, encryption, OCR and rates."""

import asyncio
import shutil
import time
from datetime import date, timedelta
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select, text
from src.config import settings
from src.models import AuditChainHead, AuditEvent
from src.services import currency, ocr
from src.services.audit_service import CHAIN_COUNT, chain_for
from src.tools.rotate_keys import rotate

from .conftest import PG_URL
from .test_regressions import JPEG, applicant, onboard, screen

GB_KEY, BOTH_KEY, OLD_KEY = "g" * 40, "b" * 40, "o" * 40

needs_tesseract = pytest.mark.skipif(
    not (shutil.which("tesseract") and shutil.which("pdftoppm")),
    reason="needs tesseract and poppler",
)


@pytest.fixture
def scoped_keys(monkeypatch):
    yesterday = date.today() - timedelta(days=1)
    monkeypatch.setattr(
        settings,
        "service_api_keys",
        f"gb:{GB_KEY}:GB,both:{BOTH_KEY}:US+GB,old:{OLD_KEY}:US:{yesterday}",
    )


async def check(client, txn, key, **headers):
    return await client.post(
        "/aml/check",
        json={"transaction_id": txn, "amount": 5, "destination_country": "RU"},
        headers={"X-API-Key": key, **headers},
    )


# Jurisdiction binding


async def test_key_cannot_pick_a_more_lenient_jurisdiction(client, scoped_keys):
    assert (await check(client, "j1", GB_KEY)).json()["status"] == "blocked"
    refused = await check(client, "j2", GB_KEY, **{"X-Jurisdiction": "US"})
    assert refused.status_code == 403


async def test_multi_jurisdiction_key_gets_the_strictest_result(client, scoped_keys):
    result = (await check(client, "j3", BOTH_KEY)).json()
    assert result["status"] == "blocked" and result["jurisdiction"] == "GB,US"


async def test_customer_jurisdiction_always_applies(client):
    await client.post(
        "/kyc/submit",
        json=applicant("brit"),
        headers={"X-Jurisdiction": "GB"},
    )
    result = await screen(client, "j4", user_id="brit", destination_country="RU")
    assert result["status"] == "blocked"


async def test_service_key_cannot_see_other_jurisdictions_customers(
    client, scoped_keys
):
    await client.post("/kyc/submit", json=applicant("american"))
    response = await client.get("/kyc/status/american", headers={"X-API-Key": GB_KEY})
    assert response.status_code == 404


async def test_expired_key_is_refused(client, scoped_keys):
    assert (await check(client, "j5", OLD_KEY)).status_code == 401


# Audit chains


async def test_events_spread_over_chains_and_verify(client, db):
    for index in range(40):
        await screen(client, f"spread{index}")
    chains = set((await db.scalars(select(AuditEvent.chain_id))).all())
    report = (await client.get("/audit/verify")).json()
    assert len(chains) > 8 and report["valid"] and report["checked"] == 40


async def test_deleting_a_chain_and_its_head_is_detected(client, db):
    await screen(client, "gone")
    chain = chain_for("aml", "gone")
    await db.execute(delete(AuditEvent).where(AuditEvent.chain_id == chain))
    await db.execute(delete(AuditChainHead).where(AuditChainHead.id == chain))
    await db.commit()
    from src.services.audit_service import ensure_chain_heads

    await ensure_chain_heads(db)  # as on restart: must not recreate it
    await db.commit()
    report = (await client.get("/audit/verify")).json()
    assert report["violations"] == [
        {"id": None, "chain": chain, "reason": "head_missing"}
    ]
    assert 0 <= chain < CHAIN_COUNT


# Encryption at rest


async def test_personal_data_and_documents_are_encrypted(client, db):
    await onboard(client, "secret")
    row = (
        await db.execute(
            text(
                "SELECT full_name, date_of_birth, document_number, ocr_raw, "
                "document_uri FROM kyc_submissions"
            )
        )
    ).one()
    assert all(value.startswith("enc:") for value in row[:4])
    with open(row[4], "rb") as handle:
        assert JPEG not in handle.read()
    viewed = await client.get("/kyc/document/secret")
    assert viewed.content == JPEG
    trail = (await client.get("/audit/trail/secret")).json()
    assert trail[-1]["event_type"] == "kyc.document_viewed"


async def test_keys_rotate_without_losing_data(client, sessions, monkeypatch):
    await onboard(client, "rotating")
    new_key = Fernet.generate_key().decode()
    old_keys = settings.data_encryption_keys
    monkeypatch.setattr(settings, "data_encryption_keys", f"{new_key},{old_keys}")
    assert await rotate(sessions) >= 5
    monkeypatch.setattr(settings, "data_encryption_keys", new_key)
    assert (await client.get("/kyc/document/rotating")).content == JPEG
    queue = (await client.get("/kyc/queue")).json()
    assert queue[0]["full_name"] == "Alice Johnson"


# Exchange rates


@pytest.fixture
def feed(monkeypatch):
    """A fake rate feed. Set feed["age"] to make the data old."""
    state = {"age": 0}

    def respond(request):
        return httpx.Response(
            200,
            json={
                "base_code": "USD",
                "rates": {"USD": 1, "EUR": 0.5},
                "time_last_update_unix": time.time() - state["age"],
            },
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        currency.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(respond)),
    )
    monkeypatch.setattr(settings, "fx_rates_url", "https://rates.test/latest/USD")
    monkeypatch.setattr(currency._Feed, "next_attempt", 0.0)
    monkeypatch.setattr(currency._Feed, "published", 0.0)
    monkeypatch.setattr(currency._Feed, "rates", {})
    return state


async def test_live_rates_are_used(feed):
    await currency.ensure_rates()
    assert currency.convert(100, "EUR", "USD") == 200


async def test_stale_rates_send_foreign_currency_to_review(feed):
    feed["age"] = 10 * 24 * 3600
    await currency.ensure_rates()
    assert currency.convert(100, "EUR", "USD") is None
    assert currency.convert(100, "USD", "USD") == 100


# Document reading

DECLARED = {
    "document_type": "national_id",
    "full_name": "Alice Johnson",
    "document_number": "A12345678",
    "date_of_birth": date(1990, 5, 15),
}


def fixture(name):
    """Synthetic specimen documents, so tests need no imaging library."""
    return (Path(__file__).parent / "fixtures" / name).read_bytes()


@needs_tesseract
@pytest.mark.parametrize(
    "name,media_type", [("card.png", "image/png"), ("card.pdf", "application/pdf")]
)
async def test_tesseract_reads_a_document(monkeypatch, name, media_type):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    result = await ocr.run_ocr(fixture(name), media_type, **DECLARED)
    assert result["extracted_name"] == "Alice Johnson"
    assert result["extracted_document_number"] == "A12345678"
    assert result["extracted_date_of_birth"] == "1990-05-15"


@needs_tesseract
async def test_someone_elses_document_is_not_verified(client, monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    await client.post("/kyc/submit", json=applicant("impostor"))
    response = await client.post(
        "/kyc/upload/impostor",
        files={"file": ("x.png", fixture("other_person.png"), "image/png")},
    )
    assert response.json()["status"] == "rejected"


@needs_tesseract
async def test_blank_image_can_be_uploaded_again(client, monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    await client.post(
        "/kyc/submit", json=applicant("blurry", document_type="national_id")
    )
    blank = await client.post(
        "/kyc/upload/blurry",
        files={"file": ("x.png", fixture("blank.png"), "image/png")},
    )
    retry = await client.post(
        "/kyc/upload/blurry",
        files={"file": ("x.png", fixture("card.png"), "image/png")},
    )
    assert blank.status_code == 422 and retry.json()["status"] == "verified"


# Check digits follow ICAO 9303. This is the specimen line from that standard.
MRZ = "L898902C36UTO7408122F1204159ZE184226B<<<<<10"


def test_mrz_is_parsed_and_check_digits_enforced():
    parsed = ocr.parse_mrz([MRZ])
    assert (parsed["number"], parsed["date_of_birth"]) == (
        "L898902C3",
        date(1974, 8, 12),
    )
    assert parsed["composite_valid"] and parsed["expiry"] == date(2012, 4, 15)
    assert ocr.parse_mrz([MRZ.replace("7408122", "7408132")]) is None


def test_mrz_birth_date_overrides_the_declared_one():
    result = ocr.match_text(
        ["ALICE JOHNSON 1990-05-15", MRZ],
        0.9,
        **{**DECLARED, "document_type": "passport", "document_number": "L898902C3"},
    )
    assert result["extracted_date_of_birth"] == "1974-08-12"


@pytest.mark.skipif(not PG_URL, reason="needs PostgreSQL")
async def test_verification_is_consistent_while_writers_run(client):
    writes = [screen(client, f"w{i}") for i in range(60)]
    checks = [client.get("/audit/verify") for _ in range(8)]
    results = await asyncio.gather(*writes[:30], *checks, *writes[30:])
    assert all(r.json()["valid"] for r in results[30:38])


def damaged(name):
    """The card fixture as a poor phone photo might capture it."""
    card = cv2.imdecode(np.frombuffer(fixture("card.png"), np.uint8), 0)
    height, width = card.shape
    if name == "tilted":
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 12, 0.85)
        card = cv2.warpAffine(card, matrix, (width, height), borderValue=255)
    elif name == "sideways":
        card = cv2.rotate(card, cv2.ROTATE_90_CLOCKWISE)
    elif name == "upside down":
        card = cv2.rotate(card, cv2.ROTATE_180)
    elif name == "uneven light":
        card = (card * np.linspace(0.18, 1.0, width)).astype(np.uint8)
    return cv2.imencode(".png", card)[1].tobytes()


@needs_tesseract
@pytest.mark.parametrize(
    "damage", ["tilted", "sideways", "upside down", "uneven light"]
)
async def test_damaged_photos_are_still_read(monkeypatch, damage):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    result = await ocr.run_ocr(damaged(damage), "image/png", **DECLARED)
    assert result["extracted_name"] == "Alice Johnson"
    assert result["extracted_document_number"] == "A12345678"
    assert result["extracted_date_of_birth"] == "1990-05-15"


@needs_tesseract
async def test_passport_mrz_is_read_from_the_image(client, monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "tesseract")
    await client.post("/kyc/submit", json=applicant("traveller", nationality="USA"))
    response = await client.post(
        "/kyc/upload/traveller",
        files={"file": ("p.png", fixture("passport.png"), "image/png")},
    )
    result = response.json()
    assert (result["status"], result["fraud_signals"]) == ("verified", [])
