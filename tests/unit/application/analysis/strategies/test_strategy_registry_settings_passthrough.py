"""Regression tests verifying StrategyRegistry threads caller settings without synchronous settings.yaml disk reloads."""

from __future__ import annotations

from contextlib import asynccontextmanager
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.calculators import technical_regime_calculator as trc_mod
from monika.application.analysis.strategies import custom_adapter as custom_adapter_mod
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy, StrategyTier
from monika.application.analysis.strategies.decay_monitor import get_strategy_decay_monitor
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.application.scheduler import edge_strategy_runner as esr_mod
from monika.application.scheduler.edge_strategy_runner import EdgeStrategyRunner
from monika.core.container import ServiceContainer, get_container


class _StubStrategy(EdgeStrategy):
    strategy_id = "stub_passthrough_strat"
    applicable_symbols = {"EURUSD"}

    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = settings or {}
        self.cfg: dict[str, Any] = {}

    async def evaluate(self, session: Any, symbol: str, settings: dict[str, Any]) -> EdgeSignal | None:
        return None


@pytest.mark.asyncio
async def test_registry_and_runner_forward_settings_without_disk_yaml_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """evaluate_all, evaluate_strategy, and EdgeStrategyRunner must avoid load_all_config() every ~63s."""
    saved_reg = dict(StrategyRegistry._registry)
    saved_dyn = dict(StrategyRegistry._dynamic_params)
    saved_sym = dict(StrategyRegistry._dynamic_symbol_params)
    saved_blk = set(StrategyRegistry._blacklisted_ids)
    saved_ic = dict(StrategyRegistry._instance_cache)
    saved_last = StrategyRegistry._last_load_time
    try:
        StrategyRegistry._registry.clear()
        StrategyRegistry._dynamic_params.clear()
        StrategyRegistry._dynamic_symbol_params.clear()
        StrategyRegistry._blacklisted_ids.clear()
        StrategyRegistry._registry["stub_passthrough_strat"] = _StubStrategy
        StrategyRegistry._instance_cache.clear()
        StrategyRegistry._last_load_time = 0.0

        cfg: dict[str, Any] = {"trading": {"edge_strategy": {"custom_strategy_ids": []}}}
        sess = SimpleNamespace(execute=lambda *_a: None)
        fake_port = SimpleNamespace(list_system_configs_by_prefix=AsyncMock(return_value=[]))
        monkeypatch.setattr(
            "monika.application.analysis.strategies.registry.get_analysis_data_port",
            lambda _s: fake_port,
        )
        monkeypatch.setattr(get_strategy_decay_monitor(), "is_tradeable", lambda _sid: True)

        orig_load_custom = custom_adapter_mod.load_custom_strategies_into_registry
        seen_settings: list[Any] = []

        async def _spy_load_custom(session: Any, settings: Any = None) -> list[str]:
            seen_settings.append(settings)
            return await orig_load_custom(session, settings=settings)

        monkeypatch.setattr(custom_adapter_mod, "load_custom_strategies_into_registry", _spy_load_custom)

        with patch(
            "monika.core.config.settings.load_all_config",
            side_effect=AssertionError("unexpected settings.yaml disk reload"),
        ):
            # 1. evaluate_all forwards settings -> zero disk reloads
            res_all = await StrategyRegistry.evaluate_all(sess, "EURUSD", cfg, force_reload=True)
            assert res_all == []
            assert len(seen_settings) == 1

            # 2. evaluate_strategy forwards settings -> zero disk reloads
            res_single = await StrategyRegistry.evaluate_strategy(
                "stub_passthrough_strat", sess, "EURUSD", cfg, force_reload=True
            )
            assert res_single is None
            assert len(seen_settings) == 2

            # 3. EdgeStrategyRunner.reload_strategies_from_db forwards self.settings -> zero disk reloads
            runner = EdgeStrategyRunner(cfg, market_data_scheduler=MagicMock())
            reloaded = await runner.reload_strategies_from_db(sess)
            assert reloaded == {}
            assert len(seen_settings) == 3

        assert seen_settings == [cfg, cfg, cfg]

        # 4. Direct call with settings=None falls back cleanly to load_all_config() returning empty
        with patch(
            "monika.core.config.settings.load_all_config",
            return_value={"trading": {"edge_strategy": {}}},
        ) as mock_load_cfg:
            res_default = await StrategyRegistry.load_dynamic_parameters(sess)
            assert isinstance(res_default, dict)
            mock_load_cfg.assert_called_once()
        assert seen_settings == [cfg, cfg, cfg, None]

        # 5. Legacy 1-arg test patch on load_dynamic_parameters still works via _call_load_dynamic_parameters
        seen: list[Any] = []

        async def _legacy_one_arg(s: Any) -> dict[str, dict[str, Any]]:
            seen.append(s)
            return {"legacy": {"k": 1}}

        monkeypatch.setattr(StrategyRegistry, "load_dynamic_parameters", _legacy_one_arg)
        out_legacy = await StrategyRegistry._call_load_dynamic_parameters(sess, settings=cfg)
        assert out_legacy == {"legacy": {"k": 1}} and seen == [sess]
    finally:
        StrategyRegistry._registry.clear()
        StrategyRegistry._registry.update(saved_reg)
        StrategyRegistry._dynamic_params = saved_dyn
        StrategyRegistry._dynamic_symbol_params = saved_sym
        StrategyRegistry._blacklisted_ids = saved_blk
        StrategyRegistry._instance_cache = saved_ic
        StrategyRegistry._last_load_time = saved_last


