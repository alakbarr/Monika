"""Commit 4 Control Plane Parity tests: 5-surface hybrid preservation, canonical paper_trading, HF9 telemetry."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from monika.application.services.backtest_service import BacktestService
from monika.application.services.telegram_query_service import TelegramQueryService
from monika.core.config._custom_profile_bridge import (
    apply_mode_aware_paper_preservation,
    read_previous_decision_mode_for_rollback,
    record_previous_profile_if_changed,
)
from monika.core.config._profile_mode_preserve import (
    HF9_SLEEVE_IDS,
    extract_dual_track_budgets,
    format_dual_track_budget_line,
    normalize_decision_mode,
    record_previous_decision_mode,
    resolve_preserved_decision_mode,
    resolve_rollback_decision_mode,
)
from monika.core.config.operator_commands import DEFAULT_COMMAND_SPECS
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.interfaces.cli.wizard.steps_llm_risk import step_risk
from monika.interfaces.dashboard.routes.config_profiles import (
    StrategyProfileSelectRequest,
    rollback_strategy_profile_impl,
    select_strategy_profile_impl,
)
from monika.interfaces.telegram.controllers import admin_strategies, callback_dispatch
from monika.interfaces.telegram.controllers.common import store_nonce
from monika.interfaces.telegram.message_formatter import format_status_slip


def test_profile_mode_preserve_helpers_full_branch() -> None:
    # normalize_decision_mode
    assert normalize_decision_mode(None) is None
    assert normalize_decision_mode(123) is None
    assert normalize_decision_mode("invalid") is None
    assert normalize_decision_mode("  QUANT_PROFILE ") == "quant_profile"
    assert normalize_decision_mode("Hybrid") == "hybrid"
    assert normalize_decision_mode("ai_only") == "ai_only"

    # resolve_preserved_decision_mode
    assert resolve_preserved_decision_mode(None) is None
    assert resolve_preserved_decision_mode({"trading": "bad"}) is None
    assert resolve_preserved_decision_mode({"trading": {"decision_mode": "hybrid"}}) == "hybrid"
    assert (
        resolve_preserved_decision_mode({"trading": {"decision_mode": "hybrid"}}, explicit_mode="quant_profile")
        == "quant_profile"
    )
    assert resolve_preserved_decision_mode({"trading": {"decision_mode": "hybrid"}}, explicit_mode="bogus") == "hybrid"

    # record_previous_decision_mode
    target: dict[str, object] = {}
    assert record_previous_decision_mode({"trading": {"decision_mode": "hybrid"}}, target, new_mode="hybrid") is None
    assert target == {}
    assert record_previous_decision_mode({}, target, new_mode="quant_profile") is None
    assert (
        record_previous_decision_mode({"trading": {"decision_mode": "hybrid"}}, target, new_mode="quant_profile")
        == "hybrid"
    )
    assert target["previous_decision_mode"] == "hybrid"

    # resolve_rollback_decision_mode
    assert resolve_rollback_decision_mode({}) is None
    assert (
        resolve_rollback_decision_mode(
            {"trading": {"decision_mode": "quant_profile", "previous_decision_mode": "hybrid"}}
        )
        == "hybrid"
    )
    assert resolve_rollback_decision_mode({"trading": {"decision_mode": "hybrid"}}) == "hybrid"

    # extract_dual_track_budgets & format_dual_track_budget_line
    defaults = extract_dual_track_budgets({"trading": {"risk": "invalid"}})
    assert defaults["strategy_profile"] == "penta_multi_asset"
    assert defaults["decision_mode"] == "hybrid"
    assert defaults["quant_max_concurrent"] == 24
    assert defaults["quant_daily_new_entry_heat_pct"] == 6.5
    assert defaults["quant_max_daily_trades"] == 30
    assert defaults["ai_council_max_concurrent"] == 4
    assert defaults["ai_daily_new_entry_heat_pct"] == 2.0
    assert defaults["ai_max_daily_trades"] == 5
    assert defaults["max_single_trade_risk_pct"] == 1.85

    line = format_dual_track_budget_line({})
    assert "Quant: 24 slots / 6.5% daily heat / 30 trades" in line
    assert "AI: 4 slots / 2.0% daily heat / 5 trades" in line
    assert "Max Single Risk: 1.85%" in line

    assert len(HF9_SLEEVE_IDS) == 8
    assert set(HF9_SLEEVE_IDS) == {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "metals_donchian_trend",
        "london_gold_breakout",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
        "fx_yield_carry_jpy",
        "crypto_asymmetric_trend",
    }


def test_bridge_records_previous_mode_and_removes_legacy_nested_paper_trading(tmp_path: Path) -> None:
    patch_t: dict[str, object] = {"decision_mode": "quant_profile"}
    merged_t: dict[str, object] = {"decision_mode": "quant_profile"}
    record_previous_profile_if_changed(
        {"trading": {"strategy_profile": "penta_multi_asset", "decision_mode": "hybrid"}},
        patch_t,
        merged_t,
        "hyper_fortress_9",
    )
    assert patch_t["previous_strategy_profile"] == "penta_multi_asset"
    assert patch_t["previous_decision_mode"] == "hybrid"
    assert merged_t["previous_decision_mode"] == "hybrid"

    # Conflicting root (paper=True) vs nested (live=False) fails closed to canonical root paper=True
    patch: dict[str, object] = {"trading": {"paper_trading": {"enabled": False}}}
    merged: dict[str, object] = {}
    merged_trading: dict[str, object] = {"paper_trading": {"enabled": False}}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": True}, "trading": {"paper_trading": {"enabled": False}}},
        patch,
        merged,
        merged_trading,
        is_custom=False,
        preserve_paper_trading=True,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert merged["paper_trading"]["enabled"] is True
    assert "paper_trading" not in merged_trading
    assert "paper_trading" not in patch["trading"]

    # read_previous_decision_mode_for_rollback branches
    assert read_previous_decision_mode_for_rollback(tmp_path / "missing.yaml") is None
    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("- list\n", encoding="utf-8")
    assert read_previous_decision_mode_for_rollback(bad_yaml) is None
    good_yaml = tmp_path / "good.yaml"
    good_yaml.write_text(
        yaml.safe_dump({"trading": {"decision_mode": "quant_profile", "previous_decision_mode": "hybrid"}}),
        encoding="utf-8",
    )
    assert read_previous_decision_mode_for_rollback(good_yaml) == "hybrid"


@pytest.mark.asyncio
async def test_dashboard_config_profiles_preserves_and_restores_hybrid(tmp_path: Path) -> None:
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "_config_version": 9,
                "paper_trading": {"enabled": True},
                "trading": {
                    "strategy_profile": "penta_multi_asset",
                    "decision_mode": "hybrid",
                },
            }
        ),
        encoding="utf-8",
    )

    with patch("monika.interfaces.dashboard.routes.config_profiles.broadcast_live_event", new_callable=AsyncMock):
        # 1) Switch to hyper_fortress_9 WITHOUT explicit decision_mode -> preserve hybrid!
        res_keep = await select_strategy_profile_impl(
            StrategyProfileSelectRequest(profile_id="hyper_fortress_9"),
            str(cfg_path),
            lambda _s: True,
        )
        assert res_keep["status"] == "success"
        assert res_keep["strategy_profile"] == "hyper_fortress_9"
        assert res_keep["decision_mode"] == "hybrid"
        saved_keep = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        assert saved_keep["trading"]["decision_mode"] == "hybrid"
        assert "paper_trading" not in saved_keep["trading"]

        # 2) Switch WITH explicit decision_mode="quant_profile" -> honor it & record previous_decision_mode="hybrid"
        res_exp = await select_strategy_profile_impl(
            StrategyProfileSelectRequest(profile_id="hyper_fortress_9", decision_mode="quant_profile"),
            str(cfg_path),
            lambda _s: True,
        )
        assert res_exp["status"] == "success"
        assert res_exp["decision_mode"] == "quant_profile"
        assert res_exp["previous_decision_mode"] == "hybrid"

        # 3) Rollback restores previous_decision_mode="hybrid" even when underlying profile rollback writes quant_profile
        def _fake_rb_write(*, target_path: Path, publish_reload: bool = True) -> tuple[str, Path]:
            target_path.write_text(
                yaml.safe_dump(
                    {
                        "_config_version": 9,
                        "paper_trading": {"enabled": True},
                        "trading": {
                            "strategy_profile": "penta_multi_asset",
                            "decision_mode": "quant_profile",
                        },
                    }
                ),
                encoding="utf-8",
            )
            return "penta_multi_asset", target_path

        with patch.object(StrategyProfileService, "rollback_previous_profile", side_effect=_fake_rb_write):
            res_rb = await rollback_strategy_profile_impl(str(cfg_path), lambda _s: True)
        assert isinstance(res_rb, dict), getattr(res_rb, "body", res_rb)
        assert res_rb["status"] == "success"
        assert res_rb["rolled_back_to"] == "penta_multi_asset"
        assert res_rb["decision_mode"] == "hybrid"
        saved_rb = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        assert saved_rb["trading"]["decision_mode"] == "hybrid"
        assert saved_rb["trading"]["previous_decision_mode"] == "quant_profile"


@pytest.mark.asyncio
async def test_telegram_strategies_status_profile_and_callback_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Operator commands SSOT
    cmd_map = {spec.name: spec for spec in DEFAULT_COMMAND_SPECS}
    assert "HF9" in cmd_map["strategies"].help_text
    assert "hyper_fortress_9" in cmd_map["profile"].help_text

    # /strategies shows dual-track budgets + all 8 HF9 sleeves
    settings = {
        "paper_trading": {"enabled": True},
        "trading": {
            "strategy_profile": "hyper_fortress_9",
            "decision_mode": "hybrid",
            "risk": {
                "quant_max_concurrent": 24,
                "quant_daily_new_entry_heat_pct": 6.5,
                "quant_max_daily_trades": 30,
                "ai_council_max_concurrent": 4,
                "ai_daily_new_entry_heat_pct": 2.0,
                "ai_max_daily_trades": 5,
                "max_single_trade_risk_pct": 1.85,
            },
            "edge_strategy": {"strategies": {sid: {"enabled": True} for sid in HF9_SLEEVE_IDS}},
        },
    }
    msg = SimpleNamespace(reply_text=AsyncMock())
    upd = SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=7))
    bot = SimpleNamespace(
        settings=settings,
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        _reject_unauthorized=AsyncMock(),
        _reject_non_admin=AsyncMock(),
    )
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_playbook_attributions",
        new_callable=AsyncMock,
        return_value=[],
    ):
        await admin_strategies.cmd_strategies(bot, upd, SimpleNamespace(args=[]))
    rendered = msg.reply_text.call_args.args[0]
    assert "hybrid" in rendered
    assert "Quant: 24 slots / 6.5% daily heat / 30 trades" in rendered
    assert "AI: 4 slots / 2.0% daily heat / 5 trades" in rendered
    assert "Max Single Risk: 1.85%" in rendered
    for sleeve in HF9_SLEEVE_IDS:
        assert sleeve in rendered

    # /profile without explicit mode preserves hybrid in nonce and confirmation text
    msg_prof = SimpleNamespace(reply_text=AsyncMock())
    upd_prof = SimpleNamespace(message=msg_prof, effective_user=SimpleNamespace(id=7))
    await admin_strategies.cmd_profile(bot, upd_prof, SimpleNamespace(args=["hyper_fortress_9"]))
    prompt_txt = msg_prof.reply_text.call_args.args[0]
    assert "<code>hybrid</code>" in prompt_txt

    # /profile rollback restores previous_decision_mode when underlying rollback changes mode
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "_config_version": 9,
                "paper_trading": {"enabled": True},
                "trading": {
                    "strategy_profile": "hyper_fortress_9",
                    "previous_strategy_profile": "penta_multi_asset",
                    "decision_mode": "quant_profile",
                    "previous_decision_mode": "hybrid",
                },
            }
        ),
        encoding="utf-8",
    )

    async def _fake_rb(_b, _u, _c):
        cfg_path.write_text(
            yaml.safe_dump(
                {
                    "_config_version": 9,
                    "paper_trading": {"enabled": True},
                    "trading": {
                        "strategy_profile": "penta_multi_asset",
                        "decision_mode": "quant_profile",
                    },
                }
            ),
            encoding="utf-8",
        )

    from monika.core.config import settings as cfg_settings_mod
    from monika.interfaces.telegram.controllers import admin_missions

    monkeypatch.setattr(cfg_settings_mod, "resolve_config_path", lambda: str(cfg_path))
    monkeypatch.setattr(admin_missions, "handle_profile_rollback_command", _fake_rb)
    await admin_strategies.cmd_profile(bot, upd_prof, SimpleNamespace(args=["rollback"]))
    restored = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert restored["trading"]["decision_mode"] == "hybrid"
    assert restored["trading"]["previous_decision_mode"] == "quant_profile"

    # callback_dispatch profile:confirm preserves hybrid when nonce decision_mode is None
    captured_override: list[object] = []

    def _capture_apply(pid: str, **kwargs):
        captured_override.append((pid, kwargs.get("decision_mode_override")))
        return cfg_path

    nonce = store_nonce(bot, user_id=7, payload={"profile_id": "hyper_fortress_9", "decision_mode": None})
    query = SimpleNamespace(
        data=f"profile:confirm:{nonce}",
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    upd_cb = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=7))
    with (
        patch.object(StrategyProfileService, "apply_profile", side_effect=_capture_apply),
        patch("monika.core.config.settings.load_settings", return_value=settings),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
            return_value=True,
        ),
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.record_system_activity",
            new_callable=AsyncMock,
        ),
    ):
        await callback_dispatch.handle_callback_query(bot, upd_cb, MagicMock())
    assert captured_override == [("hyper_fortress_9", "hybrid")]


def test_cli_wizard_and_status_formatter_parity() -> None:
    # CLI wizard preserves hybrid when switching to hyper_fortress_9
    profiles = StrategyProfileService.list_profiles()
    hf9_idx = str(next(i for i, p in enumerate(profiles, start=1) if p.profile_id == "hyper_fortress_9"))
    updates: dict[str, object] = {}
    step_risk(
        section="risk",
        current_step=4,
        settings_updates=updates,
        existing_settings={"trading": {"decision_mode": "hybrid"}},
        ask_step=lambda _p, **_k: hf9_idx,
    )
    assert updates["trading"]["strategy_profile"] == "hyper_fortress_9"
    assert updates["trading"]["decision_mode"] == "hybrid"

    # format_status_slip dual-track visibility
    slip_hybrid = format_status_slip(
        "AKTIF",
        2,
        "+$10.00",
        "$0.00",
        "now",
        now_str="2026-12-23 06:00 UTC",
        strategy_profile="hyper_fortress_9",
        decision_mode="hybrid",
        dual_track_summary=format_dual_track_budget_line({}),
    )
    assert "hyper_fortress_9 (hybrid)" in slip_hybrid
    assert "Quant: 24 slots / 6.5% daily heat / 30 trades" in slip_hybrid

    slip_quant = format_status_slip(
        "AKTIF",
        2,
        "+$10.00",
        "$0.00",
        "now",
        now_str="2026-12-23 06:00 UTC",
        strategy_profile="hyper_fortress_9",
        decision_mode="quant_profile",
        dual_track_summary=format_dual_track_budget_line({}),
    )
    assert "hyper_fortress_9 (quant_profile)" in slip_quant
    assert "Dual-Track" not in slip_quant


@pytest.mark.asyncio
async def test_backtest_service_preserves_hybrid_and_records_previous_mode() -> None:
    captured_settings: list[dict[str, object]] = []

    class _FakeEngine:
        run_record = SimpleNamespace(id=42)

        def __init__(self, **kwargs):
            captured_settings.append(kwargs["settings"])

        async def run(self):
            return None

    base_cfg = {"trading": {"strategy_profile": "penta_multi_asset", "decision_mode": "hybrid"}}
    with (
        patch(
            "monika.core.config.settings.load_all_config", side_effect=lambda: {"trading": dict(base_cfg["trading"])}
        ),
        patch("monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine", _FakeEngine),
    ):
        rid1 = await BacktestService.execute_backtest(
            days=30,
            mode="replay",
            initial_equity=10000.0,
            step_hours=1,
            strategy_profile="hyper_fortress_9",
            decision_mode=None,
        )
        rid2 = await BacktestService.execute_backtest(
            days=30,
            mode="replay",
            initial_equity=10000.0,
            step_hours=1,
            strategy_profile="hyper_fortress_9",
            decision_mode="quant_profile",
        )
    assert rid1 == 42 and rid2 == 42
    assert captured_settings[0]["trading"]["decision_mode"] == "hybrid"
    assert captured_settings[1]["trading"]["decision_mode"] == "quant_profile"
    assert captured_settings[1]["trading"]["previous_decision_mode"] == "hybrid"


@pytest.mark.asyncio
async def test_telegram_query_service_status_includes_dual_track_metadata() -> None:
    class _FakeTx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_op = SimpleNamespace(open_tx=lambda: _FakeTx())
    fake_tg = SimpleNamespace(
        get_status_db_snapshot=AsyncMock(return_value={"pos_count": 1, "risk": None, "last_analysis": None})
    )
    with (
        patch(
            "monika.application.services.telegram_query_service.resolve_port",
            side_effect=lambda name, _cls: fake_op if name == "service_operator_store" else fake_tg,
        ),
    ):
        data = await TelegramQueryService.get_status_data(
            settings={"trading": {"strategy_profile": "hyper_fortress_9", "decision_mode": "hybrid"}}
        )
    assert data["strategy_profile"] == "hyper_fortress_9"
    assert data["decision_mode"] == "hybrid"
    assert "Quant: 24 slots / 6.5% daily heat / 30 trades" in data["dual_track_summary"]


def test_custom_profile_bridge_remaining_branches() -> None:
    from monika.core.config._custom_profile_bridge import apply_mode_aware_paper_preservation

    patch_no_trading: dict[str, object] = {}
    merged: dict[str, object] = {}
    merged_trading: dict[str, object] = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": True}},
        patch_no_trading,
        merged,
        merged_trading,
        is_custom=False,
        preserve_paper_trading=True,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert isinstance(merged["paper_trading"], dict)
    assert merged["paper_trading"]["enabled"] is True
