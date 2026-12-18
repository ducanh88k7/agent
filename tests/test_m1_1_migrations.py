"""M1.1 unit tests cho Alembic skeleton — không kết nối PostgreSQL, không đọc .env thật."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "db" / "migrations"
sys.path.insert(0, str(MIGRATIONS))

from migration_config import (  # noqa: E402
    MigrationConfigurationError,
    offline_url,
    resolve_migration_url,
    safe_url_display,
)


def _load_baseline():
    path = MIGRATIONS / "versions" / "0001_baseline_schema.py"
    spec = importlib.util.spec_from_file_location("m1_1_baseline", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_resolve_migration_url_requires_migration_dsn():
    with pytest.raises(MigrationConfigurationError, match="MIGRATION_DSN"):
        resolve_migration_url({})


def test_dev_fallback_requires_explicit_flag_and_non_production_env():
    dev_mapping = {"DATABASE_URL": "postgresql://dev-user@localhost/agentic_rag"}

    with pytest.raises(MigrationConfigurationError, match="MIGRATION_DSN"):
        resolve_migration_url(dev_mapping)

    with pytest.raises(MigrationConfigurationError, match="prod"):
        resolve_migration_url(
            {
                **dev_mapping,
                "ALLOW_DEV_DSN_FALLBACK": "1",
                "APP_ENV": "production",
            }
        )

    url = resolve_migration_url(
        {**dev_mapping, "ALLOW_DEV_DSN_FALLBACK": "1", "APP_ENV": "dev"}
    )
    assert url.database == "agentic_rag"


def test_offline_mode_requires_flag_and_passwordless_dsn():
    with pytest.raises(MigrationConfigurationError, match="MIGRATION_DSN"):
        resolve_migration_url({}, offline=True)

    secret_dsn = "postgresql://migrator:must-never-appear@localhost/agentic_rag"
    with pytest.raises(MigrationConfigurationError, match="ALLOW_OFFLINE"):
        resolve_migration_url({"MIGRATION_DSN": secret_dsn}, offline=True)

    with pytest.raises(MigrationConfigurationError, match="password"):
        resolve_migration_url(
            {"MIGRATION_DSN": secret_dsn, "ALLOW_OFFLINE_MIGRATION_SQL": "1"},
            offline=True,
        )

    placeholder = "postgresql://migrator@localhost/agentic_rag"
    rendered = offline_url(
        resolve_migration_url(
            {"MIGRATION_DSN": placeholder, "ALLOW_OFFLINE_MIGRATION_SQL": "1"},
            offline=True,
        )
    )
    assert "must-never-appear" not in rendered
    assert "***" not in rendered
    assert "agentic_rag" in rendered


def test_safe_url_display_hides_password():
    url = resolve_migration_url(
        {"MIGRATION_DSN": "postgresql://migrator:top-secret@localhost/agentic_rag"}
    )
    rendered = safe_url_display(url)
    assert "top-secret" not in rendered
    assert "***" in rendered


def test_alembic_has_exactly_one_expected_head():
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS))
    heads = ScriptDirectory.from_config(config).get_heads()
    assert heads == ["0001_baseline_schema"]


def test_baseline_revision_is_blocked_until_dimension_is_verified():
    baseline = _load_baseline()

    assert baseline.revision == "0001_baseline_schema"
    assert baseline.down_revision is None
    assert baseline.BASELINE_EMBEDDING_DIM is None
    assert baseline.EXTENSION_PROVISIONING_MODE == "B"

    with pytest.raises(RuntimeError, match="UNKNOWN / NEEDS VERIFICATION"):
        baseline.upgrade()

    with pytest.raises(RuntimeError, match="backup/restore"):
        baseline.downgrade()


def test_baseline_dimension_helper_uses_only_reviewed_literal():
    baseline = _load_baseline()
    original = baseline.BASELINE_EMBEDDING_DIM
    try:
        baseline.BASELINE_EMBEDDING_DIM = 768
        assert baseline._require_verified_dimension() == 768
        baseline.BASELINE_EMBEDDING_DIM = 0
        with pytest.raises(RuntimeError, match="UNKNOWN / NEEDS VERIFICATION"):
            baseline._require_verified_dimension()
    finally:
        baseline.BASELINE_EMBEDDING_DIM = original


def test_baseline_revision_does_not_read_runtime_config():
    source = (MIGRATIONS / "versions" / "0001_baseline_schema.py").read_text("utf-8")
    assert "import os" not in source
    assert "os.getenv(" not in source
    assert "os.environ[" not in source
    assert "Settings." not in source
    assert "from_env(" not in source


def test_alembic_ini_does_not_inline_dsn():
    lines = [
        line
        for line in (ROOT / "alembic.ini").read_text("utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    active = "\n".join(lines)
    assert "sqlalchemy.url" not in active
    assert "postgresql://" not in active
