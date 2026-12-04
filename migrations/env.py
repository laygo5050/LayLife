"""Alembic environment driven by DATABASE_URL.

Credentials from the URL are never printed.
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.pool import NullPool


def _database_url():
    try:
        raw_url = os.environ["DATABASE_URL"]
    except KeyError as exc:
        raise RuntimeError("DATABASE_URL is required") from exc
    if not raw_url.strip():
        raise RuntimeError("DATABASE_URL is required")
    try:
        parsed = make_url(raw_url.strip())
    except Exception:
        raise RuntimeError("DATABASE_URL is not a valid database URL") from None
    return parsed.set(drivername="postgresql+psycopg")


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        _database_url(),
        poolclass=NullPool,
        echo=False,
    )
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                transaction_per_migration=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
