"""
Encryption at rest with Fernet (AES-128-CBC with HMAC-SHA256).

DATA_ENCRYPTION_KEYS lists keys newest first. New data uses the first key and
any listed key can decrypt, so keys rotate without downtime:
add a new key in front, restart, run `python -m src.tools.rotate_keys`, then
remove the old key.
"""

import json
from datetime import date

from cryptography.fernet import Fernet, MultiFernet
from sqlalchemy.types import Text, TypeDecorator

from ..config import settings

TEXT_PREFIX = "enc:"


def _fernet() -> MultiFernet:
    return MultiFernet([Fernet(key) for key in settings.encryption_keys])


def encrypt_bytes(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt_bytes(token: bytes) -> bytes:
    return _fernet().decrypt(token)


def encrypt_text(value: str) -> str:
    return TEXT_PREFIX + encrypt_bytes(value.encode()).decode()


def decrypt_text(value: str) -> str:
    if not value.startswith(TEXT_PREFIX):
        raise ValueError("Unencrypted value found. Run src.tools.rotate_keys.")
    return decrypt_bytes(value[len(TEXT_PREFIX) :].encode()).decode()


class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def _dump(self, value) -> str:
        return value

    def _load(self, value: str):
        return value

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt_text(self._dump(value))

    def process_result_value(self, value, dialect):
        return None if value is None else self._load(decrypt_text(value))


class EncryptedDate(EncryptedText):
    cache_ok = True

    def _dump(self, value: date) -> str:
        return value.isoformat()

    def _load(self, value: str) -> date:
        return date.fromisoformat(value)


class EncryptedJSON(EncryptedText):
    cache_ok = True

    def _dump(self, value) -> str:
        return json.dumps(value)

    def _load(self, value: str):
        return json.loads(value)
