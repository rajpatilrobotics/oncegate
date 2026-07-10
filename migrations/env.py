"""Alembic environment using Neon's direct, unpooled connection URL."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from src.oncegate.db import normalize_database_url
from src.oncegate.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def migration_url() -> str:
    """Read the direct URL required for schema migration operations."""

    value = os.environ.get("DATABASE_URL_UNPOOLED")
    if value is None or not value.strip():
        raise RuntimeError("DATABASE_URL_UNPOOLED is required for migrations")
    return normalize_database_url(value)


def run_migrations_offline() -> None:
    """Run migrations without opening a database connection."""

    context.configure(
        url=migration_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations with a short-lived direct connection."""

    connectable = create_engine(
        migration_url(),
        poolclass=NullPool,
        connect_args={"connect_timeout": 5},
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
