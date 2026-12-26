"""
Each test gets a fresh database and its own session per request.

SQLite is used by default. Set TEST_DATABASE_URL to a PostgreSQL URL to run the
suite against the schema in infra/postgres/init.sql. That database is wiped.
"""

import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

ADMIN_KEY = "a" * 40
SERVICE_KEY = "s" * 40
PG_URL = os.environ.get("TEST_DATABASE_URL")

os.environ.update(
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    REDIS_URL="redis://localhost:1/0",  # unreachable: the limiter fails open
    RULES_DIR=str(ROOT / "rules" / "jurisdictions"),
    OCR_SERVICE_URL="mock",
    AML_REQUIRE_KYC="false",  # test_controls.py covers the default
    METRICS_TOKEN="m" * 40,
    ENVIRONMENT="test",
    SECRET_KEY="k" * 40,
    DATA_ENCRYPTION_KEYS=Fernet.generate_key().decode(),
    FX_RATES_URL="",
    ADMIN_API_KEYS=f"alice:{ADMIN_KEY}",
    SERVICE_API_KEYS=f"payments:{SERVICE_KEY}",
)

from src.config import settings  # noqa: E402
from src.database import Base, get_db  # noqa: E402
from src.main import app  # noqa: E402
from src.security import url_guard  # noqa: E402
from src.services.audit_service import ensure_chain_heads  # noqa: E402


async def _reset_postgres(engine) -> None:
    schema = (ROOT / "infra" / "postgres" / "init.sql").read_text()
    async with engine.connect() as conn:
        raw = await conn.get_raw_connection()
        await raw.driver_connection.execute(
            "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" + schema
        )


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    async def fake_resolve(host):
        return [host] if host[0].isdigit() else ["93.184.215.14"]

    monkeypatch.setattr(url_guard, "resolve_host", fake_resolve)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))


@pytest_asyncio.fixture
async def sessions(tmp_path):
    if PG_URL:
        engine = create_async_engine(PG_URL, poolclass=NullPool)
        await _reset_postgres(engine)
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        await ensure_chain_heads(session)
        await session.commit()
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def db(sessions):
    async with sessions() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture
async def client(sessions):
    """An administrator client."""

    async def override_get_db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-API-Key": ADMIN_KEY},
    ) as http:
        yield http
    app.dependency_overrides.clear()
