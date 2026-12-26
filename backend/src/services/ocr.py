"""
Document reading.

OCR_SERVICE_URL selects the provider:
  "tesseract"  local OCR. Corrects rotation, skew, lighting and perspective,
               then checks the document against the application. Passports are
               also checked through the machine readable zone (MRZ).
  "mock"       development only: echoes the application without reading anything.
  http(s) URL  external service returning the same fields.

None of these detects forgery or proves that the person holding the document is
its owner. Use a specialist identity verification provider for that.
"""

import asyncio
import base64
import csv
import hashlib
import io
import random
import re
import time
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ..config import settings
from .fraud import mrz_signals
from .imaging import variants
from .screening import normalize_name

TIMEOUT_SECONDS = 30
READ_BUDGET_SECONDS = 45  # across all corrected versions of one document
MIN_WORDS = 3
MIN_CONFIDENCE = 0.40
_slots = asyncio.Semaphore(2)  # OCR is CPU heavy

MRZ_LINE_2 = re.compile(r"[A-Z0-9<]{9}\d[A-Z<]{3}\d{6}\d[MFX<]\d{6}\d[A-Z0-9<]*")
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
# A name counts only where the document says it is one: after a name label at the
# start of a line, or in a passport MRZ. Headings and other text never do.
NAME_LABEL = re.compile(
    r"^\W*(?:(?P<full>full name|name)|(?P<surname>surname|last name|family name)"
    r"|(?P<given>given names?|first names?|forenames?))\b(?!\s+of\b)"
    r"[\s:.\-]*(?P<value>.*)$",
    re.IGNORECASE,
)


class OCRUnavailable(RuntimeError):
    """The OCR provider could not be used."""


class UnreadableDocument(ValueError):
    """Too little text could be read. The applicant should upload a better image."""


async def _run(command: List[str], data: bytes) -> bytes:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError as error:
        raise OCRUnavailable(f"{command[0]} is not installed") from error
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), TIMEOUT_SECONDS)
    except asyncio.TimeoutError as error:
        process.kill()
        await process.wait()
        raise UnreadableDocument("The document took too long to read") from error
    if process.returncode != 0:
        raise UnreadableDocument("The document could not be read")
    return output


def _check_digit(value: str) -> int:
    total = 0
    for index, char in enumerate(value):
        number = 0 if char == "<" else int(char, 36)
        total += number * (7, 3, 1)[index % 3]
    return total % 10


# Characters OCR confuses, applied where the MRZ layout fixes the character class.
TO_DIGIT = str.maketrans("OQDILZSGB", "000112568")
TO_LETTER = str.maketrans("012568", "OIZSGB")
MRZ_DIGITS = (9, *range(13, 20), *range(21, 28), 42, 43)
MRZ_LETTERS = (10, 11, 12)


def _repair_mrz(line: str) -> str:
    """Fix look alike characters in a second MRZ line. Check digits still decide."""
    if len(line) < 28:
        return line
    chars = list(line)
    for positions, table in ((MRZ_DIGITS, TO_DIGIT), (MRZ_LETTERS, TO_LETTER)):
        for index in positions:
            if index < len(chars):
                chars[index] = chars[index].translate(table)
    return "".join(chars)


def _repair_number(printed: str, wanted: str, check: str) -> str:
    """
    The number field mixes letters and digits. Accept the declared number only if
    it differs by look alike characters and satisfies the printed check digit.
    """
    printed = printed.replace("<", "")
    if (
        printed != wanted
        and len(printed) == len(wanted)
        and printed.translate(TO_DIGIT) == wanted.translate(TO_DIGIT)
        and check.isdigit()
        and _check_digit(wanted.ljust(9, "<")) == int(check)
    ):
        return wanted
    return printed


def _mrz_date(value: str, *, past: bool) -> Optional[date]:
    try:
        parsed = datetime.strptime(value, "%y%m%d").date()
    except ValueError:
        return None
    if past and parsed > date.today():
        parsed = parsed.replace(year=parsed.year - 100)
    return parsed


def _mrz_name(lines: List[str]) -> str:
    """Name from the first MRZ line, such as P<UTOERIKSSON<<ANNA<MARIA<<<."""
    for line in lines:
        compact = line.replace(" ", "").upper()
        if len(compact) > 10 and compact.startswith("P") and "<<" in compact:
            return " ".join(compact[5:].replace("<", " ").split())
    return ""


