"""One or more tests for every defect found in the v0.1 review."""

import asyncio
from datetime import date

import httpx
import pytest
from sqlalchemy import delete, select, update
from src.config import Settings, settings
from src.models import AuditEvent, WebhookDelivery, WebhookRegistration
from src.services import webhook_service
from src.services.kyc_service import age_on, decide_status

from .conftest import PG_URL, SERVICE_KEY

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
postgres_only = pytest.mark.skipif(not PG_URL, reason="needs PostgreSQL")


def applicant(user_id, **extra):
    return {
        "user_id": user_id,
        "full_name": "Alice Johnson",
        "date_of_birth": "1990-05-15",
        "nationality": "US",
        "document_type": "passport",
        "document_number": "A12345678",
        **extra,
    }


async def onboard(client, user_id, content=JPEG, **extra):
    await client.post("/kyc/submit", json=applicant(user_id, **extra))
    return await client.post(
        f"/kyc/upload/{user_id}", files={"file": ("id.jpg", content, "image/jpeg")}
    )


async def screen(client, txn, amount=5.0, **extra):
    response = await client.post(
        "/aml/check", json={"transaction_id": txn, "amount": amount, **extra}
    )
    assert response.status_code == 201, response.text
    return response.json()


# Configuration


@pytest.mark.parametrize(
    "raw", ["http://a.test,http://b.test", '["http://a.test","http://b.test"]']
)
def test_cors_origins_accepts_both_formats(raw):
    assert Settings(cors_origins=raw).cors_origin_list == [
        "http://a.test",
        "http://b.test",
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"secret_key": "change-me"},
        {"admin_api_keys": ""},
        {"admin_api_keys": "admin:short"},
        {"environment": "production"},  # with the mock OCR
    ],
)
def test_unsafe_configuration_is_refused(overrides):
    with pytest.raises(ValueError):
        Settings(**overrides)


# Authentication


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/kyc/queue"),
        ("GET", "/aml/flags"),
        ("PATCH", "/aml/review/1?status=cleared"),
        ("GET", "/audit/recent"),
        ("GET", "/admin/pep/list"),
        ("GET", "/webhooks/"),
        ("POST", "/rules/reload"),
        ("GET", "/kyc/document/someone"),
    ],
)
async def test_admin_routes_require_an_admin(client, method, path):
    anonymous = await client.request(method, path, headers={"X-API-Key": ""})
    service = await client.request(method, path, headers={"X-API-Key": SERVICE_KEY})
    assert (anonymous.status_code, service.status_code) == (401, 403)


async def test_service_key_can_screen(client):
    response = await client.post(
        "/aml/check",
        json={"transaction_id": "svc", "amount": 1},
        headers={"X-API-Key": SERVICE_KEY},
    )
    assert response.status_code == 201


# KYC


def test_age_uses_calendar_birthdays():
    assert age_on(date(2008, 6, 2), today=date(2026, 6, 1)) == 17
    assert age_on(date(2008, 6, 1), today=date(2026, 6, 1)) == 18


@pytest.mark.parametrize("score", [0.0, 0.6, 1.0])
def test_underage_is_rejected_at_any_score(score):
    status = decide_status(
        score,
        underage=True,
        name_match=True,
        number_match=True,
        dob_match=True,
        pep_match=False,
    )
    assert status == "rejected"


async def test_underage_applicant_is_rejected_end_to_end(client):
    for index in range(10):
        response = await onboard(
            client,
            f"kid{index}",
            date_of_birth="2018-01-01",
            document_number=f"KID{index}",
        )
        assert response.json()["status"] == "rejected"


@pytest.mark.parametrize("name_match,number_match", [(False, True), (True, False)])
def test_mismatch_is_never_auto_verified(name_match, number_match):
    status = decide_status(
        0.95,
        underage=False,
        name_match=name_match,
        number_match=number_match,
        dob_match=True,
        pep_match=False,
    )
    assert status == "review"