@pytest.mark.asyncio
async def test_edge_strategy_runner_honors_signal_cooldown_attribute(monkeypatch: pytest.MonkeyPatch) -> None:
    """Signal-level cooldown_seconds takes precedence and custom strategy timeframes join freshness checks."""

    class _CustomTfStub(EdgeStrategy):
        strategy_id = "cust_tf_stub"
        applicable_symbols = {"EURUSD"}
        timeframe = "H1"
        _custom_spec = {"strategy_id": "cust_tf_stub"}

        async def evaluate(self, session: Any, symbol: str, settings: dict[str, Any]) -> EdgeSignal | None:
            return None

    class _CustomDupTfStub(EdgeStrategy):
        strategy_id = "cust_dup_tf_stub"
        applicable_symbols = {"EURUSD"}
        timeframe = "H4"
        _custom_spec = {"strategy_id": "cust_dup_tf_stub"}

        async def evaluate(self, session: Any, symbol: str, settings: dict[str, Any]) -> EdgeSignal | None:
            return None

    orig_container = get_container()
    saved_reg = dict(StrategyRegistry._registry)
    try:
        StrategyRegistry._registry["cust_tf_stub"] = _CustomTfStub
        StrategyRegistry._registry["cust_dup_tf_stub"] = _CustomDupTfStub
        ServiceContainer.reset()
        c = get_container()
        fake_tx = SimpleNamespace()

        @asynccontextmanager
        async def _open_tx(*, read_only: bool = False) -> AsyncIterator[Any]:
            yield fake_tx

        fake_risk_store = SimpleNamespace(
            open_tx=_open_tx,
            list_active_symbol_slots=AsyncMock(
                return_value=SimpleNamespace(blocked_slots=set(), legacy_block_all=False)
            ),
            get_system_config_value=AsyncMock(return_value=None),
            list_recent_closed_positions=AsyncMock(return_value=[]),
            get_recent_strategy_analysis_time=AsyncMock(return_value=None),
        )
        c.register_instance("scheduler_risk_store", fake_risk_store)
        monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_k: fake_risk_store)

        freshness_mock = AsyncMock(return_value={"errors": []})
        monkeypatch.setattr(esr_mod, "validate_data_freshness", freshness_mock)
        monkeypatch.setattr(trc_mod, "classify_market_regime", AsyncMock(return_value={"regime": "TREND"}))
        monkeypatch.setattr(get_strategy_decay_monitor(), "is_tradeable", lambda _sid: True)
        monkeypatch.setattr(
            StrategyRegistry, "get_tier", classmethod(lambda cls, _sid, symbol=None: StrategyTier.VALIDATED)
        )
        sig = EdgeSignal(
            strategy_id="cd_attr_strat",
            symbol="EURUSD",
            direction="buy",
            valid=True,
            confidence=0.8,
            cooldown_seconds=600.0,
        )
        monkeypatch.setattr(
            StrategyRegistry,
            "evaluate_all",
            classmethod(AsyncMock(return_value=[sig])),
        )
        gate_mock = AsyncMock(return_value=(False, "blocked_test"))
        monkeypatch.setattr(esr_mod, "evaluate_pretrade_gate", gate_mock)

        runner = EdgeStrategyRunner(
            settings={
                "trading": {
                    "decision_mode": "hybrid_optimal",
                    "asset_universe": ["EURUSD"],
                    "edge_strategy": {"signal_cooldown_seconds": 300},
                }
            }
        )
        # 400s elapsed < 600.0s signal cooldown_seconds (would have expired under runner's 300s default)
        runner._signal_cooldowns[("cd_attr_strat", "EURUSD")] = time.time() - 400.0
        await runner.run_once()
        assert freshness_mock.await_args is not None
        tfs = freshness_mock.await_args.kwargs["timeframes"]
        assert "H4" in tfs and "H1" in tfs and tfs.count("H4") == 1
        gate_mock.assert_not_awaited()
    finally:
        StrategyRegistry._registry.clear()
        StrategyRegistry._registry.update(saved_reg)
        ServiceContainer._instance = orig_container