def parse_mrz(lines: List[str], expected: str = "") -> Optional[Dict[str, Any]]:
    """Read a passport MRZ whose number and birth date check digits are valid."""
    for line in lines:
        compact = line.replace(" ", "").upper()
        match = MRZ_LINE_2.search(compact) or MRZ_LINE_2.match(_repair_mrz(compact))
        if not match:
            continue
        mrz = _repair_mrz(match.group())
        document = _repair_number(mrz[0:9], expected, mrz[9])
        mrz = document.ljust(9, "<") + mrz[9:]
        number, born, expires = mrz[0:9], mrz[13:19], mrz[21:27]
        if _check_digit(number) != int(mrz[9]) or _check_digit(born) != int(mrz[19]):
            continue
        birth = _mrz_date(born, past=True)
        if not birth:
            continue
        composite = None  # only checkable when the whole line was read
        if len(mrz) == 44 and mrz[43].isdigit():
            checked = mrz[0:10] + mrz[13:20] + mrz[21:43]
            composite = _check_digit(checked) == int(mrz[43])
        return {
            "number": number.replace("<", ""),
            "date_of_birth": birth,
            "expiry": _mrz_date(expires, past=False),
            "nationality": mrz[10:13].replace("<", ""),
            "composite_valid": composite,
            "name": _mrz_name(lines),
        }
    return None


