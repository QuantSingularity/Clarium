"""
Sanctions screening: list loading, name matching and the KYC pipeline.

Every name is made up. The list is infra/sanctions/sample.
"""

import json
import os
import shutil
import time
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text

from src.config import Settings, settings
from src.models import KYCSubmission, WebhookDelivery
from src.services.kyc_service import decide_status
from src.services.ocr import _mock
from src.services.sanctions import screen_applicant
from src.services.sanctions_list import ListUnavailable, load_list, parse_births
from src.services.sanctions_match import is_screenable, typo_distance

from .conftest import ROOT, SERVICE_KEY

SAMPLE = ROOT / "infra" / "sanctions" / "sample"
SERVICE = {"X-API-Key": SERVICE_KEY}
UNRELATED_BIRTH = date(1999, 1, 1)


@pytest.fixture
def listdir(tmp_path, monkeypatch):
    """A fresh copy of the sample list, with screening switched on."""
    folder = tmp_path / "sanctions"
    folder.mkdir()
    for name in ("sdn.csv", "alt.csv"):
        shutil.copyfile(SAMPLE / name, folder / name)
    monkeypatch.setattr(settings, "sanctions_list_dir", str(folder))
    monkeypatch.setattr(settings, "sanctions_screening_enabled", True)
    return folder


def age(folder, hours):
    then = time.time() - hours * 3600
    for name in ("sdn.csv", "alt.csv"):
        os.utime(folder / name, (then, then))


async def screen(name, born=UNRELATED_BIRTH):
    return await screen_applicant(name, [], [born])


# -- Matching -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,ent_num",
    [
        ("Dmitar Olegovich Vostrikov", 90001),
        ("VOSTRIKOV DMITAR OLEGOVICH", 90001),  # case and word order
        ("Dmitar Vostrikov", 90001),  # middle name left out
        ("Dmitar Olegovich Vostrikov Jr", 90001),
        ("Dmitar Vostrikow", 90001),  # one wrong letter
        ("Dmtiar Vostrikov", 90001),  # swapped letters
        ("Dmitri Vostrikoff", 90001),  # alias
        ("Dmitar Sarnovsky", 90001),  # former name
        ("Yusuf al-Kharimi", 90002),
        ("Yusuf Alkharimi", 90002),  # joined particle
        ("Yousuf Al Kharimi", 90002),
        ("Abu Zarqan", 90002),  # alias without a comma
        ("Jose Quibera", 90003),  # accents, first surname only
        ("Jos\u00e9 Aurelio Quibera Montalvo", 90003),
        ("Jose Montalvo", 90003),
        ("Zhan Weiqo", 90004),
        ("Wei Qo Zhan", 90004),  # split spelling
        ("Soren Mullenbrock", 90005),  # umlauts and a stroked o dropped
        ("Soren Muellenbrock", 90005),  # umlaut written as ue
        ("Siobhan O'Dravenny", 90006),
        ("Siobhan O Dravenny", 90006),
        ("SIOBHAN ODRAVENNY", 90006),
        ("Siobh\u00e1n O\u2019Dravenny", 90006),
        ("Siobahn O'Dravenny", 90006),
        ("Tariq Mohamed", 90007),
    ],
)
async def test_listed_people_are_found(listdir, name, ent_num):
    result = await screen(name)
    assert result["status"] == "possible_match"
    assert [m["ent_num"] for m in result["matches"]] == [ent_num]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "Alice Johnson",
        # One shared name part is not a match.
        "Vostrikov",
        "Anna Vostrikov",
        "Dmitar Petrov",
        "Mohammed Ali",
        "Mohammed Hassan",
        "Tariq Aziz",
        "Jose Garcia",
        "Siobhan Kelly",
        "Zarqan",
        "Abu Khan",
        "Li Zhan",
        # Given names without the surname.
        "Yusuf Hamid",
        # A different second given name on each side.
        "Aurelio Quibera Lopez",
        # Short names that differ by a letter are different names.
        "Wei Zhang",
        # An initial alone.
        "D. Vostrikov",
        # Entities and vessels are not people.
        "Marigold Star",
        "Example Holding",
    ],
)
async def test_other_people_are_not_flagged(listdir, name):
    assert (await screen(name))["status"] == "clear"


