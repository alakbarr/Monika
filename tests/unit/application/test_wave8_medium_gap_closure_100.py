"""Unit tests closing Wave 8 gaps in paper_trade_monitor and telegram admin_strategies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.monitors import paper_trade_monitor as ptm
from monika.interfaces.telegram.controllers import admin_strategies as ast_ctrl


@pytest.mark.asyncio
async def test_paper_trade_monitor_h1_replay_older_than_7d(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    old_created = (now - timedelta(days=10)).isoformat().replace("+00:00", "Z")
    from monika.core import container as container_mod

    term_store = SimpleNamespace(
        list_active_pending_orders=AsyncMock(
            return_value=[
                {"symbol": "EURUSD", "created_at": old_created},
                {"symbol": "GBPUSD", "created_at": "bad-dt"},
                {"symbol": "USDJPY", "created_at": now - timedelta(hours=1)},
            ]
        ),
        evaluate_paper_pending_orders=AsyncMock(return_value={"filled_count": 1, "expired_count": 0}),
    )
    pt_store = SimpleNamespace(
        list_bars_since=AsyncMock(
            return_value=[
                SimpleNamespace(timestamp=now - timedelta(days=9), open=1.1, high=1.11, low=1.09, close=1.105)
            ]
        ),
        commit_tx=AsyncMock(),
    )
    monkeypatch.setattr(container_mod, "resolve_port", lambda name, _cls: pt_store if "paper" in name else term_store)
    res = await ptm.evaluate_manual_paper_pending_orders(SimpleNamespace(execute=AsyncMock()))
    assert res["filled_count"] >= 1


@pytest.mark.asyncio
async def test_admin_strategies_cmd_profile_rollback_invalid_dm_and_force_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    replies: list[str] = []

    async def _reply(text, **_k):
        replies.append(str(text))

    msg = SimpleNamespace(reply_text=_reply)
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=1))
    bot = SimpleNamespace(
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        _reject_non_admin=AsyncMock(),
        settings={},
    )

    # rollback branch
    called_rb: list[bool] = []
    from monika.interfaces.telegram.controllers import admin_missions as am_mod

    monkeypatch.setattr(
        am_mod, "handle_profile_rollback_command", AsyncMock(side_effect=lambda *_a: called_rb.append(True))
    )
    await ast_ctrl.cmd_profile(bot, upd, SimpleNamespace(args=["rollback"]))
    assert called_rb == [True]

    from monika.core.config.strategy_profiles import StrategyProfileService
    from monika.core.config import settings as settings_mod

    # invalid decision_mode
    fake_spec = SimpleNamespace(profile_id="balanced", short_name="BAL", decision_mode="hybrid")
    monkeypatch.setattr(StrategyProfileService, "get_profile", lambda _n: fake_spec)
    await ast_ctrl.cmd_profile(bot, upd, SimpleNamespace(args=["balanced", "bogus_mode"]))
    assert any("Invalid decision_mode" in r for r in replies)

    # -y force apply success path
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(StrategyProfileService, "apply_profile", lambda *_a, **_k: cfg_file)
    monkeypatch.setattr(settings_mod, "load_settings", lambda _p: {"paper_trading": {"enabled": True}})
    from monika.application.services import config_management_service as cms_mod

    monkeypatch.setattr(cms_mod.ConfigManagementService, "reload_runtime_components", lambda _cfg: None)
    await ast_ctrl.cmd_profile(bot, upd, SimpleNamespace(args=["balanced", "quant_profile", "-y"]))
    assert any("Active profile updated" in r for r in replies)