def find_dates(text: str) -> set:
    """Every plausible date in the text, trying day first and month first."""
    candidates = []
    for y, m, d in re.findall(r"\b(\d{4})[-./ ](\d{2})[-./ ](\d{2})\b", text):
        candidates.append((y, m, d))
    for a, b, y in re.findall(r"\b(\d{1,2})[-./ ](\d{1,2})[-./ ](\d{4})\b", text):
        candidates += [(y, b, a), (y, a, b)]
    for d, name, y in re.findall(
        r"\b(\d{1,2})[- ]([A-Za-z]{3})[a-z]*[- ](\d{4})\b", text
    ):
        if name.upper() in MONTHS:
            candidates.append((y, MONTHS.index(name.upper()) + 1, d))
    found = set()
    for y, m, d in candidates:
        try:
            found.add(date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return found


def labelled_names(lines: List[str]) -> List[str]:
    """Complete names printed next to, or just below, a name label."""
    parts: Dict[str, List[str]] = {"full": [], "surname": [], "given": []}
    for index, line in enumerate(lines):
        label = NAME_LABEL.match(line)
        if not label:
            continue
        value = label["value"].strip()
        # A bare or bilingual label ("Surname / Nom") has its value underneath.
        if not value or value.startswith("/"):
            below = lines[index + 1] if index + 1 < len(lines) else ""
            value = "" if NAME_LABEL.match(below) else below.strip()
        if value:
            parts[next(kind for kind in parts if label[kind])].append(value)
    paired = [f"{g} {s}" for s in parts["surname"] for g in parts["given"]]
    return parts["full"] + paired


def _same_name(declared: str, printed: str) -> bool:
    """Every part must agree. A single word is too little to verify on."""
    wanted = normalize_name(declared)
    return len(wanted) > 1 and wanted == normalize_name(printed)


def _alphanumeric(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def match_text(
    lines: List[str],
    confidence: float,
    *,
    document_type: str,
    full_name: str,
    document_number: str,
    date_of_birth: date,
    nationality: str = "",
) -> Dict[str, Any]:
    """Compare recognised text with what the applicant declared."""
    text = "\n".join(lines)

    wanted = _alphanumeric(document_number)
    number = ""
    for line in lines:
        words = [_alphanumeric(w) for w in line.split()]
        # Whole words only, allowing a number printed in up to three groups.
        groups = {
            "".join(words[i : i + size])
            for size in (1, 2, 3)
            for i in range(len(words))
        }
        if wanted in groups:
            number = document_number
            break
    birth = date_of_birth if date_of_birth in find_dates(text) else None

    mrz = parse_mrz(lines, wanted) if document_type == "passport" else None
    if mrz:  # check digits make the MRZ more reliable than free text
        number = document_number if mrz["number"] == wanted else mrz["number"]
        birth = mrz["date_of_birth"]

    names = labelled_names(lines)
    if mrz and mrz["name"]:
        names.append(mrz["name"])
    name_found = any(_same_name(full_name, name) for name in names)

    signals = mrz_signals(mrz, full_name, nationality) if mrz else []
    if document_type == "passport" and not mrz:
        signals.append("mrz_not_read")

    return {
        "extracted_name": full_name if name_found else "",
        "document_names": names,  # every name read, for PEP screening
        "document_lines": lines,  # screened at upload, never stored
        "extracted_document_number": number,
        "extracted_date_of_birth": birth.isoformat() if birth else None,
        "extracted_document_type": document_type,
        "confidence": round(confidence, 4),
        "mrz_verified": bool(mrz),
        "fraud_signals": signals,
        "provider": "tesseract",
    }


async def _recognise_mrz(image: bytes) -> List[str]:
    """A second pass restricted to the characters an MRZ can contain."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789<"
    output = await _run(
        ["tesseract", "stdin", "stdout", "--psm", "6"]
        + ["-c", f"tessedit_char_whitelist={alphabet}"],
        image,
    )
    return [line for line in output.decode(errors="replace").splitlines() if line]


async def _recognise(image: bytes) -> Tuple[List[str], float]:
    """Return the recognised lines and mean confidence, or no lines if unreadable."""
    output = await _run(["tesseract", "stdin", "stdout", "tsv"], image)
    lines: Dict[tuple, List[str]] = {}
    confidences = []
    reader = csv.DictReader(
        io.StringIO(output.decode(errors="replace")),
        delimiter="\t",
        quoting=csv.QUOTE_NONE,
    )
    for row in reader:
        word = (row.get("text") or "").strip()
        if not word or float(row["conf"]) < 0:
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        lines.setdefault(key, []).append(word)
        confidences.append(float(row["conf"]) / 100)

    confidence = sum(confidences) / len(confidences) if confidences else 0.0
    if len(confidences) < MIN_WORDS or confidence < MIN_CONFIDENCE:
        return [], confidence
    return [" ".join(words) for words in lines.values()], confidence


def _fields_read(result: Dict[str, Any], document_number: str) -> Tuple:
    """Ranking of one reading: MRZ first, then matched fields, then confidence."""
    matched = (
        bool(result["extracted_name"]),
        result["extracted_document_number"] == document_number,
        bool(result["extracted_date_of_birth"]),
    )
    return result["mrz_verified"], sum(matched), result["confidence"]


async def _tesseract(content: bytes, media_type: str, **declared) -> Dict[str, Any]:
    best: Optional[Dict[str, Any]] = None
    best_rank: Tuple = ()
    names: set = set()  # from every reading, so screening misses nothing
    seen: set = set()
    async with _slots:
        if media_type == "application/pdf":
            content = await _run(
                ["pdftoppm", "-r", "200", "-png", "-singlefile", "-"], content
            )
        deadline = time.monotonic() + READ_BUDGET_SECONDS
        images = variants(content)
        while time.monotonic() < deadline:
            image = await asyncio.to_thread(next, images, None)
            if image is None:
                break
            lines, confidence = await _recognise(image)
            if not lines:
                continue
            if declared["document_type"] == "passport":
                # MRZ lines first, so the cleaner reading is the one parsed.
                lines = await _recognise_mrz(image) + lines
            result = match_text(lines, confidence, **declared)
            names.update(result["document_names"])
            seen.update(result["document_lines"])
            rank = _fields_read(result, declared["document_number"])
            if best is None or rank > best_rank:
                best, best_rank = result, rank
            complete = rank[1] == 3
            if complete and (declared["document_type"] != "passport" or rank[0]):
                break

    if best is None:
        raise UnreadableDocument("Too little text could be read from the document")
    return {**best, "document_names": sorted(names), "document_lines": sorted(seen)}


def _mock(
    *,
    document_type: str,
    full_name: str,
    document_number: str,
    date_of_birth: date,
    nationality: str = "",
) -> Dict[str, Any]:
    # Deterministic per document number so results are repeatable.
    seed = int(hashlib.sha256(document_number.encode()).hexdigest(), 16) % 1000
    confidence = random.Random(seed).uniform(0.65, 0.99)
    return {
        "extracted_name": full_name if confidence > 0.75 else full_name[:-1] + "x",
        "extracted_document_number": (
            document_number if confidence > 0.70 else document_number[:-2] + "XX"
        ),
        "extracted_date_of_birth": date_of_birth.isoformat(),
        "extracted_document_type": document_type,
        "confidence": round(confidence, 4),
        "provider": "mock-ocr-v1",
    }


async def run_ocr(
    content: bytes,
    media_type: str,
    *,
    document_type: str,
    full_name: str,
    document_number: str,
    date_of_birth: date,
    nationality: str = "",
) -> Dict[str, Any]:
    declared = {
        "document_type": document_type,
        "full_name": full_name,
        "document_number": document_number,
        "date_of_birth": date_of_birth,
        "nationality": nationality,
    }
    provider = settings.ocr_service_url
    if provider == "mock":
        return _mock(**declared)
    if provider == "tesseract":
        return await _tesseract(content, media_type, **declared)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(
                provider.rstrip("/") + "/ocr",
                json={
                    "document_base64": base64.b64encode(content).decode(),
                    "media_type": media_type,
                    "document_type": document_type,
                },
            )
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise OCRUnavailable("External OCR request failed") from error
