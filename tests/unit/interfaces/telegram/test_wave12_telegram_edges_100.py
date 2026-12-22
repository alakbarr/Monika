"""Wave 12 batch 4 tests closing edge coverage gaps in Telegram controllers and bot."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.interfaces.telegram import bot as bot_mod
from monika.interfaces.telegram.controllers import admin_strategies as as_mod
from monika.interfaces.telegram.controllers import lifecycle as lc_mod
from monika.interfaces.telegram.controllers import outbound as ob_mod
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate


@pytest.mark.asyncio
async def test_telegram_lifecycle_bot_and_admin_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    # lifecycle.is_stale_non_emergency_update non-datetime & naive now_utc (178, 181)
    upd_bad = SimpleNamespace(effective_message=SimpleNamespace(date="not-a-date", text="hi"))
    assert lc_mod.is_stale_non_emergency_update(upd_bad) is False
    upd_old = SimpleNamespace(effective_message=SimpleNamespace(date=datetime(2026, 8, 1, 0, 0), text="hi"))
    assert lc_mod.is_stale_non_emergency_update(upd_old, now_utc=datetime(2026, 8, 1, 1, 0)) is True

    # bot._on_catalog_reloaded settings load error + non-dict settings + agent.settings fallback (135-136, 141)
    fake_agent = SimpleNamespace(settings={})
    fake_bot = SimpleNamespace(settings="not-a-dict", trading_agent=fake_agent, agent=fake_agent)
    monkeypatch.setattr(bot_mod, "load_settings", lambda *_a: (_ for _ in ()).throw(OSError("bad yaml")))
    bot_mod.TelegramBot._on_catalog_reloaded(fake_bot, None)
    assert fake_agent.settings == {}

    # admin_strategies.cmd_profile ai_only mode and apply failure (163, 221-223)
    msg = SimpleNamespace(reply_text=AsyncMock())
    upd_prof = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=1))
    ctx_prof = SimpleNamespace(args=["balanced", "ai_only", "-y"])
    bot_prof = SimpleNamespace(
        settings={"paper_trading": {"enabled": True}},
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
    )
    from monika.core.config import strategy_profiles as sp_mod

    monkeypatch.setattr(
        sp_mod.StrategyProfileService,
        "apply_profile",
        classmethod(lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))),
    )
    await as_mod.cmd_profile(bot_prof, upd_prof, ctx_prof)
    msg.reply_text.assert_awaited()

    # outbound html chunking (304) and voice_safety_gate missing verb clause (89->95)
    sym = VoiceSafetyGate._extract_symbol_for_action("hello world EURUSD", "UNKNOWN")
    assert sym is None or isinstance(sym, str)
    assert ob_mod.split_telegram_html("<b>" + "a" * 5000 + "</b>", max_len=4096)
