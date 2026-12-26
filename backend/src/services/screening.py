"""Name screening against the PEP list, including aliases."""

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Dict, Iterable, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import PEPEntry

FUZZY_THRESHOLD = 0.90


def normalize_name(name: str) -> List[str]:
    """Casefold, strip accents and punctuation, and return sorted tokens."""
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return sorted(re.findall(r"[^\W_]+", plain.casefold()))


def names_match(candidate: str, listed: str) -> bool:
    a, b = normalize_name(candidate), normalize_name(listed)
    if not a or not b:
        return False
    if a == b:
        return True
    # Extra middle names: every part of a multi part listed name is present.
    if len(b) > 1 and set(b) <= set(a):
        return True
    return SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= FUZZY_THRESHOLD


async def screen_names(db: AsyncSession, names: Iterable[str]) -> List[Dict]:
    """
    Return PEP entries matching any of the given names.

    This scans the whole list, which suits lists of a few thousand entries.
    Use an indexed screening service for full commercial lists.
    """
    candidates = [n for n in names if n and n.strip()]
    if not candidates:
        return []
    entries = (await db.execute(select(PEPEntry))).scalars().all()
    return [
        {
            "name": entry.full_name,
            "country": entry.country,
            "position": entry.position,
            "risk_level": entry.risk_level,
        }
        for entry in entries
        if any(
            names_match(candidate, listed)
            for candidate in candidates
            for listed in [entry.full_name, *(entry.aliases or [])]
        )
    ]
