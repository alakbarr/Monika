"""Wave 4 invariant tests for strategy hardening, math calculators, and journal parser."""

import json
import random
from pathlib import Path

import numpy as np
import pandas as pd

from monika.application.analysis.calculators.copula_tail_risk import evaluate_joint_tail_risk
from monika.application.analysis.calculators.evt_tail_calculator import fit_gpd_tail
from monika.application.analysis.calculators.garch_volatility import GarchVolatilityEngine
from monika.application.analysis.calculators.quant_plateau_optimizer import ParameterSpec, QuantPlateauOptimizer
from monika.application.analysis.journal.journal_parser import JournalParser
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.evidence_store import _load_builtin_evidence_seed


class _DummyStrategy(EdgeStrategy):
    strategy_id = "dummy_wave4"
    applicable_symbols = {"USDJPY", "EURUSD", "XAUUSD"}
    compatible_regimes = {"TREND"}
    factor_family = "trend"

    async def evaluate(self, session, symbol, settings, as_of=None):
        return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction=None, valid=False, confidence=0.0)


def test_edge_strategy_param_and_bracket_digits():
    strat = _DummyStrategy(settings={"trading": {"edge_strategy": {"strategies": {"dummy_wave4": {"lookback": 42}}}}})
    assert strat.param("lookback", 10) == 42
    assert strat.param("missing_key", 99) == 99

    sl_jpy, tp_jpy = strat.build_bracket(150.12345, "buy", 0.5, symbol="USDJPY")
    assert sl_jpy == round(150.12345 - 0.5 * 1.5, 3)
    assert tp_jpy == round(150.12345 + 0.5 * 1.5 * 1.8, 3)

    sl_xau, tp_xau = strat.build_bracket(2650.1234, "sell", 10.0, symbol="XAUUSD")
    assert sl_xau == round(2650.1234 + 10.0 * 1.5, 2)
    assert tp_xau == round(2650.1234 - 10.0 * 1.5 * 1.8, 2)


def test_evidence_store_loads_external_seed():
    seed = _load_builtin_evidence_seed()
    assert isinstance(seed, tuple)
    assert len(seed) > 0
    assert any(item.get("strategy_id") == "asia_brk_metals" for item in seed)


def test_garch_fail_closed_and_positive_price_guard():
    short_series = pd.Series([1.10, 1.11, 1.12])
    res = GarchVolatilityEngine.estimate_garch11(short_series, is_returns=False)
    assert res.status == "ERROR"
    assert res.current_volatility == 0.0
    assert res.forecasted_volatility_1step == 0.0
    assert res.annualized_current_vol == 0.0
    assert res.annualized_forecast_vol == 0.0

    # Series with non-positive prices must be filtered before log and fail closed if <30 positive remain
    bad_prices = pd.Series([0.0, -1.5] * 20)
    res_bad = GarchVolatilityEngine.estimate_garch11(bad_prices, is_returns=False)
    assert res_bad.status == "ERROR"
    assert res_bad.current_volatility == 0.0


def test_evt_and_copula_fail_closed_on_insufficient_or_degenerate_data():
    evt_res = fit_gpd_tail(np.array([0.01, -0.02, 0.005]))
    assert evt_res.tail_class == "unknown"
    assert evt_res.risk_sizing_multiplier == 0.5

    const_a = pd.Series([0.0] * 30)
    const_b = pd.Series([0.01] * 30)
    copula_res = evaluate_joint_tail_risk(const_a, const_b)
    assert copula_res["risk_level"] == "INSUFFICIENT_DATA"
    assert copula_res["recommended_haircut"] == 0.50


def test_quant_plateau_optimizer_uses_local_rng():
    random.seed(999)
    before_state = random.getstate()

    space = [ParameterSpec(name="period", param_type="int", low=10, high=30, step=5)]
    opt1 = QuantPlateauOptimizer(param_space=space, seed=42)
    opt2 = QuantPlateauOptimizer(param_space=space, seed=42)

    assert random.getstate() == before_state
    s1 = opt1._sample_candidate([])
    s2 = opt2._sample_candidate([])
    assert s1 == s2
    assert random.getstate() == before_state


def test_journal_parser_float_disambiguation_and_non_trade_filtering():
    assert JournalParser._parse_float("1,234.56") == 1234.56
    assert JournalParser._parse_float("1.234,56") == 1234.56

    payload = json.dumps(
        [
            {
                "symbol": "EURUSD",
                "type": "BALANCE",
                "volume": 0.0,
                "open_price": 0.0,
                "profit": 1000.0,
                "open_time": "2026-10-01T10:00:00Z",
            },
            {
                "symbol": "EURUSD",
                "type": "DEPOSIT",
                "volume": 0.0,
                "open_price": 0.0,
                "profit": 500.0,
                "open_time": "2026-10-01T11:00:00Z",
            },
            {
                "symbol": "EURUSD",
                "type": "UNKNOWN_OP",
                "volume": 0.1,
                "open_price": 1.1,
                "profit": 10.0,
                "open_time": "2026-10-01T11:30:00Z",
            },
            {
                "symbol": "EURUSD",
                "type": "buy",
                "volume": 0.1,
                "open_price": 1.1050,
                "close_price": 1.1100,
                "profit": 50.0,
                "open_time": "2026-10-01T12:00:00Z",
            },
        ]
    )
    trades = JournalParser.parse_json(payload)
    assert len(trades) == 1
    assert trades[0].action == "buy"
    assert trades[0].pnl == 50.0


def test_synthesized_alphas_no_bfill_and_no_centered_rolling():
    root = Path("src/monika/application/analysis/strategies/synthesized")
    for py_file in root.glob("alpha_*.py"):
        text = py_file.read_text(encoding="utf-8")
        code_lines = [line.split("#", 1)[0] for line in text.splitlines()]
        code_only = "\n".join(code_lines)
        assert ".bfill(" not in code_only, f".bfill( found in {py_file.name}"
        assert "center=True" not in code_only, f"center=True found in {py_file.name}"