async def test_junk_upload_is_refused(client):
    response = await onboard(client, "junk", content=b"not an image")
    assert response.status_code == 415


async def test_review_flow_records_the_reviewer(client):
    await client.post("/admin/pep", json={"full_name": "Alice Johnson"})
    assert (await onboard(client, "reviewed")).json()["status"] == "review"
    decision = await client.patch("/kyc/review/reviewed", json={"status": "verified"})
    assert decision.status_code == 200
    trail = (await client.get("/audit/trail/reviewed")).json()
    assert trail[-1]["actor_id"] == "alice"


async def test_audit_log_holds_no_date_of_birth_or_document_number(client):
    await client.post("/kyc/submit", json=applicant("private"))
    payload = str((await client.get("/audit/trail/private")).json())
    assert "1990-05-15" not in payload and "A12345678" not in payload


# PEP screening


@pytest.mark.parametrize(
    "name", ["John Doe", "doe, JOHN", "Johnny Doe", "John Michael Doe", "Jöhn Doe"]
)
async def test_pep_is_matched_by_name_and_alias(client, name):
    await client.post(
        "/admin/pep", json={"full_name": "John Doe", "aliases": ["Johnny Doe"]}
    )
    result = await screen(client, "pep", counterparty_name=name)
    assert result["pep_match"] and result["flagged"]


async def test_pep_is_matched_through_the_kyc_name(client):
    await client.post("/admin/pep", json={"full_name": "John Doe"})
    await client.post("/kyc/submit", json=applicant("u42", full_name="John Doe"))
    assert (await screen(client, "kycpep", user_id="u42"))["pep_match"]


async def test_user_id_is_not_treated_as_a_name(client):
    await client.post("/admin/pep", json={"full_name": "John Doe"})
    result = await screen(client, "uid", user_id="o")
    assert not result["pep_match"] and not result["pep_screened"]


# AML rules


async def test_country_rules_come_from_the_jurisdiction(client):
    blocked = await screen(client, "b", destination_country="ir")
    monitored = await screen(client, "m", destination_country="RU")
    in_gb = await client.post(
        "/aml/check",
        json={"transaction_id": "g", "amount": 5, "destination_country": "RU"},
        headers={"X-Jurisdiction": "GB"},
    )
    assert blocked["status"] == "blocked"
    assert monitored["status"] == "clear"
    assert in_gb.json()["status"] == "blocked"


async def test_unknown_jurisdiction_is_rejected(client):
    response = await client.post(
        "/aml/check",
        json={"transaction_id": "z", "amount": 5},
        headers={"X-Jurisdiction": "ZZ"},
    )
    assert response.status_code == 422


async def test_structuring_is_detected(client):
    flags = [
        (await screen(client, f"s{i}", 9900, user_id="splitter"))["flagged"]
        for i in range(4)
    ]
    assert flags == [False, False, True, True]


async def test_threshold_uses_local_currency(client):
    result = await screen(client, "fx", 9500, currency="EUR")  # about 10,260 USD
    assert result["flagged"]
    assert (await screen(client, "fx2", 1, currency="XXX"))["flagged"]


async def test_retry_is_idempotent_and_reuse_conflicts(client):
    first = await screen(client, "same", 20)
    again = await screen(client, "same", 20)
    other = await client.post(
        "/aml/check", json={"transaction_id": "same", "amount": 21}
    )
    assert first["id"] == again["id"] and other.status_code == 409


async def test_blocked_case_cannot_be_cleared(client):
    result = await screen(client, "blk", destination_country="KP")
    response = await client.patch(f"/aml/review/{result['id']}?status=cleared")
    assert response.status_code == 409


async def test_flag_list_includes_countries(client):
    await screen(client, "cc", 50_000, source_country="US", destination_country="GB")
    row = (await client.get("/aml/flags")).json()[0]
    assert (row["source_country"], row["destination_country"]) == ("US", "GB")


# Audit chain


async def _five_events(client):
    for index in range(5):
        await screen(client, f"a{index}")


