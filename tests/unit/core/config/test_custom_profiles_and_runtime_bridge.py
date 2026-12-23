"""Unit tests for Wave 2: Custom Profile Bridge, CustomEdgeStrategyAdapter, Decay Drift Guard, and Runtime Bridge."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.strategies.base_strategy import QUARANTINED_STRATEGY_IDS, EdgeSignal
from monika.application.analysis.strategies.custom_adapter import (
    CustomEdgeStrategyAdapter,
    _candles_to_dataframe,
    _resolve_sl_tp,
    compute_custom_strategy_code_hash,
    load_custom_strategies_into_registry,
)
from monika.application.analysis.strategies.decay_monitor import (
    DecayState,
    StrategyDecayMonitor,
    StrategyHealth,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.scheduler._edge_strategy_evaluators import arbitrate_and_route_candidates
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.application.services.config_management_service import ConfigManagementService
from monika.core.config._custom_profile_bridge import (
    apply_mode_aware_paper_preservation,
    get_custom_graduation_strategy_ids,
    load_custom_profile_map,
    read_previous_profile_for_rollback,
    record_previous_profile_if_changed,
)
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
    save_custom_profile,
)
from monika.core.config.strategy_profiles import (
    StrategyProfileService,
    get_profile_graduation_strategy_ids,
)
from monika.core.container import clear_container_singleton

_SECRET = b"w2-test-hmac-secret-key-0123456789abcdef"


def _make_cert(profile_id: str, code_hashes: dict[str, str], secret: bytes = _SECRET) -> StatisticalCertification:
    base = {
        "verified_run_id": "run_001",
        "mission_id": "mission_001",
        "key_id": "k1",
        "strategy_code_hashes": code_hashes,
        "dataset_hash": "a" * 64,
        "data_source": "broker_hist",
        "n_trials_total": 120,
        "n_effective_trials": 40,
        "holdout_peeks": 1,
        "is_pf": 1.65,
        "oos_pf": 1.55,
        "oos_pf_lcb_95": 1.25,
        "dsr": 0.96,
        "fdr_q_value": 0.02,
        "cscv_pbo": 0.12,
        "jackknife_trimmed_pf": 1.42,
        "stressed_2x_pf": 1.28,
        "plateau_min_pf": 1.22,
        "oos_first_half_pf": 1.50,
        "oos_second_half_pf": 1.48,
        "max_single_symbol_share": 0.45,
        "mc_var95_dd": 8.5,
        "mc_var99_dd": 12.0,
        "risk_of_ruin_prob": 0.01,
        "oos_weeks": 20,
        "oos_trades": 65,
        "oos_trades_per_week": 3.25,
        "profitable_weeks_pct": 70.0,
        "worst_week_pnl_pct": -2.1,
        "max_consecutive_losing_weeks": 2,
        "all_8_gates_passed": True,
        "certification_hmac": "0" * 64,
    }
    sig = compute_certification_hmac(profile_id, base, secret)
    base["certification_hmac"] = sig
    return StatisticalCertification.model_validate(base)


def _make_custom_profile(
    profile_id: str = "custom_alpha_1",
    strategy_id: str = "cust_strat_1",
    code_hash: str | None = None,
    aliases: list[str] | None = None,
) -> CustomStrategyProfileSpec:
    ch = code_hash or compute_custom_strategy_code_hash("visual", {"entry_logic": "ALL"}, "")
    return CustomStrategyProfileSpec(
        profile_id=profile_id,
        label="Custom Alpha One",
        short_name="CustAlpha1",
        description="Certified custom profile for Wave 2 tests",
        decision_mode="quant_profile",
        ai_engine="classic_confluence",
        expected_trades_per_year="180",
        expected_win_rate_pct="58%",
        expected_cagr_pct="42%",
        expected_max_dd_pct="9%",
        risk={
            "max_risk_percent_per_trade": 1.0,
            "max_daily_drawdown_percent": 3.0,
            "max_weekly_drawdown_percent": 6.0,
            "min_rr_ratio": 1.5,
        },
        strategies={"asia_brk_metals": {"enabled": True}, "cta_d1_trend": {"enabled": False}},
        custom_strategy_ids=[strategy_id],
        asset_universe=["XAUUSD"],
        aliases=aliases if aliases is not None else ["ca1", "cust_alias_a", ""],
        auto_execute_min_confluence=6,
        statistical_certification=_make_cert(profile_id, {strategy_id: ch}),
    )


def _make_candles(n: int = 40, base_price: float = 2000.0) -> list[dict]:
    t0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    out = []
    for i in range(n):
        c = base_price + (i * 0.5)
        out.append(
            {
                "timestamp": (t0 + timedelta(hours=i)).isoformat(),
                "open": c - 0.3,
                "high": c + 1.0,
                "low": c - 1.0,
                "close": c,
                "volume": 100.0 + i,
            }
        )
    return out


@pytest.fixture(autouse=True)
def _reset_singletons():
    clear_container_singleton(StrategyDecayMonitor)
    yield
    clear_container_singleton(StrategyDecayMonitor)


def test_custom_profile_bridge_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    cspec = _make_custom_profile("custom_alpha_1", "cust_strat_1", aliases=["ca1", "ca1", "cust_alias_a", ""])
    save_custom_profile(cspec, path=tmp_path / "profiles" / "custom_profiles.json")

    # Custom profile with empty risk (covers risk without max_risk_percent_per_trade)
    cspec_empty_risk = CustomStrategyProfileSpec(
        profile_id="custom_empty_risk",
        label="Custom Empty Risk",
        short_name="CustEmpty",
        description="Custom profile with default empty risk",
        expected_trades_per_year="100",
        expected_win_rate_pct="55%",
        expected_cagr_pct="25%",
        expected_max_dd_pct="10%",
        risk={},
        custom_strategy_ids=["cust_strat_1"],
        asset_universe=["XAUUSD"],
        statistical_certification=_make_cert(
            "custom_empty_risk",
            {"cust_strat_1": compute_custom_strategy_code_hash("visual", {"entry_logic": "ALL"}, "")},
        ),
    )
    save_custom_profile(cspec_empty_risk, path=tmp_path / "profiles" / "custom_profiles.json")

    listed = StrategyProfileService.list_profiles()
    assert any(p.profile_id == "custom_alpha_1" and p.is_custom for p in listed)
    assert StrategyProfileService.resolve_profile_id("ca1") == "custom_alpha_1"
    assert StrategyProfileService.resolve_profile_id("cust_alias_a") == "custom_alpha_1"
    assert StrategyProfileService.resolve_profile_id("penta") == "penta_multi_asset"
    assert StrategyProfileService.get_profile("custom_alpha_1").custom_strategy_ids == ("cust_strat_1",)

    with pytest.raises(ValueError, match="Unknown strategy profile"):
        StrategyProfileService.resolve_profile_id("nonexistent_xyz")
    with pytest.raises(ValueError, match="Unknown strategy profile"):
        StrategyProfileService.get_profile("nonexistent_xyz")

    # Collision check when custom profile_id itself collides with builtin alias in map
    from monika.core.config.strategy_profiles import _ALIAS_TO_PROFILE_ID, StrategyProfileSpec

    _, cmap = load_custom_profile_map(StrategyProfileSpec, {**_ALIAS_TO_PROFILE_ID, "custom_alpha_1": "builtin"})
    assert "custom_alpha_1" not in cmap

    cfg_path = tmp_path / "settings.yaml"
    StrategyProfileService.apply_profile("penta_multi_asset", target_path=cfg_path, publish_reload=False)
    StrategyProfileService.apply_profile("custom_alpha_1", target_path=cfg_path, publish_reload=False)

    patch_custom = StrategyProfileService.build_settings_patch("custom_alpha_1")
    assert patch_custom["trading"]["edge_strategy"]["custom_strategy_ids"] == ["cust_strat_1"]
    assert patch_custom["trading"]["edge_strategy"]["custom_profile_certification_hmac"] is not None

    patch_builtin = StrategyProfileService.build_settings_patch("penta_multi_asset")
    assert patch_builtin["trading"]["edge_strategy"]["custom_strategy_ids"] == []
    assert patch_builtin["trading"]["edge_strategy"]["custom_profile_certification_hmac"] is None

    prev_pid, written = StrategyProfileService.rollback_previous_profile(target_path=cfg_path, publish_reload=False)
    assert prev_pid == "penta_multi_asset"
    assert written == cfg_path

    # Graduation IDs
    assert get_custom_graduation_strategy_ids("custom_alpha_1", "ai_only") == []
    assert get_custom_graduation_strategy_ids("missing_custom", "quant_profile") == []
    grad_ids = get_profile_graduation_strategy_ids(
        {"trading": {"strategy_profile": "custom_alpha_1", "decision_mode": "quant_profile"}}
    )
    assert "asia_brk_metals" in grad_ids
    assert "cust_strat_1" in grad_ids


def test_mode_aware_preservation_and_rollback_errors(tmp_path: Path) -> None:
    # Rollback error branches
    missing = tmp_path / "missing.yaml"
    with pytest.raises(ValueError, match="not found"):
        read_previous_profile_for_rollback(missing)

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("- not a dict\n", encoding="utf-8")
    with pytest.raises(ValueError, match="No previous strategy profile"):
        read_previous_profile_for_rollback(bad_yaml)

    no_trading = tmp_path / "no_trading.yaml"
    no_trading.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="No previous strategy profile"):
        read_previous_profile_for_rollback(no_trading)

    no_prev = tmp_path / "no_prev.yaml"
    no_prev.write_text("trading:\n  strategy_profile: ai_only\n", encoding="utf-8")
    with pytest.raises(ValueError, match="No previous strategy profile"):
        read_previous_profile_for_rollback(no_prev)

    # record_previous_profile_if_changed branches
    pt: dict = {}
    mt: dict = {}
    record_previous_profile_if_changed({}, pt, mt, "x")
    record_previous_profile_if_changed({"trading": {"strategy_profile": 123}}, pt, mt, "x")
    record_previous_profile_if_changed({"trading": {"strategy_profile": "x"}}, pt, mt, "x")
    assert pt == {}

    # apply_mode_aware_paper_preservation branches
    p1: dict = {"trading": {}}
    m1: dict = {}
    mt1: dict = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": False}},
        p1,
        m1,
        mt1,
        is_custom=True,
        preserve_paper_trading=False,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert m1 == {}

    # Live nested + root with custom unverified -> fail closed to canonical root enabled=True
    p2: dict = {"trading": {}}
    m2: dict = {}
    mt2: dict = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": False}, "trading": {"paper_trading": {"enabled": False}}},
        p2,
        m2,
        mt2,
        is_custom=True,
        preserve_paper_trading=True,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert "paper_trading" not in p2["trading"]
    assert "paper_trading" not in mt2
    assert p2["paper_trading"]["enabled"] is True
    assert m2["paper_trading"]["enabled"] is True

    # Live nested only with custom unverified -> fail closed to canonical root only
    p3_nested: dict = {"trading": {}}
    m3_nested: dict = {}
    mt3_nested: dict = {}
    apply_mode_aware_paper_preservation(
        {"trading": {"paper_trading": {"enabled": False}}},
        p3_nested,
        m3_nested,
        mt3_nested,
        is_custom=True,
        preserve_paper_trading=True,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert "paper_trading" not in p3_nested["trading"]
    assert "paper_trading" not in mt3_nested
    assert p3_nested["paper_trading"]["enabled"] is True
    assert m3_nested["paper_trading"]["enabled"] is True

    # Live root only with custom unverified -> fail closed
    p3: dict = {"trading": {}}
    m3: dict = {}
    mt3: dict = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": False}},
        p3,
        m3,
        mt3,
        is_custom=True,
        preserve_paper_trading=True,
        preserve_live_if_graduated=True,
        account_fr53_graduated=False,
        certification_verified=True,
    )
    assert p3["paper_trading"]["enabled"] is True

    # Live root only with custom graduated + certified -> keeps live at root only
    p4_root: dict = {"trading": {}}
    m4_root: dict = {}
    mt4_root: dict = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": False}},
        p4_root,
        m4_root,
        mt4_root,
        is_custom=True,
        preserve_paper_trading=True,
        preserve_live_if_graduated=True,
        account_fr53_graduated=True,
        certification_verified=True,
    )
    assert m4_root["paper_trading"]["enabled"] is False
    assert "paper_trading" not in mt4_root

    # Live nested with custom graduated + certified -> keeps live promoted to canonical root only
    p4: dict = {"trading": {}}
    m4: dict = {}
    mt4: dict = {}
    apply_mode_aware_paper_preservation(
        {"trading": {"paper_trading": {"enabled": False}}},
        p4,
        m4,
        mt4,
        is_custom=True,
        preserve_paper_trading=True,
        preserve_live_if_graduated=True,
        account_fr53_graduated=True,
        certification_verified=True,
    )
    assert m4["paper_trading"]["enabled"] is False
    assert p4["paper_trading"]["enabled"] is False
    assert "paper_trading" not in mt4

    # Paper root only -> preserved
    p5: dict = {"trading": {}}
    m5: dict = {}
    mt5: dict = {}
    apply_mode_aware_paper_preservation(
        {"paper_trading": {"enabled": True}},
        p5,
        m5,
        mt5,
        is_custom=False,
        preserve_paper_trading=True,
        preserve_live_if_graduated=False,
        account_fr53_graduated=False,
        certification_verified=False,
    )
    assert m5["paper_trading"]["enabled"] is True


@pytest.mark.asyncio
async def test_custom_edge_strategy_adapter_visual_python_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    vr = {
        "entry_logic": "ALL",
        "long_rules": [
            {
                "id": "r1",
                "left": {"indicator": "close", "params": {}},
                "op": ">",
                "right": {"type": "constant", "value": 100.0},
            }
        ],
        "short_rules": [],
        "risk": {"sl_mode": "atr", "sl_atr_mult": 1.5, "tp_atr_mult": 3.0, "cooldown_bars": 2},
    }
    ch = compute_custom_strategy_code_hash("visual", vr, "")

    adapter = CustomEdgeStrategyAdapter(
        settings={"paper_trading": {"enabled": True}},
        custom_spec={
            "strategy_id": "cust_v1",
            "mode": "visual",
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "visual_rules": vr,
            "risk": vr["risk"],
            "certified_code_hash": ch,
        },
    )
    assert adapter.cooldown_seconds == 7200.0

    # Wrong symbol
    assert await adapter.evaluate(None, "EURUSD", {"paper_trading": {"enabled": True}}) is None

    # Live code-hash mismatch -> fail closed
    tampered = CustomEdgeStrategyAdapter(
        settings={"paper_trading": {"enabled": False}},
        custom_spec={
            "strategy_id": "cust_v1",
            "mode": "visual",
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "visual_rules": vr,
            "risk": vr["risk"],
            "certified_code_hash": "0" * 64,
        },
    )
    assert await tampered.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": False}}) is None

    # < 30 candles -> None
    with patch.object(adapter, "get_historical_candles", new=AsyncMock(return_value=_make_candles(10))):
        assert await adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

    # NaN candle -> None
    bad_candles = _make_candles(35)
    bad_candles[-1]["close"] = float("nan")
    with patch.object(adapter, "get_historical_candles", new=AsyncMock(return_value=bad_candles)):
        assert await adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

    # Valid visual signal in Live with matching hash
    with patch.object(adapter, "get_historical_candles", new=AsyncMock(return_value=_make_candles(40))):
        sig = await adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": False}})
    assert isinstance(sig, EdgeSignal)
    assert sig.direction == "buy"
    assert sig.entry_price is not None and sig.stop_loss is not None and sig.take_profit is not None
    assert sig.stop_loss < sig.entry_price < sig.take_profit
    assert sig.meta["orthogonal_portfolio"] is True
    assert sig.meta["is_custom_strategy"] is True
    assert sig.meta["pretrade_profile"] == "custom_certified"
    assert getattr(sig, "timeframe") == "H1"
    assert getattr(sig, "cooldown_seconds") == 7200.0

    # Python mode branches: missing code, exception, empty, wrong bar_index, bad direction, bad brackets, valid sell
    py_empty = CustomEdgeStrategyAdapter(custom_spec={"mode": "python", "cooldown_seconds": 60.0})
    assert py_empty.cooldown_seconds == 300.0
    assert py_empty.applicable_symbols == set()
    with patch.object(py_empty, "get_historical_candles", new=AsyncMock(return_value=_make_candles(35))):
        assert await py_empty.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

    py_adapter = CustomEdgeStrategyAdapter(
        custom_spec={
            "strategy_id": "cust_p1",
            "mode": "python",
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "python_code": "def on_bar(i, bars, ind): return None",
            "risk": {"sl_mode": "pct", "sl_pct": 1.0, "tp_pct": 2.0},
        }
    )
    with patch.object(py_adapter, "get_historical_candles", new=AsyncMock(return_value=_make_candles(35))):
        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(side_effect=RuntimeError("sandbox boom")),
        ):
            assert await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(return_value=[]),
        ):
            assert await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(return_value=[{"bar_index": 0, "direction": "sell"}]),
        ):
            assert await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(return_value=[{"bar_index": 34, "direction": "hold"}]),
        ):
            assert await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(
                return_value=[{"bar_index": 34, "direction": "sell", "stop_loss": 10.0, "take_profit": 20.0}]
            ),
        ):
            assert await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}}) is None

        with patch(
            "monika.application.analysis.strategies.custom_adapter.run_custom_python_strategy_sandbox",
            new=AsyncMock(return_value=[{"bar_index": 34, "direction": "sell"}]),
        ):
            sig_sell = await py_adapter.evaluate(None, "XAUUSD", {"paper_trading": {"enabled": True}})
            assert sig_sell is not None and sig_sell.direction == "sell"
            assert sig_sell.take_profit < sig_sell.entry_price < sig_sell.stop_loss


def test_custom_adapter_helpers_and_registry_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _candles_to_dataframe fallback timestamp
    df = _candles_to_dataframe([{"open": 1, "high": 2, "low": 0.5, "close": 1.5}])
    assert df is not None and len(df) == 1

    # _resolve_sl_tp branches
    assert _resolve_sl_tp(
        direction="buy", entry_price=100.0, sig_dict={"stop_loss": 95.0, "take_profit": 110.0}, risk_cfg={}, atr_val=1.0
    ) == (95.0, 110.0)
    assert _resolve_sl_tp(
        direction="sell",
        entry_price=100.0,
        sig_dict={"stop_loss": 105.0, "take_profit": 90.0},
        risk_cfg={},
        atr_val=1.0,
    ) == (105.0, 90.0)
    assert (
        _resolve_sl_tp(
            direction="buy",
            entry_price=100.0,
            sig_dict={"stop_loss": -1.0, "take_profit": 110.0},
            risk_cfg={},
            atr_val=1.0,
        )
        is None
    )
    assert (
        _resolve_sl_tp(
            direction="buy",
            entry_price=100.0,
            sig_dict={},
            risk_cfg={"sl_mode": "pct", "sl_pct": 0.0, "tp_pct": 2.0},
            atr_val=None,
        )
        is None
    )

    # load_custom_strategies_into_registry
    import asyncio

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    cspec = _make_custom_profile("custom_reg_1", "cust_reg_strat")
    save_custom_profile(cspec, path=tmp_path / "profiles" / "custom_profiles.json")

    async def _run_loader():
        assert await load_custom_strategies_into_registry(None, {"trading": {}}) == []
        mock_store = MagicMock()
        mock_store.get_custom_strategy = AsyncMock(
            side_effect=[
                None,
                {"strategy_id": "cust_reg_strat", "mode": "visual", "symbol": "XAUUSD", "timeframe": "H1"},
                {"strategy_id": "cust_uncert_strat", "mode": "visual", "symbol": "XAUUSD", "timeframe": "H1"},
            ]
        )
        with patch("monika.core.container.resolve_port", return_value=mock_store):
            loaded = await load_custom_strategies_into_registry(
                None,
                {
                    "trading": {
                        "strategy_profile": "custom_reg_1",
                        "edge_strategy": {"custom_strategy_ids": ["", "missing_s", "cust_reg_strat"]},
                    }
                },
            )
            assert loaded == ["cust_reg_strat"]
            assert "cust_reg_strat" in StrategyRegistry._registry

            loaded_builtin = await load_custom_strategies_into_registry(
                None,
                {
                    "trading": {
                        "strategy_profile": "penta_multi_asset",
                        "edge_strategy": {"custom_strategy_ids": ["cust_uncert_strat"]},
                    }
                },
            )
            assert loaded_builtin == ["cust_uncert_strat"]

    asyncio.run(_run_loader())


def test_decay_monitor_rolling_pf_slow_bleed_and_seed() -> None:
    mon = StrategyDecayMonitor()
    # L-L-L-W(+$5) slow-bleed: consecutive_losses never reaches 4, yet PF < 0.85 triggers around trade #14
    sequence = [
        (False, -20.0),
        (False, -20.0),
        (False, -20.0),
        (True, 5.0),
        (False, -20.0),
        (False, -20.0),
        (False, -20.0),
        (True, 5.0),
        (False, -20.0),
        (False, -20.0),
        (False, -20.0),
        (True, 5.0),
        (False, -20.0),
        (True, 5.0),
    ]
    for win, pnl in sequence:
        mon.record_trade_outcome("slow_bleed_strat", win=win, is_paper=False, profit=pnl)

    health = mon.get_health("slow_bleed_strat")
    assert health.state in (DecayState.MONITORING, DecayState.DECAYED, DecayState.DISABLED)
    assert "Rolling drift" in health.reason

    # Persistence cap at 20
    for i in range(25):
        mon.record_trade_outcome("cap_strat", win=True, is_paper=False, profit=float(i + 1))
    d = mon.get_health("cap_strat").to_dict()
    assert len(d["rolling_live_pnls"]) == 20
    restored = StrategyHealth.from_dict(d)
    assert len(restored.rolling_live_pnls) == 20

    # seed_certified_strategy
    h_paper = mon.seed_certified_strategy("cust_paper", live_certified=False)
    assert h_paper.state == DecayState.ACTIVE and not h_paper.is_incubation_passed
    h_live = mon.seed_certified_strategy("cust_live", live_certified=True)
    assert h_live.state == DecayState.ACTIVE and h_live.is_incubation_passed
    q_id = next(iter(QUARANTINED_STRATEGY_IDS))
    h_q = mon.seed_certified_strategy(q_id, live_certified=True)
    assert h_q.state == DecayState.DISABLED and not h_q.is_incubation_passed


@pytest.mark.asyncio
async def test_runtime_bridge_cooldown_orthogonal_preflight_reload_and_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. EdgeStrategyRunner cooldown_override clamped >= 300s
    runner = EdgeStrategyRunner(settings={"trading": {"edge_strategy": {"signal_cooldown_seconds": 3600}}})
    runner._signal_cooldowns[("cust_1", "XAUUSD")] = 1000.0
    mock_store = MagicMock()
    mock_store.list_recent_closed_positions = AsyncMock(return_value=[])
    mock_store.get_recent_strategy_analysis_time = AsyncMock(return_value=None)
    from monika.application.scheduler import edge_strategy_runner as esr_mod

    monkeypatch.setattr(esr_mod, "_risk_store", lambda: mock_store)
    assert await runner._is_in_cooldown(None, "cust_1", "XAUUSD", 1250.0, cooldown_override=60.0) is True
    assert await runner._is_in_cooldown(None, "cust_1", "XAUUSD", 1350.0, cooldown_override=60.0) is False

    # 2. _edge_strategy_evaluators orthogonal_portfolio routing
    runner._materialize_and_route = AsyncMock()
    s1 = EdgeSignal(
        strategy_id="c1",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.8,
        meta={"orthogonal_portfolio": True},
    )
    s2 = EdgeSignal(
        strategy_id="c2",
        symbol="XAUUSD",
        direction="buy",
        valid=True,
        confidence=0.7,
        meta={"orthogonal_portfolio": True},
    )
    await arbitrate_and_route_candidates(runner, AsyncMock(), "XAUUSD", [s1, s2], 2000.0, None)
    assert runner._materialize_and_route.await_count == 2

    # 3. ConfigManagementService.reload_runtime_components updates edge_strategy_runner.settings
    new_cfg = {"trading": {"decision_mode": "quant_profile"}}
    assert ConfigManagementService.reload_runtime_components(new_cfg, edge_strategy_runner=runner) is True
    assert runner.settings["trading"]["decision_mode"] == "quant_profile"

    # 4. _analysis_preflight_checks FR-5.3 Live custom profile check
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONIKA_CUSTOM_PROFILE_HMAC_SECRET", _SECRET.decode("utf-8"))
    vr = {"entry_logic": "ALL", "long_rules": [], "short_rules": []}
    ch = compute_custom_strategy_code_hash("visual", vr, "")
    cspec = _make_custom_profile("custom_live_1", "cust_live_s", code_hash=ch)
    save_custom_profile(cspec, path=tmp_path / "profiles" / "custom_profiles.json")

    adapter_cls = type(
        "CustomAdapter_cust_live_s",
        (CustomEdgeStrategyAdapter,),
        {
            "strategy_id": "cust_live_s",
            "_custom_spec": {"strategy_id": "cust_live_s", "mode": "visual", "visual_rules": vr},
        },
    )
    StrategyRegistry.register(adapter_cls, overwrite=True)

    from monika.application.execution.service.executors._analysis_preflight_checks import (
        run_preflight_eligibility_checks,
    )

    exec_self = SimpleNamespace(
        dry_run=False,
        settings={
            "trading": {
                "strategy_profile": "custom_live_1",
                "decision_mode": "quant_profile",
                "risk": {"max_open_positions": 10},
            },
            "paper_trading": {"enabled": False, "min_paper_trades_before_live": 30, "min_paper_win_rate": 0.50},
        },
        risk_gate=SimpleNamespace(max_positions=10),
        broker_adapter=None,
    )
    analysis = SimpleNamespace(
        id=1, source_strategy_id="cust_live_s", max_hold_minutes=60, generated_at=None, brief_id=None
    )
    order_store = MagicMock()
    order_store.get_paper_trade_counts = AsyncMock(return_value=SimpleNamespace(total=60, closed=60, wins=40))
    order_store.has_position_for_analysis = AsyncMock(return_value=False)
    order_store.find_high_impact_events = AsyncMock(return_value=[])
    broker_gw = MagicMock()
    broker_gw.is_live_terminal_broker = MagicMock(return_value=False)

    with (
        patch("monika.application.agent.estop.is_estop_active", return_value=False),
        patch(
            "monika.application.execution.service.order_executor.is_analysis_executed",
            return_value=False,
        ),
    ):
        res = await run_preflight_eligibility_checks(
            exec_self,
            session=None,
            analysis=analysis,
            start=datetime.now(timezone.utc),
            symbol="XAUUSD",
            decision="buy",
            is_post_release=False,
            get_session=None,
            order_store=order_store,
            broker_gateway=broker_gw,
        )
        assert res is None or (
            "insufficient_paper_trades" not in res.risk_checks_failed
            and "custom_profile_certification_failed" not in res.risk_checks_failed
        )
        assert order_store.get_paper_trade_counts.await_args.kwargs["strategy_ids"] is None

        # Fail closed when account hasn't passed FR-5.3
        order_store.get_paper_trade_counts = AsyncMock(return_value=SimpleNamespace(total=5, closed=5, wins=2))
        res_fail = await run_preflight_eligibility_checks(
            exec_self,
            session=None,
            analysis=analysis,
            start=datetime.now(timezone.utc),
            symbol="XAUUSD",
            decision="buy",
            is_post_release=False,
            get_session=None,
            order_store=order_store,
            broker_gateway=broker_gw,
        )
        assert res_fail is not None and "insufficient_paper_trades" in res_fail.risk_checks_failed

        # Fail closed when secret missing
        monkeypatch.delenv("MONIKA_CUSTOM_PROFILE_HMAC_SECRET", raising=False)
        res_nosec = await run_preflight_eligibility_checks(
            exec_self,
            session=None,
            analysis=analysis,
            start=datetime.now(timezone.utc),
            symbol="XAUUSD",
            decision="buy",
            is_post_release=False,
            get_session=None,
            order_store=order_store,
            broker_gateway=broker_gw,
        )
        assert res_nosec is not None and "custom_profile_certification_failed" in res_nosec.risk_checks_failed


def test_load_custom_profile_map_skips_blank_and_colliding_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.core.config import custom_strategy_profiles as csp_mod
    from monika.core.config._strategy_profile_catalog import StrategyProfileSpec

    monkeypatch.setattr(csp_mod, "get_data_dir", lambda: tmp_path)
    spec = _make_custom_profile(profile_id="custom_alias_demo", aliases=["", "hf9", "dup_a", "dup_a"])
    save_custom_profile(spec)
    specs, aliases = load_custom_profile_map(StrategyProfileSpec, {"hf9": "hyper_fortress_9"})
    assert "custom_alias_demo" in specs
    assert aliases["dup_a"] == "custom_alias_demo"
    assert "hf9" not in aliases
