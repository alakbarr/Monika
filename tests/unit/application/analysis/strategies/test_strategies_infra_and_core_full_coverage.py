"""Direct branch-complete coverage tests for strategies package infrastructure."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import monika.application.analysis.strategies as strategies_pkg
import monika.application.analysis.strategies.evidence_store as evidence_mod
import monika.application.analysis.strategies.pretrade_gate as pretrade_mod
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
    StrategyHealth,
    get_strategy_decay_monitor,
)
from monika.application.analysis.strategies.evidence_store import (
    EvidenceStatus,
    RegimeEvidence,
    StrategyEvidence,
    StrategyEvidenceStore,
    compute_sizing_corrected_breakeven_bps,
)
from monika.application.analysis.strategies.hypothesis_registry import (
    HypothesisRegistry,
    HypothesisStatus,
    StrategyHypothesis,
)
from monika.application.analysis.strategies.pretrade_gate import (
    _get_estimated_round_trip_cost,
    evaluate_pretrade_gate,
)
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.domain.market.candle_ring_buffer import RingBufferHub


class _DummyStrat(EdgeStrategy):
    strategy_id = "dummy_infra_test"
    applicable_symbols = {"EURUSD"}
    compatible_regimes = {"TREND", "RANGE"}
    factor_family = "trend"

    async def evaluate(self, session, symbol: str, settings: dict, as_of=None) -> EdgeSignal:
        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction="buy",
            valid=True,
            confidence=0.7,
            entry_price=1.10,
            stop_loss=1.09,
            take_profit=1.12,
        )


def _make_candles(n: int = 20, base: float = 1.10, flat: bool = False) -> list[CandleDict]:
    start = datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc)
    bars: list[CandleDict] = []
    for i in range(n):
        c_val = base if flat else base + i * 0.001
        bars.append(
            CandleDict(
                {
                    "timestamp": (start + timedelta(hours=i)).isoformat(),
                    "open": c_val,
                    "high": c_val if flat else c_val + 0.002,
                    "low": c_val if flat else c_val - 0.002,
                    "close": c_val,
                    "volume": 100.0 + i * 5.0,
                }
            )
        )
    return bars


@pytest.mark.asyncio
async def test_strategies_init_loading_and_base_strategy(db_session, monkeypatch) -> None:
    saved_registry = dict(StrategyRegistry._registry)
    saved_classes = list(strategies_pkg._BUILTIN_STRATEGY_CLASSES)
    saved_loaded = strategies_pkg._STRATEGIES_LOADED
    saved_loading = strategies_pkg._LOADING_STRATEGIES

    try:
        assert strategies_pkg.is_loading_strategies() is False

        monkeypatch.setattr(strategies_pkg, "_LOADING_STRATEGIES", True)
        strategies_pkg.load_all_strategies()
        monkeypatch.setattr(strategies_pkg, "_LOADING_STRATEGIES", False)

        orig_loaders = strategies_pkg._BUILTIN_LOADERS

        def _broken_loader() -> None:
            raise RuntimeError("loader failure")

        monkeypatch.setattr(strategies_pkg, "_BUILTIN_LOADERS", orig_loaders + (("broken_mod", _broken_loader),))
        monkeypatch.setattr(
            StrategyRegistry,
            "log_summary",
            classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("summary fail"))),
        )
        strategies_pkg.load_all_strategies(force=True)
        assert len(StrategyRegistry._registry) > 0

        StrategyRegistry._registry.clear()
        strategies_pkg.load_all_strategies(force=False)
        assert len(StrategyRegistry._registry) > 0
        strategies_pkg.load_all_strategies(force=False)
    finally:
        StrategyRegistry._registry.clear()
        StrategyRegistry._registry.update(saved_registry)
        strategies_pkg._BUILTIN_STRATEGY_CLASSES[:] = saved_classes
        strategies_pkg._STRATEGIES_LOADED = saved_loaded
        strategies_pkg._LOADING_STRATEGIES = saved_loading

    # EdgeSignal.is_executable & CandleDict edge paths
    cd = CandleDict({"close": 1.1})
    cd.open = 1.09
    assert cd["open"] == 1.09
    with pytest.raises(AttributeError):
        _ = cd.nonexistent_attr
    nan_sig = EdgeSignal("s", "EURUSD", "buy", True, float("nan"), 1.1, 1.09, 1.12)
    assert nan_sig.is_executable() is False
    bad_tp = EdgeSignal("s", "EURUSD", "buy", True, 0.8, 1.1, 1.09, 0.0)
    assert bad_tp.is_executable() is False
    parent_sig = EdgeSignal("s", "EURUSD", "buy", True, 0.8, 1.1, 1.09, 1.12, paired_leg=bad_tp)
    assert parent_sig.is_executable() is False

    # EdgeStrategy param, resolve_strategy_cfg, parse_candle_utc, ema, atr, is_enabled, regime
    nested_cfg = {"trading": {"edge_strategy": {"strategies": {"dummy_infra_test": {"k1": 42, "enabled": False}}}}}
    strat = _DummyStrat(nested_cfg)
    assert strat.param("k1") == 42
    assert strat.param("missing", 7) == 7
    assert strat.is_enabled("EURUSD") is False
    assert (
        _DummyStrat({"trading": {"edge_strategy": {"dummy_infra_test": {"enabled": True}}}}).is_enabled("EURUSD")
        is True
    )
    assert EdgeStrategy.resolve_strategy_cfg(None, "dummy") == {}
    assert EdgeStrategy.resolve_strategy_cfg({"trading": {"edge_strategy": "bad"}}, "dummy") == {}

    ai_only_strat = _DummyStrat({"trading": {"decision_mode": "ai_only"}})
    ai_only_strat.strategy_id = "connors_rsi2_equity"
    assert ai_only_strat.is_enabled("EURUSD") is False
    ai_only_strat.strategy_id = "other_id"
    assert ai_only_strat.is_enabled("EURUSD") is True

    assert EdgeStrategy.parse_candle_utc(datetime(2026, 5, 10, 0, 0)).tzinfo == timezone.utc
    assert EdgeStrategy.parse_candle_utc("not-a-date") is None
    assert EdgeStrategy.parse_candle_utc(12345) is None
    assert EdgeStrategy.compute_ema([], 10) == 0.0
    assert EdgeStrategy.compute_ema([1.0, 2.0, 3.0], 2) > 1.0
    assert EdgeStrategy.compute_atr(_make_candles(5), period=14) == 0.0
    assert EdgeStrategy.compute_atr(_make_candles(20), period=14) > 0.0

    all_reg = _DummyStrat({})
    all_reg.compatible_regimes = {"ALL"}
    assert all_reg.is_regime_compatible("CHOP") is True

    # _current_bucket_start across all timeframes
    ref = datetime(2026, 5, 10, 14, 37, 25, tzinfo=timezone.utc)
    assert EdgeStrategy._current_bucket_start(ref, "M1").second == 0
    assert EdgeStrategy._current_bucket_start(ref, "M5").minute == 35
    assert EdgeStrategy._current_bucket_start(ref, "M15").minute == 30
    assert EdgeStrategy._current_bucket_start(ref, "M30").minute == 30
    assert EdgeStrategy._current_bucket_start(ref, "H4").hour == 12
    assert EdgeStrategy._current_bucket_start(ref, "D1").hour == 0
    assert EdgeStrategy._current_bucket_start(ref, "W1").weekday() == 0
    assert EdgeStrategy._current_bucket_start(ref, "UNKNOWN_TF").second == 0

    # get_historical_candles: RingBufferHub closed_only=True/False + exception fallback + caches
    now_dt = datetime(2026, 5, 11, 14, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(clock_mod, "now", lambda: now_dt)
    hub_bars = _make_candles(25) + [
        {
            "timestamp": now_dt.isoformat(),
            "open": 1.2,
            "high": 1.21,
            "low": 1.19,
            "close": 1.205,
            "volume": 50.0,
        }
    ]
    fake_hub = SimpleNamespace(has_buffer=lambda *_a: True, get_latest_candles=lambda *_a: hub_bars)
    monkeypatch.setattr(RingBufferHub, "get_instance", classmethod(lambda cls: fake_hub))
    closed_res = await strat.get_historical_candles(db_session, "EURUSD", "H1", 26, closed_only=True)
    assert len(closed_res) == 25
    open_res = await strat.get_historical_candles(db_session, "EURUSD", "H1", 26, closed_only=False)
    assert len(open_res) == 26

    # RingBufferHub exception + cache hits & misses + candle_series_cache hit
    monkeypatch.setattr(
        RingBufferHub,
        "get_instance",
        classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("hub err"))),
    )
    future_only = [
        {"timestamp": (now_dt + timedelta(hours=2)).isoformat(), "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1}
    ]
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: None)
    hit_cache_exact = SimpleNamespace(info={"candle_cache": {("EURUSD", "H1", None, True): _make_candles(3)}})
    assert len(await strat.get_historical_candles(hit_cache_exact, "EURUSD", "H1", 2)) == 2
    assert len(await strat.get_historical_candles(hit_cache_exact, "EURUSD", "H1", 5)) == 0
    hit_cache_sym = SimpleNamespace(info={"candle_cache": {("EURUSD", "H1"): _make_candles(3)}})
    assert len(await strat.get_historical_candles(hit_cache_sym, "EURUSD", "H1", 2)) == 2
    assert len(await strat.get_historical_candles(hit_cache_sym, "EURUSD", "H1", 5)) == 0
    sess_cache = SimpleNamespace(
        info={
            "candle_cache": {
                ("EURUSD", "H1", None, True): [],
                ("EURUSD", "H1"): future_only,
            },
            "candle_series_cache": {
                ("EURUSD", "H1"): (
                    [EdgeStrategy.parse_candle_utc(c["timestamp"]) for c in _make_candles(20)],
                    tuple(_make_candles(20)),
                )
            },
        }
    )
    assert await strat.get_historical_candles(sess_cache, "EURUSD", "H1", 5, as_of=None) == []
    assert (
        await strat.get_historical_candles(
            SimpleNamespace(info={"candle_cache": {("EURUSD", "H1"): future_only}}), "EURUSD", "H1", 5, as_of=None
        )
        == []
    )
    assert await strat.get_historical_candles(sess_cache, "EURUSD", "H1", 5, as_of="bad-as-of") == []
    small_hub = SimpleNamespace(has_buffer=lambda *_a: True, get_latest_candles=lambda *_a: _make_candles(1))
    monkeypatch.setattr(RingBufferHub, "get_instance", classmethod(lambda cls: small_hub))
    assert await strat.get_historical_candles(db_session, "EURUSD", "H1", 5, as_of=None) == []
    assert len(await strat.get_historical_candles(sess_cache, "EURUSD", "H1", 5, as_of=now_dt, closed_only=True)) == 5
    series_hits = await strat.get_historical_candles(sess_cache, "EURUSD", "H1", 5, as_of=now_dt, closed_only=False)
    assert len(series_hits) == 5

    # derive_atr_brackets & build_bracket branches
    flat_c = _make_candles(5, base=1.10, flat=True)
    with pytest.raises(ValueError):
        EdgeStrategy.derive_atr_brackets(0.0, flat_c, "buy")
    with pytest.raises(ValueError):
        EdgeStrategy.derive_atr_brackets(1.1, [flat_c[0]], "buy")
    with pytest.raises(ValueError):
        EdgeStrategy.derive_atr_brackets(1.1, flat_c, "hold")
    with pytest.raises(ValueError):
        EdgeStrategy.derive_atr_brackets(1.1, flat_c, "buy", atr_multiplier_sl=0.0)
    with pytest.raises(ValueError):
        EdgeStrategy.derive_atr_brackets(0.01, flat_c, "sell", atr_multiplier_sl=50.0, risk_reward_ratio=50.0)
    sl_s, tp_s = EdgeStrategy.derive_atr_brackets(1.10, flat_c, "sell", symbol="EURUSD")
    assert sl_s > 1.10 > tp_s

    with pytest.raises(ValueError):
        EdgeStrategy.build_bracket(1.10, "buy", 0.01, atr_multiplier_sl=-1.0)
    with pytest.raises(ValueError):
        EdgeStrategy.build_bracket(1.0, "sell", 10.0, atr_multiplier_sl=1.0, risk_reward_ratio=2.0)
    bsl, btp = EdgeStrategy.build_bracket(1.10, "buy", 0.01, symbol="EURUSD")
    assert bsl < 1.10 < btp


@pytest.mark.asyncio
async def test_decay_monitor_full_branches(db_session, monkeypatch) -> None:
    StrategyDecayMonitor.reset()
    try:
        mon = get_strategy_decay_monitor()
        mon.min_incubation_trades = 2

        bad_h = StrategyHealth.from_dict({"strategy_id": "s1", "state": "INVALID_STATE", "last_evaluated": "not-iso"})
        assert bad_h.state == DecayState.ACTIVE

        assert mon.is_live_ready("unknown_s") is False
        mon.record_trade_outcome("s_inc", win=True, is_paper=True, profit=None)
        h_inc = mon.record_trade_outcome("s_inc", win=True, is_paper=True, profit=None)
        assert h_inc.is_incubation_passed is False
        mon.record_trade_outcome("s_inc", win=False, is_paper=True, profit=-1.0)
        h_inc = mon.record_trade_outcome("s_inc", win=True, is_paper=True, profit=3.0)
        assert h_inc.is_incubation_passed is True
        assert mon.is_live_ready("s_inc") is True
        assert "s_inc" in mon.strategies

        h_inc.warning_count = 2
        mon.record_trade_outcome("s_inc", win=True, is_paper=False)
        assert h_inc.warning_count == 1

        assert mon.evaluate("s_inc", []).strategy_id == "s_inc"
        monkeypatch.setattr(
            StrategyRegistry,
            "get_tier",
            classmethod(lambda cls, sid, symbol=None: StrategyTier.VALIDATED),
        )
        assert mon.is_tradeable("validated_unmon") is True
        trades = [
            SimpleNamespace(pnl=1.0),
            SimpleNamespace(pnl=1.0),
            SimpleNamespace(pnl=1.0),
            SimpleNamespace(pnl=1.0),
            "opaque_non_dict",
        ]
        ev_active = mon.evaluate("s_inc", trades, baseline_win_rate=0.5)
        assert ev_active.state == DecayState.ACTIVE

        getattr(mon, "from_dict")({"k_bad": "not_dict", "k_ok": StrategyHealth("k_ok").to_dict()})
        getattr(mon, "from_dict")(["not", "a", "dict"])
    finally:
        StrategyDecayMonitor.reset()

    mon2 = StrategyDecayMonitor()
    getattr(mon2, "from_dict")("bad")
    await mon2.save_to_db(None)
    await mon2.load_from_db(None)

    no_commit_sess = SimpleNamespace()
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: None)
    await mon2.save_to_db(no_commit_sess)

    sync_sess = SimpleNamespace(commit=lambda: None)
    await mon2.save_to_db(sync_sess)

    broken_sess = SimpleNamespace(commit=lambda: (_ for _ in ()).throw(RuntimeError("commit fail")))
    await mon2.save_to_db(broken_sess)
    assert len(mon2.strategies) == 0


@pytest.mark.asyncio
async def test_decay_evidence_and_hypothesis_branches(tmp_path, monkeypatch) -> None:
    # evidence_store: seed loading branches + store indexing + status decay + gate branches
    seed_missing = tmp_path / "missing_seed.json"
    monkeypatch.setattr(evidence_mod, "DEFAULT_EVIDENCE_SEED_FILE", seed_missing)
    assert evidence_mod._load_builtin_evidence_seed() == ()

    seed_bad = tmp_path / "bad_seed.json"
    seed_bad.write_text("{bad json", encoding="utf-8")
    monkeypatch.setattr(evidence_mod, "DEFAULT_EVIDENCE_SEED_FILE", seed_bad)
    assert evidence_mod._load_builtin_evidence_seed() == ()

    seed_dict = tmp_path / "dict_seed.json"
    seed_dict.write_text(json.dumps({"not": "list"}), encoding="utf-8")
    monkeypatch.setattr(evidence_mod, "DEFAULT_EVIDENCE_SEED_FILE", seed_dict)
    assert evidence_mod._load_builtin_evidence_seed() == ()

    seed_good = tmp_path / "good_seed.json"
    seed_good.write_text(
        json.dumps(
            [
                {
                    "strategy_id": "seeded_s",
                    "symbol": "*",
                    "timeframe": "H1",
                    "data_window_end": "2026-05-01",
                    "gross_return": 0.2,
                    "total_trades": 50,
                    "avg_position_size": 1.0,
                    "max_concurrent_positions": 1,
                    "breakeven_bps": 10.0,
                },
                {
                    "strategy_id": "seeded_new",
                    "symbol": "*",
                    "timeframe": "H1",
                    "data_window_end": "2026-05-01",
                    "gross_return": 0.2,
                    "total_trades": 50,
                    "avg_position_size": 1.0,
                    "max_concurrent_positions": 1,
                    "breakeven_bps": 10.0,
                },
            ]
        ),
        encoding="utf-8",
    )
    default_ev_file = tmp_path / "default_store.json"
    default_ev_file.write_text(
        json.dumps(
            [
                {
                    "strategy_id": "seeded_s",
                    "symbol": "*",
                    "timeframe": "H1",
                    "data_window_end": "bad-date-format",
                    "gross_return": 0.2,
                    "total_trades": 50,
                    "avg_position_size": 1.0,
                    "max_concurrent_positions": 1,
                    "breakeven_bps": 10.0,
                    "status": "BOGUS",
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(evidence_mod, "DEFAULT_EVIDENCE_SEED_FILE", seed_good)
    monkeypatch.setattr(evidence_mod, "DEFAULT_EVIDENCE_FILE", default_ev_file)

    assert compute_sizing_corrected_breakeven_bps(0.2, 0, 1.0) == 0.0
    assert compute_sizing_corrected_breakeven_bps(-0.995, 10, 1.0) == 0.0

    store_seeded = StrategyEvidenceStore(default_ev_file)
    assert store_seeded.get_evidence("seeded_s") is not None

    corrupt_file = tmp_path / "corrupt_ev.json"
    corrupt_file.write_text("{corrupt", encoding="utf-8")
    store = StrategyEvidenceStore(corrupt_file)

    fresh_dt = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ev_empty_sym = store.record_evidence("idx_s", "", "H1", fresh_dt, 0.2, 10)
    assert ev_empty_sym.symbol == ""
    store.record_evidence("single_only", "EURUSD", "H1", fresh_dt, 0.2, 20)
    assert store.is_strategy_eligible_to_trade("single_only", symbol="CHFUSD")[0] is False
    store.record_evidence("idx_pair", "GBPUSD", "H1", fresh_dt, 0.2, 10)
    store.record_evidence("idx_pair", "EURUSD", "H1", fresh_dt, 0.2, 20)
    store.record_evidence("idx_pair", "AUDUSD", "H1", fresh_dt, 0.2, 10)
    store.record_evidence("idx_pair", "MULTI", "H1", fresh_dt, 0.2, 5)
    store.record_evidence("idx_pair", "USDJPY", "H1", fresh_dt, 0.2, 5)

    with pytest.raises(ValueError):
        store.record_evidence("bad_dt", "EURUSD", "H1", "not-a-date", 0.2, 10)

    aging_dt = (datetime.now(timezone.utc) - timedelta(days=100)).strftime("%Y-%m-%d")
    ev_aging = store.record_evidence("aging_s", "EURUSD", "H1", aging_dt, 0.2, 10)
    assert ev_aging.status == EvidenceStatus.AGING

    neg_ret = store.record_evidence("neg_s", "EURUSD", "H1", fresh_dt, -0.1, 10)
    assert neg_ret.breakeven_bps == 0.0
    assert store.is_strategy_eligible_to_trade("neg_s")[0] is False
    assert store.validate_strategy_for_trade("neg_s")[0] is False

    unrel = store.record_evidence(
        "unrel_s",
        "EURUSD",
        "H1",
        fresh_dt,
        0.5,
        20,
        regime_metrics={
            "ALL": {"sharpe": 1.0, "win_rate": 0.6, "profit_factor": 1.4, "trades": 20, "is_reliable": False}
        },
    )
    assert unrel.strategy_id == "unrel_s"
    assert store.is_strategy_eligible_to_trade("unrel_s")[0] is False

    sub_pf = store.record_evidence(
        "sub_pf",
        "EURUSD",
        "H1",
        fresh_dt,
        0.5,
        20,
        regime_metrics={
            "ALL": {"sharpe": 0.5, "win_rate": 0.4, "profit_factor": 0.8, "trades": 10, "is_reliable": True},
        },
    )
    assert sub_pf.strategy_id == "sub_pf"
    assert store.is_strategy_eligible_to_trade("sub_pf", min_breakeven_bps=1.0)[0] is False

    bad_reg = store.record_evidence(
        "bad_reg_s",
        "EURUSD",
        "H1",
        datetime.now(timezone.utc),
        0.5,
        20,
        regime_metrics={
            "ALL": {"sharpe": 1.2, "win_rate": 0.55, "profit_factor": 1.5, "trades": 20, "is_reliable": True},
            "TRENDING": {"sharpe": 0.2, "win_rate": 0.2, "profit_factor": 0.7, "trades": 6, "is_reliable": True},
            "RANGING": {"sharpe": 1.2, "win_rate": 0.5, "profit_factor": 1.2, "trades": 6, "is_reliable": True},
            "LOW_TRADES": {"sharpe": 1.2, "win_rate": 0.5, "profit_factor": 1.2, "trades": 2, "is_reliable": True},
        },
    )
    assert bad_reg.status == EvidenceStatus.FRESH
    assert store.update_decay_statuses() == 0
    assert store.validate_strategy_for_trade("bad_reg_s", regime="LOW_TRADES", symbol="EURUSD")[0] is True
    assert store.validate_strategy_for_trade("bad_reg_s", regime="TRENDING", symbol="EURUSD")[0] is False
    assert store.validate_strategy_for_trade("bad_reg_s", regime="ALL", symbol="EURUSD")[0] is True
    assert store.validate_strategy_for_trade("bad_reg_s", regime="RANGING", symbol="EURUSD")[0] is True
    assert store.validate_strategy_for_trade("aging_s", regime="TRENDING", symbol="EURUSD")[0] is True

    # update_decay_statuses transition
    store._store["bad_reg_s:EURUSD"].data_window_end = "2020-01-01"
    assert store.update_decay_statuses() >= 1

    # _save error path
    monkeypatch.setattr(Path, "replace", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
    store._save()

    # hypothesis_registry full coverage
    @dataclass
    class _PlainDC:
        x: int

    class _Color(Enum):
        RED = "red"

    class _WithDict:
        def to_dict(self) -> dict[str, int]:
            return {"ok": 1}

    corrupt_hyp = tmp_path / "bad_hyp.json"
    corrupt_hyp.write_text("{bad", encoding="utf-8")
    monkeypatch.undo()  # restore Path.replace first, then re-set evidence/hyp error only where tested
    hreg = HypothesisRegistry(corrupt_hyp)

    bad_h_model = StrategyHypothesis.from_dict({"status": "NOPE"})
    assert bad_h_model.status == HypothesisStatus.EXPLORING

    h1 = hreg.register(
        "momentum breakout thesis",
        "close > high",
        ["EURUSD"],
        generation=1,
    )
    assert hreg.register("momentum breakout thesis", "close > high", ["EURUSD"]).hypothesis_id == h1.hypothesis_id
    assert hreg.update_status("missing_id", HypothesisStatus.TESTING) is None
    hreg.update_status(
        h1.hypothesis_id,
        HypothesisStatus.INCUBATING,
        backtest_run_id="bt-9",
        metrics={
            "dt": datetime(2026, 5, 1, tzinfo=timezone.utc),
            "col": _Color.RED,
            "dc": _PlainDC(x=3),
            "tup": (1, 2),
            "wd": _WithDict(),
        },
    )
    assert hreg.is_duplicate_or_rejected("!!")[0] is False
    assert hreg.is_duplicate_or_rejected("completely unrelated phrase")[0] is False
    assert len(hreg.get_by_status(HypothesisStatus.INCUBATING)) == 1

    assert hreg.record_paper_trade("missing_id", True) is None
    h2 = hreg.register("second thesis", "rsi < 20", ["GBPUSD"])
    hreg.record_paper_trade(h2.hypothesis_id, True)  # EXPLORING status skips INCUBATING check
    hreg.record_paper_trade(h1.hypothesis_id, False, required_incubation_trades=1, min_incubation_win_rate=0.5)
    assert h1.status == HypothesisStatus.REJECTED
    assert hreg.is_duplicate_or_rejected("something distinct", similarity_threshold=0.7)[0] is False

    # _concept_similarity empty branch + _save error
    from monika.application.analysis.strategies.hypothesis_registry import _concept_similarity

    assert _concept_similarity(set(), {"abc"}) == 0.0
    monkeypatch.setattr(Path, "replace", lambda *_a: (_ for _ in ()).throw(OSError("disk err")))
    hreg._save()


@pytest.mark.asyncio
async def test_pretrade_gate_and_registry_full_branches(db_session, tmp_path, monkeypatch) -> None:
    # _get_estimated_round_trip_cost branches
    assert _get_estimated_round_trip_cost("AAPL.US", 100.0) >= 0.02
    assert _get_estimated_round_trip_cost("EUR/USD", 1.1) > 0
    assert _get_estimated_round_trip_cost("EURUSDpro", 1.1) > 0
    assert _get_estimated_round_trip_cost("MY_EURUSD_X", 1.1) > 0
    assert _get_estimated_round_trip_cost("ZZZUNKNOWN", 2.0) > 0
    assert _get_estimated_round_trip_cost("ZZZUNKNOWN", 0.0) == 0.0002

    # Rollover: crypto exempt, tz-aware rollover deadzone, naive as_of
    aware_roll_dt = datetime(2026, 5, 10, 22, 0, tzinfo=timezone.utc)
    assert (await evaluate_pretrade_gate(db_session, "BTCUSD", {}, as_of=aware_roll_dt))[0] is True
    assert (await evaluate_pretrade_gate(db_session, "EURUSD", {}, as_of=aware_roll_dt))[0] is False
    naive_ok_dt = datetime(2026, 5, 10, 12, 0)
    ok_simple, msg_simple = await evaluate_pretrade_gate(db_session, "EURUSD", {}, as_of=naive_ok_dt)
    assert ok_simple is True and msg_simple == "ok"

    # Non-toxic profile skipping chop/VP/ADX + toxic strategy/pair + invalid sl_dist + ValueError on float()
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: None)
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "EURUSD",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("smc_fvg", "EURUSD", "buy", True, 0.8, meta={"pretrade_profile": "equity_d1_mr"}),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "EURUSD",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "br_none",
                "EURUSD",
                "buy",
                True,
                0.8,
                factor_family="breakout",
                meta={"pretrade_profile": "equity_d1_mr"},
            ),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "EURUSD",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("liquidity_sweep", "EURUSD", "buy", True, 0.8),
        )
    )[0] is False
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "GBPUSD",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("london_trend_breakout", "GBPUSD", "buy", True, 0.8),
        )
    )[0] is False
    assert (
        await evaluate_pretrade_gate(
            db_session, "EURUSD", {}, as_of=naive_ok_dt, signal=EdgeSignal("good", "EURUSD", "buy", True, 0.8, 1.1, 1.1)
        )
    )[0] is False
    bad_num_val = SimpleNamespace(v="bad")
    bad_num_sig = EdgeSignal("good", "EURUSD", "buy", True, 0.8, bad_num_val.v, bad_num_val.v)

    monkeypatch.setattr(pretrade_mod, "compute_bollinger_donchian_chop", AsyncMock(return_value={"chop_block": False}))
    monkeypatch.setattr(pretrade_mod, "compute_volume_profile", AsyncMock(return_value={"error": "vp down"}))
    monkeypatch.setattr(pretrade_mod, "classify_market_regime", AsyncMock(return_value={"adx": None}))
    assert (await evaluate_pretrade_gate(db_session, "USDCHF", {}, strategy_type="trend", as_of=naive_ok_dt))[
        0
    ] is False

    monkeypatch.setattr(
        pretrade_mod,
        "compute_volume_profile",
        AsyncMock(side_effect=[{"error": "vp down"}, {"regime": "imbalanced"}, {"regime": "balanced"}]),
    )
    monkeypatch.setattr(
        pretrade_mod,
        "classify_market_regime",
        AsyncMock(return_value={"adx": 30.0}),
    )
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: None)

    assert (
        await evaluate_pretrade_gate(
            db_session,
            "EURUSD",
            {"trading": {"edge_strategy": {"volume_profile": {"required": True}}}},
            strategy_type="trend",
            as_of=naive_ok_dt,
            signal=bad_num_sig,
        )
    )[0] is False
    assert (await evaluate_pretrade_gate(db_session, "USDCHF", {}, strategy_type="mean_reversion", as_of=naive_ok_dt))[
        0
    ] is False
    assert (await evaluate_pretrade_gate(db_session, "USDCHF", {}, strategy_type="trend", as_of=naive_ok_dt))[
        0
    ] is False
    monkeypatch.setattr(pretrade_mod, "compute_volume_profile", AsyncMock(return_value={"regime": "neutral"}))
    monkeypatch.setattr(pretrade_mod, "classify_market_regime", AsyncMock(return_value={"adx": 10.0}))
    assert (await evaluate_pretrade_gate(db_session, "USDCHF", {}, strategy_type="trend", as_of=naive_ok_dt))[
        0
    ] is False
    monkeypatch.setattr(pretrade_mod, "classify_market_regime", AsyncMock(return_value={"adx": 30.0}))

    # Microstructure physics filters (trend_trailing, trend, breakout, MR, tri_convergent, exception)
    base_bars = [{"open": 1.10, "high": 1.105, "low": 1.095, "close": 1.10, "volume": 100.0} for _ in range(18)]
    huge_bar = [{"open": 1.10, "high": 1.16, "low": 1.10, "close": 1.159, "volume": 300.0}]
    port_micro = SimpleNamespace(get_ohlcv_bars=AsyncMock(return_value=base_bars + huge_bar))
    monkeypatch.setattr("monika.domain.ports.analysis_repository.get_analysis_data_port", lambda *_a: port_micro)

    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("tsm_momentum", "USDCHF", "buy", True, 0.8, 1.1, 1.0, factor_family="trend"),
        )
    )[0] is False
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("custom_t", "USDCHF", "buy", True, 0.8, 1.1, 1.0, factor_family="trend"),
        )
    )[0] is False

    mod_bars = [{"open": 1.10, "high": 1.105, "low": 1.095, "close": 1.10, "volume": 100.0} for _ in range(18)] + [
        {"open": 1.10, "high": 1.106, "low": 1.098, "close": 1.105, "volume": 100.0}
    ]
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=mod_bars))
    # Anti-chase bias > 2.0 ATR with close far from avg
    far_bars = mod_bars[:-1] + [{"open": 1.15, "high": 1.152, "low": 1.148, "close": 1.151, "volume": 100.0}]
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=far_bars))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("custom_t", "USDCHF", "buy", True, 0.8, 1.15, 1.10, factor_family="trend"),
        )
    )[0] is False

    # Breakout tiny SL & low conviction
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "london_trend_breakout", "USDCHF", "buy", True, 0.8, 1.10, 1.0999, factor_family="breakout"
            ),
        )
    )[0] is False
    low_conv = base_bars + [{"open": 1.105, "high": 1.106, "low": 1.098, "close": 1.099, "volume": 100.0}]
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=low_conv))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("br_none_micro", "USDCHF", "buy", True, 0.8, None, None, factor_family="breakout"),
        )
    )[0] is False
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("br_x", "USDCHF", "buy", True, 0.8, 1.10, 1.05, factor_family="breakout"),
        )
    )[0] is False

    # Mean reversion extreme marubozu + blowoff
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=base_bars + huge_bar))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("mr_x", "USDCHF", "buy", True, 0.8, 1.10, 1.05, factor_family="mean_reversion"),
        )
    )[0] is False
    blowoff_bar = [{"open": 1.10, "high": 1.112, "low": 1.099, "close": 1.111, "volume": 500.0}]
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=base_bars + blowoff_bar))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("mr_x", "USDCHF", "buy", True, 0.8, 1.10, 1.05, factor_family="mean_reversion"),
        )
    )[0] is False

    # Tri-convergent vol out of bounds + exhaustion
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=base_bars + blowoff_bar))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "tri_convergent_alpha", "USDCHF", "buy", True, 0.8, 1.10, 1.05, factor_family="tri_convergent"
            ),
        )
    )[0] is False
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=far_bars))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "tri_convergent_alpha", "USDCHF", "buy", True, 0.8, 1.15, 1.10, factor_family="tri_convergent"
            ),
        )
    )[0] is False

    # Passing microstructure checks for tsm_momentum, trend, breakout, tri_convergent
    calm_bar = {"open": 1.100, "high": 1.106, "low": 1.098, "close": 1.103, "volume": 100.0}
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(return_value=base_bars + [calm_bar]))
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("tsm_momentum", "USDCHF", "buy", True, 0.8, 1.103, 1.08, factor_family="trend"),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("custom_t", "USDCHF", "buy", True, 0.8, 1.103, 1.08, factor_family="trend"),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "london_trend_breakout", "USDCHF", "buy", True, 0.8, 1.103, 1.101, factor_family="breakout"
            ),
        )
    )[0] is False
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("br_ok", "USDCHF", "buy", True, 0.8, 1.103, 1.08, factor_family="breakout"),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal(
                "tri_convergent_alpha", "USDCHF", "buy", True, 0.8, 1.103, 1.08, factor_family="tri_convergent"
            ),
        )
    )[0] is True
    assert (
        await evaluate_pretrade_gate(
            db_session,
            "USDCHF",
            {},
            as_of=naive_ok_dt,
            signal=EdgeSignal("mr_ok", "USDCHF", "buy", True, 0.8, 1.103, 1.08, factor_family="mean_reversion"),
        )
    )[0] is True

    # Microstructure exception branch
    monkeypatch.setattr(port_micro, "get_ohlcv_bars", AsyncMock(side_effect=RuntimeError("micro fail")))
    ok_ex, _ = await evaluate_pretrade_gate(
        db_session,
        "USDCHF",
        {},
        as_of=naive_ok_dt,
        signal=EdgeSignal("eq", "USDCHF", "buy", True, 0.8, 1.1, 1.05, meta={"pretrade_profile": "equity_d1_mr"}),
    )
    assert ok_ex is True
