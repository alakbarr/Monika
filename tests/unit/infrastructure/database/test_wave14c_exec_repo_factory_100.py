"""Wave 14C tests closing exact residual gaps in execution_order_store_repository and factory."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.models import store as store_mod
from monika.core.security import credential_vault as vault_mod
from monika.infrastructure.credentials import credential_pool as cp_mod
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)
from monika.infrastructure.providers import capabilities as caps_mod
from monika.infrastructure.providers.factory import factory as factory_mod
from monika.infrastructure.providers.factory.factory import LLMFactory
from monika.infrastructure.providers.provider_registry import ProviderRegistry


class _FakeAsyncSession(AsyncSession):
    def __init__(self, bind: object | None = None, *, nested: bool = False, has_bind: bool = True) -> None:
        self._fake_bind = bind
        self._fake_nested = nested
        self.committed = False
        self.got_args: list[object] = []
        if not has_bind:
            self.__dict__["get_bind"] = None

    def get_bind(self, bind=None, clause=None, _kw=None, **kw: object):
        return self._fake_bind

    def in_nested_transaction(self) -> bool:
        return self._fake_nested

    async def commit(self) -> None:
        self.committed = True

    async def get(self, entity: object, ident: object, **_k: object) -> object:
        self.got_args.append((entity, ident))
        return SimpleNamespace(id=ident)


@pytest.mark.asyncio
async def test_execution_order_store_repo_guards() -> None:
    repo = SqlAlchemyExecutionOrderStoreRepository()
    # Non-callable get_bind -> False (94)
    assert await repo.commit_sqlite_intent_if_durable(tx=_FakeAsyncSession(has_bind=False)) is False
    # Non-sqlite dialect -> False (97)
    pg_bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    assert await repo.commit_sqlite_intent_if_durable(tx=_FakeAsyncSession(bind=pg_bind)) is False
    # Nested transaction -> False (103)
    sq_bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), url="sqlite:///disk.db")
    sq_nested = _FakeAsyncSession(bind=sq_bind, nested=True)
    assert await repo.commit_sqlite_intent_if_durable(tx=sq_nested) is False
    assert sq_nested.committed is False
    # get_order_by_id with None order_id / tx -> None (607)
    assert await repo.get_order_by_id(None, tx=_FakeAsyncSession()) is None
    assert await repo.get_order_by_id(123, tx=None) is None


def test_llm_factory_catalog_default_and_route_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[dict[str, object]] = []

    class _FakeClient:
        def __init__(self, **kw: object) -> None:
            created.append(kw)

    monkeypatch.setattr(ProviderRegistry, "create_client", classmethod(lambda _cls, **kw: _FakeClient(**kw)))
    monkeypatch.setattr(
        vault_mod.vault,
        "get_secret",
        lambda _k: (_ for _ in ()).throw(RuntimeError("vault unavailable")),
    )
    monkeypatch.setattr(
        cp_mod,
        "get_credential_pool",
        lambda: (_ for _ in ()).throw(RuntimeError("pool unavailable")),
    )

    # Catalog fallback branch (97) + route.base_url falsy (316->318) + pspec.cli_path (325) + cred_pool error (443-444)
    pspec = SimpleNamespace(
        id="customprov",
        prefixes=(),
        kind="direct",
        enabled=True,
        timeout_seconds=10.0,
        max_retries=1,
        streaming=SimpleNamespace(model_dump=lambda mode="python": {}),
        allow_local_endpoint=False,
        plan=None,
        transport=None,
        cli_path="/usr/bin/fake-cli",
        zdr_only=False,
    )
    route = SimpleNamespace(
        wire_model="custom-model",
        model_spec=None,
        base_url="",
        extra_headers={},
        api_key_env="FAKE_MISSING_KEY",
        fallback_api_key_envs=(),
        protocol="openai",
    )
    empty_snap = SimpleNamespace(
        document=SimpleNamespace(models={}),
        provider_index={"customprov": pspec},
        model_index={},
        provider_canonical_index={},
        provider_wire_index={},
        canonical_id_by_lower={},
        global_alias_index={},
        bootstrapped_from_seed=False,
    )
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_snapshot=lambda: empty_snap)),
    )
    monkeypatch.setattr(factory_mod, "resolve_route", lambda *_a, **_k: route)
    monkeypatch.setattr(
        caps_mod,
        "resolve_effective_role_params",
        lambda **_k: SimpleNamespace(
            effective_max_tokens=128, raw_max_tokens=128, thinking_level="none", thinking_budget=0
        ),
    )

    fac = LLMFactory(
        settings={
            "llm": {
                "default_provider": "customprov",
                "task_roles": {},
                "model_catalog": {"my-default-model": {"provider": "customprov"}},
                "providers": {"customprov": {"enabled": True}},
            }
        }
    )
    # Trigger line 97 (catalog non-empty, no default_model/chat_fast)
    client_cat = fac.get_client_for_task("unknown_role_xyz")
    assert client_cat is not None

    # Trigger 316->318 (empty base_url), 325 (cli_path set), 443-444 (vault get_secret error) directly
    direct = fac._create_client_instance("my-default-model", {"provider": "customprov"}, task_role="chat")
    assert isinstance(direct, _FakeClient)
    assert created[0]["model_name"] == "my-default-model"
    assert created[0]["provider_config"]["cli_path"] == "/usr/bin/fake-cli"
    assert "base_url" not in created[0]["provider_config"]

    # Trigger line 100->123 (empty catalog AND empty snapshot models)
    fac_empty = LLMFactory(
        settings={
            "llm": {
                "default_provider": "customprov",
                "task_roles": {},
                "model_catalog": {},
                "providers": {"customprov": {"enabled": True}},
            }
        }
    )
    client_empty = fac_empty.get_client_for_task("unknown_role_empty")
    assert client_empty is not None
