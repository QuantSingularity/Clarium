"""
Clarium KYC Service

The score measures how well a document matches the application. It never
overrides hard rules: an underage applicant is rejected, and a mismatch or PEP
hit can never be verified automatically.

A possible sanctions match always goes to a person, even when the application
would otherwise be rejected. Without a completed screening, where one is
required, nothing is verified automatically.

A date of birth read from the document must agree before auto verification.
"""

from datetime import date
from typing import Any, Dict, Optional, Tuple

from ..config import settings
from .sanctions import CLEAR, POSSIBLE_MATCH
from .screening import normalize_name

VALID_TRANSITIONS = {
    "pending": {"processing"},
    "processing": {"verified", "rejected", "review"},
    "review": {"verified", "rejected"},
    "verified": set(),
    "rejected": set(),
}


def age_on(date_of_birth: date, today: Optional[date] = None) -> int:
    """Completed calendar years."""
    today = today or date.today()
    had_birthday = (today.month, today.day) >= (date_of_birth.month, date_of_birth.day)
    return today.year - date_of_birth.year - (0 if had_birthday else 1)


def minimum_age_for(rules: Dict[str, Any]) -> int:
    return max(
        settings.kyc_minimum_age, rules.get("age_gate", {}).get("minimum_age", 0)
    )


def compute_identity_score(
    ocr_result: Dict[str, Any],
    submitted_name: str,
    submitted_number: str,
    submitted_birth: date,
) -> Tuple[float, Dict[str, Any]]:
    """OCR confidence 40%, name match 35%, document number match 25%."""
    confidence = min(max(float(ocr_result.get("confidence", 0.0)), 0.0), 1.0)
    name_match = normalize_name(submitted_name) == normalize_name(
        ocr_result.get("extracted_name", "")
    )
    number_match = (
        submitted_number.strip().upper()
        == str(ocr_result.get("extracted_document_number", "")).strip().upper()
    )
    dob_match = ocr_result.get("extracted_date_of_birth") == submitted_birth.isoformat()
    score = confidence * 0.40 + 0.35 * name_match + 0.25 * number_match
    breakdown = {
        "ocr_confidence": round(confidence, 4),
        "name_match": name_match,
        "document_number_match": number_match,
        "date_of_birth_match": dob_match,
        "total": round(score, 4),
    }
    return round(score, 4), breakdown


def decide_status(
    score: float,
    *,
    underage: bool,
    name_match: bool,
    number_match: bool,
    dob_match: bool,
    pep_match: bool,
    suspicious: bool = False,
    sanctions: Optional[str] = None,  # screening outcome, None if not required
) -> str:
    if sanctions == POSSIBLE_MATCH:
        return "review"
    if underage or score < settings.kyc_score_threshold_review:
        return "rejected"
    identity = name_match and number_match and dob_match
    screened = sanctions in (None, CLEAR)
    clean = identity and not pep_match and not suspicious and screened
    if clean and score >= settings.kyc_score_threshold_verified:
        return "verified"
    return "review"


def is_valid_transition(current: str, target: str) -> bool:
    return target in VALID_TRANSITIONS.get(current, set())
