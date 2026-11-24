from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Message

from monika.interfaces.telegram.controllers import (
    admin_ops,
    admin_plugins,
    admin_strategies,
    callback_dispatch,
    callback_execution,
    callback_plugins_models,
)
from monika.interfaces.telegram.controllers.common import store_nonce


def _make_bot(*, is_auth: bool = True, is_admin: bool = True, execution_service=None, settings=None):
    return SimpleNamespace(
        settings=settings if settings is not None else {},
        execution_service=execution_service,
        _is_authorized=lambda _u: is_auth,
        _is_admin=lambda _u: is_admin,
        _reject_unauthorized=AsyncMock(),
        _reject_non_admin=AsyncMock(),
        _chat_agents={},
        _active_nonces={},
        _fallback_events={},
        _fallback_results={},
        _background_tasks=set(),
        _chunk_text=lambda t, **_kw: [t],
        _build_plugins_text=lambda ps: f"plugins:{len(ps)}",
        _build_plugins_keyboard=lambda _ps: MagicMock(),
        _build_playbooks_text=AsyncMock(return_value="playbooks"),
        _build_rollback_text=AsyncMock(return_value="rollback"),
        _build_crystallized_text=AsyncMock(return_value="crystallized"),
        _resolve_action_agent=AsyncMock(return_value=None),
        _cmd_model=AsyncMock(),
        topic_manager=SimpleNamespace(get_session_for_topic=AsyncMock(return_value="topic_1")),
    )


def _make_upd(text: str = "", user_id: int = 100, chat_id: int = 100, thread_id=None, query=None):
    msg = SimpleNamespace(
        text=text,
        message_thread_id=thread_id,
        chat=SimpleNamespace(send_action=AsyncMock()),
        reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())),
        reply_document=AsyncMock(),
    )
    return SimpleNamespace(
        message=msg,
        effective_message=msg,
        effective_user=SimpleNamespace(id=user_id, username="op", first_name="Op"),
        effective_chat=SimpleNamespace(id=chat_id),
        callback_query=query,
    )


