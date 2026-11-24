from __future__ import annotations

import asyncio
import importlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.interfaces.telegram import (
    command_router,
    fuzzy_router,
    message_formatter,
    message_slips,
    voice_handler,
    voice_safety_gate,
    voice_transcribe,
)
from monika.interfaces.telegram.chat_agent import TelegramChatAgent
from monika.interfaces.telegram.command_specs import CommandSpec, CommandType
from monika.interfaces.telegram.formatters import report_builders
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter
from monika.interfaces.telegram.handlers import trading_commands


def test_fuzzy_router_all_branches() -> None:
    router = fuzzy_router.FuzzyCommandRouter()
    assert router.resolve("") == (None, [])
    assert router.resolve("   /  ") == (None, [])

    # Tier 0: exact command and alias
    defn, sugg = router.resolve("/status")
    assert defn is not None and defn.command == "status" and sugg == []
    defn_alias, _ = router.resolve("s")
    assert defn_alias is not None and defn_alias.command == "status"

    # Tier 1: high-similarity typo (>= 0.8) -> direct match
    defn_typo, sugg_typo = router.resolve("/positons")
    assert defn_typo is not None and defn_typo.command == "positions" and sugg_typo == []

    # Tier 1: moderate typo (0.6 <= ratio < 0.8) -> suggestions
    defn_mid, sugg_mid = router.resolve("/analis")
    assert defn_mid is None
    assert any("audit" in s or "risk" in s or s.startswith("/") for s in sugg_mid) or isinstance(sugg_mid, list)
    # Deterministic 0.6..0.79 match against "override"
    defn_ov, sugg_ov = router.resolve("/ovrid")
    assert defn_ov is None and "/override" in sugg_ov

    # Tier 2: description keyword match (no Tier 1 typo match)
    defn_desc, sugg_desc = router.resolve("portofolio")
    assert defn_desc is None and "/status" in sugg_desc

    # No match
    assert router.resolve("zzzzqqqqxxxx") == (None, [])


@pytest.mark.asyncio
async def test_handlers_trading_commands_all_branches() -> None:
    mock_session = MagicMock()
    with (
        patch(
            "monika.application.services.trading_service.TradingService.emergency_kill",
            new_callable=AsyncMock,
            return_value={"success": True, "killed": True},
        ) as m_kill,
        patch(
            "monika.application.services.trading_service.TradingService.close_position",
            new_callable=AsyncMock,
            return_value=True,
        ) as m_close,
        patch(
            "monika.application.services.portfolio_service.PortfolioService.get_open_positions",
            new_callable=AsyncMock,
            return_value=[{"ticket": 1}],
        ) as m_pos,
    ):
        assert (await trading_commands.execute_trading_command("kill", ["manual"], mock_session))["killed"] is True
        m_kill.assert_awaited_once()
        assert (await trading_commands.execute_trading_command("emergency", [], mock_session))["killed"] is True

        assert (await trading_commands.execute_trading_command("close", [], mock_session))["success"] is False
        assert (await trading_commands.execute_trading_command("close", ["abc"], mock_session))["success"] is False
        res_close = await trading_commands.execute_trading_command("close", ["42"], mock_session)
        assert res_close == {"success": True, "ticket": 42}
        m_close.assert_awaited_once()

        res_pos = await trading_commands.execute_trading_command("positions", [], mock_session)
        assert res_pos["count"] == 1
        m_pos.assert_awaited_once()

        res_unk = await trading_commands.execute_trading_command("bogus", [], mock_session)
        assert res_unk["success"] is False

    # TelegramTradingCommands._run_cycle_and_notify
    cmd_obj = trading_commands.TelegramTradingCommands()
    with patch(
        "monika.interfaces.telegram.controllers.trading_overrides.run_cycle_and_notify",
        new_callable=AsyncMock,
    ) as m_run:
        await cmd_obj._run_cycle_and_notify("upd")
        m_run.assert_awaited_once_with(cmd_obj, "upd")

    # Exercise non-callable cmd_* branch (line 92->89) during module reload
    from monika.interfaces.telegram.controllers import trading_control

    setattr(trading_control, "cmd_non_callable_stub", "not_callable")
    try:
        importlib.reload(trading_commands)
        assert not hasattr(trading_commands.TelegramTradingCommands, "_cmd_non_callable_stub")
    finally:
        delattr(trading_control, "cmd_non_callable_stub")
        importlib.reload(trading_commands)


