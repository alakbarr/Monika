# ==============================================================================
# File: infrastructure/database/alembic_runner.py
# ==============================================================================

"""Programmatic Alembic migration runner independent of CWD or alembic.ini (G44)."""

from __future__ import annotations

from typing import Optional

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from monika.core.paths import get_alembic_migrations_dir


def build_programmatic_alembic_config(sqlalchemy_url: Optional[str] = None) -> Config:
    """Build an Alembic Config anchored to PACKAGE_ROOT/infrastructure/database/migrations."""
    migrations_dir = get_alembic_migrations_dir()
    if not migrations_dir.exists():
        raise FileNotFoundError(f"Alembic migrations directory not found at {migrations_dir}")
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.attributes["configure_logger"] = False
    if sqlalchemy_url:
        cfg.attributes["sqlalchemy_url"] = sqlalchemy_url
        cfg.set_main_option("sqlalchemy.url", sqlalchemy_url.replace("%", "%%"))
    return cfg


def get_alembic_script_head() -> Optional[str]:
    """Return canonical Alembic head revision without relying on CWD or alembic.ini."""
    cfg = build_programmatic_alembic_config()
    script = ScriptDirectory.from_config(cfg)
    return script.get_current_head()


def run_alembic_upgrade_sync(
    target_url: Optional[str] = None,
    revision: str = "head",
) -> tuple[bool, str]:
    """Synchronously apply Alembic migrations in-process from any working directory."""
    try:
        cfg = build_programmatic_alembic_config(sqlalchemy_url=target_url)
        command.upgrade(cfg, revision)
        return True, f"migrated:{revision}"
    except Exception as exc:
        return False, str(exc)


__all__ = [
    "build_programmatic_alembic_config",
    "get_alembic_script_head",
    "run_alembic_upgrade_sync",
]
