"""Wave 14F tests closing exact residual gaps in telegram/controllers/admin_strategies.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.services import config_management_service as cms_mod
from monika.core.config import settings as settings_mod
from monika.core.config import strategy_profiles as sp_mod
from monika.interfaces.telegram.controllers import admin_strategies as as_mod


def _mk_bot(*, settings: object = None) -> SimpleNamespace:
    return SimpleNamespace(
        settings=settings,
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        _reject_unauthorized=AsyncMock(),
        _reject_non_admin=AsyncMock(),
        _nonces={},
    )


def _mk_update() -> SimpleNamespace:
    return SimpleNamespace(
        message=SimpleNamespace(reply_text=AsyncMock()),
        effective_user=SimpleNamespace(id=1),
    )


@pytest.mark.asyncio
async def test_cmd_profile_ai_only_and_settings_update_and_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Covers 157->171 (dm_arg=None), 163 (ai_only), 212->215 (bot.settings not dict), 221-223 (apply error)
    spec = SimpleNamespace(
        profile_id="penta_multi_asset",
        short_name="Penta",
        decision_mode="hybrid",
        expected_trades_per_year="100",
        expected_win_rate_pct="55",
        expected_cagr_pct="40",
        expected_max_dd_pct="10",
    )
    monkeypatch.setattr(sp_mod.StrategyProfileService, "get_profile", classmethod(lambda _c, _n: spec))
    monkeypatch.setattr(
        sp_mod.StrategyProfileService, "apply_profile", classmethod(lambda _c, *_a, **_k: tmp_path / "s.yaml")
    )
    monkeypatch.setattr(settings_mod, "load_settings", lambda _p=None: {"trading": {"decision_mode": "ai_only"}})
    monkeypatch.setattr(cms_mod.ConfigManagementService, "reload_runtime_components", staticmethod(lambda _s: None))

    # 1) dm_arg is None (157->171) + force apply with non-dict bot.settings (212->215)
    bot1 = _mk_bot(settings="not-a-dict")
    upd1 = _mk_update()
    await as_mod.cmd_profile(bot1, upd1, SimpleNamespace(args=["penta_multi_asset", "-y"]))
    assert "Active profile updated" in upd1.message.reply_text.call_args.args[0]

    # 2) dm_arg == "ai_only" (163) + force apply updates dict bot.settings
    bot2 = _mk_bot(settings={"old": 1})
    upd2 = _mk_update()
    await as_mod.cmd_profile(bot2, upd2, SimpleNamespace(args=["penta_multi_asset", "ai_only", "-y"]))
    assert bot2.settings["trading"]["decision_mode"] == "ai_only"

    # 3) apply_profile raises -> caught and replied (221-223)
    monkeypatch.setattr(
        sp_mod.StrategyProfileService,
        "apply_profile",
        classmethod(lambda _c, *_a, **_k: (_ for _ in ()).throw(RuntimeError("write failed"))),
    )
    upd3 = _mk_update()
    await as_mod.cmd_profile(bot2, upd3, SimpleNamespace(args=["penta_multi_asset", "-y"]))
    assert "Failed to apply strategy profile" in upd3.message.reply_text.call_args.args[0]
