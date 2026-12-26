"""
Clarium AML Rule Engine

Every applicable jurisdiction is evaluated and the strictest outcome wins. A
transaction is flagged when a mandatory rule fires, or when the combined risk
score reaches AML_HIGH_RISK_SCORE. A blocked country gives status "blocked".
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import AMLCheck, KYCSubmission
from .currency import convert
from .screening import screen_names

logger = logging.getLogger("clarium.aml")

# Baseline risk by ISO 3166-1 alpha-2 code, 0.0 (low) to 1.0 (very high).
COUNTRY_RISK_SCORES: Dict[str, float] = {
    "AF": 0.95, "KP": 0.98, "IR": 0.92, "SY": 0.93, "YE": 0.88, "LY": 0.85,
    "SO": 0.87, "SD": 0.82, "MM": 0.80, "VE": 0.78, "CU": 0.75, "BY": 0.72,
    "RU": 0.70, "NG": 0.62, "PK": 0.60, "MX": 0.55, "UA": 0.50, "EG": 0.48,
    "CN": 0.45, "TR": 0.42, "US": 0.05, "GB": 0.05, "DE": 0.05, "FR": 0.06,
    "JP": 0.04, "CA": 0.05, "AU": 0.05, "CH": 0.06, "SG": 0.06, "NL": 0.05,
}  # fmt: skip
DEFAULT_COUNTRY_RISK = 0.35

# Structuring: repeated amounts just under the reporting threshold.
STRUCTURING_BAND = 0.90
STRUCTURING_COUNT = 3
AGGREGATION_WINDOW = timedelta(hours=24)


@dataclass
class AMLResult:
    risk_score: float
    flagged: bool
    blocked: bool
    flag_reasons: List[str]
    pep_match: bool
    pep_details: Optional[List[Dict]]
    pep_screened: bool
    amount_usd: Optional[float]

    @property
    def status(self) -> str:
        if self.blocked:
            return "blocked"
        return "flagged" if self.flagged else "clear"


@dataclass(frozen=True)
class _Facts:
    """Everything about a transaction that does not depend on the jurisdiction."""

    amount: float
    currency: str
    countries: Tuple[str, ...]
    recent_count: Optional[int]  # None without a user_id
    history_usd: Tuple[float, ...]
    pep_match: bool
    kyc_status: Optional[str]  # None when KYC is not required


@dataclass(frozen=True)
class _Verdict:
    score: float
    flagged: bool
    blocked: bool
    reasons: List[str]


def _evaluate(rules: Dict, facts: _Facts) -> _Verdict:
    reasons: List[str] = []
    score = 0.0
    mandatory = False
    blocked = False

    def hit(weight: float, reason: str, *, always_flag: bool = True) -> None:
        nonlocal score, mandatory
        score += weight
        mandatory = mandatory or always_flag
        reasons.append(reason)

    limits = rules.get("transaction_limits", {})
    aml_rules = rules.get("aml_rules", {})
    geo = rules.get("geographic_restrictions", {})
    local = rules.get("currency", "USD")
    amount, currency = facts.amount, facts.currency

    # Amount rules, evaluated in the jurisdiction's own currency
    reporting = aml_rules.get("ctr_threshold") or limits.get("cash_reporting_threshold")
    if not reporting:
        reporting = convert(settings.aml_amount_threshold, "USD", local)

    local_amount = convert(amount, currency, local)
    if local_amount is None or reporting is None:
        hit(0.40, f"No current rate for {currency}: thresholds need manual review")
    else:
        if local_amount >= reporting:
            hit(0.40, f"Amount {amount:.2f} {currency} meets reporting threshold "
                      f"{reporting:.0f} {local}")  # fmt: skip
        maximum = limits.get("max_single_transaction")
        if maximum and local_amount > maximum:
            hit(0.30, f"Amount exceeds single transaction limit {maximum} {local}")

    if (
        facts.recent_count is not None
        and facts.recent_count >= settings.aml_velocity_max_transactions
    ):
        hit(0.35, f"Velocity: {facts.recent_count + 1} transactions in "
                  f"{settings.aml_velocity_window_minutes} minutes")  # fmt: skip

    if (
        facts.recent_count is not None
        and local_amount is not None
        and reporting is not None
    ):
        converted = (convert(a, "USD", local) for a in facts.history_usd)
        history = [a for a in converted if a is not None]

        daily = limits.get("daily_aggregate_limit")
        if daily and sum(history) + local_amount > daily:
            hit(0.35, f"24 hour total exceeds {daily} {local}")

        floor = reporting * STRUCTURING_BAND
        near = [a for a in [*history, local_amount] if floor <= a < reporting]
        if (
            aml_rules.get("structuring_detection")
            and floor <= local_amount < reporting
            and len(near) >= STRUCTURING_COUNT
        ):
            hit(0.40, f"Structuring: {len(near)} transactions just under "
                      f"{reporting:.0f} {local} in 24 hours")  # fmt: skip

    # Geography
    countries = facts.countries
    listed = {
        key: sorted(set(countries) & set(geo.get(key, [])))
        for key in ("blocked_countries", "high_risk_countries", "enhanced_monitoring")
    }
    geo_risk = max(
        (COUNTRY_RISK_SCORES.get(c, DEFAULT_COUNTRY_RISK) for c in countries),
        default=DEFAULT_COUNTRY_RISK,
    )
    if listed["blocked_countries"]:
        blocked = True
        hit(1.0, f"Geographic: blocked country {listed['blocked_countries']}")
    elif listed["high_risk_countries"]:
        hit(geo_risk * 0.50,
            f"Geographic: high risk country {listed['high_risk_countries']}")  # fmt: skip
    elif listed["enhanced_monitoring"]:
        hit(0.25, f"Geographic: monitored country {listed['enhanced_monitoring']}",
            always_flag=False)  # fmt: skip
    elif geo_risk >= 0.70:
        hit(geo_risk * 0.20, f"Geographic: elevated baseline risk {geo_risk:.2f}",
            always_flag=False)  # fmt: skip
    else:
        score += geo_risk * 0.05

    if facts.pep_match:
        hit(0.50, "PEP match")

    if facts.kyc_status == "rejected":
        blocked = True
        hit(1.0, "Customer failed KYC")
    elif facts.kyc_status not in (None, "verified"):
        hit(0.40, f"Customer is not KYC verified ({facts.kyc_status})")

    score = min(round(score, 4), 1.0)
    flagged = mandatory or score >= settings.aml_high_risk_score
    return _Verdict(score, flagged, blocked, reasons if flagged else [])


async def run_aml_check(
    db: AsyncSession,
    *,
    rulesets: Dict[str, Dict],
    transaction_id: str,
    user_id: Optional[str],
    amount: float,
    currency: str,
    source_country: Optional[str] = None,
    destination_country: Optional[str] = None,
    sender_name: Optional[str] = None,
    counterparty_name: Optional[str] = None,
    kyc_status: Optional[str] = None,
) -> AMLResult:
    now = datetime.now(timezone.utc)
    recent_count: Optional[int] = None
    history: Tuple[float, ...] = ()
    if user_id:
        velocity_start = now - timedelta(minutes=settings.aml_velocity_window_minutes)
        recent_count = await db.scalar(
            select(func.count(AMLCheck.id)).where(
                AMLCheck.user_id == user_id, AMLCheck.checked_at >= velocity_start
            )
        )
        rows = await db.execute(
            select(AMLCheck.amount_usd).where(
                AMLCheck.user_id == user_id,
                AMLCheck.checked_at >= now - AGGREGATION_WINDOW,
                AMLCheck.amount_usd.is_not(None),
            )
        )
        history = tuple(float(value) for value in rows.scalars())

    # PEP screening by name: verified KYC name plus any names on the request
    names = [sender_name, counterparty_name]
    if user_id:
        customer = (
            await db.execute(
                select(KYCSubmission.full_name, KYCSubmission.ocr_raw).where(
                    KYCSubmission.user_id == user_id
                )
            )
        ).one_or_none()
        if customer:
            names.append(customer.full_name)
            names.extend((customer.ocr_raw or {}).get("document_names", []))
    pep_screened = any(n and n.strip() for n in names)
    matches = await screen_names(db, names) if pep_screened else []

    facts = _Facts(
        amount=amount,
        currency=currency,
        countries=tuple(c.upper() for c in (source_country, destination_country) if c),
        recent_count=recent_count,
        history_usd=history,
        pep_match=bool(matches),
        kyc_status=kyc_status,
    )
    verdicts = {code: _evaluate(rules, facts) for code, rules in rulesets.items()}

    label = len(verdicts) > 1
    reasons = [
        f"[{code}] {reason}" if label else reason
        for code, verdict in verdicts.items()
        for reason in verdict.reasons
    ]
    score = max(v.score for v in verdicts.values())
    flagged = any(v.flagged for v in verdicts.values())
    if flagged:
        logger.info("AML flagged txn=%s score=%s", transaction_id, score)

    amount_usd = convert(amount, currency, "USD")
    return AMLResult(
        risk_score=score,
        flagged=flagged,
        blocked=any(v.blocked for v in verdicts.values()),
        flag_reasons=reasons,
        pep_match=bool(matches),
        pep_details=matches or None,
        pep_screened=pep_screened,
        amount_usd=None if amount_usd is None else round(amount_usd, 4),
    )
