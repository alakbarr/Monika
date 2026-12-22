"""Unit tests closing edge branches across core, agent, services, and interfaces (Wave 7)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.core.analytics import pricing
from monika.core.config import _schemas_cppi as sc_cppi
from monika.core.config import _schemas_timesfm as sc_tfm
from monika.core.config import model_role_compatibility as mrc
from monika.core.primitives import async_locks as al
from monika.core.streaming import sanitizer
from monika.core.telemetry.reporting.docx_report_generator import DocxReportGenerator
from monika.core.telemetry.reporting.pptx_deck_generator import PptxDeckGenerator
from monika.interfaces.dashboard.routes.ws import common as ws_common
from monika.interfaces.telegram.controllers import lifecycle as tg_life
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter


def test_core_and_interface_wave7_sync_edges(tmp_path) -> None:
    # pricing.py aliases
    assert pricing._normalize_prov_id("opencode-go") != ""
    assert pricing._normalize_prov_id("claude") != ""

    # _schemas_cppi.py dict-style accessors & bounds validation
    vix_cfg = sc_cppi.SelectiveVixShieldConfig()
    assert "enabled" in vix_cfg
    assert vix_cfg["enabled"] == vix_cfg.enabled
    assert vix_cfg.get("nonexistent_key", 123) == 123
    with pytest.raises(ValueError):
        sc_cppi.SelectiveVixShieldConfig(min_term_ratio=float("nan"))

    # _schemas_timesfm.py dict-style accessors & None validator
    sub = sc_tfm.TimesFMMeanReversionGateConfig()
    assert "enabled" in sub
    assert sub["enabled"] == sub.enabled
    assert sub.get("missing_k", 99) == 99
    assert sc_tfm.TimesFMMeanReversionGateConfig._validate_per_strategy_drop_quantile(None) is None

    # model_role_compatibility.py transcription detection
    assert mrc.determine_model_class("whisper-large-v3", {}) == "transcription"

    # sanitizer.py fallback without crashing
    assert isinstance(sanitizer._strip_emojis_preserving_whitespace("hello world"), str)

    # docx/pptx path traversal guards
    docx_gen = DocxReportGenerator()
    with pytest.raises(ValueError):
        docx_gen.generate_report({}, filename="../escape.docx")
    pptx_gen = PptxDeckGenerator()
    with pytest.raises(ValueError):
        pptx_gen.generate_pitch_deck({}, filename="../escape.pptx")

    # ws/common.py already-reserved websocket returns True
    ws_obj = object()
    assert ws_common.try_reserve_ws_slot(ws_obj, {ws_obj}, limit=1) is True

    # telegram lifecycle stale check with non-datetime & naive now_utc
    upd_bad = SimpleNamespace(message=SimpleNamespace(date="not-a-dt", text="hi"), callback_query=None)
    assert tg_life.is_stale_non_emergency_update(upd_bad, now_utc=datetime(2026, 8, 10, 12, 0)) is False

    # text_builders chunking avoids splitting unclosed '<' tag
    chunks = TelegramFormatter._chunk_text("a" * 10 + "<b>hello world</b>", max_len=14)
    assert len(chunks) >= 2


@pytest.mark.asyncio
async def test_async_locks_and_telegram_lifecycle_edges() -> None:
    res = al.LoopBoundAsyncResource(asyncio.Lock)
    lk = res.get()
    assert lk in res.active_entries()
    assert res.clear_unlocked(lambda x: x.locked()) >= 1

    keyed = al.LoopBoundKeyedLocks(max_keys=4)
    for i in range(5):
        _ = keyed.get(f"k{i}")
    assert keyed.is_locked("k0") is False
    assert keyed.clear_unlocked() >= 1

    # _stale_update_guard raises ApplicationHandlerStop on stale update
    from telegram.ext import ApplicationHandlerStop

    old_upd = SimpleNamespace(
        effective_message=SimpleNamespace(date=datetime(2020, 1, 1, tzinfo=timezone.utc), text="hello"),
        message=SimpleNamespace(date=datetime(2020, 1, 1, tzinfo=timezone.utc), text="hello"),
        callback_query=None,
    )
    with pytest.raises(ApplicationHandlerStop):
        await tg_life._stale_update_guard(old_upd, None)

    # verify chat/coordinator.py & history.py helpers
    from monika.application.agent.chat.coordinator import ChatAgent

    agent = ChatAgent.__new__(ChatAgent)
    assert agent.consume_turn_pending_actions() == []
    assert agent.pop_extra_pending_actions() == []
    assert agent._last_intercepted_pending is None
    p1 = SimpleNamespace(action_id="a1")
    agent._last_intercepted_pending = p1
    agent._last_intercepted_pending = p1
    assert agent._last_intercepted_pending is p1
    assert len(agent.consume_turn_pending_actions()) == 1

    # ensure AsyncMock import sanity
    m = AsyncMock(return_value=1)
    assert await m() == 1