@pytest.mark.parametrize("position", [0, 2, 4])
async def test_deleting_any_event_is_detected(client, db, position):
    await _five_events(client)
    ids = (await db.scalars(select(AuditEvent.id).order_by(AuditEvent.id))).all()
    await db.execute(delete(AuditEvent).where(AuditEvent.id == ids[position]))
    await db.commit()
    assert not (await client.get("/audit/verify")).json()["valid"]


@pytest.mark.parametrize("change", [{"payload": {}}, {"ip_address": "6.6.6.6"}])
async def test_editing_an_event_is_detected(client, db, change):
    await _five_events(client)
    await db.execute(update(AuditEvent).values(**change))
    await db.commit()
    assert not (await client.get("/audit/verify")).json()["valid"]


@postgres_only
async def test_concurrent_writes_keep_one_chain_and_exact_velocity(client):
    results = await asyncio.gather(
        *[screen(client, f"c{i}", user_id="burst") for i in range(40)]
    )
    report = (await client.get("/audit/verify")).json()
    assert report["valid"] and report["checked"] == 40
    assert sum(r["flagged"] for r in results) == 30


# Rate limiting


class CountingRedis:
    def __init__(self):
        self.counts = {}

    async def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key, ttl):
        return True


async def test_rate_limit_returns_429_and_ignores_path_parameters(client, monkeypatch):
    from src.middleware import rate_limit

    fake = CountingRedis()
    monkeypatch.setattr(rate_limit, "_get_redis", lambda: fake)
    monkeypatch.setattr(rate_limit.time, "time", lambda: 1_000_000)
    codes = [(await client.post(f"/kyc/upload/u{i}")).status_code for i in range(7)]
    assert codes[-2:] == [429, 429]


# Webhooks


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:6379/", "http://10.0.0.5/", "ftp://example.com/x"]
)
async def test_internal_webhook_targets_are_refused(client, url):
    assert (await client.post("/webhooks/", json={"url": url})).status_code == 422


async def test_allowlisted_internal_webhook_is_accepted(client, monkeypatch):
    monkeypatch.setattr(settings, "webhook_allowed_private_hosts", "flowlet-api")
    response = await client.post("/webhooks/", json={"url": "http://flowlet-api/h"})
    assert response.status_code == 201


async def test_webhook_gets_three_attempts_with_exponential_backoff(monkeypatch):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    monkeypatch.setattr(
        webhook_service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport),
    )
    delivery = WebhookDelivery(id=1, event_type="x", payload={}, attempts=0)
    hook = WebhookRegistration(url="https://example.com/h")
    history = []
    for _ in range(3):
        await webhook_service.deliver_webhook(None, delivery, hook)
        history.append((delivery.attempts, delivery.status))
    assert history == [(1, "retrying"), (2, "retrying"), (3, "failed")]


async def test_submission_and_clearance_emit_webhooks(client):
    hook = (
        await client.post("/webhooks/", json={"url": "https://example.com/h"})
    ).json()
    await client.post("/kyc/submit", json=applicant("hooked"))
    result = await screen(client, "clearme", 50_000)
    await client.patch(f"/aml/review/{result['id']}?status=cleared")
    sent = (await client.get(f"/webhooks/{hook['id']}/deliveries")).json()
    assert {d["event_type"] for d in sent} == {
        "kyc.submitted",
        "aml.flagged",
        "aml.cleared",
    }


async def test_worker_delivers_each_due_webhook_once(client, sessions, monkeypatch):
    from src.workers import webhook_worker

    sent = []

    def receive(request):
        sent.append(request.headers["X-Clarium-Event"])
        return httpx.Response(200)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        webhook_service.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(receive)),
    )
    monkeypatch.setattr(webhook_worker, "AsyncSessionLocal", sessions)
    await client.post("/webhooks/", json={"url": "https://example.com/h"})
    await client.post("/kyc/submit", json=applicant("worker"))

    await webhook_worker.process_pending()
    await webhook_worker.process_pending()
    assert sent == ["kyc.submitted"]
