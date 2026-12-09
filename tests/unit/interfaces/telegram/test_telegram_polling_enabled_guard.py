"""Tests for 3-way telegram.polling_enabled parity (G23/G48) & secondary outbound-only lifecycle."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.core.config._schemas_platform import TelegramConfig
from monika.interfaces.telegram.controllers import lifecycle as tg_lifecycle


def test_telegram_polling_enabled_three_way_sync() -> None:
    repo_root = Path(__file__).resolve().parents[4]

    cfg_default = TelegramConfig()
    assert cfg_default.polling_enabled is True
    cfg_disabled = TelegramConfig(polling_enabled=False)
    assert cfg_disabled.polling_enabled is False

    yaml_text = (repo_root / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    assert "polling_enabled: true" in yaml_text

    catalog_text = (
        repo_root / "frontend" / "src" / "components" / "panels" / "config" / "engineDataCatalog.ts"
    ).read_text(encoding="utf-8")
    assert "telegram.polling_enabled" in catalog_text


@pytest.mark.asyncio
async def test_telegram_run_polling_lifecycle_skips_start_polling_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot_logger = logging.getLogger("test.telegram.polling_guard")
    monkeypatch.setattr("monika.interfaces.telegram.controllers.lifecycle.track_task", lambda _b, t: t, raising=False)

    async def _mk_bot(
        *, polling_enabled: bool | None, attr_override: bool | None = None
    ) -> tuple[SimpleNamespace, AsyncMock, AsyncMock, list[bool]]:
        start_polling = AsyncMock()
        set_commands = AsyncMock()
        seen_running: list[bool] = []

        async def _noop_queue() -> None:
            return None

        settings = {"telegram": {}} if polling_enabled is None else {"telegram": {"polling_enabled": polling_enabled}}
        bot = SimpleNamespace(
            settings=settings,
            admin_chat_id=12345,
            _stop_event=asyncio.Event(),
            _is_running=False,
            _outbound_worker_task=None,
            _process_outbound_queue=_noop_queue,
            _app=SimpleNamespace(
                _initialized=False,
                running=False,
                initialize=AsyncMock(),
                start=AsyncMock(),
                updater=SimpleNamespace(running=False, start_polling=start_polling),
                bot=SimpleNamespace(set_my_commands=set_commands),
                create_task=AsyncMock(),
                process_error=AsyncMock(),
            ),
        )
        flush_queue = AsyncMock(side_effect=lambda: seen_running.append(bool(bot._is_running)))
        bot._flush_offline_queue = flush_queue
        if attr_override is not None:
            bot.polling_enabled = attr_override
        return bot, start_polling, flush_queue, seen_running

    # 1. polling_enabled=False skips start_polling but still flushes outbound alert queue cleanly
    bot_off, sp_off, flush_off, seen_off = await _mk_bot(polling_enabled=False)

    async def _stop_after(b: SimpleNamespace) -> None:
        await asyncio.sleep(0.02)
        b._stop_event.set()

    stopper = asyncio.create_task(_stop_after(bot_off))
    await tg_lifecycle.run_polling_lifecycle(bot_off, bot_logger)
    await stopper
    sp_off.assert_not_awaited()
    flush_off.assert_awaited_once()
    assert seen_off == [True]
    assert bot_off._is_running is False

    # 2. Default (unset / True) calls updater.start_polling
    bot_on, sp_on, flush_on, seen_on = await _mk_bot(polling_enabled=None)
    stopper2 = asyncio.create_task(_stop_after(bot_on))
    await tg_lifecycle.run_polling_lifecycle(bot_on, bot_logger)
    await stopper2
    sp_on.assert_awaited_once()
    flush_on.assert_awaited_once()
    assert seen_on == [True]
    assert bot_on._is_running is False

    # 3. Explicit bot.polling_enabled attribute & non-dict settings fallbacks
    assert (
        tg_lifecycle._is_polling_enabled(
            SimpleNamespace(polling_enabled=False, settings={"telegram": {"polling_enabled": True}})
        )
        is False
    )
    assert tg_lifecycle._is_polling_enabled(SimpleNamespace(settings="not_a_dict")) is True
    assert tg_lifecycle._is_polling_enabled(SimpleNamespace(settings={"telegram": "bad"})) is True
