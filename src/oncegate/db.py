"""Lazy PostgreSQL engine and deterministic async session handling."""

from collections.abc import AsyncIterator
from datetime import datetime
from threading import Lock
from typing import cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .config import Settings, get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_engine_lock = Lock()


def normalize_database_url(database_url: str) -> str:
    """Normalize common Postgres URLs for SQLAlchemy's Psycopg 3 dialect."""

    value = database_url.strip()
    if value.startswith("postgres://"):
        return value.replace("postgres://", "postgresql+psycopg://", 1)
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+psycopg://", 1)
    if value.startswith("postgresql+psycopg://"):
        return value
    raise ValueError("DATABASE_URL must use a PostgreSQL URL")


def get_engine(settings: Settings | None = None) -> AsyncEngine:
    """Create the small warm-reusable async engine on first database use."""

    global _engine, _session_factory

    if _engine is not None:
        return _engine

    with _engine_lock:
        if _engine is None:
            runtime_settings = settings or get_settings()
            _engine = create_async_engine(
                normalize_database_url(runtime_settings.database_url),
                pool_size=1,
                max_overflow=1,
                pool_timeout=3,
                pool_pre_ping=True,
                pool_recycle=240,
                connect_args={"connect_timeout": 5},
            )
            _session_factory = async_sessionmaker(
                bind=_engine,
                class_=AsyncSession,
                autoflush=False,
                expire_on_commit=False,
            )

    if _engine is None:  # pragma: no cover - defensive invariant
        raise RuntimeError("database engine was not initialized")
    return _engine


def _get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    if _session_factory is None:  # pragma: no cover - defensive invariant
        raise RuntimeError("database session factory was not initialized")
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """Yield one request-scoped session and always release its connection."""

    factory = _get_session_factory()
    async with factory() as session:
        try:
            yield session
        finally:
            if session.in_transaction():
                await session.rollback()


async def apply_transaction_timeouts(session: AsyncSession) -> None:
    """Apply fail-closed limits to the current short transaction."""

    if not session.in_transaction():
        raise RuntimeError("transaction timeouts require an active transaction")

    await session.execute(text("SET LOCAL lock_timeout = '2s'"))
    await session.execute(text("SET LOCAL statement_timeout = '8s'"))
    await session.execute(text("SET LOCAL idle_in_transaction_session_timeout = '10s'"))


async def database_clock(session: AsyncSession) -> datetime:
    """Read PostgreSQL wall-clock time for lease decisions."""

    value = await session.scalar(text("SELECT clock_timestamp()"))
    if value is None:  # pragma: no cover - PostgreSQL always returns one value
        raise RuntimeError("database clock did not return a timestamp")
    return cast(datetime, value)


async def reset_engine() -> None:
    """Dispose and clear the process engine, primarily for reconnection tests."""

    global _engine, _session_factory

    with _engine_lock:
        engine = _engine
        _engine = None
        _session_factory = None

    if engine is not None:
        await engine.dispose()
