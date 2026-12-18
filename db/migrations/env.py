"""Alembic environment cho M1.1.

Không đọc .env, không log DSN, không autogenerate. DSN chỉ đến từ MIGRATION_DSN
(hoặc fallback dev có flag rõ ràng). Mọi DDL nằm trong revision được review tay.
"""
from __future__ import annotations

import logging
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from migration_config import (
    MigrationConfigurationError,
    offline_url,
    resolve_migration_url,
)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

logger = logging.getLogger("alembic.env")

# M1.1 không định nghĩa ORM model. Không bật autogenerate.
target_metadata = None


def run_migrations_offline() -> None:
    """Sinh SQL thuần (--sql); không mở connection và không nhúng credential."""
    try:
        url = resolve_migration_url(os.environ, offline=True)
    except MigrationConfigurationError as exc:
        logger.error("%s", exc)
        raise

    context.configure(
        url=offline_url(url),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=False,
        transaction_per_migration=False,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Chạy migration trong transaction của một connection Alembic riêng."""
    try:
        url = resolve_migration_url(os.environ, offline=False)
    except MigrationConfigurationError as exc:
        logger.error("%s", exc)
        raise

    # NullPool: migration là one-shot, không giữ connection dùng lại sau khi kết thúc.
    engine = create_engine(
        url,
        future=True,
        poolclass=pool.NullPool,
        pool_pre_ping=True,
    )

    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=False,
                transaction_per_migration=False,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        # NullPool không giữ connection, nhưng dispose vẫn bảo đảm mọi resource được trả lại.
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
