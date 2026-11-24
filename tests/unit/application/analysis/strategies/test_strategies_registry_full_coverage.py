"""Direct branch-complete coverage tests for StrategyRegistry."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import monika.application.analysis.strategies as strategies_pkg
import monika.application.analysis.strategies.registry as registry_mod
import monika.core.primitives.clock as clock_mod
from monika.application.analysis.strategies.base_strategy import (
    CandleDict,
    EdgeSignal,
    EdgeStrategy,
    StrategyTier,
)
from monika.application.analysis.strategies.decay_monitor import (
    DecayState,
    StrategyDecayMonitor,
    get_strategy_decay_monitor,
)
from monika.application.analysis.strategies.registry import StrategyRegistry


class _GlobalStrat(EdgeStrategy):
    strategy_id = "custom_global_strat"
    applicable_symbols = set()
    compatible_regimes = {"TREND"}
    factor_family = "mean_reversion"

    @property
    def broken_prop(self) -> int:
        return 1

    @broken_prop.setter
    def broken_prop(self, _v: int) -> None:
        raise RuntimeError("prop readonly")

    def set_parameters(self, _params: dict) -> None:
        raise RuntimeError("set_parameters err")

    async def evaluate(self, session, symbol: str, settings: dict, as_of=None, current_regime=None) -> EdgeSignal:
        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="buy",
            valid=True,
            confidence=0.75,
            entry_price=0.0,
            stop_loss=None,
            take_profit=None,
            factor_family="mean_reversion",
        )


class _KwargsInitStrat(EdgeStrategy):
    strategy_id = "kw_init_strat"
    compatible_regimes = {"ALL"}

    def __init__(self, *, flag: bool = True) -> None:
        self.settings = {}
        self.cfg = {}
        self.flag = flag

    async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
        return EdgeSignal("kw_init_strat", symbol, "buy", True, 0.7, 1.10, 1.09, 1.12, factor_family="trend")


class _NoArgStrat(EdgeStrategy):
    strategy_id = "noarg_strat"
    compatible_regimes = {"ALL"}

    def __init__(self) -> None:
        self.settings = {}
        self.cfg = {}

    def evaluate(self, session, symbol: str, settings: dict, as_of=None) -> EdgeSignal:
        if as_of is not None:
            raise TypeError("force fallback")
        return EdgeSignal("mock_returned_id", symbol, "buy", True, 0.7, 1.10, 1.09, 1.12)


class _SynStubStrat(EdgeStrategy):
    strategy_id = "syn_stub_strat"
    compatible_regimes = {"ALL"}

    async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="buy",
            valid=True,
            confidence=0.8,
            entry_price=1.10,
            stop_loss=1.09,
            take_profit=1.12,
            tags=["synthesized_alpha"],
        )


@pytest.mark.asyncio
async def test_registry_metadata_tier_params_and_load_dynamic(tmp_path, monkeypatch) -> None:
    saved_reg = dict(StrategyRegistry._registry)
    saved_dyn = dict(StrategyRegistry._dynamic_params)
    saved_sym = dict(StrategyRegistry._dynamic_symbol_params)
    saved_blk = set(StrategyRegistry._blacklisted_ids)
    saved_tc = dict(StrategyRegistry._tier_cache)
    saved_ic = dict(StrategyRegistry._instance_cache)
    saved_loaded = strategies_pkg._STRATEGIES_LOADED
    StrategyDecayMonitor.reset()

    try:
        _ = StrategyRegistry.SYNTHESIZED_DIR
        StrategyRegistry._tier_cache = {
            "s1": (1.0, StrategyTier.VALIDATED),
            ("s1", "EURUSD"): (1.0, StrategyTier.VALIDATED),
            ("s2", "EURUSD"): (1.0, StrategyTier.VALIDATED),
        }
        StrategyRegistry.invalidate_tier_cache("s1")
        assert ("s2", "EURUSD") in StrategyRegistry._tier_cache
        assert ("s1", "EURUSD") not in StrategyRegistry._tier_cache
        StrategyRegistry.invalidate_tier_cache()
        assert StrategyRegistry._tier_cache == {}

        decay_mon = get_strategy_decay_monitor()
        h_dis = decay_mon.get_health("disabled_strat")
        h_dis.state = DecayState.DISABLED
        assert StrategyRegistry.get_tier("disabled_strat") == StrategyTier.QUARANTINED

        monkeypatch.setattr("monika.domain.ports.get_default_evidence_store", lambda: None)
        assert StrategyRegistry.get_tier("custom_global_strat") == StrategyTier.EXPERIMENTAL
        decay_mon.get_health("pending_inc_strat").is_incubation_passed = False
        monkeypatch.setattr(
            "monika.domain.ports.get_default_evidence_store",
            lambda: SimpleNamespace(is_strategy_eligible_to_trade=lambda *_a, **_k: (True, "ok")),
        )
        assert StrategyRegistry.get_tier("pending_inc_strat") == StrategyTier.EXPERIMENTAL
        monkeypatch.setattr(
            "monika.domain.ports.get_default_evidence_store",
            lambda: (_ for _ in ()).throw(RuntimeError("ev fail")),
        )
        assert StrategyRegistry.get_tier("custom_global_strat") == StrategyTier.EXPERIMENTAL

        StrategyRegistry._registry.clear()
        StrategyRegistry.register(_GlobalStrat, overwrite=True)
        with pytest.raises(ValueError):
            StrategyRegistry.register(_GlobalStrat, overwrite=False)

        total, counts = StrategyRegistry.get_strategy_counts()
        assert total == 1 and counts["GLOBAL"] == 1

        StrategyRegistry._registry.clear()
        orig_ensure = StrategyRegistry._ensure_loaded
        monkeypatch.setattr(StrategyRegistry, "_ensure_loaded", classmethod(lambda cls: None))
        StrategyRegistry.log_summary()
        monkeypatch.setattr(StrategyRegistry, "_ensure_loaded", orig_ensure)

        StrategyRegistry._registry.clear()
        monkeypatch.setattr(strategies_pkg, "_LOADING_STRATEGIES", True)
        assert StrategyRegistry.list_strategies() == []

        saved_bcls = list(strategies_pkg._BUILTIN_STRATEGY_CLASSES)
        strategies_pkg._BUILTIN_STRATEGY_CLASSES[:] = [_GlobalStrat]
        strategies_pkg._STRATEGIES_LOADED = True
        monkeypatch.setattr(strategies_pkg, "_LOADING_STRATEGIES", False)
        assert StrategyRegistry.list_all() == ["custom_global_strat"]
        strategies_pkg._BUILTIN_STRATEGY_CLASSES[:] = saved_bcls

        StrategyRegistry._registry.clear()
        StrategyRegistry.register(_GlobalStrat)

        # _validate_dynamic_params & _apply_dynamic_params_to_strategy & hot_reload
        assert StrategyRegistry._validate_dynamic_params({"_bad": 1, "evaluate": 2, "enabled": True, "ok": 5}) == {
            "enabled": True,
            "ok": 5,
        }
        g_inst = _GlobalStrat({})
        StrategyRegistry._apply_dynamic_params_to_strategy(g_inst, {})
        StrategyRegistry._apply_dynamic_params_to_strategy(g_inst, {"broken_prop": 2})
        getattr(StrategyRegistry, "hot_reload")("custom_global_strat", "not_dict")
        StrategyRegistry.hot_reload("custom_global_strat", {"_bad": 1})

        # load_dynamic_parameters rich DB rows
        now_dt = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(clock_mod, "now", lambda: now_dt)

        fake_root = tmp_path / "repo"
        q_dir = fake_root / "archive" / "strategies" / "quarantine"
        q_dir.mkdir(parents=True)
        (q_dir / "q_file_strat.py").write_text("# q", encoding="utf-8")
        monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: fake_root)

        rt_dir = tmp_path / "rt_syn"
        rt_dir.mkdir(parents=True)
        static_dir = tmp_path / "static_syn"
        static_dir.mkdir(parents=True)
        (static_dir / "heal_static.py").write_text("class HealStatic: pass", encoding="utf-8")
        (rt_dir / "heal_read_err.py").mkdir()  # reading directory triggers OSError
        (rt_dir / "heal_none.py").write_text("# uncompilable", encoding="utf-8")
        (static_dir / "heal_nosym.py").write_text("class HealStatic: pass", encoding="utf-8")

        monkeypatch.setattr(StrategyRegistry, "SYNTHESIZED_DIR", rt_dir)
        monkeypatch.setattr(registry_mod, "get_static_strategies_dir", lambda: static_dir)

        class _HealedCls(EdgeStrategy):
            strategy_id = "heal_static"

            async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
                return EdgeSignal("heal_static", symbol, "sell", False, 0.0)

        class _FakeSynthSched:
            def __init__(self, _s: dict) -> None:
                pass

            def compile_strategy_class(self, code: str, cls_name: str):
                if cls_name == "GoodNoSymCls":
                    return type(
                        "GoodNoSymCls", (EdgeStrategy,), {"strategy_id": "good_nosym", "evaluate": _HealedCls.evaluate}
                    )
                if "HealStatic" in code:
                    return _HealedCls
                return None

        monkeypatch.setattr(
            "monika.application.scheduler.strategy_synthesis_scheduler.StrategySynthesisScheduler",
            _FakeSynthSched,
        )

        assert StrategyRegistry.get("custom_global_strat") is _GlobalStrat
        StrategyRegistry._apply_dynamic_params_to_strategy(SimpleNamespace(), {"x": 1})
        StrategyRegistry.hot_reload("custom_global_strat", {"ok": 2}, symbol="EURUSD")

        # Configure health statuses in decay_monitor
        decay_mon.get_health("s_disabled").state = DecayState.DISABLED
        setattr(decay_mon.get_health("s_degraded"), "state", SimpleNamespace(value="degraded"))
        setattr(decay_mon.get_health("s_inc"), "state", SimpleNamespace(value="incubating"))

        rows_params = [
            {"key": "", "value": "{}"},
            {"key": "strategy_params_single", "value": json.dumps({"ok": 1})},
            {"key": "strategy_params_globalonly", "value": json.dumps([1, 2])},
            {"key": "strategy_params_badjson", "value": "{bad"},
            {"key": "strategy_params_custom_global_EURUSD", "value": json.dumps({"ok": 9})},
        ]
        rows_alphas = [
            {"key": "candidate_alpha_1", "value": ""},
            {"key": "candidate_alpha_ignored", "value": json.dumps({"status": "REJECTED"})},
            {
                "key": "candidate_alpha_2",
                "value": json.dumps(
                    {
                        "status": "ACCEPTED",
                        "hypothesis": {
                            "strategy_type": "custom_global_strat",
                            "symbol": "EURUSD",
                            "parameters": {"p": 1},
                        },
                    }
                ),
            },
            {
                "key": "candidate_alpha_2b",
                "value": json.dumps(
                    {"status": "ACCEPTED", "hypothesis": {"strategy_type": "", "symbol": "EURUSD", "parameters": {}}}
                ),
            },
            {"key": "candidate_alpha_3", "value": "{bad"},
        ]
        rows_synths = [
            {"key": "syn_empty", "value": ""},
            {"key": "syn_badjson", "value": "{bad"},
            {"key": "syn_noname", "value": json.dumps({"sharpe_ratio": 1.0})},
            {
                "key": "syn_deg",
                "value": json.dumps(
                    {"strategy_id": "s_degraded", "symbol": "EURUSD", "python_code": "pass", "class_name": "X"}
                ),
            },
            {
                "key": "syn_inc",
                "value": json.dumps(
                    {"strategy_id": "s_inc", "symbol": "EURUSD", "python_code": "pass", "class_name": "X"}
                ),
            },
            {
                "key": "syn_qfile",
                "value": json.dumps(
                    {"strategy_id": "q_file_strat", "symbol": "EURUSD", "python_code": "pass", "class_name": "X"}
                ),
            },
            {
                "key": "syn_dis",
                "value": json.dumps(
                    {"strategy_id": "s_disabled", "symbol": "EURUSD", "python_code": "pass", "class_name": "X"}
                ),
            },
            {
                "key": "syn_stub",
                "value": json.dumps(
                    {
                        "strategy_id": "mock_stub_1",
                        "symbol": "EURUSD",
                        "python_code": 'direction="buy" confidence=0.8',
                        "class_name": "MockStub",
                    }
                ),
            },
            {
                "key": "syn_good_1",
                "value": json.dumps(
                    {
                        "strategy_id": "good_nosym",
                        "python_code": "class X: pass",
                        "class_name": "GoodNoSymCls",
                        "sharpe_ratio": 2.0,
                    }
                ),
            },
            {
                "key": "syn_good_sym",
                "value": json.dumps(
                    {
                        "strategy_id": "good_withsym",
                        "symbol": "GBPUSD",
                        "python_code": "class X: pass",
                        "class_name": "GoodNoSymCls",
                        "sharpe_ratio": 2.1,
                    }
                ),
            },
            {"key": "syn_nocode", "value": json.dumps({"strategy_id": "no_code_id", "symbol": "EURUSD"})},
            {
                "key": "syn_stub_ok",
                "value": json.dumps(
                    {
                        "strategy_id": "mock_stub_ok",
                        "symbol": "EURUSD",
                        "python_code": 'direction="buy" confidence=0.8',
                        "class_name": "MockStub",
                    }
                ),
            },
            {
                "key": "syn_heal",
                "value": json.dumps(
                    {
                        "strategy_id": "heal_static",
                        "symbol": "EURUSD",
                        "python_code": "broken",
                        "class_name": "HealStatic",
                        "sharpe_ratio": 1.5,
                    }
                ),
            },
            {
                "key": "syn_heal_nosym",
                "value": json.dumps(
                    {
                        "strategy_id": "heal_nosym",
                        "python_code": "broken",
                        "class_name": "HealStatic",
                        "sharpe_ratio": 1.4,
                    }
                ),
            },
            {
                "key": "syn_heal_none",
                "value": json.dumps(
                    {
                        "strategy_id": "heal_none",
                        "symbol": "EURUSD",
                        "python_code": "broken",
                        "class_name": "HealNoneCls",
                        "sharpe_ratio": 1.3,
                    }
                ),
            },
            {
                "key": "syn_read_err",
                "value": json.dumps(
                    {
                        "strategy_id": "heal_read_err",
                        "symbol": "EURUSD",
                        "python_code": "broken",
                        "class_name": "ReadErr",
                        "sharpe_ratio": 1.2,
                    }
                ),
            },
            {
                "key": "syn_missing_disk",
                "value": json.dumps(
                    {
                        "strategy_id": "missing_disk",
                        "symbol": "EURUSD",
                        "python_code": "broken",
                        "class_name": "MissDisk",
                        "sharpe_ratio": 1.1,
                    }
                ),
            },
            {
                "key": "syn_explode",
                "value": json.dumps(
                    {"strategy_id": "exp_sym", "symbol": "EURUSD", "python_code": "x", "class_name": 123}
                ),
            },
        ]

        async def _list_cfg(prefix: str, as_of=None):
            if prefix == "strategy_params_":
                return rows_params
            if prefix == "candidate_alpha_":
                return rows_alphas
            return rows_synths

        port = SimpleNamespace(
            list_system_configs_by_prefix=_list_cfg,
            delete_system_config=AsyncMock(side_effect=[RuntimeError("purge err"), None]),
            set_system_config=AsyncMock(),
        )
        monkeypatch.setattr(registry_mod, "get_analysis_data_port", lambda *_a: port)
        sess_dyn = SimpleNamespace(commit=AsyncMock())
        await StrategyRegistry.load_dynamic_parameters(sess_dyn)
        # Re-run heal_static with a session lacking .commit to cover no-commit branch
        StrategyRegistry._registry.pop("heal_static", None)
        port_nocommit = SimpleNamespace(
            list_system_configs_by_prefix=AsyncMock(
                side_effect=[
                    [],
                    [],
                    [
                        {
                            "key": "st",
                            "value": json.dumps(
                                {
                                    "strategy_id": "mock_nocommit",
                                    "symbol": "EURUSD",
                                    "python_code": 'direction="buy" confidence=0.8',
                                    "class_name": "MockNC",
                                }
                            ),
                        },
                        {
                            "key": "h",
                            "value": json.dumps(
                                {
                                    "strategy_id": "heal_static",
                                    "symbol": "GBPUSD",
                                    "python_code": "broken",
                                    "class_name": "HealStatic",
                                }
                            ),
                        },
                    ],
                ]
            ),
            delete_system_config=AsyncMock(),
            set_system_config=AsyncMock(),
        )
        monkeypatch.setattr(registry_mod, "get_analysis_data_port", lambda *_a: port_nocommit)
        await StrategyRegistry.load_dynamic_parameters(SimpleNamespace())
        monkeypatch.setattr(registry_mod, "get_analysis_data_port", lambda *_a: None)
        assert isinstance(await StrategyRegistry.load_dynamic_parameters(SimpleNamespace()), dict)

        StrategyRegistry._registry.pop("heal_static", None)
        port_syncc = SimpleNamespace(
            list_system_configs_by_prefix=AsyncMock(
                side_effect=[
                    [],
                    [],
                    [
                        {
                            "key": "st2",
                            "value": json.dumps(
                                {
                                    "strategy_id": "mock_syncc",
                                    "symbol": "EURUSD",
                                    "python_code": 'direction="buy" confidence=0.8',
                                    "class_name": "MockSC",
                                }
                            ),
                        },
                        {
                            "key": "h2",
                            "value": json.dumps(
                                {
                                    "strategy_id": "heal_static",
                                    "symbol": "AUDUSD",
                                    "python_code": "broken",
                                    "class_name": "HealStatic",
                                }
                            ),
                        },
                    ],
                ]
            ),
            delete_system_config=AsyncMock(),
            set_system_config=AsyncMock(),
        )
        monkeypatch.setattr(registry_mod, "get_analysis_data_port", lambda *_a: port_syncc)
        await StrategyRegistry.load_dynamic_parameters(SimpleNamespace(commit=lambda: None))

        # Hit MAX_SYNTHESIZED_PER_SYMBOL & decay_mon load_from_db exception & outer load_dynamic_parameters exception
        StrategyRegistry.MAX_SYNTHESIZED_PER_SYMBOL = 1
        monkeypatch.setattr(
            "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor",
            lambda: (_ for _ in ()).throw(RuntimeError("decay err")),
        )
        rows_synths_quota = [
            {
                "key": "syn_q",
                "value": json.dumps(
                    {
                        "strategy_id": "heal_static_q",
                        "symbol": "EURUSD",
                        "python_code": "broken",
                        "class_name": "HealStatic",
                    }
                ),
            },
        ]
        # Reuse existing compiled class with MAX_SYNTHESIZED_PER_SYMBOL=0 so quota skip runs immediately
        StrategyRegistry.MAX_SYNTHESIZED_PER_SYMBOL = 0
        port2 = SimpleNamespace(
            list_system_configs_by_prefix=AsyncMock(side_effect=[[], [], rows_synths_quota]),
            delete_system_config=AsyncMock(),
            set_system_config=AsyncMock(),
        )
        monkeypatch.setattr(registry_mod, "get_analysis_data_port", lambda *_a: port2)
        await StrategyRegistry.load_dynamic_parameters(sess_dyn)

        monkeypatch.setattr(
            registry_mod, "get_analysis_data_port", lambda *_a: (_ for _ in ()).throw(RuntimeError("outer err"))
        )
        await StrategyRegistry.load_dynamic_parameters(sess_dyn)
    finally:
        StrategyRegistry._registry.clear()
        StrategyRegistry._registry.update(saved_reg)
        StrategyRegistry._dynamic_params = saved_dyn
        StrategyRegistry._dynamic_symbol_params = saved_sym
        StrategyRegistry._blacklisted_ids = saved_blk
        StrategyRegistry._tier_cache = saved_tc
        StrategyRegistry._instance_cache = saved_ic
        StrategyRegistry.MAX_SYNTHESIZED_PER_SYMBOL = 5
        strategies_pkg._STRATEGIES_LOADED = saved_loaded
        StrategyDecayMonitor.reset()


@pytest.mark.asyncio
async def test_registry_evaluate_all_and_evaluate_strategy_full(monkeypatch) -> None:
    saved_reg = dict(StrategyRegistry._registry)
    saved_dyn = dict(StrategyRegistry._dynamic_params)
    saved_sym = dict(StrategyRegistry._dynamic_symbol_params)
    saved_blk = set(StrategyRegistry._blacklisted_ids)
    saved_ic = dict(StrategyRegistry._instance_cache)
    saved_last = StrategyRegistry._last_load_time
    StrategyDecayMonitor.reset()

    try:
        StrategyRegistry._registry.clear()
        StrategyRegistry._instance_cache.clear()
        StrategyRegistry._dynamic_params.clear()
        StrategyRegistry._dynamic_symbol_params.clear()

        class _BadRetStrat(EdgeStrategy):
            strategy_id = "bad_ret"
            compatible_regimes = {"ALL"}

            async def evaluate(self, session, symbol: str, settings: dict):
                return "not_an_edge_signal"

        class _NoHistStrat:
            strategy_id = "no_hist_sig"
            factor_family = "trend"

            def is_enabled(self, _sym: str) -> bool:
                return True

            async def evaluate(self, session, symbol: str, settings: dict):
                return EdgeSignal("no_hist_sig", symbol, "buy", True, 0.7, None, None, None)

        class _SqlAlchemyBoom(Exception):
            pass

        _SqlAlchemyBoom.__module__ = "sqlalchemy.exc"

        class _SqlBoomStrat(EdgeStrategy):
            strategy_id = "sql_boom"
            compatible_regimes = {"ALL"}

            async def evaluate(self, session, symbol: str, settings: dict):
                raise _SqlAlchemyBoom("db err")

        class _HistValidStrat(EdgeStrategy):
            strategy_id = "hist_valid"
            compatible_regimes = {"ALL"}
            factor_family = "trend"

            async def get_historical_candles(
                self,
                session,
                symbol: str,
                timeframe: str = "H1",
                limit: int = 100,
                as_of=None,
                closed_only: bool = True,
            ):
                return [
                    CandleDict(
                        {"timestamp": "2026-05-10T00:00:00Z", "open": 1.1, "high": 1.12, "low": 1.09, "close": 1.11}
                    ),
                    CandleDict(
                        {"timestamp": "2026-05-10T01:00:00Z", "open": 1.11, "high": 1.13, "low": 1.10, "close": 1.12}
                    ),
                ]

            async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
                return EdgeSignal("hist_valid", symbol, "buy", True, 0.85, 0.0, None, None)

        class _HistFailStrat(_HistValidStrat):
            strategy_id = "hist_fail"

            async def get_historical_candles(self, *a, **k):
                raise RuntimeError("candles fail")

        class _DisabledStrat(EdgeStrategy):
            strategy_id = "disabled_strat_eval"
            compatible_regimes = {"ALL"}

            def is_enabled(self, _sym: str) -> bool:
                return False

            async def evaluate(self, session, symbol: str, settings: dict):
                return EdgeSignal(self.strategy_id, symbol, None, False, 0.0)

        class _InvalidSigStrat(EdgeStrategy):
            strategy_id = "invalid_sig_strat"
            compatible_regimes = {"ALL"}

            async def evaluate(self, session, symbol: str, settings: dict):
                return EdgeSignal(self.strategy_id, symbol, None, False, 0.0)

        class _NoArgAsyncFallback(EdgeStrategy):
            strategy_id = "noarg_async_fb"
            compatible_regimes = {"ALL"}

            def evaluate(self, session, symbol: str, settings: dict, as_of=None):
                if as_of is not None:
                    raise TypeError("sync fallback async")

                async def _coro() -> EdgeSignal:
                    return EdgeSignal("mock_returned_id", symbol, "buy", True, 0.7, 1.10, 1.09, 1.12)

                return _coro()

        class _SlOnlyStrat(_HistValidStrat):
            strategy_id = "sl_only_strat"

            async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
                return EdgeSignal(self.strategy_id, symbol, "buy", True, 0.85, None, 1.08, 1.15)

        class _TpSetStrat(_HistValidStrat):
            strategy_id = "tp_set_strat"

            async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
                return EdgeSignal(self.strategy_id, symbol, "buy", True, 0.85, 1.11, None, 1.15)

        class _EmptyCandlesStrat(EdgeStrategy):
            strategy_id = "empty_candles_strat"
            compatible_regimes = {"ALL"}

            async def get_historical_candles(self, *_a, **_k):
                return []

            async def evaluate(self, session, symbol: str, settings: dict) -> EdgeSignal:
                return EdgeSignal(self.strategy_id, symbol, "buy", True, 0.85, 1.10, None, None)

        reg_map: dict = StrategyRegistry._registry
        reg_map["none_callable"] = lambda *_a: None
        reg_map["kw_init_strat"] = _KwargsInitStrat
        reg_map["noarg_async_fb"] = _NoArgAsyncFallback
        reg_map["noarg_strat"] = _NoArgStrat
        reg_map["syn_stub_strat"] = _SynStubStrat
        reg_map["bad_ret"] = _BadRetStrat
        reg_map["no_hist_sig"] = _NoHistStrat
        reg_map["sql_boom"] = _SqlBoomStrat
        reg_map["hist_valid"] = _HistValidStrat
        reg_map["hist_fail"] = _HistFailStrat
        reg_map["custom_global_strat"] = _GlobalStrat

        class _QuarantinedEvalStrat(_GlobalStrat):
            strategy_id = "smc_fvg"

        reg_map["smc_fvg"] = _QuarantinedEvalStrat
        reg_map["disabled_strat_eval"] = _DisabledStrat
        reg_map["invalid_sig_strat"] = _InvalidSigStrat
        reg_map["sl_only_strat"] = _SlOnlyStrat
        reg_map["tp_set_strat"] = _TpSetStrat
        reg_map["empty_candles_strat"] = _EmptyCandlesStrat
        reg_map["non_call_inst_all"] = _NoArgStrat()

        decay_m = get_strategy_decay_monitor()
        for active_sid in (
            "none_callable",
            "kw_init_strat",
            "noarg_async_fb",
            "noarg_strat",
            "syn_stub_strat",
            "bad_ret",
            "no_hist_sig",
            "sql_boom",
            "hist_valid",
            "hist_fail",
            "custom_global_strat",
            "disabled_strat_eval",
            "invalid_sig_strat",
            "sl_only_strat",
            "tp_set_strat",
            "empty_candles_strat",
            "non_call_inst_all",
            "non_call_inst",
            "non_call_plain",
            "non_call_no_cfg",
        ):
            decay_m.get_health(active_sid).state = DecayState.ACTIVE

        StrategyRegistry._dynamic_params["hist_valid"] = {"foo": 1}
        StrategyRegistry._dynamic_symbol_params[("hist_valid", "EURUSD")] = {"bar": 2}

        sess_exec = SimpleNamespace(
            execute=lambda *_a: None,
            rollback=lambda: (_ for _ in ()).throw(RuntimeError("rb fail")),
        )
        sess_async_rb = SimpleNamespace(execute=lambda *_a: None, rollback=AsyncMock())
        sess_no_exec = SimpleNamespace()

        async def _fail_dyn(_s):
            raise RuntimeError("dyn fail")

        monkeypatch.setattr(StrategyRegistry, "load_dynamic_parameters", _fail_dyn)
        # Validate tier branch for hist_valid
        monkeypatch.setattr(
            StrategyRegistry,
            "get_tier",
            classmethod(
                lambda cls, sid, symbol=None: (
                    StrategyTier.VALIDATED if sid == "hist_valid" else StrategyTier.EXPERIMENTAL
                )
            ),
        )

        # First run with settings={} so _KwargsInitStrat hits **settings branch!
        res1 = await StrategyRegistry.evaluate_all(
            sess_exec, "EURUSD", {}, force_reload=True, current_regime="RANGE", as_of="2026-05-10"
        )
        assert any(s.strategy_id == "hist_valid" for s in res1)

        # Second run with settings={"x": 1} & uncached _NoArgStrat & async rollback session
        StrategyRegistry._instance_cache.pop(_NoArgStrat, None)
        decay_m.get_health("bad_ret").state = DecayState.DISABLED
        res2 = await StrategyRegistry.evaluate_all(
            sess_async_rb, "EURUSD", {"x": 1}, force_reload=False, current_regime="TREND"
        )
        assert len(res2) >= 1

        sess_sync_rb = SimpleNamespace(execute=lambda *_a: None, rollback=lambda: None)
        res3 = await StrategyRegistry.evaluate_all(
            sess_sync_rb, "EURUSD", {"x": 1}, force_reload=False, current_regime="TREND"
        )
        assert len(res3) >= 1

        # evaluate_strategy full paths
        assert await StrategyRegistry.evaluate_strategy("unknown_id", sess_exec, "EURUSD", {}) is None
        assert await StrategyRegistry.evaluate_strategy("smc_fvg", sess_exec, "EURUSD", {}) is None

        decay_m.get_health("hist_valid").state = DecayState.DISABLED
        assert await StrategyRegistry.evaluate_strategy("hist_valid", sess_exec, "EURUSD", {}) is None
        decay_m.get_health("hist_valid").state = DecayState.ACTIVE

        reg_map["non_call_inst"] = _NoArgStrat()
        reg_map["non_call_plain"] = SimpleNamespace(
            evaluate=lambda *_a: EdgeSignal("non_call_plain", "EURUSD", "buy", True, 0.7, 1.1, 1.09, 1.12)
        )
        reg_map["non_call_no_cfg"] = SimpleNamespace(
            settings={},
            evaluate=lambda *_a: EdgeSignal("non_call_no_cfg", "EURUSD", "buy", True, 0.7, 1.1, 1.09, 1.12),
        )
        StrategyRegistry._dynamic_params["non_call_plain"] = {"foo": 1}
        StrategyRegistry._dynamic_symbol_params[("non_call_plain", "EURUSD")] = {"bar": 2}

        assert await StrategyRegistry.evaluate_strategy("none_callable", sess_no_exec, "EURUSD", {}) is None
        assert await StrategyRegistry.evaluate_strategy("kw_init_strat", sess_exec, "EURUSD", {}) is not None
        assert (
            await StrategyRegistry.evaluate_strategy(
                "noarg_strat", sess_no_exec, "EURUSD", {"x": 1}, as_of="2026-05-10"
            )
            is not None
        )
        assert (
            await StrategyRegistry.evaluate_strategy(
                "custom_global_strat", sess_no_exec, "EURUSD", {}, current_regime="RANGE"
            )
            is None
        )
        assert (
            await StrategyRegistry.evaluate_strategy(
                "custom_global_strat", sess_no_exec, "EURUSD", {}, current_regime="TREND"
            )
            is not None
        )
        assert await StrategyRegistry.evaluate_strategy("non_call_inst", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("non_call_plain", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("non_call_no_cfg", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("no_hist_sig", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("sl_only_strat", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("tp_set_strat", sess_no_exec, "EURUSD", {}) is not None
        assert await StrategyRegistry.evaluate_strategy("empty_candles_strat", sess_no_exec, "EURUSD", {}) is not None
        sig_hv = await StrategyRegistry.evaluate_strategy(
            "hist_valid", sess_exec, "EURUSD", {}, force_reload=True, as_of="2026-05-10"
        )
        assert sig_hv is not None and sig_hv.stop_loss is not None
        assert await StrategyRegistry.evaluate_strategy("hist_fail", sess_no_exec, "EURUSD", {}) is not None

        async def _ok_dyn(_s):
            return {}

        monkeypatch.setattr(StrategyRegistry, "load_dynamic_parameters", _ok_dyn)
        StrategyRegistry._last_load_time = 0.0
        assert (
            await StrategyRegistry.evaluate_strategy("hist_valid", sess_exec, "EURUSD", {}, force_reload=False)
            is not None
        )
        assert (
            await StrategyRegistry.evaluate_strategy("hist_valid", sess_exec, "EURUSD", {}, force_reload=False)
            is not None
        )
    finally:
        StrategyRegistry._registry.clear()
        StrategyRegistry._registry.update(saved_reg)
        StrategyRegistry._dynamic_params = saved_dyn
        StrategyRegistry._dynamic_symbol_params = saved_sym
        StrategyRegistry._blacklisted_ids = saved_blk
        StrategyRegistry._instance_cache = saved_ic
        StrategyRegistry._last_load_time = saved_last
        StrategyDecayMonitor.reset()
