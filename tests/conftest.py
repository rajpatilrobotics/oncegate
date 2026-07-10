"""PostgreSQL-backed test fixtures."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.oncegate.config import get_settings
from src.oncegate.db import get_session, normalize_database_url


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    raw_url = os.getenv("ONCEGATE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.fail("ONCEGATE_TEST_DATABASE_URL is required; PostgreSQL tests never skip.")

    normalized = normalize_database_url(raw_url)
    parsed = make_url(normalized)
    if not parsed.drivername.startswith("postgresql"):
        pytest.fail("ONCEGATE_TEST_DATABASE_URL must be PostgreSQL.")
    if not parsed.database or not parsed.database.endswith("_test"):
        pytest.fail("The test database name must end with '_test'.")

    os.environ["DATABASE_URL"] = normalized
    os.environ["DATABASE_URL_UNPOOLED"] = normalized
    os.environ["PUBLIC_BASE_URL"] = "http://testserver"
    get_settings.cache_clear()
    alembic_config = Config("alembic.ini")
    command.upgrade(alembic_config, "head")
    yield normalized


@pytest_asyncio.fixture
async def db_engine(test_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        test_database_url,
        pool_size=25,
        max_overflow=0,
        pool_pre_ping=True,
    )
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE TABLE attempts, operations CASCADE"))
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(
    db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False, class_=AsyncSession)


@pytest_asyncio.fixture
async def app_instance(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[FastAPI]:
    from src.oncegate.main import app

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    yield app
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def client(app_instance: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app_instance, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture
def claim_payload() -> dict[str, object]:
    return {
        "scope": "nanda-demo",
        "idempotency_key": "send-invoice:INV-1042",
        "action": "send_invoice",
        "intent": {
            "invoice_id": "INV-1042",
            "amount_cents": 12500,
            "currency": "USD",
        },
        "owner_id": "billing-agent",
        "lease_seconds": 60,
    }
