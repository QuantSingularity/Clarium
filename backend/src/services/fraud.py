"""
Signals that a submission deserves a human look.

These catch careless tampering and reuse. They are not forgery detection: a well
made fake raises none of them. Any signal blocks automatic verification.
"""

from datetime import date
from typing import Any, Dict, List

from .screening import normalize_name

EDITING_SOFTWARE = (
    b"Adobe Photoshop",
    b"GIMP",
    b"Paint.NET",
    b"paint.net",
    b"Affinity Photo",
    b"Pixelmator",
    b"Canva",
    b"iLovePDF",
    b"PDFescape",
)


def file_signals(content: bytes) -> List[str]:
    """Names of image editors left in the file's metadata."""
    if any(marker in content for marker in EDITING_SOFTWARE):
        return ["editing_software"]
    return []


def mrz_signals(mrz: Dict[str, Any], full_name: str, nationality: str) -> List[str]:
    signals = []
    if mrz["composite_valid"] is False:
        signals.append("mrz_check_digit_mismatch")
    if mrz["expiry"] and mrz["expiry"] < date.today():
        signals.append("document_expired")
    if mrz["name"]:
        printed = set(normalize_name(mrz["name"]))
        declared = set(normalize_name(full_name))
        # The MRZ truncates long names, so require only a shared part.
        if printed and not printed & declared:
            signals.append("mrz_name_mismatch")
    if len(nationality) == 3 and mrz["nationality"] != nationality.upper():
        signals.append("mrz_nationality_mismatch")
    return signals