@pytest.mark.asyncio
async def test_match_says_what_matched_and_why(listdir):
    result = await screen("Dmitri Vostrikoff", date(1968, 3, 14))
    match = result["matches"][0]
    assert match["listed_name"] == "VOSTRIKOV, Dmitar Olegovich"
    assert match["matched_name"] == "VOSTRIKOFF, Dimitri"
    assert match["matched_on"] == "alias (aka)"
    assert match["screened_name"] == "Dmitri Vostrikoff"
    assert match["screened_from"] == "application"
    assert match["program"] == "EXAMPLE-EO1"
    assert match["date_of_birth"] == "match"
    assert match["listed_births"] == ["14 Mar 1968"]
    assert match["explanation"] == (
        "Approximate alias (aka) match on dmitri ~ dimitri, vostrikoff. "
        "Date of birth agrees."
    )
    assert len(result["list_version"]) == 64
    assert result["list_date"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "born,expected",
    [
        (date(1968, 3, 14), "match"),
        (date(1968, 7, 1), "year_match"),
        (date(1990, 1, 1), "differs"),
    ],
)
async def test_date_of_birth_is_compared_but_never_clears(listdir, born, expected):
    result = await screen("Dmitar Vostrikov", born)
    assert result["status"] == "possible_match"
    assert result["matches"][0]["date_of_birth"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,born",
    [
        ("D. Vostrikov", date(1968, 3, 14)),
        ("Aurelio Quibera Lopez", date(1981, 9, 2)),
    ],
)
async def test_equal_date_of_birth_lowers_the_bar(listdir, name, born):
    assert (await screen(name, born))["status"] == "possible_match"


@pytest.mark.asyncio
async def test_equal_date_of_birth_is_not_a_match_alone(listdir):
    assert (await screen("Siobhan Kelly", date(1990, 11, 30)))["status"] == "clear"
    assert (await screen("D. V.", date(1968, 3, 14)))["status"] == "clear"


@pytest.mark.asyncio
async def test_names_from_the_document_are_screened(listdir):
    result = await screen_applicant(
        "Alice Johnson",
        ["alice johnson", "Name: Tariq Mohammed", None, 7],
        [UNRELATED_BIRTH],
    )
    assert result["matches"][0]["screened_from"] == "document"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "\u042e\u0441\u0443\u0444 \u0425\u0430\u0440\u0438\u043c\u0438",
        "...",
        "Li \u738b",
    ],
)
async def test_non_latin_names_are_not_reported_clear(listdir, name):
    assert not is_screenable(name)
    assert (await screen(name))["status"] == "unscreenable"


def test_typo_tolerance_depends_on_length():
    assert typo_distance("wang", "wong") is None
    assert typo_distance("zhan", "zhang") is None
    assert typo_distance("li", "lu") is None
    assert typo_distance("john", "jhon") == 1
    assert typo_distance("yusf", "yusuf") == 1
    assert typo_distance("petrov", "petrof") == 1
    assert typo_distance("petrov", "pedrof") is None
    assert typo_distance("vostrikov", "vastrikof") == 2


# -- The list -----------------------------------------------------------------


def test_birth_dates_are_read_from_remarks():
    written, dates, years = parse_births(
        "DOB 17 Jan 1941; alt. DOB circa 1950; DOB 1960 to 1962; "
        "DOB 31 Feb 1970; POB Nowhere 1999; DOB Jun 1985."
    )
    assert written == [
        "17 Jan 1941",
        "circa 1950",
        "1960 to 1962",
        "31 Feb 1970",
        "Jun 1985",
    ]
    assert dates == {date(1941, 1, 17)}
    assert years == {1941, 1949, 1950, 1951, 1960, 1961, 1962, 1970, 1985}


def test_end_of_file_byte_and_windows_encoding_are_accepted(listdir):
    path = listdir / "sdn.csv"
    content = path.read_bytes().decode("utf-8")
    path.write_bytes(content.encode("cp1252") + b"\x1a")
    entries = load_list().entries
    assert len(entries) == 7
    assert entries[90005].name == "M\u00dcLLENBR\u00d6CK, S\u00f8ren"


def test_list_is_reloaded_when_a_file_changes(listdir):
    first = load_list()
    assert load_list() is first
    with open(listdir / "alt.csv", "ab") as handle:
        handle.write(b'90007,80008,"aka","MOHAMMED, Tarek",-0- \r\n')
    second = load_list()
    assert second.version != first.version
    assert second.name_count == first.name_count + 1