@pytest.mark.asyncio
async def test_admin_ops_all_branches() -> None:
    bot = _make_bot()
    bot_unauth = _make_bot(is_auth=False)

    # parse_cron_add_args: 5-field vs single token
    assert admin_ops.parse_cron_add_args(["add", "job1", "*/5", "*", "*", "*", "*", "run", "it"]) == (
        "job1",
        "*/5 * * * *",
        "run it",
    )
    assert admin_ops.parse_cron_add_args(["add", "job2", "@hourly", "do", "x"]) == ("job2", "@hourly", "do x")

    # cmd_counterfactual
    await admin_ops.cmd_counterfactual(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_counterfactual(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_counterfactual(bot, _make_upd(), SimpleNamespace(args=["abc"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.simulate_counterfactual",
        new_callable=AsyncMock,
        side_effect=[
            {"status": "error", "message": "not found"},
            {
                "status": "ok",
                "symbol": "XAUUSD",
                "direction": "BUY",
                "entry_price": 2000.0,
                "original": {"pnl": 10.0, "stop_loss": 1990.0, "take_profit": 2020.0, "exit_reason": "TP"},
                "counterfactual": {
                    "new_stop_loss": 1980.0,
                    "survived_sl": True,
                    "outcome": "WIN",
                    "estimated_pnl": 20.0,
                    "pnl_diff": 10.0,
                },
                "notes": "ok",
            },
            RuntimeError("cf err"),
        ],
    ):
        await admin_ops.cmd_counterfactual(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
        await admin_ops.cmd_counterfactual(bot, _make_upd(), SimpleNamespace(args=["1", "10", "5"]))  # type: ignore[arg-type]
        await admin_ops.cmd_counterfactual(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]

    # cmd_chronicle
    await admin_ops.cmd_chronicle(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_chronicle(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_chronicle(bot, _make_upd(), SimpleNamespace(args=["Jan", "bad_yr"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.analysis.tools.handlers.trade_intel.handle_get_market_chronicle",
        new_callable=AsyncMock,
        side_effect=[
            {"chronicles": []},
            {
                "year": 2026,
                "chronicles": [
                    {"event_date": "2026-01-01", "category": "macro", "headline": "CPI", "narrative": "Hot"}
                ],
            },
        ],
    ):
        await admin_ops.cmd_chronicle(bot, _make_upd(), SimpleNamespace(args=["Jan", "2026"]))  # type: ignore[arg-type]
        await admin_ops.cmd_chronicle(bot, _make_upd(), SimpleNamespace(args=["Jan", "2026"]))  # type: ignore[arg-type]

    # cmd_export_chat & cmd_undo
    await admin_ops.cmd_export_chat(bot, SimpleNamespace(message=None, effective_user=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_export_chat(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.export_user_chat",
            new_callable=AsyncMock,
            side_effect=[[], [{"role": "user", "content": "hi"}]],
        ),
        patch(
            "monika.application.analysis.memory.sharegpt_exporter.ShareGptExporter.to_sharegpt_format",
            return_value=[{"conversations": []}],
        ),
    ):
        await admin_ops.cmd_export_chat(bot, _make_upd(), SimpleNamespace(args=["bad_limit"]))  # type: ignore[arg-type]
        await admin_ops.cmd_export_chat(bot, _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]

    await admin_ops.cmd_undo(bot, SimpleNamespace(message=None, effective_user=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_undo(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.undo_user_chat",
        new_callable=AsyncMock,
        side_effect=[0, 2],
    ):
        await admin_ops.cmd_undo(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_ops.cmd_undo(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_reset (topic cached + uncached temp ChatAgent)
    await admin_ops.cmd_reset(bot, SimpleNamespace(message=None, effective_user=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_reset(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot._chat_agents["topic_1"] = SimpleNamespace(reset=AsyncMock(return_value=3))
    await admin_ops.cmd_reset(bot, _make_upd(thread_id=9), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.interfaces.telegram.chat_agent.ChatAgent", return_value=SimpleNamespace(reset=AsyncMock(return_value=0))
    ):
        await admin_ops.cmd_reset(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_backup, cmd_playbooks, cmd_rollback, cmd_crystallized
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.create_db_backup",
        new_callable=AsyncMock,
        side_effect=[
            {"success": True, "backup_file": "b.db", "size_mb": 1.2, "timestamp": "now"},
            {"success": False, "error": "disk"},
        ],
    ):
        await admin_ops.cmd_backup(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_ops.cmd_backup(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await admin_ops.cmd_playbooks(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_playbooks(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_playbooks(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await admin_ops.cmd_rollback(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_rollback(bot, _make_upd(), SimpleNamespace(args=["pb1"]))  # type: ignore[arg-type]

    await admin_ops.cmd_crystallized(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_crystallized(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_ops.cmd_crystallized(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_cron: list (empty, unified engine + exception), remove (ok, not found), add (empty prompt, ok, fail), invalid, outer exception
    fake_job = SimpleNamespace(name="u1", schedule_expression="0 * * * *", prompt="p", description="d", enabled=True)
    with (
        patch(
            "monika.application.analysis.tools.domain.cron_tool.handle_manage_cron",
            new_callable=AsyncMock,
            side_effect=[
                {"jobs": []},
                {"jobs": [{"name": "c1", "cron_expression": "* * * * *", "instruction": "do", "enabled": False}]},
                {"success": True},
                {"success": False},
                {"success": True},
                {"success": False, "error": "bad expr"},
                RuntimeError("cron err"),
            ],
        ),
        patch(
            "monika.application.scheduler.unified_cron_engine.get_unified_cron_engine",
            side_effect=[RuntimeError("no engine"), SimpleNamespace(list_jobs=lambda: [fake_job])],
        ),
    ):
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["list"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["remove", "c1"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["remove", "c2"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["add", "j", "@daily", ""]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["add", "j", "@daily", "run"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["add", "j", "@daily", "run"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["unknown"]))  # type: ignore[arg-type]
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["list"]))  # type: ignore[arg-type]

    # Extra admin_ops branches: valid year + empty narrative, 1 arg, export no args, update.message=None for backup/rollback/cron (via __wrapped__), cron duplicate job name
    with patch(
        "monika.application.analysis.tools.handlers.trade_intel.handle_get_market_chronicle",
        new_callable=AsyncMock,
        return_value={
            "chronicles": [{"event_date": "2026-01-01", "category": "cpi", "headline": "H", "narrative": ""}],
            "year": 2026,
        },
    ):
        await admin_ops.cmd_chronicle(bot, _make_upd(), SimpleNamespace(args=["Jan", "2026"]))  # type: ignore[arg-type]
        await admin_ops.cmd_chronicle(bot, _make_upd(), SimpleNamespace(args=["Jan"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.export_user_chat",
        new_callable=AsyncMock,
        return_value=[],
    ):
        await admin_ops.cmd_export_chat(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    for fn_adm in (admin_ops.cmd_backup, admin_ops.cmd_rollback, admin_ops.cmd_cron):
        await fn_adm.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]
    dup_job = SimpleNamespace(name="c1", schedule_expression="* * * * *", prompt="p", description="d", enabled=True)
    with (
        patch(
            "monika.application.analysis.tools.domain.cron_tool.handle_manage_cron",
            new_callable=AsyncMock,
            return_value={
                "jobs": [{"name": "c1", "cron_expression": "* * * * *", "instruction": "do", "enabled": True}]
            },
        ),
        patch(
            "monika.application.scheduler.unified_cron_engine.get_unified_cron_engine",
            return_value=SimpleNamespace(list_jobs=lambda: [dup_job]),
        ),
    ):
        await admin_ops.cmd_cron(bot, _make_upd(), SimpleNamespace(args=["list"]))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_admin_plugins_and_strategies_all_branches() -> None:
    bot = _make_bot(
        settings={
            "trading": {
                "strategy_profile": "b",
                "decision_mode": "hybrid",
                "paper_trading": {"enabled": True},
                "edge_strategy": {"strategies": {"connors_rsi2_equity": {"enabled": True}}},
            }
        }
    )
    bot_unauth = _make_bot(is_auth=False)
    bot_nonadm = _make_bot(is_admin=False)

    # cmd_model
    reg_mock = SimpleNamespace(
        get_all_overrides=lambda: {"custom_role": {"primary": "m1"}},
        set_role_model=MagicMock(),
        clear_overrides=MagicMock(),
    )
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
            return_value=reg_mock,
        ),
        patch(
            "monika.core.config.settings.get_settings",
            return_value={"llm": {"task_roles": {"chat_telegram": {"primary": "g"}}}},
        ),
    ):
        await admin_plugins.cmd_model(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_plugins.cmd_model(
            bot, _make_upd(), SimpleNamespace(args=["set", "chat_telegram", "m2", "bad_slot"])
        )  # type: ignore[arg-type]
        await admin_plugins.cmd_model(bot, _make_upd(), SimpleNamespace(args=["reset", "chat_telegram"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_model(bot, _make_upd(), SimpleNamespace(args=["bad"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        side_effect=RuntimeError("m err"),
    ):
        await admin_plugins.cmd_model(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_skills
    await admin_plugins.cmd_skills(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_plugins.cmd_skills(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.skills.loader.list_skills",
        return_value=[f"c{i}" for i in range(10)] + [f"alpha_{i}" for i in range(10)],
    ):
        await admin_plugins.cmd_skills(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch("monika.application.skills.loader.list_skills", side_effect=RuntimeError("sk err")):
        await admin_plugins.cmd_skills(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_plugins & cmd_plugin_catalog
    await admin_plugins.cmd_plugins(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_plugins.cmd_plugins(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.plugins.engine.installer.list_all_plugins_status",
        side_effect=[[], [{"id": "p1"}], RuntimeError("p err")],
    ):
        await admin_plugins.cmd_plugins(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugins(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugins(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await admin_plugins.cmd_plugin_catalog(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_plugins.cmd_plugin_catalog(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.plugins.engine.installer.get_community_catalog",
        side_effect=[[{"name": "P", "package": "pkg", "description": "d"}], RuntimeError("cat err")],
    ):
        await admin_plugins.cmd_plugin_catalog(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugin_catalog(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_plugin_install, cmd_plugin_uninstall, cmd_plugin_toggle
    await admin_plugins.cmd_plugin_install(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.plugins.engine.installer.validate_package_spec",
            side_effect=[(False, "bad"), (True, "")],
        ),
        patch("monika.application.plugins.engine.installer.run_pip_install", return_value=(True, "ok")),
    ):
        await admin_plugins.cmd_plugin_install(bot, _make_upd(), SimpleNamespace(args=["badpkg"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugin_install(bot, _make_upd(), SimpleNamespace(args=["goodpkg"]))  # type: ignore[arg-type]

    await admin_plugins.cmd_plugin_uninstall(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.plugins.engine.installer.validate_package_spec",
            side_effect=[(False, "bad"), (True, "")],
        ),
        patch("monika.application.plugins.engine.installer.run_pip_uninstall", return_value=(False, "fail")),
    ):
        await admin_plugins.cmd_plugin_uninstall(bot, _make_upd(), SimpleNamespace(args=["bad"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugin_uninstall(bot, _make_upd(), SimpleNamespace(args=["good"]))  # type: ignore[arg-type]

    await admin_plugins.cmd_plugin_toggle(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.plugins.engine.installer.list_all_plugins_status",
            return_value=[
                {"id": "core", "can_toggle": False, "enabled": True, "category": "c"},
                {"id": "ext", "can_toggle": True, "enabled": False, "category": "e"},
            ],
        ),
        patch("monika.application.plugins.engine.installer.toggle_plugin_state", return_value=(True, "toggled")),
    ):
        await admin_plugins.cmd_plugin_toggle(bot, _make_upd(), SimpleNamespace(args=["core"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugin_toggle(bot, _make_upd(), SimpleNamespace(args=["ext"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_plugin_toggle(bot, _make_upd(), SimpleNamespace(args=["missing"]))  # type: ignore[arg-type]

    # cmd_memory
    await admin_plugins.cmd_memory(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_plugins.cmd_memory(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.search_memory_reflections",
        new_callable=AsyncMock,
        side_effect=[
            [],
            [
                SimpleNamespace(
                    outcome_pnl_usd=50.0, specific_lesson="good", reflection_text="r", symbol="XAUUSD", decision="buy"
                )
            ],
            RuntimeError("mem err"),
        ],
    ):
        await admin_plugins.cmd_memory(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_plugins.cmd_memory(bot, _make_upd(), SimpleNamespace(args=["XAUUSD"]))  # type: ignore[arg-type]
        await admin_plugins.cmd_memory(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # admin_strategies: cmd_strategies & cmd_profile
    await admin_strategies.cmd_strategies(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_strategies.cmd_strategies(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch("monika.application.analysis.strategies.load_all_strategies"),
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_playbook_attributions",
            new_callable=AsyncMock,
            side_effect=[
                [SimpleNamespace(win_rate=0.6, total_pnl=10.0, rule_text="r" * 100, symbol="XAUUSD", status="active")],
                [],
                RuntimeError("strat err"),
            ],
        ),
    ):
        await admin_strategies.cmd_strategies(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_strategies.cmd_strategies(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await admin_strategies.cmd_strategies(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await admin_strategies.cmd_profile(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot_nonadm, _make_upd(), SimpleNamespace(args=["a"]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["invalid_prof"]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["a", "invalid_dm"]))  # type: ignore[arg-type]
    await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["a", "quant_profile"]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.core.config.strategy_profiles.StrategyProfileService.apply_profile", return_value="settings.yaml"
        ),
        patch("monika.core.config.settings.load_settings", return_value={"trading": {"decision_mode": "hybrid"}}),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components"
        ),
    ):
        await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["b", "hybrid", "-y"]))  # type: ignore[arg-type]
        await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["a", "ai_only", "-y"]))  # type: ignore[arg-type]
    with patch(
        "monika.core.config.strategy_profiles.StrategyProfileService.apply_profile",
        side_effect=RuntimeError("apply err"),
    ):
        await admin_strategies.cmd_profile(bot, _make_upd(), SimpleNamespace(args=["a", "-y"]))  # type: ignore[arg-type]

    # Extra admin_plugins & admin_strategies branches:
    for fn_p in (
        admin_plugins.cmd_model,
        admin_plugins.cmd_plugin_install,
        admin_plugins.cmd_plugin_uninstall,
        admin_plugins.cmd_plugin_toggle,
    ):
        await fn_p.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        return_value=reg_mock,
    ):
        await admin_plugins.cmd_model(bot, _make_upd(), SimpleNamespace(args=["set", "chat_telegram", "m3"]))  # type: ignore[arg-type]
    with patch("monika.application.skills.loader.list_skills", return_value=["core1", "playbook_x"]):
        await admin_plugins.cmd_skills(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot_noset = SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=lambda _u: True, settings=None)
    with (
        patch(
            "monika.core.config.strategy_profiles.StrategyProfileService.apply_profile", return_value="settings.yaml"
        ),
        patch("monika.core.config.settings.load_settings", return_value={"trading": {"decision_mode": "hybrid"}}),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components"
        ),
    ):
        await admin_strategies.cmd_profile(bot_noset, _make_upd(), SimpleNamespace(args=["b", "-y"]))  # type: ignore[arg-type]
    assert reg_mock.set_role_model.call_count == 2
    assert reg_mock.clear_overrides.call_count == 1


@pytest.mark.asyncio
async def test_callbacks_dispatch_execution_plugins_models() -> None:
    exec_svc = SimpleNamespace(
        close_all_positions=AsyncMock(return_value={"closed": 1, "total": 1}),
        kill_switch=AsyncMock(return_value={"closed": 2, "total": 2}),
        close_position_by_ticket=AsyncMock(
            side_effect=[
                {"success": True, "profit": 10.0},
                {"success": False, "error": "err"},
                {"success": True},
                {"success": False, "error": "err"},
            ]
        ),
        close_positions_batch=AsyncMock(
            side_effect=[{"closed_tickets": [1]}, {"failed_tickets": [2], "errors": "e"}, {}]
        ),
        apply_immediate_breakeven=AsyncMock(
            side_effect=[{"status": "success"}, {"status": "fail", "message": "x"}, {"breakeven_count": 2}]
        ),
        execute_by_analysis_id=AsyncMock(
            side_effect=[
                SimpleNamespace(summary=lambda: "done"),
                RuntimeError("ex err"),
                SimpleNamespace(summary=lambda: "done"),
                RuntimeError("ex err"),
            ]
        ),
    )
    bot = _make_bot(
        execution_service=exec_svc,
        settings={"llm": {"task_roles": {"chat_telegram": {"primary": "m1"}}}, "model_catalog": {"m2": {}}},
    )
    bot._cmd_status = AsyncMock()
    bot_unauth = _make_bot(is_auth=False)
    bot_nonadm = _make_bot(is_admin=False)

    def _q(data: str, msg=None):
        return SimpleNamespace(data=data, message=msg, answer=AsyncMock(), edit_message_text=AsyncMock())

    # No query, unauthorized, cancel
    await callback_dispatch.handle_callback_query(bot, SimpleNamespace(callback_query=None), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot_unauth, _make_upd(query=_q("cancel")), MagicMock())  # type: ignore[arg-type]
    q_ccl = _q("cancel")
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=q_ccl), MagicMock())  # type: ignore[arg-type]
    q_ccl.edit_message_text.assert_awaited()

    # cmd:*
    real_msg = MagicMock(spec=Message)
    upd_cmd = SimpleNamespace(
        message=None, effective_user=SimpleNamespace(id=100), callback_query=_q("cmd:status", msg=real_msg)
    )
    await callback_dispatch.handle_callback_query(bot, upd_cmd, MagicMock())  # type: ignore[arg-type]
    bot._cmd_status.assert_awaited_once()
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("cmd:nope")), MagicMock())  # type: ignore[arg-type]

    # closeall:confirm:*
    n_ca = store_nonce(bot, user_id=100, payload={"action": "closeall"})
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("closeall:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q(f"closeall:confirm:{n_ca}")), MagicMock())  # type: ignore[arg-type]
    bot_ks = _make_bot(execution_service=SimpleNamespace(kill_switch=AsyncMock(return_value={"closed": 1, "total": 1})))
    n_ks = store_nonce(bot_ks, user_id=100, payload={})
    await callback_dispatch.handle_callback_query(bot_ks, _make_upd(query=_q(f"closeall:confirm:{n_ks}")), MagicMock())  # type: ignore[arg-type]
    bot_no_es = _make_bot(execution_service=SimpleNamespace())
    n_ne = store_nonce(bot_no_es, user_id=100, payload={})
    await callback_dispatch.handle_callback_query(
        bot_no_es, _make_upd(query=_q(f"closeall:confirm:{n_ne}")), MagicMock()
    )  # type: ignore[arg-type]
    bot_none_es = _make_bot(execution_service=None)
    n_n0 = store_nonce(bot_none_es, user_id=100, payload={})
    await callback_dispatch.handle_callback_query(
        bot_none_es, _make_upd(query=_q(f"closeall:confirm:{n_n0}")), MagicMock()
    )  # type: ignore[arg-type]

    # unsuspend_all:confirm:*
    await callback_dispatch.handle_callback_query(
        bot_nonadm, _make_upd(query=_q("unsuspend_all:confirm:x")), MagicMock()
    )  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("unsuspend_all:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    n_ua1 = store_nonce(bot, user_id=100, payload={})
    n_ua2 = store_nonce(bot, user_id=100, payload={})
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.unsuspend_all",
        new_callable=AsyncMock,
        side_effect=[["EURUSD"], []],
    ):
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"unsuspend_all:confirm:{n_ua1}")), MagicMock()
        )  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"unsuspend_all:confirm:{n_ua2}")), MagicMock()
        )  # type: ignore[arg-type]

    # profile:confirm:*
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("profile:confirm:x")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("profile:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    for dm in ("quant_profile", "hybrid", "ai_only"):
        n_p = store_nonce(bot, user_id=100, payload={"profile_id": "a", "decision_mode": dm})
        with (
            patch("monika.core.config.strategy_profiles.StrategyProfileService.apply_profile", return_value="s.yaml"),
            patch("monika.core.config.settings.load_settings", return_value={"trading": {"decision_mode": dm}}),
            patch(
                "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
                return_value=True,
            ),
            patch(
                "monika.application.services.telegram_command_service.TelegramCommandService.record_system_activity",
                new_callable=AsyncMock,
            ),
        ):
            await callback_dispatch.handle_callback_query(
                bot, _make_upd(query=_q(f"profile:confirm:{n_p}")), MagicMock()
            )  # type: ignore[arg-type]

    # override:confirm:*
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("override:confirm:x")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("override:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    n_ov1 = store_nonce(bot, user_id=100, payload={"updated_fields": {"risk": 1}, "param": "risk"})
    n_ov2 = store_nonce(bot, user_id=100, payload={"updated_fields": {}, "param": "reset"})
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.apply_risk_override",
        new_callable=AsyncMock,
        side_effect=[RuntimeError("bad"), None],
    ):
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"override:confirm:{n_ov1}")), MagicMock()
        )  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"override:confirm:{n_ov2}")), MagicMock()
        )  # type: ignore[arg-type]

    # fallback:*
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("fallback:once:f1")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("fallback:once:missing")), MagicMock())  # type: ignore[arg-type]
    ev_set = asyncio.Event()
    ev_set.set()
    bot._fallback_events["f_set"] = ev_set
    bot._fallback_results["f_set"] = {}
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("fallback:once:f_set")), MagicMock())  # type: ignore[arg-type]
    for fb_act in ("once", "always", "reject"):
        bot._fallback_events["f1"] = asyncio.Event()
        bot._fallback_results["f1"] = {}
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q(f"fallback:{fb_act}:f1")), MagicMock())  # type: ignore[arg-type]

    # pause:confirm & killswitch:confirm
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("pause:confirm:x")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("pause:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    n_ps = store_nonce(bot, user_id=100, payload={"reason": "r", "duration_hours": 1.0, "duration_desc": "1 jam"})
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.pause_trading",
        new_callable=AsyncMock,
    ):
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q(f"pause:confirm:{n_ps}")), MagicMock())  # type: ignore[arg-type]

    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("killswitch:confirm:bad")), MagicMock())  # type: ignore[arg-type]
    n_ks1 = store_nonce(bot, user_id=100, payload={})
    n_ks2 = store_nonce(bot, user_id=100, payload={})
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.trigger_emergency_kill_callback",
        new_callable=AsyncMock,
        side_effect=[{"closed": 1, "total": 1}, None],
    ):
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"killswitch:confirm:{n_ks1}")), MagicMock()
        )  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(
            bot, _make_upd(query=_q(f"killswitch:confirm:{n_ks2}")), MagicMock()
        )  # type: ignore[arg-type]

    # Unknown callback
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("unknown_cb")), MagicMock())  # type: ignore[arg-type]

    # plg:* callbacks
    with (
        patch(
            "monika.application.plugins.engine.installer.list_all_plugins_status",
            return_value=[
                {"id": "c", "can_toggle": False, "enabled": True, "category": "core"},
                {"id": "e", "can_toggle": True, "enabled": False, "category": "ext"},
            ],
        ),
        patch(
            "monika.application.plugins.engine.installer.get_community_catalog",
            return_value=[{"name": "P", "package": "pkg", "description": "d"}],
        ),
        patch("monika.application.plugins.engine.installer.toggle_plugin_state"),
        patch(
            "monika.application.plugins.engine.installer.validate_package_spec",
            side_effect=[(False, "bad"), (True, ""), (True, "")],
        ),
        patch(
            "monika.application.plugins.engine.installer.run_pip_install", side_effect=[(True, "ok"), (False, "err")]
        ),
    ):
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:ref")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:cat")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("plg:t:e")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:t:c")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:t:e")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:t:none")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("plg:inst:0")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:inst:bad")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:inst:0")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("plg:inst:0")), MagicMock())  # type: ignore[arg-type]

    # mdl:* callbacks
    reg_m = SimpleNamespace(
        get_all_overrides=lambda: {"extra_role": {}},
        get_role_model=lambda r, slot="primary": "ov_m",
        set_role_model=MagicMock(),
        clear_overrides=MagicMock(),
    )
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        return_value=reg_m,
    ):
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("mdl:menu")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("mdl:r:chat_telegram")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("mdl:s:chat_telegram:m1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("mdl:reset_all")), MagicMock())  # type: ignore[arg-type]

    # Position, Approval, and Trade Action callbacks (callback_execution)
    for cb in ("close:0", "close:1:-1", "close:1:0.1", "close:1", "be:5", "be:6", "bulk_be"):
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q(cb)), MagicMock())  # type: ignore[arg-type]
        with patch("monika.application.bootstrap.resolve_shared_execution_service", return_value=exec_svc):
            await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q(cb)), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot_none_es, _make_upd(query=_q("close:1")), MagicMock())  # type: ignore[arg-type]

    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub:
        m_hub.return_value.approve = AsyncMock(side_effect=[(True, "ok"), (False, "fail")])
        m_hub.return_value.reject = AsyncMock()
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("appr_yes:t1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("appr_yes:t1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("appr_yes:t2")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("appr_no:t1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("appr_no:t1")), MagicMock())  # type: ignore[arg-type]

    # Voice proposal execution branches directly + via confirm:
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="close", details={"ticket": 1, "lots": 0.1})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="close", details={"ticket": 2})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="close", details={})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="close", details={})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="close", details={})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="bogus", details={"lots": 0.1})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="buy", details={"lots": 0})
    )
    await callback_execution._execute_voice_proposal(
        bot, _q("x"), 1, SimpleNamespace(symbol="XAUUSD", action_type="buy", details={"lots": 0.1, "stop_loss": "bad"})
    )
    await callback_execution._execute_voice_proposal(
        bot,
        _q("x"),
        1,
        SimpleNamespace(
            symbol="XAUUSD", action_type="buy", details={"lots": 0.1, "stop_loss": 1900, "take_profit": -1}
        ),
    )
    await callback_execution._execute_voice_proposal(
        bot,
        _q("x"),
        1,
        SimpleNamespace(
            symbol="XAUUSD", action_type="buy", details={"lots": 0.1, "stop_loss": 1900, "take_profit": 1800}
        ),
    )
    await callback_execution._execute_voice_proposal(
        bot,
        _q("x"),
        1,
        SimpleNamespace(
            symbol="XAUUSD", action_type="sell", details={"lots": 0.1, "stop_loss": 1900, "take_profit": 2000}
        ),
    )

    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.execute_voice_approved_analysis",
        new_callable=AsyncMock,
        side_effect=[
            SimpleNamespace(
                executed=True, decision="buy", executed_lots=0.1, symbol="XAUUSD", executed_price=2000, mt5_ticket=9
            ),
            SimpleNamespace(executed=False, risk_rejection_reasons=["DD"], mt5_error=None),
        ],
    ):
        await callback_execution._execute_voice_proposal(
            bot,
            _q("x"),
            1,
            SimpleNamespace(
                symbol="XAUUSD", action_type="buy", details={"lots": 0.1, "stop_loss": 1900, "take_profit": 2100}
            ),
        )
        await callback_execution._execute_voice_proposal(
            bot,
            _q("x"),
            1,
            SimpleNamespace(
                symbol="XAUUSD", action_type="sell", details={"lots": 0.1, "stop_loss": 2100, "take_profit": 1900}
            ),
        )

    # confirm:, allow_session:, reject: via handle_trade_action_callback
    fake_req_vp_err = SimpleNamespace(
        request_type="trade_proposal",
        symbol="XAUUSD",
        action_type="buy",
        details={"lots": 0.1, "stop_loss": 1900, "take_profit": 2100},
    )
    fake_req = SimpleNamespace(request_type="trade_proposal", symbol="XAUUSD", action_type="buy", details={"lots": 0.1})
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub:
        m_hub.return_value.get_request.side_effect = [
            fake_req_vp_err,
            fake_req,
            None,
            None,
            None,
            None,
            None,
            fake_req,
            None,
            None,
            None,
        ]
        m_hub.return_value.approve = AsyncMock(side_effect=[(True, "ok"), (False, "no")])
        m_hub.return_value.reject = AsyncMock()
        with patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.execute_voice_approved_analysis",
            new_callable=AsyncMock,
            side_effect=RuntimeError("vp err"),
        ):
            await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:v1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:v2")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:123")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:124")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:str_miss")), MagicMock())  # type: ignore[arg-type]
        bot._resolve_action_agent = AsyncMock(
            return_value=SimpleNamespace(
                confirm_action=AsyncMock(return_value=(True, "ok")),
                approve_for_session=AsyncMock(return_value=(True, "sess")),
                reject_action=AsyncMock(return_value="rej"),
            )
        )
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("confirm:a1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("allow_session:a1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("reject:h1")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("reject:a1")), MagicMock())  # type: ignore[arg-type]
        bot._resolve_action_agent = AsyncMock(return_value=None)
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("allow_session:125")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("allow_session:126")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("allow_session:miss")), MagicMock())  # type: ignore[arg-type]
        with patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.reject_trade_proposal",
            new_callable=AsyncMock,
        ):
            await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("reject:127")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("reject:miss")), MagicMock())  # type: ignore[arg-type]

    # Remaining callback_dispatch, callback_execution, callback_plugins_models branches:
    # - cmd:* with query.message NOT a Message (49->51)
    await callback_dispatch.handle_callback_query(
        bot,
        SimpleNamespace(
            message=None, effective_user=SimpleNamespace(id=100), callback_query=_q("cmd:status", msg="not_msg")
        ),
        MagicMock(),
    )  # type: ignore[arg-type]
    # - closeall:confirm non-admin, killswitch:confirm non-admin
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("closeall:confirm:n")), MagicMock())  # type: ignore[arg-type]
    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("killswitch:confirm:n")), MagicMock())  # type: ignore[arg-type]
    # - profile:confirm unknown decision_mode + bot without settings dict
    n_p_unk = store_nonce(
        bot_noset := SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=lambda _u: True),
        user_id=100,
        payload={"profile_id": "a", "decision_mode": "unknown"},
    )
    with (
        patch("monika.core.config.strategy_profiles.StrategyProfileService.apply_profile", return_value="s.yaml"),
        patch("monika.core.config.settings.load_settings", return_value={"trading": {"decision_mode": "ai_only"}}),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
            return_value=True,
        ),
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.record_system_activity",
            new_callable=AsyncMock,
        ),
    ):
        await callback_dispatch.handle_callback_query(
            bot_noset, _make_upd(query=_q(f"profile:confirm:{n_p_unk}")), MagicMock()
        )  # type: ignore[arg-type]
    # - fallback unknown action (198->202)
    bot._fallback_events["f_unk"] = asyncio.Event()
    bot._fallback_results["f_unk"] = {}
    await callback_dispatch.handle_callback_query(bot, _make_upd(query=_q("fallback:bogus:f_unk")), MagicMock())  # type: ignore[arg-type]

    # - callback_execution: _execute_voice_proposal take_profit=None (168->180) + non-admin confirm:/allow_session:/reject:
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.execute_voice_approved_analysis",
        new_callable=AsyncMock,
        return_value=SimpleNamespace(
            executed=True, decision="buy", executed_lots=0.1, symbol="XAUUSD", executed_price=2000, mt5_ticket=11
        ),
    ):
        await callback_execution._execute_voice_proposal(
            bot,
            _q("x"),
            1,
            SimpleNamespace(symbol="XAUUSD", action_type="buy", details={"lots": 0.1, "stop_loss": 1900}),
        )
    for cb_adm in ("confirm:1", "allow_session:1", "reject:1"):
        await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q(cb_adm)), MagicMock())  # type: ignore[arg-type]

    # - callback_plugins_models: edit_message_text raising in plg:ref / plg:cat / plg:t:, direct unmatched calls, non-admin mdl, >10 roles, >12 models / too long model name
    q_err_edit = _q("plg:ref")
    q_err_edit.edit_message_text = AsyncMock(side_effect=RuntimeError("msg unchanged"))
    with (
        patch(
            "monika.application.plugins.engine.installer.list_all_plugins_status",
            return_value=[{"id": "e", "can_toggle": True, "enabled": False, "category": "ext"}],
        ),
        patch("monika.application.plugins.engine.installer.get_community_catalog", return_value=[]),
        patch("monika.application.plugins.engine.installer.toggle_plugin_state"),
    ):
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=q_err_edit), MagicMock())  # type: ignore[arg-type]
        q_err_edit.data = "plg:cat"
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=q_err_edit), MagicMock())  # type: ignore[arg-type]
        q_err_edit.data = "plg:t:e"
        await callback_dispatch.handle_callback_query(bot, _make_upd(query=q_err_edit), MagicMock())  # type: ignore[arg-type]
    await callback_plugins_models.handle_plugin_callback(bot, _make_upd(), _q("plg:other"), "plg:other")  # type: ignore[arg-type]

    await callback_dispatch.handle_callback_query(bot_nonadm, _make_upd(query=_q("mdl:menu")), MagicMock())  # type: ignore[arg-type]
    bot_many_roles = _make_bot(
        settings={
            "llm": {"task_roles": {f"role_{i}": {"primary": ""} for i in range(15)}},
            "model_catalog": "not_dict",
        }
    )
    bot_many_roles._router = SimpleNamespace(is_admin=lambda _u: True)
    reg_empty_ovr = SimpleNamespace(
        get_all_overrides=lambda: {"extra1": {}, "chat_telegram": {}}, get_role_model=lambda r, slot="primary": None
    )
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        return_value=reg_empty_ovr,
    ):
        await callback_dispatch.handle_callback_query(bot_many_roles, _make_upd(query=_q("mdl:menu")), MagicMock())  # type: ignore[arg-type]
        await callback_dispatch.handle_callback_query(bot_many_roles, _make_upd(query=_q("mdl:r:role_0")), MagicMock())  # type: ignore[arg-type]
        bot_many_models = _make_bot(
            settings={
                "llm": {
                    "task_roles": {
                        "chat_telegram": {"primary": "", "fallback_1": "x" * 70, "fallback_2": "m1", "fallback_3": "m1"}
                    }
                },
                "model_catalog": {f"cat_m_{i}": {} for i in range(15)},
            }
        )
        await callback_dispatch.handle_callback_query(
            bot_many_models, _make_upd(query=_q("mdl:r:chat_telegram")), MagicMock()
        )  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_runtime_model_registry",
        return_value=reg_empty_ovr,
    ):
        await callback_plugins_models.handle_model_callback(bot, _make_upd(), _q("mdl:other"), "mdl:other")  # type: ignore[arg-type]
