from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB

from ..database import Base
from ..security.crypto import EncryptedDate, EncryptedJSON, EncryptedText

# Use JSONB on PostgreSQL (indexable, efficient) but fall back to the generic
# JSON type on other backends such as SQLite (used by the test suite), which
# does not understand JSONB and would fail at table creation.
JSONType = JSON().with_variant(JSONB(), "postgresql")


def _now():
    return datetime.now(timezone.utc)


class KYCSubmission(Base):
    __tablename__ = "kyc_submissions"

    id = Column(Integer, primary_key=True)
    user_id = Column(String(256), unique=True, nullable=False, index=True)
    status = Column(String(32), nullable=False, default="pending", index=True)
    full_name = Column(EncryptedText)
    date_of_birth = Column(EncryptedDate)
    nationality = Column(String(8))
    document_type = Column(String(64))
    document_number = Column(EncryptedText)
    document_uri = Column(Text)
    jurisdiction = Column(String(8), nullable=False, default="US")
    ocr_raw = Column(EncryptedJSON)
    document_fingerprint = Column(String(64), index=True)
    file_digest = Column(String(64), index=True)
    fraud_signals = Column(JSON)
    ocr_confidence = Column(Float)
    identity_score = Column(Float)
    reviewer_notes = Column(EncryptedText)
    # None: screening was not required when this application was processed.
    sanctions_status = Column(String(16))
    sanctions_list_version = Column(String(64))
    sanctions_screening = Column(EncryptedJSON)
    submitted_at = Column(DateTime(timezone=True), default=_now)
    updated_at = Column(DateTime(timezone=True), default=_now, onupdate=_now)
    verified_at = Column(DateTime(timezone=True))
    rejected_at = Column(DateTime(timezone=True))


class AMLCheck(Base):
    __tablename__ = "aml_checks"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    transaction_id = Column(String(256), nullable=False, unique=True, index=True)
    user_id = Column(String(256), index=True)
    amount = Column(Numeric(18, 4), nullable=False)
    currency = Column(String(8), nullable=False, default="USD")
    source_country = Column(String(8))
    destination_country = Column(String(8))
    sender_name = Column(EncryptedText)
    counterparty_name = Column(EncryptedText)
    jurisdiction = Column(String(64), nullable=False, default="US")
    amount_usd = Column(Numeric(18, 4))  # None when the currency is unsupported
    pep_screened = Column(Boolean, nullable=False, default=False)
    risk_score = Column(Float, nullable=False, default=0.0)
    flagged = Column(Boolean, nullable=False, default=False, index=True)
    flag_reasons = Column(JSONType, default=list)
    pep_match = Column(Boolean, nullable=False, default=False)
    pep_match_details = Column(EncryptedJSON)
    status = Column(String(32), nullable=False, default="clear")
    checked_at = Column(DateTime(timezone=True), default=_now)
    reviewed_at = Column(DateTime(timezone=True))
    reviewer_id = Column(String(256))


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chain_id = Column(Integer, nullable=False)
    entity_type = Column(String(64), nullable=False)
    entity_id = Column(String(256), nullable=False)
    event_type = Column(String(128), nullable=False)
    actor_id = Column(String(256))
    payload = Column(JSONType, nullable=False, default=dict)
    ip_address = Column(String(45))  # store as string for simplicity
    prev_hash = Column(String(64))
    this_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), default=_now)


class AuditChainHead(Base):
    """One row per audit chain, recording where that chain ends."""

    __tablename__ = "audit_chain_head"

    id = Column(Integer, primary_key=True)
    event_count = Column(BigInteger, nullable=False, default=0)
    last_hash = Column(String(64))
    head_mac = Column(String(64), nullable=False)


class WebhookRegistration(Base):
    __tablename__ = "webhook_registrations"

    id = Column(Integer, primary_key=True)
    url = Column(Text, nullable=False)
    secret = Column(EncryptedText)
    events = Column(JSONType, nullable=False, default=lambda: ["*"])
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=_now)
    updated_at = Column(DateTime(timezone=True), default=_now, onupdate=_now)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    webhook_id = Column(Integer, nullable=False)
    event_type = Column(String(128), nullable=False)
    payload = Column(JSONType, nullable=False)
    status = Column(String(32), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    response_code = Column(Integer)
    response_body = Column(Text)
    next_retry_at = Column(DateTime(timezone=True))
    delivered_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), default=_now)


class PEPEntry(Base):
    __tablename__ = "pep_list"

    id = Column(Integer, primary_key=True)
    full_name = Column(String(512), nullable=False)
    aliases = Column(JSONType, default=list)
    country = Column(String(8))
    position = Column(Text)
    risk_level = Column(String(16), nullable=False, default="high")
    source = Column(String(128))
    added_at = Column(DateTime(timezone=True), default=_now)
