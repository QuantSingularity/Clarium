"""
Sanctions screening of KYC applicants.

The outcome is one of:
  clear          screened, nothing found
  possible_match a person must decide
  unscreenable   the name is not in the Latin alphabet, so it was not compared
  unavailable    the list is missing, unreadable, empty or stale

Only "clear" may be approved automatically. Results are for administrators:
applicants and service keys must never learn of a match.
"""

import asyncio
import logging
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from ..config import settings
from .sanctions_list import Entry, ListUnavailable, SanctionsList, load_list
from .sanctions_match import NameMatch, Similar, is_screenable

logger = logging.getLogger("clarium.sanctions")

CLEAR = "clear"
POSSIBLE_MATCH = "possible_match"
UNSCREENABLE = "unscreenable"
UNAVAILABLE = "unavailable"

MAX_RECORDED_MATCHES = 20
QUALITY_ORDER = {"exact": 0, "partial": 1, "approximate": 2}
DOB_ORDER = {"match": 0, "year_match": 1, "not_listed": 2, "differs": 3}


def _compare_birth(entry: Entry, births: Sequence[date]) -> str:
    """The best agreement between any applicant date and the listed ones."""
    if any(born in entry.birth_dates for born in births):
        return "match"
    if any(born.year in entry.birth_years for born in births):
        return "year_match"
    return "differs" if entry.birth_years else "not_listed"


def _explain(match: NameMatch, dob: str) -> str:
    agreed = ", ".join(
        mine if mine == theirs else f"{mine} ~ {theirs}" for mine, theirs in match.pairs
    )
    text = f"{match.quality.capitalize()} {match.listed.kind} match on {agreed}."
    if match.listed_only:
        text += f" Only in the list: {', '.join(match.listed_only)}."
    if match.applicant_only:
        text += f" Only in the applicant name: {', '.join(match.applicant_only)}."
    return (
        text
        + {
            "match": " Date of birth agrees.",
            "year_match": " Year of birth agrees.",
            "differs": " Date of birth differs.",
            "not_listed": " The list gives no date of birth.",
        }[dob]
    )


def _search(
    current: SanctionsList,
    names: Sequence[tuple],
    births: Sequence[date],
) -> List[Dict[str, Any]]:
    """The strongest match for each listed person."""
    born = set(births)
    dob_agrees = {
        e.ent_num for e in current.entries.values() if born & set(e.birth_dates)
    }
    cache: Similar = {}
    best: Dict[int, tuple] = {}
    for name, source in names:
        for match in current.index.search(name, dob_agrees, cache):
            entry = current.entries[match.listed.ent_num]
            dob = _compare_birth(entry, births)
            # The declared name is preferred over text read from the document.
            rank = (
                QUALITY_ORDER[match.quality],
                match.edits,
                source != "application",
            )
            if entry.ent_num in best and best[entry.ent_num][0] <= rank:
                continue
            best[entry.ent_num] = (
                rank,
                {
                    "ent_num": entry.ent_num,
                    "listed_name": entry.name,
                    "matched_name": match.listed.name,
                    "matched_on": match.listed.kind,
                    "quality": match.quality,
                    "screened_name": name,
                    "screened_from": source,
                    "program": entry.program,
                    "listed_births": entry.births,
                    "date_of_birth": dob,
                    "explanation": _explain(match, dob),
                },
            )
    ordered = sorted(
        best.values(), key=lambda item: (DOB_ORDER[item[1]["date_of_birth"]], item[0])
    )
    return [match for _, match in ordered]


def _screen(
    applicant_name: str,
    document_names: Iterable[str],
    births: Sequence[date],
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "status": UNAVAILABLE,
        "reason": None,
        "list_version": None,
        "list_date": None,
        "screened_at": datetime.now(timezone.utc).isoformat(),
        "match_count": 0,
        "matches": [],
    }
    try:
        current = load_list()
    except ListUnavailable as error:
        logger.error("Sanctions list unavailable: %s", error)
        result.update(
            reason=error.reason,
            list_version=error.version,
            list_date=error.list_date.isoformat() if error.list_date else None,
        )
        return result

    names = [(applicant_name, "application")]
    seen = {applicant_name.strip().casefold()}
    for name in document_names:
        if isinstance(name, str) and name.strip().casefold() not in seen:
            seen.add(name.strip().casefold())
            names.append((name, "document"))
    matches = _search(current, names, births)

    if matches:
        status = POSSIBLE_MATCH
    else:
        status = CLEAR if is_screenable(applicant_name) else UNSCREENABLE
    result.update(
        status=status,
        list_version=current.version,
        list_date=current.list_date.isoformat(),
        match_count=len(matches),
        matches=matches[:MAX_RECORDED_MATCHES],
    )
    return result


async def screen_applicant(
    applicant_name: str,
    document_names: Iterable[str],
    births: Sequence[date],
) -> Optional[Dict[str, Any]]:
    """
    Screen one applicant. births holds the declared date of birth and any read
    from the document. Returns None when screening is not required.
    """
    if not settings.sanctions_required:
        return None
    return await asyncio.to_thread(
        _screen, applicant_name, list(document_names), list(births)
    )


def audit_summary(screening: Dict[str, Any]) -> Dict[str, Any]:
    """What goes into the permanent log: no names and no dates of birth."""
    return {
        "status": screening["status"],
        "reason": screening["reason"],
        "list_version": screening["list_version"],
        "list_date": screening["list_date"],
        "match_count": screening["match_count"],
        "matches": [
            {
                "ent_num": m["ent_num"],
                "matched_on": m["matched_on"],
                "quality": m["quality"],
                "date_of_birth": m["date_of_birth"],
            }
            for m in screening["matches"]
        ],
    }


def list_status() -> Dict[str, Any]:
    """For administrators: can applicants be screened right now? Blocking."""
    status: Dict[str, Any] = {
        "required": settings.sanctions_required,
        "status": "disabled",
        "message": None,
        "version": None,
        "list_date": None,
        "max_age_hours": settings.sanctions_max_age_hours,
        "individuals": 0,
        "names": 0,
    }
    if not settings.sanctions_required:
        return status
    try:
        current = load_list()
    except ListUnavailable as error:
        status.update(
            status=error.reason,
            message=str(error),
            version=error.version,
            list_date=error.list_date.isoformat() if error.list_date else None,
        )
        return status
    status.update(
        status="ok",
        version=current.version,
        list_date=current.list_date.isoformat(),
        individuals=len(current.entries),
        names=current.name_count,
    )
    return status
