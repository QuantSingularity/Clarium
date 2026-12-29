"""
Re-encrypt all stored data with the newest key in DATA_ENCRYPTION_KEYS.
Also encrypts any plaintext left from an earlier version. Safe to re-run.

    python -m src.tools.rotate_keys
"""

import asyncio
import os

from sqlalchemy import text

from ..database import AsyncSessionLocal
from ..security.crypto import (
    TEXT_PREFIX,
    decrypt_bytes,
    decrypt_text,
    encrypt_bytes,
    encrypt_text,
)

ENCRYPTED_COLUMNS = {
    "kyc_submissions": [
        "full_name",
        "date_of_birth",
        "document_number",
        "ocr_raw",
        "reviewer_notes",
        "sanctions_screening",
    ],
    "aml_checks": ["sender_name", "counterparty_name", "pep_match_details"],
    "webhook_registrations": ["secret"],
}
FILE_TOKEN_PREFIX = b"gAAAAA"  # every Fernet token starts like this


def _rotate_file(path: str) -> None:
    with open(path, "rb") as handle:
        data = handle.read()
    if data.startswith(FILE_TOKEN_PREFIX):
        data = decrypt_bytes(data)
    temporary = path + ".tmp"
    with open(temporary, "wb") as handle:
        handle.write(encrypt_bytes(data))
    os.replace(temporary, path)


async def rotate(session_factory=AsyncSessionLocal) -> int:
    changed = 0
    async with session_factory() as db:
        for table, columns in ENCRYPTED_COLUMNS.items():
            for column in columns:
                # Table and column names come from the constant above.
                rows = await db.execute(
                    text(f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL")
                )
                for row_id, value in rows.all():
                    if value.startswith(TEXT_PREFIX):
                        value = decrypt_text(value)
                    await db.execute(
                        text(f"UPDATE {table} SET {column} = :v WHERE id = :id"),
                        {"v": encrypt_text(value), "id": row_id},
                    )
                    changed += 1
        paths = await db.execute(
            text(
                "SELECT document_uri FROM kyc_submissions "
                "WHERE document_uri IS NOT NULL"
            )
        )
        for (path,) in paths.all():
            if os.path.exists(path):
                _rotate_file(path)
                changed += 1
        await db.commit()
    return changed


if __name__ == "__main__":
    print(f"Re-encrypted {asyncio.run(rotate())} values and files")
