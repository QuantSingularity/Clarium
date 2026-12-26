from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# No slashes, so identifiers are safe in URL paths and logs.
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")]
CountryCode = Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{2}$", to_upper=True)]
WebhookEvent = Literal[
    "*",
    "kyc.submitted",
    "kyc.verified",
    "kyc.rejected",
    "kyc.review",
    "aml.flagged",
    "aml.cleared",
]

# -- KYC ----------------------------------------------------------------------


class KYCStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    VERIFIED = "verified"
    REJECTED = "rejected"
    REVIEW = "review"


class KYCSubmitRequest(BaseModel):
    user_id: Identifier
    full_name: str = Field(..., min_length=1, max_length=512)
    date_of_birth: date
    nationality: str = Field(..., min_length=2, max_length=3)
    document_type: str = Field(..., pattern="^(passport|national_id|driving_license)$")
    document_number: str = Field(..., min_length=3, max_length=64)

    model_config = ConfigDict(
        str_strip_whitespace=True,
        json_schema_extra={
            "example": {
                "user_id": "user_001",
                "full_name": "Alice Johnson",
                "date_of_birth": "1990-05-15",
                "nationality": "US",
                "document_type": "passport",
                "document_number": "A12345678",
            }
        },
    )

    @field_validator("date_of_birth")
    @classmethod
    def _plausible_birth_date(cls, value: date) -> date:
        if value > date.today() or value.year < 1900:
            raise ValueError("date_of_birth is not a plausible date")
        return value


class KYCStatusResponse(BaseModel):
    user_id: str
    status: KYCStatus
    identity_score: Optional[float]
    ocr_confidence: Optional[float]
    submitted_at: datetime
    updated_at: datetime
    verified_at: Optional[datetime]
    rejected_at: Optional[datetime]
    reviewer_notes: Optional[str]

    model_config = ConfigDict(from_attributes=True)


class KYCReviewRequest(BaseModel):
    status: Literal["verified", "rejected"]
    reviewer_notes: Optional[str] = Field(None, max_length=2000)


# AML


class AMLCheckRequest(BaseModel):
    transaction_id: Identifier
    user_id: Optional[Identifier] = None
    amount: float = Field(..., gt=0, le=1e12, allow_inf_nan=False)
    currency: str = Field(default="USD", pattern="^[A-Za-z]{3}$")
    source_country: Optional[CountryCode] = None
    destination_country: Optional[CountryCode] = None
    sender_name: Optional[str] = Field(None, max_length=512)
    counterparty_name: Optional[str] = Field(None, max_length=512)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "transaction_id": "txn_abc123",
                "user_id": "user_001",
                "amount": 15000.00,
                "currency": "USD",
                "source_country": "US",
                "destination_country": "RU",
                "counterparty_name": "Jane Roe",
            }
        }
    )

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, value: str) -> str:
        return value.upper()


class AMLCheckResponse(BaseModel):
    id: int
    transaction_id: str
    jurisdiction: str
    flagged: bool
    risk_score: float
    flag_reasons: List[str]
    pep_match: bool
    pep_screened: bool
    status: str
    checked_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PEPCreateRequest(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=512)
    aliases: List[str] = Field(default_factory=list, max_length=50)
    country: Optional[str] = Field(None, max_length=8)
    position: Optional[str] = Field(None, max_length=1000)
    risk_level: Literal["low", "medium", "high"] = "high"
    source: Optional[str] = Field(None, max_length=128)


# -- Audit ---------------------------------------------------------------------


class AuditEventResponse(BaseModel):
    id: int
    entity_type: str
    entity_id: str
    event_type: str
    actor_id: Optional[str]
    payload: Dict[str, Any]
    this_hash: str
    prev_hash: Optional[str]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -- Webhooks ------------------------------------------------------------------


class WebhookCreateRequest(BaseModel):
    url: str = Field(..., max_length=2048)
    secret: Optional[str] = Field(None, max_length=256)
    events: List[WebhookEvent] = Field(default=["*"], min_length=1)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "url": "https://myapp.example.com/hooks/clarium",
                "secret": "my-webhook-secret",
                "events": ["kyc.verified", "kyc.rejected", "aml.flagged"],
            }
        }
    )


class WebhookResponse(BaseModel):
    id: int
    url: str
    events: List[str]
    is_active: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class WebhookDeliveryResponse(BaseModel):
    id: int
    webhook_id: int
    event_type: str
    status: str
    attempts: int
    response_code: Optional[int]
    delivered_at: Optional[datetime]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# -- Rules ---------------------------------------------------------------------


class JurisdictionRulesResponse(BaseModel):
    jurisdiction: str
    rules: Dict[str, Any]
    effective_date: Optional[str]
    last_updated: Optional[str]
