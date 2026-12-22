"""Wave 17I tests closing residual tot=2 gaps in settings_runtime_adapter, tier_migration_engine, and task_board_repository."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from monika.core.models import resolver as res_mod
from monika.infrastructure.adapters import settings_runtime_adapter as sra_mod
from monika.infrastructure.database import tier_migration_engine as tme_mod
from monika.infrastructure.database.repositories import task_board_repository as tbr_mod


@pytest.mark.asyncio
async def test_settings_runtime_adapter_resolves_provider_from_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers settings_runtime_adapter.py: 69 (if spec is not None: provider = spec.provider)
    fake_spec = SimpleNamespace(provider="gemini")
    monkeypatch.setattr(res_mod, "resolve_model_entry", lambda *_a, **_k: ("gemini-test", fake_spec))
    fake_client = SimpleNamespace(generate=AsyncMock(return_value="OK"))
    monkeypatch.setattr(sra_mod, "create_client", lambda *_a, **_k: fake_client)
    adapter = sra_mod.InfrastructureSettingsRuntimeAdapter()
    out = await adapter.test_llm_model(model_id="gemini-test", settings={})
    assert out["provider"] == "gemini"


def test_tier_migration_engine_coerce_numeric_column() -> None:
    # Covers tier_migration_engine.py: 161 (_coerce_numeric branch on sa.Numeric column)
    meta = sa.MetaData()
    tbl = sa.Table("t_num", meta, sa.Column("price", sa.Numeric(18, 6)))
    coerced = tme_mod._coerce_row_for_table(tbl, {"price": "123.45"}, skip_tsvector=False)
    assert coerced["price"] == Decimal("123.45")


def test_task_board_repo_update_description_missing_raises(tmp_path: Path) -> None:
    # Covers task_board_repository.py: 470 (raise TaskNotFoundError when row is None)
    repo = tbr_mod.SqlAlchemyTaskBoardRepository()
    db_file = tmp_path / "board.db"
    repo.ensure_store(db_file)
    with pytest.raises(tbr_mod.TaskNotFoundError):
        repo.update_task_description(
            session_id="s1",
            team_id="t1",
            task_id="missing_task",
            description="new",
            now_ts=1.0,
            db_path=db_file,
        )


def test_nine_router_provider_empty_wire_and_no_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers nine_router_provider.py: 50->47 (spec.wire_model empty), 70->75 (nr_prov present without alias hit)
    from monika.infrastructure.providers import nine_router_provider as nr_mod

    fake_snap = SimpleNamespace(
        document=SimpleNamespace(
            models={
                "free-no-wire": SimpleNamespace(
                    provider="ninerouter",
                    provider_wire_models={},
                    pricing=SimpleNamespace(is_free=True),
                    wire_model="",
                )
            }
        ),
        provider_index={"ninerouter": SimpleNamespace(model_aliases={})},
        model_index={},
    )
    monkeypatch.setattr(
        nr_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: SimpleNamespace(get_snapshot=lambda: fake_snap)),
    )
    assert "free-no-wire" in nr_mod.get_9router_free_model_ids()
    assert nr_mod.normalize_9router_model_name("some-custom-model") == "some-custom-model"


@pytest.mark.asyncio
async def test_pending_action_reconcile_cleanup_error_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers pending_action.py: 342-343 (cleanup_old_actions error ignored during reconcile_at_boot)
    from monika.infrastructure.storage import pending_action as pa_mod

    store = pa_mod.PendingActionManager.__new__(pa_mod.PendingActionManager)
    monkeypatch.setattr(store, "cleanup_old_actions", lambda: (_ for _ in ()).throw(OSError("perm")))
    monkeypatch.setattr(store, "get_unconfirmed_actions", lambda: [])
    res = await store.reconcile_at_boot(None)
    assert res == []