def unusable(folder, how):
    sdn, alt = folder / "sdn.csv", folder / "alt.csv"
    if how == "no sdn":
        sdn.unlink()
    elif how == "no alt":
        alt.unlink()
    elif how == "web page":
        sdn.write_text("<html><body>Service unavailable</body></html>\n")
    elif how == "cut short":
        sdn.write_bytes(sdn.read_bytes()[:-60])
    elif how == "binary":
        sdn.write_bytes(b"\x00\x81\x8d" * 20)
    elif how == "not a number":
        sdn.write_bytes(sdn.read_bytes().replace(b"90001", b"9000x"))
    elif how == "directory":
        sdn.unlink()
        sdn.mkdir()
    elif how == "different publications":
        with open(alt, "ab") as handle:
            handle.write(b'99999,1,"aka","NOBODY, Known",-0- \r\n')
    elif how == "empty sdn and alt":
        sdn.write_bytes(b"")
        alt.write_bytes(b"\x1a")
    elif how == "empty alt":
        alt.write_bytes(b"")
    elif how == "no individuals":
        sdn.write_bytes(sdn.read_bytes().replace(b'"individual"', b"-0- "))
    elif how == "old":
        age(folder, settings.sanctions_max_age_hours + 1)
    elif how == "from the future":
        age(folder, -48)


