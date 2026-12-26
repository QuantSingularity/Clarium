"""Customer checks, rule approval, tamper signals and monitoring."""

import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml
from src.config import settings
from src.services import ocr
from src.services.fraud import file_signals, mrz_signals
from src.services.rule_engine import JurisdictionRuleEngine
from src.tools.approve_rules import approve
from src.workers import monitor

from .test_regressions import JPEG, applicant, onboard

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def require_kyc(monkeypatch):
    monkeypatch.setattr(settings, "aml_require_kyc", True)


async def check(client, txn, **extra):
    return await client.post(
        "/aml/check", json={"transaction_id": txn, "amount": 5, **extra}
    )


# AML depends on the customer


async def test_user_id_cannot_be_left_out(client, require_kyc):
    assert (await check(client, "anon")).status_code == 422


@pytest.mark.parametrize(
    "state,expected", [(None, "not found"), ("pending", "pending")]
)
async def test_unverified_customers_are_flagged(client, require_kyc, state, expected):
    if state:
        await client.post("/kyc/submit", json=applicant("u"))
    result = (await check(client, "t", user_id="u")).json()
    assert result["status"] == "flagged"
    assert f"not KYC verified ({expected})" in result["flag_reasons"][0]


async def test_rejected_customers_are_blocked(client, require_kyc):
    await onboard(client, "kid", date_of_birth="2018-01-01")
    assert (await check(client, "t", user_id="kid")).json()["status"] == "blocked"


async def test_verified_customers_can_be_clear(client, require_kyc):
    await onboard(client, "ok")
    await client.patch("/kyc/review/ok", json={"status": "verified"})
    assert (await check(client, "t", user_id="ok")).json()["status"] == "clear"


# Rules


def test_published_lists_are_merged_and_only_add_countries():
    engine = JurisdictionRuleEngine(str(ROOT / "rules" / "jurisdictions"))
    for code in engine.list_jurisdictions():
        geo = engine.get(code)["geographic_restrictions"]
        assert {"KP", "IR", "MM"} <= set(geo["high_risk_countries"]), code
    assert "RU" in engine.get("EU")["geographic_restrictions"]["high_risk_countries"]


@pytest.fixture
def rules_copy(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "rules", tmp_path / "rules")
    monkeypatch.setattr(settings, "rules_require_approval", True)
    return str(tmp_path / "rules" / "jurisdictions")


def test_unapproved_rules_are_not_used(rules_copy):
    engine = JurisdictionRuleEngine(rules_copy)
    assert engine.get("US") is None and "US" in engine.unapproved


def test_approval_is_voided_by_any_change_to_an_applied_list(rules_copy):
    approve(rules_copy, "US", "Test Reviewer")
    engine = JurisdictionRuleEngine(rules_copy)
    approved = engine.get("US")
    assert approved and "US" not in engine.unapproved

    listing = Path(rules_copy).parent / "lists" / "fatf.yaml"
    data = yaml.safe_load(listing.read_text())
    data["countries"]["call_for_action"].append("ZZ")
    listing.write_text(yaml.safe_dump(data))
    # The running process keeps the approved version; a new one has none.
    assert engine.get("US") == approved and "US" in engine.unapproved
    assert JurisdictionRuleEngine(rules_copy).get("US") is None


def test_production_requires_approval_by_default(monkeypatch):
    monkeypatch.setattr(settings, "rules_require_approval", None)
    monkeypatch.setattr(settings, "environment", "production")
    assert settings.approval_required


# Tamper signals


async def test_reused_document_is_sent_to_review(client):
    await onboard(client, "first")
    second = (await onboard(client, "second")).json()
    assert second["status"] == "review"
    assert second["fraud_signals"] == ["document_number_reused", "file_reused"]


async def test_editing_software_is_noticed(client):
    result = (await onboard(client, "edited", content=JPEG + b"Adobe Photoshop")).json()
    assert result["status"] == "review"
    assert result["fraud_signals"] == ["editing_software"]
    assert file_signals(JPEG) == []


@pytest.mark.parametrize(
    "change,signal",
    [
        ({"expiry": date(2000, 1, 1)}, "document_expired"),
        ({"composite_valid": False}, "mrz_check_digit_mismatch"),
        ({"name": "BROWN ROBERT"}, "mrz_name_mismatch"),
        ({"nationality": "FRA"}, "mrz_nationality_mismatch"),
    ],
)
def test_mrz_inconsistencies(change, signal):
    mrz = {
        "expiry": date(2099, 1, 1),
        "composite_valid": True,
        "name": "JOHNSON ALICE",
        "nationality": "USA",
    }
    assert mrz_signals(mrz, "Alice Johnson", "USA") == []
    assert mrz_signals({**mrz, **change}, "Alice Johnson", "USA") == [signal]


def test_number_repair_needs_lookalikes_and_a_matching_check_digit():
    check = str(ocr._check_digit("A1234560<"))
    assert ocr._repair_number("A123456O<", "A1234560", check) == "A1234560"
    assert ocr._repair_number("A1234561<", "A1234560", check) == "A1234561"


@pytest.mark.parametrize("number", ["A12345679", "A1234567"])
def test_a_different_document_number_never_matches(number):
    result = ocr.match_text(
        ["ALICE JOHNSON", "1990-05-15", "No A12345678"],
        0.9,
        document_type="national_id",
        full_name="Alice Johnson",
        document_number=number,
        date_of_birth=date(1990, 5, 15),
    )
    assert result["extracted_document_number"] == ""


# Monitoring


async def test_metrics_need_the_token_and_use_route_templates(client):
    await client.get("/kyc/status/someone-private")
    assert (await client.get("/metrics")).status_code == 401
    response = await client.get(
        "/metrics", headers={"Authorization": f"Bearer {settings.metrics_token}"}
    )
    assert 'route="/kyc/status/{user_id}"' in response.text
    assert "someone-private" not in response.text
    assert 'route="unmatched"' not in response.text


async def test_monitor_reports_tampering_and_backlog(client, db, sessions, monkeypatch):
    from sqlalchemy import update
    from src.models import AuditEvent

    monkeypatch.setattr(monitor, "AsyncSessionLocal", sessions)
    await client.post("/admin/pep", json={"full_name": "Alice Johnson"})
    await onboard(client, "waiting")
    await monitor.collect()
    assert await monitor.verify_audit_log()
    assert monitor.KYC_REVIEW_BACKLOG._value.get() == 1

    await db.execute(update(AuditEvent).values(payload={}))
    await db.commit()
    assert not await monitor.verify_audit_log()
    assert monitor.AUDIT_VALID._value.get() == 0
