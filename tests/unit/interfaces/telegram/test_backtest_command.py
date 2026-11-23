from __future__ import annotations

import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.interfaces.telegram.bot import TelegramBot
from monika.interfaces.telegram.controllers.market_charts import cmd_backtest, run_backtest_and_notify


def _make_authorized_bot() -> TelegramBot:
    with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123"}):
        with patch("monika.interfaces.telegram.bot.ApplicationBuilder"):
            return TelegramBot({"telegram": {"allowed_users": [123], "admin_chat_id": "123"}})


def _make_update(user_id: int = 123):
    replies: list[tuple[str, dict]] = []

    async def _reply_text(msg: str, **kwargs):
        replies.append((msg, kwargs))

    msg = SimpleNamespace(reply_text=_reply_text)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id, username="admin"),
        effective_chat=SimpleNamespace(id=user_id, type="private"),
        message=msg,
        _replies=replies,
    )
    return update


@pytest.mark.asyncio
async def test_cmd_backtest_validates_days_and_schedules_task():
    bot = _make_authorized_bot()
    run_record = SimpleNamespace(
        initial_equity=10000.0,
        final_equity=10500.0,
        total_trades=5,
        win_rate=60.0,
        started_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
    )
    constructed_days: list[int] = []

    def _fake_engine_cls(start_time, end_time, settings, **kwargs):
        constructed_days.append(round((end_time - start_time).total_seconds() / 86400))
        return SimpleNamespace(run=AsyncMock(return_value=run_record), trades=[])

    with patch(
        "monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine", side_effect=_fake_engine_cls
    ):
        upd_def = _make_update()
        await cmd_backtest(bot, upd_def, SimpleNamespace(args=[]))
        assert len(upd_def._replies) >= 1
        assert "Memulai Point-in-Time Backtest (30 hari)" in upd_def._replies[0][0]

        upd_45 = _make_update()
        await cmd_backtest(bot, upd_45, SimpleNamespace(args=["45"]))
        assert len(upd_45._replies) >= 1
        assert "Memulai Point-in-Time Backtest (45 hari)" in upd_45._replies[0][0]

        for t in list(getattr(bot, "_background_tasks", [])):
            await t

        assert constructed_days == [30, 45]


@pytest.mark.asyncio
async def test_cmd_backtest_rejects_invalid_or_out_of_bounds_args():
    bot = _make_authorized_bot()

    upd_bad = _make_update()
    await cmd_backtest(bot, upd_bad, SimpleNamespace(args=["invalid"]))
    assert len(upd_bad._replies) == 1
    assert "Format salah" in upd_bad._replies[0][0]

    upd_oob = _make_update()
    await cmd_backtest(bot, upd_oob, SimpleNamespace(args=["999"]))
    assert len(upd_oob._replies) == 1
    assert "harus antara 1 dan 365" in upd_oob._replies[0][0]


@pytest.mark.asyncio
async def test_run_backtest_and_notify_formats_summary():
    bot = _make_authorized_bot()
    update = _make_update()

    run_record = SimpleNamespace(
        initial_equity=10000.0,
        final_equity=10500.0,
        total_trades=5,
        win_rate=60.0,
        started_at=datetime(2026, 5, 1, tzinfo=timezone.utc),
    )
    fake_engine = SimpleNamespace(
        run=AsyncMock(return_value=run_record),
        trades=[SimpleNamespace(symbol="XAUUSD", pnl_pct=2.5)],
    )

    with patch("monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine", return_value=fake_engine):
        await run_backtest_and_notify(bot, update, 30)

    assert len(update._replies) == 1
    summary_text = update._replies[0][0]
    assert "XAUUSD" in summary_text
    assert "Win rate: 60.00%" in summary_text
    assert "Total PnL: +5.00%" in summary_text
