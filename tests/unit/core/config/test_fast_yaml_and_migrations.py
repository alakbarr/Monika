"""Focused unit tests for Phase 1 fast YAML caching, frontmatter cache, and sync SQLite migrations."""

from __future__ import annotations

import runpy
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic import context as alembic_context
from alembic.config import Config

from monika.application.skills import skills_hub
from monika.core.config import settings as settings_mod


def test_load_yaml_dict_fast_cache_isolation_invalidation_and_eviction(tmp_path: Path) -> None:
    cfg = tmp_path / "sample.yaml"
    cfg.write_text("alpha: 1\nnested:\n  flag: true\n", encoding="utf-8")

    settings_mod._YAML_FILE_CACHE.clear()
    first = settings_mod.load_yaml_dict_fast(str(cfg))
    assert first == {"alpha": 1, "nested": {"flag": True}}

    # Mutating returned dict must not poison cached copy
    first["nested"]["flag"] = False
    second = settings_mod.load_yaml_dict_fast(str(cfg))
    assert second["nested"]["flag"] is True

    # Same-size overwrite must invalidate via content digest
    cfg.write_text("alpha: 2\nnested:\n  flag: true\n", encoding="utf-8")
    third = settings_mod.load_yaml_dict_fast(str(cfg))
    assert third["alpha"] == 2

    # Non-dict YAML returns empty dict
    list_cfg = tmp_path / "list.yaml"
    list_cfg.write_text("- item1\n- item2\n", encoding="utf-8")
    assert settings_mod.load_yaml_dict_fast(str(list_cfg)) == {}

    # Cache eviction threshold (>256 entries)
    settings_mod._YAML_FILE_CACHE.clear()
    for idx in range(258):
        p = tmp_path / f"f_{idx}.yaml"
        p.write_text(f"k: {idx}\n", encoding="utf-8")
        assert settings_mod.load_yaml_dict_fast(str(p)) == {"k": idx}
    assert len(settings_mod._YAML_FILE_CACHE) <= 2


def test_skills_hub_frontmatter_cache_isolation_and_eviction() -> None:
    hub = skills_hub.SkillsHub(search_directories=[])
    skills_hub._FRONTMATTER_CACHE.clear()

    doc = "---\nname: alpha_skill\ntags:\n  - fx\n---\nBody text"
    meta1, body1 = hub._parse_frontmatter(doc)
    assert meta1["name"] == "alpha_skill"
    assert body1 == "Body text"

    meta1["tags"].append("mutated")
    meta2, _ = hub._parse_frontmatter(doc)
    assert meta2["tags"] == ["fx"]

    # Eviction threshold (>512 entries)
    for idx in range(514):
        m, b = hub._parse_frontmatter(f"---\nname: s{idx}\n---\nbody{idx}")
        assert m["name"] == f"s{idx}"
        assert b == f"body{idx}"
    assert len(skills_hub._FRONTMATTER_CACHE) <= 2


def test_sync_sqlite_migrations_fk_violation_and_prod_pragma(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "fk_bad.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))")
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("INSERT INTO child (id, parent_id) VALUES (1, 999)")
        conn.commit()
    finally:
        conn.close()

    repo = Path(__file__).resolve().parents[4]
    env_path = repo / "src" / "monika" / "infrastructure" / "database" / "migrations" / "env.py"
    cfg = Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(env_path.parent))
    cfg.attributes["configure_logger"] = False
    cfg.attributes["sqlalchemy_url"] = f"sqlite:///{db_path.as_posix()}"

    monkeypatch.setattr(alembic_context, "config", cfg, raising=False)
    monkeypatch.setattr(alembic_context, "is_offline_mode", lambda: True, raising=False)
    monkeypatch.setattr(alembic_context, "configure", lambda **_kw: None, raising=False)

    class _NoopTx:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(alembic_context, "begin_transaction", _NoopTx, raising=False)
    monkeypatch.setattr(alembic_context, "run_migrations", lambda: None, raising=False)
    ns = runpy.run_path(str(env_path))
    run_sync = ns["run_sync_sqlite_migrations"]

    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        pytest.raises(RuntimeError, match="foreign key violation"),
    ):
        run_sync(f"sqlite+aiosqlite:///{db_path.as_posix()}")