UNUSABLE = [
    ("no sdn", "missing"),
    ("no alt", "missing"),
    ("web page", "unreadable"),
    ("cut short", "unreadable"),
    ("binary", "unreadable"),
    ("not a number", "unreadable"),
    ("directory", "unreadable"),
    ("different publications", "unreadable"),
    ("empty sdn and alt", "empty"),
    ("empty alt", "empty"),
    ("no individuals", "empty"),
    ("old", "stale"),
    ("from the future", "stale"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("how,reason", UNUSABLE)
async def test_an_unusable_list_screens_nobody_as_clear(listdir, how, reason):
    assert (await screen("Alice Johnson"))["status"] == "clear"
    unusable(listdir, how)
    result = await screen("Alice Johnson")
    assert (result["status"], result["reason"]) == ("unavailable", reason)


def test_maximum_age_is_configurable(listdir, monkeypatch):
    age(listdir, 100)
    with pytest.raises(ListUnavailable) as error:
        load_list()
    assert error.value.reason == "stale" and error.value.version
    monkeypatch.setattr(settings, "sanctions_max_age_hours", 101)
    assert load_list()


@pytest.mark.parametrize(
    "environment,enabled,required",
    [
        ("development", False, False),
        ("development", True, True),
        ("production", False, True),
    ],
)
def test_production_always_requires_screening(environment, enabled, required):
    configured = Settings(
        environment=environment,
        sanctions_screening_enabled=enabled,
        fx_rates_url="https://rates.example",
        ocr_service_url="tesseract",
    )
    assert configured.sanctions_required is required


def test_maximum_age_must_be_positive():
    with pytest.raises(ValidationError):
        Settings(sanctions_max_age_hours=0)


def test_only_a_clear_result_can_verify():
    good = dict(
        underage=False,
        name_match=True,
        number_match=True,
        dob_match=True,
        pep_match=False,
    )
    assert decide_status(1.0, **good) == "verified"
    assert decide_status(1.0, **good, sanctions="clear") == "verified"
    for outcome in ("possible_match", "unscreenable", "unavailable"):
        assert decide_status(1.0, **good, sanctions=outcome) == "review"
    # A possible match reaches a person even if it would be rejected.
    assert decide_status(0.1, **good, sanctions="possible_match") == "review"
    assert decide_status(0.1, **good, sanctions="unavailable") == "rejected"


# -- The KYC pipeline ---------------------------------------------------------


def good_number(index=0):
    """A document number the mock OCR reads correctly."""
    numbers = (f"D{n:07d}" for n in range(10_000))
    good = (
        number
        for number in numbers
        if _mock(
            document_type="passport",
            full_name="A B",
            document_number=number,
            date_of_birth=UNRELATED_BIRTH,
        )["confidence"]
        > 0.9
    )
    for _ in range(index):
        next(good)
    return next(good)


async def apply(client, user, name, born="1999-01-01", index=0):
    submitted = await client.post(
        "/kyc/submit",
        headers=SERVICE,
        json={
            "user_id": user,
            "full_name": name,
            "date_of_birth": born,
            "nationality": "US",
            "document_type": "passport",
            "document_number": good_number(index),
        },
    )
    assert submitted.status_code == 201
    content = b"\x89PNG\r\n\x1a\n" + user.encode()
    uploaded = await client.post(
        f"/kyc/upload/{user}",
        headers=SERVICE,
        files={"file": ("id.png", content, "image/png")},
    )
    assert uploaded.status_code == 200
    return uploaded.json()


async def queued(client, user):
    rows = (await client.get("/kyc/queue")).json()
    return next(row for row in rows if row["user_id"] == user)


async def trail(client, user):
    return (await client.get(f"/audit/trail/{user}")).json()


async def review(client, user, status="verified", notes=None):
    return await client.patch(
        f"/kyc/review/{user}", json={"status": status, "reviewer_notes": notes}
    )


@pytest.mark.asyncio
async def test_clear_applicant_is_verified_and_the_list_version_kept(
    client, listdir, db
):
    assert (await apply(client, "u1", "Alice Johnson"))["status"] == "verified"
    row = (await db.execute(select(KYCSubmission))).scalar_one()
    version = load_list().version
    assert (row.sanctions_status, row.sanctions_list_version) == ("clear", version)
    event = (await trail(client, "u1"))[-1]
    assert event["payload"]["sanctions"]["list_version"] == version


@pytest.mark.asyncio
async def test_possible_match_goes_to_review_without_telling_the_applicant(
    client, listdir, db
):
    hook = {"url": "https://hooks.example.com/kyc", "events": ["*"]}
    assert (await client.post("/webhooks/", json=hook)).status_code == 201

    result = await apply(client, "u1", "Dmitar Vostrikov", "1968-03-14")
    assert result["status"] == "review"
    assert "sanction" not in json.dumps(result).lower()
    assert result["pep_match"] is False and result["fraud_signals"] == []

    status = await client.get("/kyc/status/u1", headers=SERVICE)
    assert "sanction" not in status.text.lower()
    payloads = (await db.execute(select(WebhookDelivery.payload))).scalars().all()
    assert {p["event"] for p in payloads} == {"kyc.submitted", "kyc.review"}
    assert "sanction" not in json.dumps(payloads).lower()

    # The reviewer sees what matched and why.
    row = await queued(client, "u1")
    assert row["review_flags"] == ["sanctions_possible_match"]
    assert row["date_of_birth"] == "1968-03-14"
    match = row["sanctions"]["matches"][0]
    assert match["listed_name"] == "VOSTRIKOV, Dmitar Olegovich"
    assert "Date of birth agrees" in match["explanation"]

    # The permanent log identifies the list entry, not the person.
    event = (await trail(client, "u1"))[-1]
    assert event["payload"]["sanctions"]["matches"] == [
        {
            "ent_num": 90001,
            "matched_on": "primary name",
            "quality": "partial",
            "date_of_birth": "match",
        }
    ]
    assert "vostrikov" not in json.dumps(event).lower()

    stored = (
        await db.execute(text("SELECT sanctions_screening FROM kyc_submissions"))
    ).scalar_one()
    assert stored.startswith("enc:")


@pytest.mark.asyncio
async def test_clearing_a_match_needs_notes_which_stay_private(client, listdir):
    await apply(client, "u1", "Dmitar Vostrikov")
    for notes in (None, "   "):
        refused = await review(client, "u1", notes=notes)
        assert refused.status_code == 400 and "notes" in refused.json()["detail"]

    note = "Different person: passport and address checked"
    accepted = await review(client, "u1", notes=note)
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "verified"
    assert accepted.json()["reviewer_notes"] == note

    service = await client.get("/kyc/status/u1", headers=SERVICE)
    assert service.json()["reviewer_notes"] is None
    assert (await client.get("/kyc/status/u1")).json()["reviewer_notes"] == note

    event = (await trail(client, "u1"))[-1]
    assert event["event_type"] == "kyc.verified" and event["actor_id"] == "alice"
    assert event["payload"]["sanctions_on_file"]["matches"][0]["ent_num"] == 90001
    assert event["payload"]["sanctions_at_decision"]["list_version"]
    assert (await client.get("/audit/verify")).json()["valid"]


@pytest.mark.asyncio
async def test_a_match_can_be_rejected_without_notes(client, listdir):
    await apply(client, "u1", "Dmitar Vostrikov")
    assert (await review(client, "u1", "rejected")).status_code == 200
    event = (await trail(client, "u1"))[-1]
    assert event["payload"]["sanctions_on_file"]["status"] == "possible_match"


@pytest.mark.asyncio
async def test_underage_match_is_reviewed_and_cannot_be_verified(client, listdir):
    born = f"{date.today().year - 10}-01-01"
    assert (await apply(client, "u1", "Tariq Mohammed", born))["status"] == "review"
    assert (await review(client, "u1", notes="checked")).status_code == 400
    assert (await review(client, "u1", "rejected")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["no sdn", "web page", "empty alt", "old"])
async def test_unusable_list_prevents_automatic_approval(client, listdir, how):
    unusable(listdir, how)
    result = await apply(client, "u1", "Alice Johnson")
    assert result["status"] == "review"
    assert "sanction" not in json.dumps(result).lower()
    row = await queued(client, "u1")
    assert row["review_flags"] == ["sanctions_not_screened"]
    assert row["sanctions"]["status"] == "unavailable"

    assert (await review(client, "u1")).status_code == 400
    assert (await review(client, "u1", notes="Checked by hand")).status_code == 200
    event = (await trail(client, "u1"))[-1]
    assert event["payload"]["sanctions_at_decision"]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_production_without_a_list_never_auto_approves(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "sanctions_screening_enabled", False)
    monkeypatch.setattr(settings, "sanctions_list_dir", str(tmp_path / "nowhere"))
    assert (await apply(client, "u1", "Alice Johnson"))["status"] == "review"


@pytest.mark.asyncio
async def test_screening_off_changes_nothing(client, db):
    assert (await apply(client, "u1", "Dmitar Vostrikov"))["status"] == "verified"
    row = (await db.execute(select(KYCSubmission))).scalar_one()
    assert row.sanctions_status is None and row.sanctions_screening is None
    assert "sanctions" not in (await trail(client, "u1"))[-1]["payload"]


@pytest.mark.asyncio
async def test_list_recovered_before_the_decision(client, listdir):
    age(listdir, 100)
    await apply(client, "u1", "Alice Johnson")
    age(listdir, 0)
    # Screened clear at decision time, so no notes are needed.
    assert (await review(client, "u1")).status_code == 200
    assert (await queued(client, "u1"))["sanctions"]["status"] == "clear"


@pytest.mark.asyncio
async def test_new_match_at_decision_time_stops_the_approval(client, listdir):
    age(listdir, 100)
    await apply(client, "u1", "Dmitar Vostrikov")
    age(listdir, 0)

    stopped = await review(client, "u1", notes="Looks fine")
    assert stopped.status_code == 409
    row = await queued(client, "u1")
    assert row["status"] == "review"
    assert row["sanctions"]["matches"][0]["ent_num"] == 90001
    assert (await trail(client, "u1"))[-1]["event_type"] == "kyc.screened"

    # Now the reviewer has seen it.
    assert (await review(client, "u1", notes="Checked")).status_code == 200


@pytest.mark.asyncio
async def test_match_stays_on_record_when_the_list_drops_it(client, listdir):
    await apply(client, "u1", "Tariq Mohammed")
    sdn = listdir / "sdn.csv"
    kept = [r for r in sdn.read_bytes().splitlines() if not r.startswith(b"90007,")]
    sdn.write_bytes(b"\r\n".join(kept))

    assert (await review(client, "u1")).status_code == 400
    assert (await review(client, "u1", notes="Removed from list")).status_code == 200
    assert (await queued(client, "u1"))["sanctions"]["status"] == "possible_match"


@pytest.mark.asyncio
async def test_application_from_before_screening_is_screened_on_approval(
    client, listdir, monkeypatch
):
    monkeypatch.setattr(settings, "sanctions_screening_enabled", False)
    monkeypatch.setattr(settings, "kyc_score_threshold_verified", 1.1)
    await apply(client, "u1", "Dmitar Vostrikov")
    assert (await queued(client, "u1"))["sanctions"] is None

    monkeypatch.setattr(settings, "sanctions_screening_enabled", True)
    assert (await review(client, "u1")).status_code == 409
    assert (await queued(client, "u1"))["sanctions"]["status"] == "possible_match"


@pytest.mark.asyncio
async def test_administrators_see_the_state_of_the_list(client, listdir):
    status = (await client.get("/admin/sanctions")).json()
    assert status["status"] == "ok" and status["required"] is True
    assert (status["individuals"], status["names"]) == (7, 13)
    assert status["version"] == load_list().version
    assert (await client.get("/admin/sanctions", headers=SERVICE)).status_code == 403

    await apply(client, "u1", "Dmitar Vostrikov")
    assert (await client.get("/admin/stats")).json()["kyc"]["sanctions_review"] == 1

    age(listdir, 100)
    status = (await client.get("/admin/sanctions")).json()
    assert status["status"] == "stale" and "older than" in status["message"]


@pytest.mark.asyncio
async def test_list_state_when_screening_is_off(client):
    status = (await client.get("/admin/sanctions")).json()
    assert status["status"] == "disabled" and status["required"] is False
