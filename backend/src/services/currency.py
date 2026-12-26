"""
Currency conversion for threshold checks.

Without FX_RATES_URL a fixed, indicative table is used (development). With it,
rates are fetched from a feed shaped like https://open.er-api.com/v6/latest/USD
(that provider requires attribution). If the feed is older than
FX_MAX_AGE_HOURS, foreign currencies cannot be converted and those transactions
are flagged for manual review.
"""

import asyncio
import logging
import time
from typing import Dict, Optional

import httpx

from ..config import settings
from . import metrics

logger = logging.getLogger("clarium.fx")

REFRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 300

STATIC_USD_PER_UNIT = {
    "USD": 1.0, "EUR": 1.08, "GBP": 1.27, "SGD": 0.74, "AED": 0.2723,
    "CHF": 1.12, "CAD": 0.73, "AUD": 0.66, "JPY": 0.0067, "CNY": 0.14,
    "INR": 0.012, "PKR": 0.0036,
}  # fmt: skip


class _Feed:
    rates: Dict[str, float] = {}  # USD per unit
    published: float = 0.0  # unix time of the data
    next_attempt: float = 0.0
    lock = asyncio.Lock()


async def ensure_rates() -> None:
    """Refresh the feed when due. A failure keeps the previous rates."""
    if not settings.fx_rates_url or time.time() < _Feed.next_attempt:
        return
    async with _Feed.lock:
        if time.time() < _Feed.next_attempt:
            return
        _Feed.next_attempt = time.time() + RETRY_SECONDS
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(settings.fx_rates_url)
                response.raise_for_status()
                body = response.json()
            if body.get("base_code", body.get("base")) != "USD":
                raise ValueError("feed base currency must be USD")
            rates = {
                code.upper(): 1 / float(per_usd)
                for code, per_usd in body["rates"].items()
                if float(per_usd) > 0
            }
            _Feed.published = float(body.get("time_last_update_unix") or time.time())
            _Feed.rates = rates
            _Feed.next_attempt = time.time() + REFRESH_SECONDS
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            logger.error("Exchange rate refresh failed: %s", error)
            metrics.FX_FAILURES.inc()


def _table() -> Dict[str, float]:
    if not settings.fx_rates_url:
        return STATIC_USD_PER_UNIT
    if time.time() - _Feed.published > settings.fx_max_age_hours * 3600:
        return {}
    return _Feed.rates


def convert(amount: float, source: str, target: str) -> Optional[float]:
    """Return the amount in the target currency, or None if no current rate."""
    source, target = source.upper(), target.upper()
    if source == target:
        return amount
    rates = {"USD": 1.0, **_table()}
    if source not in rates or target not in rates:
        return None
    return amount * rates[source] / rates[target]
