"""Migration-only configuration helpers cho M1.1.

Module này là pure function: không mở DB, không đọc file .env và không import config runtime.
Mục đích là để env.py và unit test dùng chung một cách resolve DSN, fail-fast và an toàn log.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

from sqlalchemy.engine import URL, make_url

MIGRATION_DSN_ENV = "MIGRATION_DSN"
DEV_DSN_ENV = "DATABASE_URL"
DEV_FALLBACK_FLAG = "ALLOW_DEV_DSN_FALLBACK"
OFFLINE_FLAG = "ALLOW_OFFLINE_MIGRATION_SQL"

_TRUE_VALUES = {"1", "true", "yes", "on"}
_PRODUCTION_ENV_VALUES = {"prod", "production"}


class MigrationConfigurationError(RuntimeError):
    """Cấu hình migration không hợp lệ; không nên tiếp tục Alembic."""


def _truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() in _TRUE_VALUES


def _nonempty(env: Mapping[str, str], key: str) -> str | None:
    value = env.get(key)
    if value is None or not value.strip():
        return None
    return value


def resolve_migration_url(
    env: Mapping[str, str] | None = None,
    *,
    offline: bool = False,
) -> URL:
    """Resolve DSN cho Alembic từ environment mapping được truyền vào.

    - Production/online luôn yêu cầu MIGRATION_DSN (role migrator), không fallback ngầm.
    - Dev chỉ được fallback sang DATABASE_URL khi có flag rõ ràng và APP_ENV không phải production.
    - Offline (--sql) bắt buộc flag riêng và DSN không có password để không nhúng secret vào SQL sinh ra.
    """
    environ: Mapping[str, str] = os.environ if env is None else env

    raw = _nonempty(environ, MIGRATION_DSN_ENV)
    source = MIGRATION_DSN_ENV

    if raw is None:
        if offline:
            raise MigrationConfigurationError(
                f"{MIGRATION_DSN_ENV} is required even in offline mode; "
                "use a passwordless placeholder DSN"
            )
        if not _truthy(environ.get(DEV_FALLBACK_FLAG)):
            raise MigrationConfigurationError(
                f"{MIGRATION_DSN_ENV} is missing; inject it from the migration secret store"
            )
        app_env = (environ.get("APP_ENV") or "").strip().lower()
        if app_env in _PRODUCTION_ENV_VALUES:
            raise MigrationConfigurationError(
                "dev DSN fallback is forbidden when APP_ENV is prod/production"
            )
        raw = _nonempty(environ, DEV_DSN_ENV)
        if raw is None:
            raise MigrationConfigurationError(
                f"{DEV_DSN_ENV} is empty; dev DSN fallback needs an explicit value"
            )
        source = DEV_DSN_ENV

    try:
        url = make_url(raw)
    except Exception as exc:  # SQLAlchemy raises several URL parse error types
        raise MigrationConfigurationError(f"{source} is not a valid SQLAlchemy URL") from exc

    if url.get_backend_name() != "postgresql":
        raise MigrationConfigurationError("migration DSN must use the postgresql dialect")

    if offline:
        if not _truthy(environ.get(OFFLINE_FLAG)):
            raise MigrationConfigurationError(
                f"{OFFLINE_FLAG}=1 is required for offline SQL generation"
            )
        if url.password:
            raise MigrationConfigurationError(
                "offline migration DSN must not contain a password"
            )

    return url


def safe_url_display(url: URL) -> str:
    """Chuỗi chỉ dùng để debug; luôn che password."""
    return url.render_as_string(hide_password=True)


def offline_url(url: URL) -> str:
    """DSN không password truyền cho Alembic khi sinh SQL thuần."""
    return url.set(password=None).render_as_string(hide_password=True)
