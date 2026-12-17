"""Unit & integration tests for Telegram /model, /provider, tokenized buttons, and hot-reload."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml

from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.telegram.controllers import admin_models, callback_plugins_models


@pytest.fixture
def isolated_telegram_udmc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cfg_dir / "settings.yaml"
    models_path = cfg_dir / "models.yaml"
    disc_path = cfg_dir / "discovered_catalog.json"

    long_id = "openrouter-organization/very-long-reasoning-model-identifier-exceeding-sixty-four-bytes"
    doc = ModelCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OpenRouter",
                kind="router",
                protocol="openai_chat",
                base_url="https://openrouter.ai/api/v1",
                api_key_env="OPENROUTER_API_KEY",
            ),
            "opencode": ProviderSpec(
                id="opencode",
                display_name="OpenCode",
                kind="harness",
                protocol="opencode_harness",
                auth_mode="none",
            ),
        },
        models={
            "gpt-5-mini": ModelSpec(
                id="gpt-5-mini",
                provider="openrouter",
                wire_model="openai/gpt-5-mini",
                capabilities=CapabilitiesSpec(context_window=65536, max_output_tokens=8192),
                status="active",
                tags=["fast"],
            ),
            long_id: ModelSpec(
                id=long_id,
                provider="openrouter",
                wire_model=long_id,
                capabilities=CapabilitiesSpec(context_window=128000, max_output_tokens=8192),
                pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                tier1_corroborated=True,
                cost_tier="free",
                status="active",
                tags=["deep", "free"],
            ),
            "bound-old": ModelSpec(
                id="bound-old",
                provider="opencode",
                wire_model="bound-old",
                status="active",
            ),
        },
    )
    disc = DiscoveredCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderDiscoveryRecord(
                status="ok",
                models=[DiscoveredModelEntry(id="gpt-5-mini", provider="openrouter", wire_model="openai/gpt-5-mini")],
            )
        },
    )
    models_path.write_text(
        yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    disc_path.write_text(json.dumps(disc.model_dump(mode="json", exclude_none=True), indent=2), encoding="utf-8")
    settings_path.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "task_roles": {
                        "chat_fast": {"primary": "gpt-5-mini", "max_tokens": 8192},
                        "chat_medium": {"primary": "bound-old", "max_tokens": 8192},
                    }
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    store = ModelCatalogStore.get_instance()
    store.configure_paths(models_path=models_path, seed_path=models_path, discovery_path=disc_path)
    store.reload_active()
    store.reload_discovery()

    monkeypatch.setattr("monika.core.paths.get_config_dir", lambda: cfg_dir)
    monkeypatch.setattr(
        "monika.core.config.settings.get_settings", lambda: yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    )
    monkeypatch.setattr(
        "monika.interfaces.telegram.bot.load_settings",
        lambda *a, **kw: yaml.safe_load(settings_path.read_text(encoding="utf-8")),
    )
    monkeypatch.setattr(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        staticmethod(lambda: store),
    )
    try:
        yield settings_path
    finally:
        store.clear_path_overrides()
        store.reload_active()


def _make_update_ctx(
    args: list[str], *, chat_id: int = 1001, user_id: int = 1001
) -> tuple[Any, Any, list[dict[str, Any]]]:
    replies: list[dict[str, Any]] = []

    async def reply_text(text: str, **kw: Any) -> None:
        replies.append({"text": text, **kw})

    msg = SimpleNamespace(
        reply_text=reply_text,
        chat=SimpleNamespace(send_action=AsyncMock()),
    )
    upd = SimpleNamespace(
        message=msg,
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=user_id, username="admin"),
    )
    ctx = SimpleNamespace(args=args)
    return upd, ctx, replies


def _make_bot(settings: dict[str, Any], *, is_admin: bool = True) -> Any:
    return SimpleNamespace(
        settings=settings,
        _is_authorized=lambda u: True,
        _is_admin=lambda u: is_admin,
        _on_catalog_reloaded=lambda *a: None,
    )


def test_telegram_model_callback_registry_security_ttl_and_eviction(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = admin_models.TelegramModelCallbackRegistry(ttl_seconds=10.0, max_entries=16)
    tok = reg.mint(111, "switch_role_model", {"role": "chat_fast", "model_id": "m1"})
    assert len(tok) <= 20
    # Cross-chat hijacking denied fail-closed
    assert reg.consume(222, tok) is None
    # Single-use owner consume succeeds, replay fails
    act, pay = reg.consume(111, tok) or ("", {})
    assert act == "switch_role_model" and pay["model_id"] == "m1"
    assert reg.consume(111, tok) is None

    # Eviction beyond max_entries
    tokens = [reg.mint(111, "x", {"i": i}) for i in range(20)]
    assert reg.consume(111, tokens[0]) is None
    assert reg.consume(111, tokens[-1]) is not None

    # TTL expiry
    fake_now = [100.0]
    monkeypatch.setattr(admin_models.time, "monotonic", lambda: fake_now[0])
    t_exp = reg.mint(111, "expire", {"k": 1})
    fake_now[0] = 200.0
    assert reg.consume(111, t_exp) is None


@pytest.mark.asyncio
async def test_telegram_cmd_model_and_cmd_provider_full_flows(
    isolated_telegram_udmc: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = _make_bot(yaml.safe_load(isolated_telegram_udmc.read_text(encoding="utf-8")))

    # /model list & /model list openrouter
    u, c, rep = _make_update_ctx([])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL ROUTING" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["list", "openrouter"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "Catalog (openrouter)" in rep[-1]["text"]

    # /model show
    u, c, rep = _make_update_ctx(["show", "gpt-5-mini"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "gpt-5-mini" in rep[-1]["text"]

    # /model add + edit
    u, c, rep = _make_update_ctx(
        [
            "add",
            "tg-added",
            "openrouter",
            "org/tg-added",
            "name=TG Added",
            "ctx=64000",
            "max_out=4096",
            "in=0.1",
            "out=0.2",
            "tags=fast,test",
        ]
    )
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL SAVED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["edit", "tg-added", "free=true", "status=active", "base_url=", "api_key_env="])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL SAVED" in rep[-1]["text"]

    # /model set + fallback reset
    u, c, rep = _make_update_ctx(["set", "chat_fast", "tg-added", "primary"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL HOT-SWAPPED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["reset", "chat_fast"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL OVERRIDES RESET" in rep[-1]["text"]

    # /model remove conflict renders inline mdl:t: replacement buttons, then remove with replace_with
    u, c, rep = _make_update_ctx(["remove", "bound-old"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "DELETE BLOCKED" in rep[-1]["text"] and rep[-1]["reply_markup"] is not None

    u, c, rep = _make_update_ctx(["remove", "bound-old", "replace_with=gpt-5-mini"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL REMOVED" in rep[-1]["text"]

    # /model sync & test
    async def _disc_all(*, provider_ids: Any = None, include_cli: bool = True, timeout: float = 15.0) -> dict[str, Any]:
        from monika.domain.ports.model_discovery_port import (
            DiscoveredModelRecord as PortDiscEntry,
            ProviderDiscoveryResult,
        )

        return {
            "openrouter": ProviderDiscoveryResult(
                provider_id="openrouter",
                status="ok",
                models=(PortDiscEntry(id="m_new", provider="openrouter", wire_model="m_new"),),
            )
        }

    async def _probe(mid: str, **kw: Any) -> Any:
        from monika.domain.ports.model_discovery_port import ModelProbeResult

        return ModelProbeResult(
            ok=(mid == "gpt-5-mini"),
            model_id=mid,
            provider_id="openrouter",
            wire_model=mid,
            latency_ms=15,
            error=None if mid == "gpt-5-mini" else "err",
        )

    monkeypatch.setattr(admin_models, "ensure_infra_ports_registered", lambda: None)
    orig_sync = admin_models.ModelCatalogService.sync_providers
    monkeypatch.setattr(
        admin_models.ModelCatalogService,
        "sync_providers",
        classmethod(lambda cls, **kw: orig_sync(discovery_port=SimpleNamespace(discover_all=_disc_all), **kw)),
    )
    monkeypatch.setattr(admin_models.ModelCatalogService, "probe_model_live", staticmethod(_probe))

    u, c, rep = _make_update_ctx(["sync", "openrouter"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "DISCOVERY SYNCED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["test", "gpt-5-mini"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "PROBE OK" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["test", "bad-model"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "PROBE FAILED" in rep[-1]["text"]

    # Invalid usage & CatalogNotFoundError
    u, c, rep = _make_update_ctx(["unknown_subcmd"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "Invalid format" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["show", "missing-m"])
    await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "MODEL ERROR" in rep[-1]["text"]

    # /provider list/add/edit/test/remove(conflict->force)
    u, c, rep = _make_update_ctx([])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "AI PROVIDERS" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(
        [
            "add",
            "myprov",
            "kind=direct",
            "protocol=openai_chat",
            "base_url=https://api.example.com/v1",
            "allow_local=false",
            "enabled=true",
        ]
    )
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER SAVED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["edit", "myprov", "display_name=My Prov Updated", "enabled=false"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER SAVED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["test", "openrouter"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER OK" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["remove", "openrouter"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER DELETE BLOCKED" in rep[-1]["text"] and rep[-1]["reply_markup"] is not None

    u, c, rep = _make_update_ctx(["remove", "myprov", "force=true"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER REMOVED" in rep[-1]["text"]

    u, c, rep = _make_update_ctx(["bogus"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "Invalid format" in rep[-1]["text"]


@pytest.mark.asyncio
async def test_telegram_callbacks_long_id_tokens_and_bot_reload_subscription(
    isolated_telegram_udmc: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = _make_bot(yaml.safe_load(isolated_telegram_udmc.read_text(encoding="utf-8")))
    long_id = "openrouter-organization/very-long-reasoning-model-identifier-exceeding-sixty-four-bytes"

    edited: list[dict[str, Any]] = []
    query = SimpleNamespace(
        answer=AsyncMock(),
        edit_message_text=AsyncMock(side_effect=lambda txt, **kw: edited.append({"text": txt, **kw})),
    )
    upd = SimpleNamespace(
        effective_chat=SimpleNamespace(id=707),
        effective_user=SimpleNamespace(id=707),
    )

    # mdl:r:chat_fast generates <=64-byte button OR mdl:t: token for long slugs
    await callback_plugins_models.handle_model_callback(bot, upd, query, "mdl:r:chat_fast")
    buttons = [btn for row in edited[-1]["reply_markup"].inline_keyboard for btn in row]
    cb_list = [b.callback_data for b in buttons]
    assert all(len(cb.encode("utf-8")) <= 64 for cb in cb_list)
    tok_cbs = [cb for cb in cb_list if cb.startswith("mdl:t:")]
    assert tok_cbs, "Expected >64B model ID to encode into mdl:t:<token>"

    # Execute mdl:t: switch_role_model on same chat -> succeeds; cross-chat fails cleanly
    await callback_plugins_models.handle_model_callback(bot, upd, query, tok_cbs[0])
    assert "MODEL UPDATED" in edited[-1]["text"]
    assert long_id in edited[-1]["text"]
    await callback_plugins_models.handle_model_callback(bot, upd, query, "mdl:t:invalid_or_expired")
    assert "expired" in edited[-1]["text"]

    # Execute mdl:t: replace_delete and force_delete_provider
    reg = admin_models.get_model_callback_registry()
    rep_tok = reg.mint(707, "replace_delete", {"old_id": "bound-old", "new_id": "gpt-5-mini"})
    await callback_plugins_models.handle_model_callback(bot, upd, query, f"mdl:t:{rep_tok}")
    assert "REPLACED &amp; DELETED" in edited[-1]["text"]

    del_prov_tok = reg.mint(707, "force_delete_provider", {"provider_id": "opencode"})
    await callback_plugins_models.handle_model_callback(bot, upd, query, f"mdl:t:{del_prov_tok}")
    assert "PROVIDER CASCADE DELETED" in edited[-1]["text"]

    # Real TelegramBot hot-reload subscriber & stop() unsubscribe
    from monika.interfaces.telegram.bot import TelegramBot

    tbot = TelegramBot.__new__(TelegramBot)
    tbot.settings = {"llm": {"task_roles": {"chat_fast": {"primary": "old"}}}}
    a_upd = SimpleNamespace(update_settings=lambda s: setattr(a_upd, "called_with", s))
    a_attr = SimpleNamespace(settings={})
    tbot._chat_agents = {1: a_upd, 2: a_attr}
    tbot._is_running = False
    tbot._app = None
    store = ModelCatalogStore.get_instance()
    store.subscribe("active", tbot._on_catalog_reloaded)
    tbot._on_catalog_reloaded(store.get_snapshot())
    assert a_upd.called_with["llm"]["task_roles"]["chat_fast"]["primary"] == long_id
    assert a_attr.settings["llm"]["task_roles"]["chat_fast"]["primary"] == long_id

    tbot._message_debouncer = None
    tbot._stop_event = None
    monkeypatch.setattr("monika.interfaces.telegram.bot.lifecycle.cleanup_runtime", AsyncMock())
    await tbot.stop()
    a_upd.called_with = None
    store.reload_active()
    assert a_upd.called_with is None

    # Additional edge branches for 100% stmt+branch on admin_models.py
    assert (
        admin_models._extract_chat_id(SimpleNamespace(effective_chat=None, effective_user=SimpleNamespace(id=55))) == 55
    )
    assert admin_models._extract_chat_id(SimpleNamespace(effective_chat=None, effective_user=None)) == 0
    reg_exp = admin_models.TelegramModelCallbackRegistry(ttl_seconds=10.0)
    t_past = reg_exp.mint(1, "x", {})
    with reg_exp._lock:
        c_id, act_n, pay_d, _ = reg_exp._entries[t_past]
        reg_exp._entries[t_past] = (c_id, act_n, pay_d, -999999.0)
    monkeypatch.setattr(admin_models, "_MODEL_CALLBACK_REGISTRY", reg_exp)

    # _sync_bot_runtime_after_mutation non-dict settings, no reload attr, exception
    admin_models._sync_bot_runtime_after_mutation(SimpleNamespace(settings="not_a_dict"))
    monkeypatch.setattr(
        "monika.core.config.settings.load_settings", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    admin_models._sync_bot_runtime_after_mutation(SimpleNamespace(settings={}))

    # Empty message fast-return
    await admin_models.cmd_model.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))
    await admin_models.cmd_provider.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))

    # _build_model_fields_from_kv branches: omitted wire_model on existing base & base lacking wire_model
    built = admin_models._build_model_fields_from_kv(
        "tg-added", {"tags": "fast"}, base={"id": "tg-added", "wire_model": "org/tg-added"}
    )
    assert built["wire_model"] == "org/tg-added" and "pricing" not in built
    assert admin_models._build_model_fields_from_kv("tg-new", {}, base={"id": "tg-new"})["wire_model"] == "tg-new"

    # Invalid slot fallback + non-ModelCatalogStore legacy registry path (scoped via context!)
    legacy_calls: list[tuple[str, str, str]] = []
    legacy_reg = SimpleNamespace(set_role_model=lambda r, m, slot="primary": legacy_calls.append((r, m, slot)))
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
            staticmethod(lambda: legacy_reg),
        )
        u, c, rep = _make_update_ctx(["set", "chat_fast", "tg-added", "bogus_slot"])
        await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert legacy_calls == [("chat_fast", "tg-added", "primary")]

    # Generic unhandled Exception branch on both cmd_model & cmd_provider
    with monkeypatch.context() as mp:
        mp.setattr(
            admin_models.ModelCatalogService,
            "get_model",
            staticmethod(lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom_m"))),
        )
        u, c, rep = _make_update_ctx(["show", "any"])
        await admin_models.cmd_model.__wrapped__(bot, u, c)
    assert "Error evaluating /model" in rep[-1]["text"]

    # Provider add without explicit enabled=, CatalogNotFoundError on edit, and generic Exception error path
    u, c, rep = _make_update_ctx(["edit", "missing_provider_xyz", "display_name=Nope"])
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER ERROR" in rep[-1]["text"]
    u, c, rep = _make_update_ctx(
        ["add", "p_default_en", "kind=direct", "protocol=openai_chat", "base_url=https://api2.example.com/v1"]
    )
    await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "PROVIDER SAVED" in rep[-1]["text"]
    with monkeypatch.context() as mp:
        mp.setattr(
            admin_models.ModelCatalogService,
            "list_providers",
            staticmethod(lambda **kw: (_ for _ in ()).throw(RuntimeError("boom_p"))),
        )
        u, c, rep = _make_update_ctx(["list"])
        await admin_models.cmd_provider.__wrapped__(bot, u, c)
    assert "Error evaluating /provider" in rep[-1]["text"]

    # Callback coverage: >10 long roles, store lookup error on mdl:r:, unknown mdl:t: action, mdl:s: & mdl:t: legacy switch
    bot_many = _make_bot(
        {"llm": {"task_roles": {f"role_{'x' * 55}_{i}": {"primary": "gpt-5-mini"} for i in range(12)}}}
    )
    await callback_plugins_models.handle_model_callback(bot_many, upd, query, "mdl:menu")
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.core.models.store.ModelCatalogStore.get_instance",
            lambda: (_ for _ in ()).throw(RuntimeError("snap_err")),
        )
        await callback_plugins_models.handle_model_callback(bot, upd, query, "mdl:r:chat_fast")
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
            staticmethod(lambda: legacy_reg),
        )
        t_leg = reg_exp.mint(707, "switch_role_model", {"role": "chat_fast", "model_id": "gpt-5-mini"})
        await callback_plugins_models.handle_model_callback(bot, upd, query, f"mdl:t:{t_leg}")
    unknown_tok = reg_exp.mint(707, "unknown_action", {})
    await callback_plugins_models.handle_model_callback(bot, upd, query, f"mdl:t:{unknown_tok}")
    await callback_plugins_models.handle_model_callback(bot, upd, query, "mdl:s:chat_fast:gpt-5-mini")
    assert "gpt-5-mini" in edited[-1]["text"]
