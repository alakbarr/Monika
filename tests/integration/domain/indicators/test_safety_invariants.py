"""Regression & property-based tests for PR R1.3 financial, security, and indicator safety fixes."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from monika.application.analytics.cds_outcome_tracker import is_cds_trade_win
from monika.application.analytics.paper_suspension import (
    get_streak_status,
    get_suspended_symbols,
    suspend_symbol,
)
from monika.core.models.store import ModelCatalogStore
from monika.core.native.rust_bridge import cscv_pbo_from_chunks_f64
from monika.core.security.terminal_guard import is_secret_credential_file
from monika.core.serialization import fast_json
from monika.core.validation.tool_response_validator import ToolResponseValidator
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.indicators.chart_patterns import find_swing_pivots, scan_all_chart_patterns
from monika.domain.indicators.order_flow import OrderFlowEngine, OrderFlowSnapshot
from monika.domain.indicators.regime_detector import SchmittRegimeDetector
from monika.domain.risk.approval_hub import ApprovalHub, BoundedMandate
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import PaperTradeRecord, SystemConfig


def test_r13_core_security_validation_serialization_and_universe() -> None:
    # 1. CSCV Rust bridge rejects mismatched shapes safely (no panic/abort)
    sums = np.ones((4, 2), dtype=np.float64)
    sq_bad = np.ones((3, 2), dtype=np.float64)
    counts = np.array([10, 10, 10, 10], dtype=np.uintp)
    combos = np.array([[0, 1], [2, 3]], dtype=np.uintp)
    assert cscv_pbo_from_chunks_f64(sums, sq_bad, counts, combos) is None
    assert cscv_pbo_from_chunks_f64(sums, sums, np.array([10, 10], dtype=np.uintp), combos) is None
    assert cscv_pbo_from_chunks_f64(sums, sums, counts, np.array([[0, 99]], dtype=np.uintp)) is None

    # 2. settings.yaml & backups are classified secret for agent reads
    assert is_secret_credential_file("settings.yaml") is True
    assert is_secret_credential_file("settings.yml") is True
    assert is_secret_credential_file("settings.yaml.good") is True

    # 3. ToolResponseValidator fails closed on NaN / Inf / missing / bad bars
    _, ok_nan, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history",
        {"symbol": "EURUSD", "bars": [{"open": float("nan"), "high": 1.1, "low": 1.0, "close": 1.05}]},
    )
    assert ok_nan is False
    _, ok_inv, _ = ToolResponseValidator.validate_and_sanitize(
        "get_price_history",
        {"symbol": "EURUSD", "bars": [{"open": 1.0, "high": 0.9, "low": 1.0, "close": 1.0}]},
    )
    assert ok_inv is False

    # 4. groq-compound marked deprecated in UDMC seed catalog
    snap = ModelCatalogStore.get_instance().get_snapshot()
    assert snap.model_index["groq-compound"].status == "deprecated"
    assert snap.model_index["groq-compound-mini"].status == "deprecated"

    # 5. fast_json refuses raw __dict__ secret leaks and normalizes NaN in fallback
    class _SecretObj:
        def __init__(self) -> None:
            self._api_secret = "leak"

    with pytest.raises(TypeError):
        fast_json.dumps({"leak": _SecretObj()})
    with patch.object(fast_json, "orjson", None):
        assert json.loads(fast_json.dumps({"x": float("nan"), "y": float("inf")})) == {"x": None, "y": None}

    # 6. us_equities_303.json has zero corrupted med_sp_pct == 0 entries
    universe = json.loads(Path("config/universes/us_equities_303.json").read_text(encoding="utf-8"))
    zero_spread = [item["symbol"] for item in universe["symbols"] if float(item["med_sp_pct"]) <= 0.0]
    assert zero_spread == []


@pytest.mark.asyncio
async def test_r13_paper_suspension_and_cds_win_consistency(db_session) -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    # Corrupt timestamp entry keeps symbol suspended fail-closed
    db_session.add(
        SystemConfig(
            key="suspended_symbols",
            value=json.dumps([{"symbol": "EUR/USD", "until": "not-a-timestamp"}]),
        )
    )
    await db_session.commit()

    with patch("monika.core.primitives.clock.now", return_value=now):
        suspended = await get_suspended_symbols(db_session)
        assert "EURUSD" in suspended

        # Malformed top-level JSON fails closed with wildcard sentinel
        cfg = (await db_session.execute(__import__("sqlalchemy").select(SystemConfig))).scalar_one()
        cfg.value = "{bad_json"
        await db_session.commit()
        assert await get_suspended_symbols(db_session) == ["*"]

        # Strategy-isolated manual suspension & normalized streak lookup
        cfg.value = "[]"
        await db_session.commit()
        await suspend_symbol(db_session, "EUR/USD", duration_hours=4.0, reason="test_a", strategy_id="Gap_Fade")
        await suspend_symbol(db_session, "EUR/USD", duration_hours=6.0, reason="test_b", strategy_id="Connors")
        raw_list = json.loads(cfg.value)
        assert len(raw_list) == 2

        db_session.add(
            PaperTradeRecord(
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                stop_loss=1.09,
                take_profit=1.12,
                status="closed",
                exit_reason="sl_hit",
                pnl_pct=-1.0,
                opened_at=now - timedelta(hours=2),
                closed_at=now - timedelta(hours=1),
                source_strategy_id="gap_fade",
            )
        )
        await db_session.commit()
        streak = await get_streak_status(db_session, "eur/usd", strategy_id=" GAP_FADE ")
        assert streak["symbol"] == "EURUSD"
        assert streak["consecutive_losses"] == 1
        assert streak["is_suspended"] is True

    # Unified CDS win definition rejects losing trailing_sl even when exit_reason is trailing_sl
    assert is_cds_trade_win(SimpleNamespace(pnl_pct=-0.35, exit_reason="trailing_sl")) is False
    assert is_cds_trade_win(SimpleNamespace(pnl_pct=0.80, exit_reason="trailing_sl")) is True


@pytest.mark.asyncio
async def test_r13_mechanical_fortress_closes_bypasses_and_timeouts() -> None:
    gate = RiskGate(
        settings={
            "trading": {
                "paper_trading": {"enabled": False, "initial_balance": 10000.0},
                "risk": {
                    "max_spread_points": {"EURUSD": 10.0},
                    "max_positions_per_factor_family": 1,
                },
                "edge_strategy": {"macro_gate_exempt_strategies": ["gap_fade"]},
            }
        }
    )

    # 1. Spread short-circuit 0.05% deleted: 45 pts > 10 pts MUST reject even when relative spread < 0.05%
    mock_mt5 = MagicMock()
    mock_mt5.is_connected = AsyncMock(return_value=True)
    mock_mt5.get_spread = AsyncMock(
        return_value={"spread_points": 45.0, "spread_cost": 0.00045, "bid": 1.1000, "ask": 1.10045}
    )
    gate._mt5 = mock_mt5
    ok_sp, _ = await gate._check_max_spread(MagicMock(), "EURUSD", is_paper=False)
    assert ok_sp is False

    # 2. Plane-1 macro_gate_exempt spoof blocked
    spoof_proposal = SimpleNamespace(
        source_strategy_id="ai_rogue",
        macro_gate_exempt=True,
        metadata={"macro_gate_exempt": True},
    )
    gate._data_provider = MagicMock(
        get_macro_regime_inputs=AsyncMock(return_value={"dxy_val": 105.0, "real_yield_val": 2.5})
    )
    ok_mac, _ = await gate._check_macro_regime(MagicMock(), "XAUUSD", "buy", proposal=spoof_proposal)
    assert ok_mac is False

    # 3. Plane-1 max_hold_hours TimesFM spoof blocked
    spoof_hold = SimpleNamespace(
        source_strategy_id="ai_rogue",
        max_hold_hours=240.0,
        metadata={
            "max_hold_hours": 240.0,
            "timesfm_quantiles": {
                "q10": [1.05] * 24,
                "q30": [1.06] * 24,
                "q50": [1.07] * 24,
                "q70": [1.08] * 24,
                "q90": [1.09] * 24,
            },
        },
    )
    sizing = SizingResult(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=2.0,
        is_valid=True,
    )
    ok_tfm, _ = await gate._check_timesfm_expectancy(MagicMock(), "EURUSD", "buy", sizing, proposal=spoof_hold)
    assert ok_tfm is False

    # 4. Scalar max_positions_per_factor_family enforces cap on built-in family too
    ok_fac, _ = await gate._check_strategy_factor_exposure(
        MagicMock(),
        {"source_strategy_id": "connors_rsi2_equity"},
        simulated_positions=[MagicMock(source_strategy_id="connors_rsi2_equity")],
    )
    assert ok_fac is False

    # 5. Case-insensitive BUY vs buy correlation risk (positive corr treated as same-dir, not hedge)
    gate.correlation_limit = 1.5
    with (
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation",
            AsyncMock(return_value=(0.95, "test")),
        ),
        patch(
            "monika.domain.risk.portfolio_correlation_gate.check_single_proposal_concentration",
            return_value=(True, "ok"),
        ),
    ):
        ok_corr, _ = await gate.check_correlation_exposure(
            MagicMock(),
            "EURUSD",
            "BUY",
            volume=1.0,
            simulated_positions=[{"symbol": "GBPUSD", "direction": "buy", "lot_size": 1.0}],
            is_paper=False,
        )
        assert ok_corr is False

    # 6. BoundedMandate signs status & rejects status tampering + MT5 timeout fails closed
    hub = ApprovalHub(mandate_secret=b"unit-test-secret-key-0123456789abcdef")
    m = hub.issue_mandate(operator="owner", authorized_symbols=["EURUSD"])
    hub.revoke_mandate(m.mandate_id, operator="owner", reason="audit")
    assert m.status == "revoked"
    m.status = "active"
    assert m.verify_integrity(b"unit-test-secret-key-0123456789abcdef") is False

    async def _hang(*_a, **_kw):
        await asyncio.Event().wait()

    sizer = PositionSizer(
        settings={"trading": {"paper_trading": {"enabled": False}}}, mt5_client=MagicMock(get_account_info=_hang)
    )
    with patch("monika.domain.risk.position_sizing.asyncio.timeout", side_effect=lambda _s: asyncio.timeout(0.005)):
        res_hang = await sizer.calculate_with_session(
            None, "EURUSD", "buy", 1.1000, 1.0950, 1.1100, account_equity=None
        )
        assert res_hang.is_valid is False


def test_r13_indicators_and_sizing_decimal_invariants() -> None:
    # OrderFlowSnapshot & SchmittRegimeDetector never fabricate datetime.now()
    snap = OrderFlowSnapshot(
        symbol="EURUSD",
        mode="SYNTHETIC_TICK_RULE",
        order_book_imbalance=0.0,
        cvd_session_delta=0.0,
        cvd_divergence="NONE",
    )
    assert snap.timestamp is None
    assert snap.to_dict()["timestamp"] is None

    det = SchmittRegimeDetector(enter_fused=0.6, exit_fused=0.4, correlation_window=10)
    assert det.is_stale() is True

    # chart_patterns emits causal confirmed_at when timestamps provided
    dates = pd.date_range("2026-01-01", periods=40, freq="1h", tz=timezone.utc)
    highs = np.array([100.0 + (5.0 if i == 15 else 0.1 * (i % 5)) for i in range(40)], dtype=np.float64)
    lows = np.array([99.0 - (5.0 if i == 25 else 0.1 * (i % 5)) for i in range(40)], dtype=np.float64)
    pivots = find_swing_pivots(highs, lows, order=3, timestamps=dates)
    assert len(pivots) >= 1
    assert "confirmed_at" in pivots[0]
    assert pivots[0]["confirmed_index"] == pivots[0]["index"] + 3

    df_pat = pd.DataFrame(
        {
            "timestamp": dates,
            "open": highs - 0.5,
            "high": highs,
            "low": lows,
            "close": (highs + lows) * 0.5,
            "volume": [1000.0] * 40,
        }
    )
    pat_res = scan_all_chart_patterns(df_pat, order=3)
    assert pat_res["status"] == "success"
    assert pat_res["total_pivots_analyzed"] >= 1


@hyp_settings(max_examples=25, deadline=None)
@given(
    expected=st.floats(min_value=1.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    delta=st.floats(min_value=0.0, max_value=5.0, allow_nan=False, allow_infinity=False),
)
def test_r13_hypothesis_sizing_calculator_decimal_round_down(expected: float, delta: float) -> None:
    slip = SizingCalculator.compute_slippage_pips(expected, expected + delta, pip_size=0.01)
    assert math.isfinite(slip)
    assert slip >= 0.0
    exact = float((Decimal(str(expected + delta)) - Decimal(str(expected))) / Decimal("0.01"))
    assert slip <= exact + 1e-9
