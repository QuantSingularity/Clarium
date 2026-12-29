"""
Loads the operator supplied sanctions list: OFAC's sdn.csv and alt.csv.

Neither file has a header row, and "-0-" means empty.
  sdn.csv: ent_num, SDN_Name, SDN_Type, Program, Title, Call_Sign, Vess_type,
           Tonnage, GRT, Vess_flag, Vess_owner, Remarks
  alt.csv: ent_num, alt_num, alt_type, alt_name, alt_remarks

Applicants are people, so only entries of type "individual" are kept. Dates of
birth are read from the Remarks text.

A list that is missing, unreadable, empty or stale raises ListUnavailable. The
files carry no publication date, so their age is the file modification time.
"""

import csv
import hashlib
import io
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Dict, FrozenSet, List, Optional, Tuple

from ..config import settings
from .sanctions_match import ListedName, NameIndex, listed_name

SDN_FILE = "sdn.csv"
ALT_FILE = "alt.csv"
SDN_COLUMNS = 12
ALT_COLUMNS = 5
NULL = "-0-"
END_OF_FILE = "\x1a"  # some exports end with a DOS end of file character
MAX_CLOCK_SKEW = timedelta(hours=1)

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
DOB_SEGMENT = re.compile(r"^\s*(?:alt\.\s*)?DOB\b(.*)$", re.IGNORECASE)
DOB_PART = re.compile(
    r"(?P<circa>circa\s+)?"
    r"(?:(?:(?P<day>\d{1,2})\s+)?(?P<month>[A-Za-z]{3})[a-z]*\s+)?"
    r"(?P<year>(?:18|19|20)\d{2})"
    r"(?P<to>\s+to\s+)?",
    re.IGNORECASE,
)


