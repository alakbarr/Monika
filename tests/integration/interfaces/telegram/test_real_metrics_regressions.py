# ==============================================================================
# File: tests/test_cycle0b_real_metrics_regressions.py
# ==============================================================================
"""Cycle 0B regression tests eliminating synthetic preview bars and hardcoded fake metrics."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from monika.interfaces.dashboard.api import _dependencies, app
from monika.interfaces.dashboard.routes.trading_endpoints.market_data import get_db_session
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatterMixin
from monika.interfaces.telegram.bot import TelegramBot as TelegramMarketCommandsMixin
from monika.interfaces.telegram.message_formatter import convert_usd_to_idr, format_currency_dual
from tests.conftest import create_mock_async_session


def test_market_candles_and_workspace_fail_closed_when_empty() -> None:
    """Market endpoints must return unavailable with empty candles instead of synthetic preview bars."""
    _dependencies.clear()
    mock_session = create_mock_async_session()
    exec_res = MagicMock()
    exec_res.scalars.return_value.all.return_value = []
    exec_res.scalar_one_or_none.return_value = None
    mock_session.execute = AsyncMock(return_value=exec_res)

    async def override_db():
        yield mock_session

    app.dependency_overrides[get_db_session] = override_db
    try:
        with patch.dict(os.environ, {"DASHBOARD_API_KEY": "k-admin-0b"}, clear=False):
            client = TestClient(app, headers={"X-API-Key": "k-admin-0b"})
            resp = client.get("/api/v1/market/candles/EURUSD?timeframe=H4&count=20")
            assert resp.status_code == 200
            data = resp.json()
            assert data["is_synthetic"] is False
            assert data["status"] == "unavailable"
            assert data["candles"] == []
            assert data["count"] == 0

            ws_resp = client.get("/api/v1/market/chart-workspace/EURUSD?timeframe=H4&count=20")
            assert ws_resp.status_code == 200
            ws_data = ws_resp.json()
            assert ws_data["source"] == "unavailable"
            assert ws_data["candles"] == []
            assert ws_data["count"] == 0
    finally:
        app.dependency_overrides.pop(get_db_session, None)


def test_tui_dashboard_has_no_hardcoded_macro_placeholders() -> None:
    """TUI DashboardApp and TuiDataSyncController must never embed hardcoded rates like 5.25%, +0.23%, or 14.5 VIX."""
    repo_root = Path(__file__).resolve().parents[4]
    dashboard_src = (repo_root / "src/monika/interfaces/cli/tui_app/dashboard.py").read_text(encoding="utf-8")
    data_sync_src = (repo_root / "src/monika/interfaces/cli/tui_app/controllers/data_sync.py").read_text(
        encoding="utf-8"
    )

    for forbidden in ("5.25% - 5.50%", "+0.23%", "50 / 100", "1.25%", "else 14.5", "else 50", 'current_value", 50'):
        assert forbidden not in dashboard_src, f"Hardcoded placeholder '{forbidden}' remains in dashboard.py"
        assert forbidden not in data_sync_src, f"Hardcoded placeholder '{forbidden}' remains in data_sync.py"


class _DummyTextBot(TelegramFormatterMixin):
    def __init__(self) -> None:
        self.cycle_scheduler = None


@pytest.mark.asyncio
async def test_telegram_pipeline_and_crystallized_use_real_metrics(tmp_path: Path) -> None:
    """Pipeline and crystallized skill slips must not emit hardcoded '38.2s', 'OPTIMAL', or fake 100% win rates."""
    bot = _DummyTextBot()

    empty_session = AsyncMock()
    empty_res = MagicMock()
    empty_res.scalar_one_or_none.return_value = None
    empty_session.execute = AsyncMock(return_value=empty_res)
    sess_ctx = MagicMock()
    sess_ctx.__aenter__ = AsyncMock(return_value=empty_session)
    sess_ctx.__aexit__ = AsyncMock(return_value=None)

    with patch("monika.infrastructure.database.db.get_session", return_value=sess_ctx):
        pipe_txt = await bot._build_pipeline_text()

    assert "38.2s" not in pipe_txt
    assert "5/5" not in pipe_txt
    assert "OPTIMAL" not in pipe_txt

    skill_a = tmp_path / "skill_a.md"
    skill_a.write_text(
        "---\nname: skill_a\nsymbol: EURUSD\nwin_count: 3\ntotal_trades: 6\ntotal_pnl_usd: 120.0\n---\nBody",
        encoding="utf-8",
    )
    skill_b = tmp_path / "skill_b.md"
    skill_b.write_text(
        "---\nname: skill_b\nsymbol: XAUUSD\nwin_count: 3\ntotal_pnl_usd: 50.0\n---\nBody",
        encoding="utf-8",
    )

    with patch("monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer") as mock_cryst:
        mock_cryst.return_value.SKILLS_DIR = tmp_path
        cryst_txt = await bot._build_crystallized_text()

    assert "WinRate: 50.0%" in cryst_txt
    assert "WinRate: N/A" in cryst_txt
    assert "100.0%" not in cryst_txt


class _DummyMarketBot(TelegramMarketCommandsMixin):
    def __init__(self) -> None:
        self.settings = {}

    def _is_authorized(self, update: object) -> bool:
        return True


@pytest.mark.asyncio
async def test_cmd_alpha_filters_timeframe_and_cmd_regime_vix_no_fake_15() -> None:
    """_cmd_alpha must filter PriceOHLCV by timeframe and _cmd_regime must report VIX N/A when DB has no rows."""
    bot = _DummyMarketBot()
    update = MagicMock()
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()
    update.message.chat = MagicMock()
    update.message.chat.send_action = AsyncMock()
    ctx = MagicMock()
    ctx.args = ["EURUSD", "unknown_factor", "H4"]

    executed_stmts: list[object] = []

    async def fake_execute(stmt):
        executed_stmts.append(stmt)
        res = MagicMock()
        res.scalars.return_value.all.return_value = []
        res.scalar_one_or_none.return_value = None
        return res

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=fake_execute)
    sess_ctx = MagicMock()
    sess_ctx.__aenter__ = AsyncMock(return_value=session)
    sess_ctx.__aexit__ = AsyncMock(return_value=None)

    with patch("monika.infrastructure.database.db.get_session", return_value=sess_ctx):
        await bot._cmd_alpha(update, ctx)

    assert executed_stmts, "Expected SQL query in _cmd_alpha"
    stmt_sql = str(executed_stmts[0])
    assert "timeframe" in stmt_sql.lower()

    # Now test _cmd_regime with empty VIXData -> must NOT output fake 15.00
    update_reg = MagicMock()
    update_reg.message = MagicMock()
    update_reg.message.reply_text = AsyncMock()
    update_reg.message.chat = MagicMock()
    update_reg.message.chat.send_action = AsyncMock()
    ctx_reg = MagicMock()
    ctx_reg.args = ["EURUSD"]

    with (
        patch("monika.infrastructure.database.db.get_session", return_value=sess_ctx),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            new=AsyncMock(return_value={"regime": "RANGING", "composite_quality": 0.5, "adx": 18.0, "vol_ratio": 1.0}),
        ),
    ):
        await bot._cmd_regime(update_reg, ctx_reg)

    reply = update_reg.message.reply_text.call_args[0][0]
    assert "15.00" not in reply
    assert "N/A" in reply


def test_currency_dual_does_not_fabricate_usd_idr_rate() -> None:
    """Without an explicit live exchange_rate, convert_usd_to_idr/format_currency_dual must not fabricate 16250.0."""
    assert convert_usd_to_idr(100.0) is None
    dual_no_rate = format_currency_dual(100.0)
    assert "1.625.000" not in dual_no_rate
    assert "$100.00" in dual_no_rate

    assert convert_usd_to_idr(100.0, exchange_rate=16000.0) == 1600000.0
    assert format_currency_dual(10.5, exchange_rate=16000.0) == "$10.50 (~Rp 168.000)"
