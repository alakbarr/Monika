"""Honest full-coverage tests for application/analysis/arbitration modules."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from monika.application.analysis.arbitration import ArbitrationResult, SignalArbitrator
from monika.application.analysis.arbitration.arbitration_weights import compute_empirical_arbitrator_weights
from monika.domain.ports import analysis_repository as analysis_repo_mod


class _ArbitrationPort:
    def __init__(self, pairs=None, paper_trades=None, trade_outcomes=None, raise_pt: bool = False):
        self._pairs = pairs or []
        self._pt = paper_trades or []
        self._to = trade_outcomes or []
        self._raise_pt = raise_pt

    async def get_closed_trades_with_analyses(self, limit: int = 30, as_of=None):
        return self._pairs

    async def get_paper_trades(self, status: str = "closed", limit: int = 60):
        if self._raise_pt:
            raise RuntimeError("paper trades query failure")
        return self._pt

    async def get_trade_outcomes(self, limit: int = 60):
        return self._to


def test_arbitration_result_properties() -> None:
    res = ArbitrationResult(
        symbol="EURUSD",
        decision="buy",
        confidence=0.81,
        risk_multiplier=1.1,
        selected_source="concordant",
        arbitration_reason="aligned",
        meta={"conflict_detected": True},
    )
    assert res.final_direction == "buy"
    assert res.final_confidence == 0.81
    assert res.reasoning == "aligned"
    assert res.conflict_detected is True


@pytest.mark.asyncio
async def test_compute_empirical_weights_and_multiplier_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await compute_empirical_arbitrator_weights(None, 0.45, 0.55) == (0.45, 0.55)

    # Sparse (<8 brier) + None analysis item
    sparse_pairs = [
        {
            "trade": {
                "symbol": "EURUSD",
                "exit_reason": "sl_hit",
                "pnl_pct": -1.0,
                "decision_source": "strategy_runner",
                "confidence": "bad" if i < 5 else 0.5,
            },
            "analysis": None if i == 9 else {"confidence": float("nan") if i < 5 else 0.5, "source_strategy_id": None},
        }
        for i in range(10)
    ]
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(pairs=sparse_pairs))
    wq_sparse, wl_sparse = await compute_empirical_arbitrator_weights(object(), symbol="EURUSD")
    assert 0.20 <= wq_sparse <= 0.80 and abs(wq_sparse + wl_sparse - 1.0) < 1e-3

    # Full >= 8 entries: mixed outcomes (not 3-streak), non-quant record, strategy_confidence=NaN
    pairs_win = []
    for i in range(14):
        if i == 13:
            ana = None
        else:
            ana = {
                "confidence": "bad" if i == 3 else (float("nan") if i == 4 else 0.85),
                "source_strategy_id": "donchian_h1" if i < 6 else None,
                "strategy_confidence": "bad" if i == 0 else (float("nan") if i == 1 else (None if i >= 6 else 0.80)),
            }
        pairs_win.append(
            {
                "trade": {
                    "symbol": "EURUSD" if i % 2 == 0 else "GBPUSD",
                    "exit_reason": "sl_hit" if i == 1 else "tp_hit",
                    "pnl_pct": -0.5 if i == 1 else 1.2,
                    "decision_source": "manual" if i == 12 else ("strategy_runner" if i >= 6 else "quant"),
                    "confidence": float("nan") if i == 7 else (0.75 if i >= 6 else None),
                },
                "analysis": ana,
            }
        )
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(pairs=pairs_win))
    wq_mix, _ = await compute_empirical_arbitrator_weights(object(), symbol="EURUSD")
    assert 0.20 <= wq_mix <= 0.80

    # All-winning streak (>= 3 top wins)
    pairs_all_win = [
        {
            "trade": {"symbol": "EURUSD", "exit_reason": "tp_hit", "pnl_pct": 1.0, "decision_source": "quant"},
            "analysis": {"confidence": 0.8, "source_strategy_id": "donchian_h1", "strategy_confidence": 0.8},
        }
        for _ in range(12)
    ]
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(pairs=pairs_all_win))
    wq_win, wl_win = await compute_empirical_arbitrator_weights(object(), symbol="EURUSD")
    assert 0.20 <= wq_win <= 0.80

    # Losing streaks (all first 3 losses) for both LLM & Quant
    pairs_loss = [
        {
            "trade": {
                "symbol": "EURUSD",
                "exit_reason": "sl_hit",
                "pnl_pct": -1.0,
                "decision_source": "quant",
                "confidence": 0.8,
            },
            "analysis": {"confidence": 0.9, "source_strategy_id": "donchian_h1", "strategy_confidence": 0.8},
        }
        for _ in range(12)
    ]
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(pairs=pairs_loss))
    wq_loss, _ = await compute_empirical_arbitrator_weights(object(), symbol="EURUSD")
    assert 0.20 <= wq_loss <= 0.80

    # Empirical concordant multiplier branches
    arb = SignalArbitrator()
    assert await arb._get_empirical_concordant_multiplier(None, default_mult=1.15) == 1.15

    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: None)
    assert await arb._get_empirical_concordant_multiplier(object(), default_mult=1.15) == 1.15

    high_pt = [{"decision_source": "concordant", "exit_reason": "tp_hit", "pnl_pct": 1.0} for _ in range(16)]
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(paper_trades=high_pt))
    assert await arb._get_empirical_concordant_multiplier(object(), default_mult=1.10, max_mult=1.25) > 1.10

    med_to = [{"decision_source": "concordant", "was_profitable": i < 9} for i in range(16)]
    monkeypatch.setattr(
        analysis_repo_mod,
        "get_analysis_data_port",
        lambda s: _ArbitrationPort(paper_trades=[], trade_outcomes=med_to),
    )
    assert await arb._get_empirical_concordant_multiplier(object(), default_mult=1.15) == 1.15

    poor_to = [{"decision_source": "concordant", "was_profitable": i < 2} for i in range(16)]
    monkeypatch.setattr(
        analysis_repo_mod,
        "get_analysis_data_port",
        lambda s: _ArbitrationPort(paper_trades=[], trade_outcomes=poor_to),
    )
    assert await arb._get_empirical_concordant_multiplier(object(), default_mult=1.15) == 1.00

    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort(raise_pt=True))
    assert await arb._get_empirical_concordant_multiplier(object(), default_mult=1.15) == 1.15


@pytest.mark.asyncio
async def test_arbitration_concordant_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "monika.application.calibration.confidence_calibrator.get_calibrated_confidence",
        lambda s, conf: _async_val(conf),
    )
    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_trading_event_store", lambda: None)

    arb = SignalArbitrator(
        arbitration_cfg={
            "dynamic_bayesian_boost": True,
            "empirical_joint_pooling": False,
            "dynamic_brier_weighting": False,
            "dynamic_concordant_multiplier": True,
            "concordant_boost_conf": 0.05,
        }
    )

    # Opposing open_position + non-dict item + other symbol + same direction + ATR gap guard picking Quant levels
    res_quant_levels = await arb.arbitrate(
        session=object(),
        symbol="EURUSD",
        quant_signal=SimpleNamespace(
            direction="buy",
            strategy_id="donchian_h1",
            confidence=0.80,
            valid=True,
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1150,
            meta={"atr": 0.0040},
        ),
        llm_decision={
            "decision": "buy",
            "confidence": 0.50,
            "entry_price": 1.1100,
            "stop_loss": 1.1000,
            "take_profit": 1.1150,
        },
        open_positions=[
            "not_dict",
            {"symbol": "GBPUSD", "direction": "sell"},
            {"symbol": "EURUSD", "direction": "buy"},
            {"symbol": "EURUSD", "direction": "sell"},
        ],
    )
    assert res_quant_levels.selected_source == "concordant" and res_quant_levels.meta["level_source"] == "quant"

    # Non-list open_positions + ATR gap guard selecting LLM levels (llm_rr > quant_rr and entry_gap <= gap_thresh*2)
    arb_bay = SignalArbitrator(
        arbitration_cfg={
            "dynamic_bayesian_boost": True,
            "empirical_joint_pooling": True,
            "dynamic_brier_weighting": False,
            "dynamic_concordant_multiplier": False,
            "concordant_boost_conf": 0.05,
        }
    )
    monkeypatch.setattr(analysis_repo_mod, "get_analysis_data_port", lambda s: _ArbitrationPort())
    res_llm_levels = await arb_bay.arbitrate(
        session=object(),
        symbol="EURUSD",
        quant_signal={
            "direction": "buy",
            "strategy_id": "donchian_h1",
            "confidence": 0.75,
            "valid": True,
            "entry_price": 1.1000,
            "stop_loss": 1.0900,
            "take_profit": 1.1050,
            "meta": {"atr": 0.0100},
        },
        llm_decision={
            "decision": "buy",
            "confidence": 0.55,
            "entry_price": 1.1060,
            "stop_loss": 1.1040,
            "take_profit": 1.1200,
        },
        open_positions="not_a_list",
    )
    assert res_llm_levels.selected_source == "concordant" and res_llm_levels.meta["level_source"] == "llm"

    # Small gap (entry_gap <= gap_threshold) with l_conf < 0.60 skips ATR gap guard cleanly
    res_small_gap = await arb_bay.arbitrate(
        session=None,
        symbol="EURUSD",
        quant_signal={
            "direction": "buy",
            "strategy_id": "donchian_h1",
            "confidence": 0.75,
            "valid": True,
            "entry_price": 1.1000,
            "stop_loss": 1.0900,
            "take_profit": 1.1200,
            "meta": {"atr": 0.0100},
        },
        llm_decision={
            "decision": "buy",
            "confidence": 0.55,
            "entry_price": 1.1001,
            "stop_loss": 1.0900,
            "take_profit": 1.1200,
        },
    )
    assert res_small_gap.selected_source == "concordant" and res_small_gap.meta["level_source"] == "llm"

    # No quant_entry (llm_entry == 0 or quant_entry == 0) + zero take_profit -> skips BracketOptimizer then hits geometry violation in entry
    res_no_entry = await arb_bay.arbitrate(
        session=None,
        symbol="EURUSD",
        quant_signal={"direction": "buy", "strategy_id": "donchian_h1", "confidence": 0.80, "valid": True},
        llm_decision={"decision": "buy", "confidence": 0.80, "entry_price": 1.10, "stop_loss": 1.09},
    )
    assert res_no_entry.decision == "buy"

    # High dynamic boost >= 0.70 both + BracketOptimizer valid=False inside concordant
    res_bracket_reject = await arb_bay.arbitrate(
        session=object(),
        symbol="EURUSD",
        quant_signal={
            "direction": "buy",
            "strategy_id": "donchian_h1",
            "confidence": 0.80,
            "valid": True,
            "entry_price": 1.1000,
            "stop_loss": 1.1050,
            "take_profit": 1.1010,
            "meta": {"atr": 0.005},
        },
        llm_decision={
            "decision": "buy",
            "confidence": 0.80,
            "entry_price": 1.1000,
            "stop_loss": 1.1050,
            "take_profit": 1.1010,
        },
    )
    assert res_bracket_reject.decision == "wait"

    class _BrokenOptimizer:
        def optimize(self, **kwargs):
            raise RuntimeError("optimizer broken")

    monkeypatch.setattr("monika.domain.execution.bracket_optimizer.BracketOptimizer", _BrokenOptimizer)
    res_bracket_err = await arb_bay.arbitrate(
        session=None,
        symbol="EURUSD",
        quant_signal={
            "direction": "buy",
            "strategy_id": "donchian_h1",
            "confidence": 0.80,
            "valid": True,
            "entry_price": 1.1000,
            "stop_loss": 1.0900,
            "take_profit": 1.1200,
        },
        llm_decision={
            "decision": "buy",
            "confidence": 0.80,
            "entry_price": 1.1000,
            "stop_loss": 1.0900,
            "take_profit": 1.1200,
        },
    )
    assert res_bracket_err.decision == "wait"


@pytest.mark.asyncio
async def test_arbitration_conflicts_entry_and_signal_arbitrator_full(monkeypatch: pytest.MonkeyPatch) -> None:
    class _EventStoreOK:
        @staticmethod
        async def emit(**kwargs):
            return None

    class _EventStoreFail:
        @staticmethod
        async def emit(**kwargs):
            raise RuntimeError("emit err")

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_trading_event_store", lambda: _EventStoreOK)
    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: None)

    arb = SignalArbitrator(settings={"trading": {"decision_mode": ""}})

    # Empty / str regime / kwargs regime / invalid quant_signals type / non-directional quant
    assert (await arb.arbitrate(None, "EURUSD", regime_info="ranging")).selected_source == "fail_closed_exhausted"
    assert (
        await arb.arbitrate(None, "EURUSD", market_regime="trending_bullish")
    ).selected_source == "fail_closed_exhausted"
    assert (await arb.arbitrate(None, "EURUSD", quant_signals="not_a_list")).selected_source == "fail_closed_exhausted"
    assert (
        await arb.arbitrate(None, "EURUSD", quant_signals=[{"direction": "wait", "confidence": "bad", "valid": True}])
    ).selected_source == "quant"

    # Standalone quant guards + object quant_signal without dict meta + list/tuple WFE & Sharpe + sub-baseline sharpe
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "confidence": 0.8, "valid": True, "meta": {"is_quarantined": True}},
        )
    ).selected_source == "quarantine_suppression"
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "confidence": 0.8, "valid": True, "meta": {"is_incubating": True}},
        )
    ).selected_source == "incubation_gate"

    res_obj_q = await arb.arbitrate(
        object(),
        "EURUSD",
        vix_level=28.0,
        quant_signal=SimpleNamespace(
            direction="buy",
            strategy_id="alpha_ok",
            confidence=0.80,
            valid=True,
            entry_price="$1.1000",
            stop_loss="bad",
            take_profit=1.12,
            meta={},
        ),
        wfe=[],
        sharpe=1.20,
        alpha_result=SimpleNamespace(composite_alpha_score=0.35),
    )
    assert res_obj_q.selected_source == "fail_closed_geometry_violation"

    # Non-dict meta skipped cleanly in entry + standalone LLM buy + invalid sharpe list + neutral alpha score (0.0)
    res_nondict_meta = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={"direction": "wait", "valid": False, "meta": "non_dict"},
        llm_decision={
            "decision": "buy",
            "confidence": 0.80,
            "risk_multiplier": 1.0,
            "entry_price": 1.10,
            "stop_loss": 1.09,
            "take_profit": 1.12,
        },
        wfe="not_float",
        sharpe=[],
        alpha_score=0.10,
    )
    assert res_nondict_meta.decision == "buy"

    # LLM single invalid state + risk_multiplier ValueError + error branch
    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_trading_event_store", lambda: _EventStoreFail)
    res_llm_bad_dir = await arb.arbitrate(
        None,
        "EURUSD",
        llm_decision={"decision": "unknown_state", "confidence": 0.80, "risk_multiplier": "bad_float"},
    )
    assert res_llm_bad_dir.selected_source == "fail_closed_llm_error"

    res_llm_wait = await arb.arbitrate(
        object(), "EURUSD", llm_decision={"decision": "wait", "confidence": float("nan"), "risk_multiplier": 0.5}
    )
    assert res_llm_wait.selected_source == "llm" and res_llm_wait.decision == "wait"

    res_llm_zero = await arb.arbitrate(
        None,
        "EURUSD",
        llm_decision={"decision": "buy", "confidence": "bad", "risk_multiplier": float("nan")},
    )
    assert res_llm_zero.selected_source == "fail_closed_zero_conviction"

    # Both valid: inf quant conf + unparseable string llm conf -> ValueError at L295
    res_both_str_conf = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={"direction": "buy", "confidence": float("inf"), "valid": True},
        llm_decision={"decision": "error", "confidence": "bad_str_conf"},
    )
    assert res_both_str_conf.selected_source == "fail_closed_llm_error"

    res_str_sharpe = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={
            "direction": "buy",
            "confidence": 0.80,
            "valid": True,
            "entry_price": 1.10,
            "stop_loss": 1.11,
            "take_profit": None,
            "meta": {},
        },
        wfe=0.40,
        sharpe="bad_float",
        alpha_score="not_a_float",
    )
    assert res_str_sharpe.selected_source == "fail_closed_geometry_violation"

    # Entry None on res + populated via kwargs + SELL geometry violations (sl<=entry, tp>=entry, non-numeric entry [1])
    res_sell_kw_entry = await arb.arbitrate(
        None,
        "EURUSD",
        llm_decision={
            "decision": "sell",
            "confidence": 0.80,
            "risk_multiplier": 0.5,
            "stop_loss": 1.09,
            "take_profit": 1.08,
        },
        entry_price=1.10,
    )
    assert res_sell_kw_entry.selected_source == "fail_closed_geometry_violation"

    res_sell_tp_bad = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={
            "direction": "sell",
            "confidence": 0.80,
            "valid": True,
            "entry_price": 1.10,
            "stop_loss": 1.12,
            "take_profit": 1.12,
        },
    )
    assert res_sell_tp_bad.selected_source == "fail_closed_geometry_violation"

    res_buy_tp_bad = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={
            "direction": "buy",
            "confidence": 0.80,
            "valid": True,
            "entry_price": [1],
            "stop_loss": 1.09,
            "take_profit": 1.12,
        },
        alpha_score=-0.50,
    )
    assert res_buy_tp_bad.selected_source == "fail_closed_geometry_violation"

    res_buy_tp_le = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={
            "direction": "buy",
            "confidence": 0.80,
            "valid": True,
            "entry_price": 1.10,
            "stop_loss": 1.09,
            "take_profit": 1.095,
        },
    )
    assert res_buy_tp_le.selected_source == "fail_closed_geometry_violation"

    # LLM single WAIT + NaN confidence + EventStore error
    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_trading_event_store", lambda: _EventStoreFail)
    res_llm_wait = await arb.arbitrate(
        object(), "EURUSD", llm_decision={"decision": "wait", "confidence": float("nan"), "risk_multiplier": 0.5}
    )
    assert res_llm_wait.selected_source == "llm" and res_llm_wait.decision == "wait"

    res_llm_zero = await arb.arbitrate(
        None,
        "EURUSD",
        llm_decision={"decision": "buy", "confidence": "bad", "risk_multiplier": float("nan")},
    )
    assert res_llm_zero.selected_source == "fail_closed_zero_conviction"

    # Unhandled exception fail-closed in _do_arbitrate
    arb_dyn: Any = arb
    res_exc = await arb_dyn.arbitrate(
        None,
        "EURUSD",
        vix_level="bad_type",
        quant_signal={"direction": "buy", "confidence": 0.8, "valid": True},
    )
    assert res_exc.selected_source == "fail_closed_exception"

    # Both valid: inf quant conf + NaN/bad llm conf + invalid llm direction
    res_both_bad_llm = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={"direction": "buy", "confidence": float("inf"), "valid": True},
        llm_decision={"decision": "error", "confidence": float("nan")},
    )
    assert res_both_bad_llm.selected_source == "fail_closed_llm_error"

    # Patch decay monitor + timesfm BEFORE conflict tests so order is deterministic!
    class _FakeTimesFM:
        def __init__(self, settings):
            self._s = settings

        async def get_latest_forecast(self, session, sym, timeframe="H1", max_age_hours=8.0):
            return {"is_fallback": False, "quantile_skew": 0.35}

    class _Evidence1Arg:
        @staticmethod
        def is_strategy_eligible_to_trade(strat_id: str):
            return (True, "ok")

    class _FakeDecayMon:
        @staticmethod
        def is_monitored(sid):
            return True

        @staticmethod
        def is_tradeable(sid):
            return sid != "quarantined_sid"

        @staticmethod
        def get_health(sid):
            return SimpleNamespace(is_incubation_passed=(sid != "ungrad_sid"))

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _FakeTimesFM)
    monkeypatch.setattr("monika.domain.ports.get_default_evidence_store", lambda: _Evidence1Arg())
    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier", lambda *a, **k: "experimental"
    )
    monkeypatch.setattr(
        "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor", lambda: _FakeDecayMon()
    )

    # Conflict cases
    res_vix_def = await arb.arbitrate(
        None,
        "EURUSD",
        vix_level=36.0,
        quant_signal={"direction": "buy", "confidence": 0.8, "valid": True},
        llm_decision={"decision": "sell", "confidence": 0.7},
    )
    assert res_vix_def.selected_source == "defensive_override"

    res_mr_block = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={"direction": "buy", "strategy_id": "rsi_mean_reversion", "confidence": 0.85, "valid": True},
        llm_decision={"decision": "sell", "confidence": 0.70},
        regime_info={"regime": "strong_trend"},
    )
    assert res_mr_block.selected_source == "regime_protection"

    res_inc_conf = await arb.arbitrate(
        None,
        "EURUSD",
        quant_signal={"direction": "buy", "strategy_id": "my_incubating_alpha", "confidence": 0.85, "valid": True},
        llm_decision={"decision": "wait", "confidence": 0.50},
        timesfm_skew="bad_float",
    )
    assert res_inc_conf.selected_source == "llm" and res_inc_conf.decision == "wait"

    res_chop_conf = await arb._resolve_signal_conflict(
        session=None,
        symbol="EURUSD",
        quant_signal={"direction": "buy"},
        quant_strat_id="safe_strat",
        q_dir="buy",
        q_conf=0.8,
        l_dir="wait",
        l_conf=0.5,
        l_calibrated=0.5,
        w_q=0.5,
        w_l=0.5,
        vix_level=15.0,
        vix_defensive_thresh=25.0,
        market_regime="volatile_chop",
        q_pretrade_profile=None,
        regime_info=None,
        llm_decision={},
        min_q_trend_override=0.75,
        quant_priority_risk_mult=0.7,
        _get_q=lambda k, d=None: d,
        kwargs={},
    )
    assert res_chop_conf.selected_source == "chop_block_suppression"

    res_tie_none = await arb._resolve_signal_conflict(
        session=None,
        symbol="EURUSD",
        quant_signal={"direction": "buy"},
        quant_strat_id="safe_strat",
        q_dir="buy",
        q_conf=0.8,
        l_dir="hold",
        l_conf=0.5,
        l_calibrated=0.5,
        w_q=0.5,
        w_l=0.5,
        vix_level=15.0,
        vix_defensive_thresh=25.0,
        market_regime="ranging",
        q_pretrade_profile=None,
        regime_info=None,
        llm_decision={},
        min_q_trend_override=0.75,
        quant_priority_risk_mult=0.7,
        _get_q=lambda k, d=None: d,
        kwargs={"timesfm_skew": -0.25},
    )
    assert res_tie_none.selected_source == "conflict_suppression"

    # TimesFM raises error fallback + Decay quarantine + ungraduated + strong TimesFM opposition
    class _ErrTimesFM:
        def __init__(self, settings):
            pass

        async def get_latest_forecast(self, session, sym, timeframe="H1", max_age_hours=8.0):
            raise RuntimeError("tfm down")

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _ErrTimesFM)
    res_tfm_err = await arb.arbitrate(
        object(),
        "EURUSD",
        quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.8, "valid": True},
        llm_decision={"decision": "sell", "confidence": 0.7},
    )
    assert res_tfm_err.selected_source == "conflict_suppression"

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _FakeTimesFM)
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "quarantined_sid", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "sell", "confidence": 0.7},
            entry_price=1.10,
            stop_loss=1.11,
            take_profit=1.08,
        )
    ).selected_source == "decay_quarantine"

    # Non-monitored orthogonal strategy + StrategyTier.QUARANTINED + StrategyRegistry exception + DecayMonitor is_live_ready & exception
    class _LiveReadyDecay:
        @staticmethod
        def is_monitored(sid):
            return sid == "mon_live"

        @staticmethod
        def is_tradeable(sid):
            return True

        @staticmethod
        def is_live_ready(sid):
            return False

    monkeypatch.setattr(
        "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor", lambda: _LiveReadyDecay()
    )
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "mon_live", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5},
        )
    ).selected_source == "llm"

    from monika.application.analysis.strategies.base_strategy import StrategyTier

    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier",
        lambda *a, **k: StrategyTier.QUARANTINED,
    )
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "london_gold_breakout", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5},
            timesfm_skew=float("nan"),
        )
    ).selected_source == "llm"

    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    monkeypatch.setattr(
        "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor",
        lambda: (_ for _ in ()).throw(RuntimeError("dec err")),
    )
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "london_gold_breakout", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5},
        )
    ).selected_source == "llm"

    # TimesFM fallback (is_fallback=True)
    class _FallbackTimesFM:
        def __init__(self, settings):
            pass

        async def get_latest_forecast(self, session, sym, timeframe="H1", max_age_hours=8.0):
            return {"is_fallback": True, "quantile_skew": 0.9}

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _FallbackTimesFM)
    assert (
        await arb.arbitrate(
            object(),
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "custom_x", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5},
        )
    ).selected_source == "llm"

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _FakeTimesFM)
    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier", lambda *a, **k: "experimental"
    )
    monkeypatch.setattr(
        "monika.application.analysis.strategies.decay_monitor.get_strategy_decay_monitor", lambda: _FakeDecayMon()
    )

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "ungrad_sid", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5},
        )
    ).selected_source == "llm"

    assert (
        await arb.arbitrate(
            object(),
            "EURUSD",
            quant_signal={"direction": "sell", "strategy_id": "donchian", "confidence": 0.8, "valid": True},
            llm_decision={"decision": "buy", "confidence": 0.7},
        )
    ).selected_source == "statistical_suppression"

    # Ranging mean-rev + Trending breakout quant precedence + Wait overrides + TimesFM tiebreak + Conviction + avoid block
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "bollinger_reversion",
                "confidence": 0.80,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "wait", "confidence": 0.5, "rationale": "normal"},
            regime_info={"regime": "ranging"},
            timesfm_skew=0.35,
        )
    ).selected_source == "quant"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "donchian_breakout",
                "confidence": 0.85,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "sell", "confidence": 0.60},
            regime_info={"regime": "strong_trend"},
            timesfm_skew=0.25,
        )
    ).selected_source == "quant"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "london_gold_breakout",
                "confidence": 0.80,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "wait", "confidence": 0.5},
            timesfm_skew=0.05,
        )
    ).selected_source == "quant"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.80, "valid": True},
            llm_decision={"decision": "avoid", "confidence": 0.90},
        )
    ).selected_source == "llm"

    for rat, skew in (("market exhausted at ADR 100%", 0.30), ("ok", -0.20), ("ok", 0.05)):
        res_wait_keep = await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "custom_alpha", "confidence": 0.80, "valid": True},
            llm_decision={"decision": "wait", "confidence": 0.5, "rationale": rat},
            timesfm_skew=skew,
        )
        assert res_wait_keep.selected_source == "llm" and res_wait_keep.decision == "wait"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "incubating_alpha",
                "confidence": 0.80,
                "valid": True,
                "meta": {"is_incubating": True},
            },
            llm_decision={"decision": "sell", "confidence": 0.70},
            timesfm_skew=0.25,
        )
    ).selected_source == "incubation_conflict_suppression"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.70, "valid": True},
            llm_decision={
                "decision": "sell",
                "confidence": 0.75,
                "entry_price": 1.10,
                "stop_loss": 1.11,
                "take_profit": 1.08,
            },
            timesfm_skew=-0.25,
        )
    ).selected_source == "timesfm_tie_break_llm"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.60, "valid": True},
            llm_decision={
                "decision": "sell",
                "confidence": 0.80,
                "entry_price": 1.10,
                "stop_loss": 1.11,
                "take_profit": 1.08,
            },
            timesfm_skew=0.05,
        )
    ).selected_source == "llm_conviction_precedence"

    # quant_conviction_precedence via direct conflict helper when abs(tfm_skew) check bypassed? No, wait:
    # Check L414: q_conf >= l_conf + 0.10 and tfm_confirms requires abs(tfm_skew) >= 0.20, wait: at L358 abs(tfm_skew)>=0.20 already returned tiebreak when favored_source exists!
    # Unless q_dir != tfm_favors and l_dir != tfm_favors? No tfm_confirms means q_dir == tfm_favors! Keep test exercising L401 & conflict_suppression:
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "trend_x",
                "confidence": 0.85,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "sell", "confidence": 0.70},
            timesfm_skew=0.10,
        )
    ).selected_source == "conflict_suppression"

    # Also test EvidenceStore 2-arg path & StrategyTier.VALIDATED & TimesFM None/None-engine & tie_break_quant
    class _Evidence2Arg:
        @staticmethod
        def is_strategy_eligible_to_trade(strat_id: str, symbol: str = ""):
            return (True, "ok")

    monkeypatch.setattr("monika.domain.ports.get_default_evidence_store", lambda: _Evidence2Arg())
    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier", lambda *a, **k: "experimental"
    )
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "london_gold_breakout",
                "confidence": 0.80,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "wait", "confidence": 0.5},
            timesfm_skew=0.05,
        )
    ).selected_source == "quant"

    monkeypatch.setattr("monika.domain.ports.get_default_evidence_store", lambda: None)
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "london_gold_breakout",
                "confidence": 0.80,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "wait", "confidence": 0.5},
            timesfm_skew=0.05,
        )
    ).selected_source == "llm"

    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "trend_x",
                "confidence": 0.70,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "sell", "confidence": 0.75},
            timesfm_skew=0.25,
        )
    ).selected_source == "timesfm_tie_break_quant"

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: None)
    assert (
        await arb.arbitrate(
            object(),
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.70, "valid": True},
            llm_decision={"decision": "sell", "confidence": 0.65},
        )
    ).selected_source == "conflict_suppression"

    class _NoneTimesFM:
        def __init__(self, settings):
            pass

        async def get_latest_forecast(self, session, sym, timeframe="H1", max_age_hours=8.0):
            return None

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _NoneTimesFM)
    assert (
        await arb.arbitrate(
            object(),
            "EURUSD",
            quant_signal={"direction": "buy", "strategy_id": "trend_x", "confidence": 0.70, "valid": True},
            llm_decision={"decision": "sell", "confidence": 0.65},
        )
    ).selected_source == "conflict_suppression"

    monkeypatch.setattr("monika.domain.ports.runtime_ports.get_timesfm_engine", lambda: _FakeTimesFM)
    monkeypatch.setattr("monika.domain.ports.get_default_evidence_store", lambda: _Evidence1Arg())
    monkeypatch.setattr(
        "monika.application.analysis.strategies.registry.StrategyRegistry.get_tier",
        lambda *a, **k: (
            __import__(
                "monika.application.analysis.strategies.base_strategy", fromlist=["StrategyTier"]
            ).StrategyTier.VALIDATED
        ),
    )
    assert (
        await arb.arbitrate(
            None,
            "EURUSD",
            quant_signal={
                "direction": "buy",
                "strategy_id": "london_gold_breakout",
                "confidence": 0.80,
                "valid": True,
                "entry_price": 1.10,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            },
            llm_decision={"decision": "wait", "confidence": 0.5},
            timesfm_skew=0.05,
        )
    ).selected_source == "quant"


async def _async_val(val: Any) -> Any:
    return val