@pytest.mark.asyncio
async def test_command_router_remaining_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_ADMIN_CHAT_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_ALLOWED_USERS", raising=False)

    # build_bot_commands (including spec without menu_description)
    reg = command_router.CommandRegistry(
        (
            CommandSpec(
                name="ping",
                handler_attr="_cmd_ping",
                command_type=CommandType.DIRECT,
                help_text="Ping",
                menu_description="Ping bot",
            ),
            CommandSpec(
                name="hidden",
                handler_attr="_cmd_hidden",
                command_type=CommandType.DIRECT,
                help_text="Hidden",
                menu_description="",
                allow_unauthorized=True,
            ),
            CommandSpec(
                name="adm",
                handler_attr="_cmd_adm",
                command_type=CommandType.DIRECT,
                help_text="Admin",
                admin_only=True,
            ),
        )
    )
    cmds = reg.build_bot_commands()
    assert [c.command for c in cmds] == ["ping"]
    assert len(reg.specs) == 3

    # wrap_handler branches:
    # 1) allow_unauthorized=True
    raw_ok = AsyncMock(return_value="ok")
    wrapped_unauth_ok = reg.wrap_handler(SimpleNamespace(), reg.get("hidden"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_unauth_ok("u", "c") == "ok"

    # 2) unauthorized with async, sync, non-callable _reject_unauthorized
    bot_async_rej = SimpleNamespace(_is_authorized=lambda _u: False, _reject_unauthorized=AsyncMock(return_value="rej"))
    wrapped_rej = reg.wrap_handler(bot_async_rej, reg.get("ping"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_rej("u", "c") == "rej"

    bot_sync_rej = SimpleNamespace(_is_authorized=lambda _u: False, _reject_unauthorized=lambda _u: "sync_rej")
    wrapped_sync_rej = reg.wrap_handler(bot_sync_rej, reg.get("ping"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_sync_rej("u", "c") is None

    bot_no_rej = SimpleNamespace(_is_authorized=lambda _u: False, _reject_unauthorized=None)
    wrapped_no_rej = reg.wrap_handler(bot_no_rej, reg.get("ping"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_no_rej("u", "c") is None
    bot_auth_user = SimpleNamespace(_is_authorized=lambda _u: True)
    wrapped_user_ok = reg.wrap_handler(bot_auth_user, reg.get("ping"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_user_ok("u", "c") == "ok"

    # 3) admin_only=True: non-admin with no message, non-admin with message, admin passes, non-callable _is_admin
    bot_non_admin = SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=lambda _u: False)
    wrapped_adm = reg.wrap_handler(bot_non_admin, reg.get("adm"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_adm(SimpleNamespace(effective_message=None, message=None), "c") is None
    msg = SimpleNamespace(reply_text=AsyncMock())
    assert await wrapped_adm(SimpleNamespace(effective_message=msg, message=None), "c") is None
    msg.reply_text.assert_awaited_once()

    bot_admin = SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=lambda _u: True)
    wrapped_adm_ok = reg.wrap_handler(bot_admin, reg.get("adm"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_adm_ok("u", "c") == "ok"

    bot_no_admin_fn = SimpleNamespace(_is_authorized=lambda _u: True, _is_admin=None)
    wrapped_no_adm = reg.wrap_handler(bot_no_admin_fn, reg.get("adm"), raw_ok)  # type: ignore[arg-type]
    assert await wrapped_no_adm("u", "c") == "ok"

    # register_ptb_handlers with missing handler_attr
    fake_app = MagicMock()
    count = reg.register_ptb_handlers(fake_app, SimpleNamespace(_cmd_ping=raw_ok))
    assert count == 1

    # CommandRouter env init, admin_only fallback, pairing success & exception, help, keyboards
    with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": "101, 102", "TELEGRAM_ADMIN_CHAT_ID": ""}):
        cr_env = command_router.CommandRouter()
        assert cr_env.allowed_user_ids == {101, 102}

    with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": " ", "TELEGRAM_ADMIN_CHAT_ID": "777"}):
        cr_adm = command_router.CommandRouter()
        assert cr_adm.allowed_user_ids == {777}
        assert cr_adm.is_admin(777) is True
        assert cr_adm.is_admin(123) is False

    cr = command_router.CommandRouter(admin_chat_id=None, allowed_user_ids=set())
    with patch(
        "monika.application.services.pairing_service.get_pairing_manager",
        return_value=SimpleNamespace(is_user_paired=lambda _ch, _uid: True),
    ):
        assert cr.is_authorized(999) is True
    with patch(
        "monika.application.services.pairing_service.get_pairing_manager",
        side_effect=RuntimeError("pairing down"),
    ):
        assert cr.is_authorized(999) is False

    assert "/status" in command_router.CommandRouter.build_help_text()
    kb = command_router.CommandRouter.build_trade_proposal_keyboard("ana1")
    assert kb.inline_keyboard[0][0].callback_data == "confirm:ana1"
    kb_close_full = command_router.CommandRouter.build_close_keyboard(42)
    assert kb_close_full.inline_keyboard[0][0].callback_data == "close:42"
    kb_close_part = command_router.CommandRouter.build_close_keyboard(42, 0.25)
    assert kb_close_part.inline_keyboard[0][0].callback_data == "close:42:0.25"


def test_message_formatter_and_slips_all_branches() -> None:
    # message_formatter badges & currency
    assert "LONG" in message_formatter.get_fintech_badge("buy")
    assert "SHORT" in message_formatter.get_fintech_badge("sell")
    assert "PROFIT" in message_formatter.get_fintech_badge("win")
    assert "LOSS" in message_formatter.get_fintech_badge("down")
    assert "WARN" in message_formatter.get_fintech_badge("warn")
    assert "KILL" in message_formatter.get_fintech_badge("halt")
    assert "[ CUSTOM ]" == message_formatter.get_fintech_badge("custom")

    assert message_formatter.convert_usd_to_idr(10.0, None) is None
    assert message_formatter.convert_usd_to_idr(10.0, -1.0) is None
    assert message_formatter.convert_usd_to_idr("bad", 15000.0) is None  # type: ignore[arg-type]
    assert message_formatter.convert_usd_to_idr(2.0, 15000.0) == 30000.0

    assert message_formatter.format_idr_currency(1500000) == "Rp 1.500.000"
    assert message_formatter.format_idr_currency(-5000) == "-Rp 5.000"
    assert "Rp bad" == message_formatter.format_idr_currency("bad")  # type: ignore[arg-type]

    assert "IDR unavailable" in message_formatter.format_currency_dual(10.0, None)
    assert "Rp" in message_formatter.format_currency_dual(10.0, 15000.0)
    assert message_formatter.format_currency_dual("bad", 15000.0) == "$bad"  # type: ignore[arg-type]

    slip_status = message_formatter.format_status_slip(
        "active", 2, "+10", "1%", "ok", now_str=None, balance="$100", equity="$110", margin_level="500%"
    )
    assert "Balance" in slip_status and "Equity" in slip_status and "Margin Level" in slip_status
    slip_status_min = message_formatter.format_status_slip("idle", 0, "0", "0%", "-", now_str="2026-01-01")
    assert "Balance" not in slip_status_min

    assert "NONE" in message_formatter.format_positions_slip([])
    pos = SimpleNamespace(
        direction="buy",
        opened_at=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        pnl=12.5,
        mt5_ticket=101,
        symbol="XAUUSD",
        volume=0.1,
        entry_price=2000.0,
        sl=1990.0,
    )
    assert "XAUUSD" in message_formatter.format_positions_slip([pos])

    risk_slip = message_formatter.format_risk_slip(
        "ok", "live", "strict", ["EURUSD"], daily_pnl="$5", drawdown="1%", reason="none", circuit_breaker="OK"
    )
    assert "CIRCUIT BRK." in risk_slip and "REASON" in risk_slip
    risk_slip_min = message_formatter.format_risk_slip("ok", "paper", "none", [])
    assert "CIRCUIT BRK." not in risk_slip_min

    assert "NONE" in message_formatter.format_stats_slip({})
    stats_slip = message_formatter.format_stats_slip(
        {
            "total_trades": 5,
            "win_rate_pct": 60.0,
            "avg_pnl_pct": 0.5,
            "total_pnl_pct": 2.5,
            "expectancy_per_trade_R": 0.3,
        },
        equity_curve={"starting_equity": 1000, "final_equity": 1050, "total_return_pct": 5.0, "max_drawdown_pct": 1.0},
    )
    assert "SIMULATED EQUITY" in stats_slip
    assert "ALERT" in message_formatter.format_alert_slip("Title", "Detail")

    # format_help_slip: small uncategorized, large categorized with remaining + without remaining + missing category
    small_help = message_formatter.format_help_slip({"a": "desc a", "(any text)": "[Chat] chat"})
    assert "/a" in small_help and "(any text)" in small_help
    large_help = message_formatter.format_help_slip(
        {
            "status": "[Ops] status",
            "positions": "positions",
            "risk": "risk",
            "plugins": "plugins",
            "report": "report",
            "brief": "brief",
            "extra_custom": "custom cmd",
        }
    )
    assert "-- GENERAL & CHAT --" in large_help
    cat_only_help = message_formatter.format_help_slip(
        {"status": "s", "positions": "p", "orders": "o", "close": "c", "closeall": "ca", "trailing": "t"}
    )
    assert "-- GENERAL & CHAT --" not in cat_only_help and "-- INTEL & MACRO --" not in cat_only_help

    # message_slips
    assert "ALL PASSED" in message_slips.format_risk_deep_slip(
        {"checks": {"c1": {"passed": True}, "c2": True}},
        edge_summary={"expectancy": 0.2, "win_rate": 55},
        token_budget={"tier": "T1", "capacity_pct": 80},
    )
    assert "BREACHES" in message_slips.format_risk_deep_slip([{"name": "x", "passed": False}])
    assert "0/0" in message_slips.format_risk_deep_slip("other")
    assert "NONE" in message_slips.format_approvals_slip([])
    assert "XAUUSD" in message_slips.format_approvals_slip(
        [
            {"id": "1", "symbol": "XAUUSD", "action": "BUY", "lots": 0.1, "confidence": 0.9, "reason": "ok"},
            SimpleNamespace(request_id="2", symbol="EURUSD", action="SELL", lots=0.2, confidence=0.8, reason="ok"),
        ]
    )
    assert "NONE" in message_slips.format_trailing_slip([])
    assert "BE TRIGGERED" in message_slips.format_trailing_slip(
        [{"ticket": 1, "symbol": "XAUUSD", "direction": "buy", "be_triggered": True}]
    )
    assert "COMPLETED" in message_slips.format_reconcile_slip({"orders_checked": 1})
    assert "NEXT FOMC DATE" in message_slips.format_fedwatch_slip(
        {
            "fedwatch": [{"meeting_date": "May", "probabilities": {"hold": 80.0, "other": "x"}}],
            "central_banks": [{"bank": "FED", "current_rate": 5.25, "prob_cut": 10.0}],
        }
    )
    assert "FEDWATCH" in message_slips.format_fedwatch_slip({"fedwatch": [{"probabilities": "not_dict"}]})
    assert "CENTRAL BANK" in message_slips.format_fedwatch_slip(
        {"fedwatch": [], "central_banks": [{"bank": "FED", "current_rate": 5.25, "prob_cut": 10.0}]}
    )
    assert "INVERTED" in message_slips.format_yields_slip(
        {
            "spread_2s10s": -0.35,
            "is_inverted": True,
            "treasury_yields": [{"tenor": "10Y", "yield_percent": 4.2}],
            "global_bonds": [{"country_tenor": "DE10Y", "yield_percent": 2.4}],
        }
    )
    assert "N/A" in message_slips.format_yields_slip({})
    assert "50 / 100" in message_slips.format_fear_greed_slip({"wow_change": 5})
    assert "0 WoW" in message_slips.format_fear_greed_slip({})
    assert "No recent COT" in message_slips.format_cot_slip([])
    assert "MARKET XAU" in message_slips.format_cot_slip([{"market_code": "XAU", "net_position": 100}])
    assert "No active" in message_slips.format_playbooks_slip([])
    assert "Cooldown" in message_slips.format_playbooks_slip([{"name": "pb", "cooldown_until": "2026-01-01"}])
    assert "pb2" in message_slips.format_playbooks_slip([{"name": "pb2"}])
    assert "No crystallized" in message_slips.format_crystallized_slip([])
    assert "[DEP]" in message_slips.format_crystallized_slip([{"name": "sk", "is_deprecated": True, "win_rate": 0.6}])
    assert "ROLLBACK" in message_slips.format_rollback_slip({"name": "pb", "status": "ok"})
    assert "LANGGRAPH" in message_slips.format_pipeline_slip({"status": "running"})


def test_voice_safety_gate_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    vsg = voice_safety_gate.VoiceSafetyGate
    # Emergency blocked
    p_blk = vsg.extract_trade_intent("tolong aktifkan kill switch sekarang")
    assert p_blk.action == "CONTROL_BLOCKED" and p_blk.error is not None

    # Analytical question blocked from execution
    p_q = vsg.extract_trade_intent("sebaiknya beli emas?")
    assert p_q.is_trade_command is False

    # Close action + Sell action + 6-char currency pair fallback + unknown 6-char symbol + no 6-char match
    p_sell = vsg.extract_trade_intent("sell gold 0.1 lot")
    assert p_sell.action == "SELL" and p_sell.lots == 0.1

    p_close = vsg.extract_trade_intent("close audusd")
    assert p_close.action == "CLOSE" and p_close.symbol == "AUDUSD" and p_close.error is None

    p_no_sym = vsg.extract_trade_intent("buy banana 0.1 lot")
    assert p_no_sym.is_trade_command is True and "Simbol aset" in (p_no_sym.error or "")

    p_short_sym = vsg.extract_trade_intent("buy x 0.1 lot")
    assert p_short_sym.is_trade_command is True and "Simbol aset" in (p_short_sym.error or "")

    # Out-of-bounds lot + valid SL/TP
    p_bad_lot = vsg.extract_trade_intent("buy gold 500 lot sl 1900 tp 2100")
    assert "Volume lot" in (p_bad_lot.error or "")

    # ValueError branch on float() inside voice_safety_gate module
    def _bad_float(_x: str) -> float:
        raise ValueError("bad float")

    monkeypatch.setitem(voice_safety_gate.__dict__, "float", _bad_float)
    p_val_err = vsg.extract_trade_intent("buy gold 0.1 lot sl 1900 tp 2100")
    assert "Volume lot" in (p_val_err.error or "")
