"""Wave 12 batch 5 tests closing PG/idempotency branches in migrations 0006/0012, sqlite_wal, and embedding."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.database import sqlite_wal as sw_mod
from monika.infrastructure.llm import embedding as emb_mod


@pytest.mark.asyncio
async def test_sqlite_wal_and_embedding_alias_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[str] = []
    fake_conn = SimpleNamespace(execute=AsyncMock(side_effect=lambda sql: executed.append(sql)))
    await sw_mod.apply_sqlite_pragmas_async(fake_conn, busy_timeout_ms=5000)
    assert any("journal_mode=WAL" in s for s in executed)
    assert any("busy_timeout=5000" in s for s in executed)

    # embedding.py UDMC error + LEGACY_MODEL_MIGRATIONS hit (106-107, 110-112)
    from monika.core.models import resolver as res_mod

    monkeypatch.setattr(res_mod, "resolve_wire_model", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no udmc")))
    if emb_mod.LEGACY_MODEL_MIGRATIONS:
        old_key = next(iter(emb_mod.LEGACY_MODEL_MIGRATIONS))
        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        monkeypatch.setattr(
            HttpClientFactory,
            "get_instance",
            classmethod(
                lambda _cls: SimpleNamespace(get_session=AsyncMock(side_effect=RuntimeError("stop after migrate")))
            ),
        )
        res_emb = await emb_mod.generate_gemini_embedding("hello", model=old_key, api_key="k")
        assert res_emb is None


def test_migrations_0006_and_0012_pg_and_existing_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    m0006 = importlib.import_module(
        "monika.infrastructure.database.migrations.versions.0006_chart_drawings_and_pending_orders"
    )
    m0012 = importlib.import_module(
        "monika.infrastructure.database.migrations.versions.0012_autonomous_orchestration_control_plane"
    )

    class _PgBind:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, stmt, *_a, **_k):
            sql = str(stmt)
            if "indexdef" in sql:
                return SimpleNamespace(scalar=lambda: "CREATE UNIQUE INDEX uq ON orders (symbol)")
            return SimpleNamespace(fetchall=lambda: [("ix_chart_drawings_symbol",), ("idx_chart_drawings_sym_tf",)])

    class _FakeInsp:
        def get_table_names(self):
            return ["chart_drawings", "orders", *getattr(m0012, "_TABLE_ORDER", ())]

        def get_columns(self, _tbl: str):
            return [{"name": c} for c, _t in getattr(m0006, "_ORDER_COLUMNS", ())]

        def get_indexes(self, _tbl: str):
            return []

    ops_log: list[str] = []
    fake_op = SimpleNamespace(
        get_bind=lambda: _PgBind(),
        get_context=lambda: SimpleNamespace(as_sql=False),
        create_table=lambda *_a, **_k: ops_log.append("create_table"),
        create_index=lambda name, *_a, **_k: ops_log.append(f"create_index:{name}"),
        add_column=lambda *_a, **_k: ops_log.append("add_column"),
        drop_index=lambda name, *_a, **_k: ops_log.append(f"drop_index:{name}"),
        drop_column=lambda *_a, **_k: ops_log.append("drop_column"),
        drop_table=lambda name, *_a, **_k: ops_log.append(f"drop_table:{name}"),
        execute=lambda *_a, **_k: ops_log.append("execute"),
    )
    monkeypatch.setattr(m0006, "op", fake_op)
    monkeypatch.setattr(m0006.sa, "inspect", lambda _b: _FakeInsp())
    m0006.upgrade()
    m0006.downgrade()

    # Empty tables / missing orders branch in 0006 upgrade & downgrade
    class _EmptyInsp:
        def get_table_names(self):
            return []

        def get_columns(self, _tbl: str):
            return []

        def get_indexes(self, _tbl: str):
            return []

    monkeypatch.setattr(m0006.sa, "inspect", lambda _b: _EmptyInsp())
    m0006.upgrade()
    m0006.downgrade()

    # 0012 PG dialect index lookup + pre-existing tables + empty downgrade skip
    monkeypatch.setattr(m0012, "op", fake_op)
    monkeypatch.setattr(m0012.sa, "inspect", lambda _b: _FakeInsp())
    m0012.upgrade()
    m0012.downgrade()

    monkeypatch.setattr(m0012.sa, "inspect", lambda _b: _EmptyInsp())
    m0012.downgrade()
    assert ops_log