class ListUnavailable(Exception):
    """The list cannot be used. reason: missing, unreadable, empty or stale."""

    def __init__(
        self,
        reason: str,
        message: str,
        version: Optional[str] = None,
        list_date: Optional[datetime] = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.version = version
        self.list_date = list_date


@dataclass
class Entry:
    ent_num: int
    name: str
    program: str
    births: List[str] = field(default_factory=list)  # as written in the list
    birth_dates: FrozenSet[date] = frozenset()
    birth_years: FrozenSet[int] = frozenset()


@dataclass
class SanctionsList:
    version: str  # SHA-256 over both files
    list_date: datetime  # modification time of the older file
    entries: Dict[int, Entry]
    index: NameIndex

    @property
    def name_count(self) -> int:
        return len(self.index.names)


def parse_births(remarks: str) -> Tuple[List[str], FrozenSet[date], FrozenSet[int]]:
    """
    Read "DOB 17 Jan 1941", "alt. DOB circa 1968", "DOB 1960 to 1962" and so on.
    Returns the text as listed, exact dates, and years (circa widens by one).
    """
    written: List[str] = []
    dates = set()
    years = set()
    for segment in remarks.split(";"):
        found = DOB_SEGMENT.match(segment)
        if not found:
            continue
        value = found[1].strip().rstrip(".")
        written.append(value)
        range_start = None
        for part in DOB_PART.finditer(value):
            year = int(part["year"])
            month = (part["month"] or "").lower()
            if part["day"] and month in MONTHS and not part["circa"]:
                try:
                    dates.add(date(year, MONTHS.index(month) + 1, int(part["day"])))
                except ValueError:
                    pass  # an impossible date still counts for its year
            years.add(year)
            if part["circa"]:
                years.update((year - 1, year + 1))
            if range_start is not None:
                years.update(range(range_start, year + 1))
            range_start = year if part["to"] else None
    return written, frozenset(dates), frozenset(years)


def _value(cell: str) -> str:
    cell = cell.strip()
    return "" if cell == NULL else cell


def _rows(content: bytes, columns: int, name: str) -> List[List[str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252")  # a ValueError here means unreadable
    if "\x00" in text:
        raise ValueError(f"{name} is not a text file")
    rows = []
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    for row in reader:
        if not row or all(cell.strip(f" {END_OF_FILE}") == "" for cell in row):
            continue
        if len(row) != columns:
            raise ValueError(
                f"{name} line {reader.line_num}: expected {columns} columns, "
                f"found {len(row)}"
            )
        rows.append([_value(cell) for cell in row])
    return rows


def parse_list(sdn: bytes, alt: bytes) -> Tuple[Dict[int, Entry], List[ListedName]]:
    """
    Parse both files. Any malformed row rejects the whole list: a partly read
    list would silently miss people.
    """
    sdn_rows = _rows(sdn, SDN_COLUMNS, SDN_FILE)
    alt_rows = _rows(alt, ALT_COLUMNS, ALT_FILE)

    entries: Dict[int, Entry] = {}
    names: List[ListedName] = []
    known = set()
    for row in sdn_rows:
        ent_num, name, kind = int(row[0]), row[1], row[2].lower()
        if not name or ent_num in known:
            raise ValueError(f"{SDN_FILE}: entry {ent_num} is unnamed or repeated")
        known.add(ent_num)
        if kind != "individual":
            continue
        written, dates, years = parse_births(row[11])
        entries[ent_num] = Entry(ent_num, name, row[3], written, dates, years)
        names.append(listed_name(ent_num, name, "primary name"))

    for row in alt_rows:
        ent_num = int(row[0])
        if ent_num not in known:
            raise ValueError(
                f"{ALT_FILE}: entry {ent_num} is not in {SDN_FILE}, so the files "
                "are incomplete or from different publications"
            )
        if ent_num in entries and row[3]:
            alias_type = row[2].rstrip(".").lower() or "aka"
            names.append(listed_name(ent_num, row[3], f"alias ({alias_type})"))

    return entries, names


_lock = threading.Lock()
_cache: Dict[str, object] = {"signature": None, "result": None}


def _signature(paths: List[str]) -> Tuple:
    stats = [os.stat(path) for path in paths]
    return tuple((p, s.st_mtime_ns, s.st_size, s.st_ino) for p, s in zip(paths, stats))


def _read(paths: List[str], signature: Tuple) -> SanctionsList:
    contents = []
    for path in paths:
        with open(path, "rb") as handle:
            contents.append(handle.read())
    if _signature(paths) != signature:
        raise ListUnavailable("unreadable", "The list changed while being read")

    digest = hashlib.sha256()
    for content in contents:
        digest.update(len(content).to_bytes(8, "big") + content)
    version = digest.hexdigest()
    oldest = min(mtime for _, mtime, _, _ in signature) / 1e9
    list_date = datetime.fromtimestamp(oldest, timezone.utc)

    sdn, alt = contents
    try:
        entries, names = parse_list(sdn, alt)
    except (ValueError, csv.Error) as error:
        raise ListUnavailable("unreadable", str(error), version, list_date) from error
    # Every entry has one primary name, so equal counts mean no aliases at all.
    if not entries or len(names) == len(entries):
        raise ListUnavailable(
            "empty",
            f"No individuals in {SDN_FILE}, or no aliases for them in {ALT_FILE}",
            version,
            list_date,
        )
    return SanctionsList(version, list_date, entries, NameIndex(names))


def load_list() -> SanctionsList:
    """
    The current list. It is parsed again only when a file changes, and its age is
    checked on every call. Blocking: call it in a worker thread.
    """
    paths = [
        os.path.join(settings.sanctions_list_dir, name) for name in (SDN_FILE, ALT_FILE)
    ]
    with _lock:
        try:
            signature = _signature(paths)
            if signature != _cache["signature"]:
                try:
                    result: object = _read(paths, signature)
                except ListUnavailable as error:
                    result = error
                _cache.update(signature=signature, result=result)
            result = _cache["result"]
        except FileNotFoundError as error:
            raise ListUnavailable(
                "missing", f"{error.filename} does not exist"
            ) from error
        except OSError as error:
            raise ListUnavailable(
                "unreadable", f"{error.filename} cannot be read: {error.strerror}"
            ) from error

    if isinstance(result, ListUnavailable):
        raise ListUnavailable(
            result.reason, str(result), result.version, result.list_date
        )
    assert isinstance(result, SanctionsList)

    age = datetime.now(timezone.utc) - result.list_date
    limit = timedelta(hours=settings.sanctions_max_age_hours)
    if age > limit or age < -MAX_CLOCK_SKEW:
        problem = (
            f"is older than {settings.sanctions_max_age_hours} hours"
            if age > limit
            else "has a modification time in the future"
        )
        raise ListUnavailable(
            "stale", f"The list {problem}", result.version, result.list_date
        )
    return result
