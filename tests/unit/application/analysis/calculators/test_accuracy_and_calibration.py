"""Regression and property-based tests for Phase 2 calibration (14/20), 0.75*ADR, OHLCV indicators, and G10 GDP YoY%."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import given, settings as hyp_settings, strategies as st
import pytest

from monika.application.analysis.calculators.adaptive_policy import AdaptiveRiskPolicy
from monika.application.analysis.calculators.technical_regime_calculator import (
    compute_ohlcv_indicator_snapshot,
)
from monika.application.analysis.calculators.universal_macro_analyzer import UniversalMacroAnalyzer
from monika.application.analysis.stages.per_asset.specialist_council import (
    compute_specialist_consensus_summary,
)
from monika.application.analysis.tools.executor import FACTOR_POINT_MAP
from monika.application.analysis.tools.handlers.market_data_handlers.structures_smc import (
    handle_get_optimal_intraday_levels,
)
from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
from monika.domain.ports import RiskPortRegistry, register_adaptive_risk_policy_factory
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.data_ingestion.sources.fred_treasury_yield import MACRO_METRIC_SERIES


def test_phase2_defaults_and_factor_point_map() -> None:
    assert DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE == 14
    assert FACTOR_POINT_MAP["institutional_contrarian_synergy"] == 2
    assert FACTOR_POINT_MAP["institutional_alignment"] == 2
    assert MACRO_METRIC_SERIES["CLVMNACSCAB1GQEA19"]["unit"] == "EUR_MILLIONS"


@pytest.mark.asyncio
async def test_universal_macro_converts_eurozone_gdp_levels_to_yoy_pct() -> None:
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    macro_rows = [
        SimpleNamespace(
            metric_type="EUROZONE_REAL_GDP",
            record_date=now,
            value=3_300_000.0,
            unit="EUR_MILLIONS",
            change_value=None,
            regime=None,
            metadata_json=None,
        ),
        SimpleNamespace(
            metric_type="EUROZONE_REAL_GDP",
            record_date=now - timedelta(days=365),
            value=3_250_000.0,
            unit="EUR_MILLIONS",
            change_value=None,
            regime=None,
            metadata_json=None,
        ),
        SimpleNamespace(
            metric_type="US_REAL_GDP",
            record_date=now,
            value=2.5,
            unit="PERCENT_CHANGE",
            change_value=None,
            regime=None,
            metadata_json=None,
        ),
    ]
    rate_rows = [
        SimpleNamespace(bank="FED", rate_percent=4.5, effective_date=now),
        SimpleNamespace(bank="ECB", rate_percent=3.25, effective_date=now),
    ]

    res_macro = MagicMock()
    res_macro.scalars.return_value.all.return_value = macro_rows
    res_rates = MagicMock()
    res_rates.scalars.return_value.all.return_value = rate_rows

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[res_macro, res_rates])

    analyzer = UniversalMacroAnalyzer(session)
    out = await analyzer.analyze_g10_macro_divergence("EURUSD")
    # EU YoY = (3.30M - 3.25M)/3.25M * 100 = 1.54%; growth_diff = 1.54 - 2.50 = -0.96% (NOT 3.3 million!)
    assert abs(out["gdp_growth_differential_pct"]) < 5.0
    assert out["gdp_growth_differential_pct"] == pytest.approx(-0.96, abs=0.05)


@pytest.mark.asyncio
async def test_ohlcv_indicator_fallback_computes_values_without_db_indicator_rows() -> None:
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    # Generate 60 rising H4 bars (newest first, as DB DESC query returns)
    bars_desc = [
        SimpleNamespace(
            open=1.08 + (59 - i) * 0.0005,
            high=1.08 + (59 - i) * 0.0005 + 0.0020,
            low=1.08 + (59 - i) * 0.0005 - 0.0010,
            close=1.08 + (59 - i) * 0.0005 + 0.0003,
            timestamp=now - timedelta(hours=4 * i),
        )
        for i in range(60)
    ]
    res = MagicMock()
    res.scalars.return_value.all.return_value = bars_desc
    session = AsyncMock()
    session.execute = AsyncMock(return_value=res)

    snap = await compute_ohlcv_indicator_snapshot(session, "EURUSD", "H4", as_of=now)
    assert snap["atr_14"] > 0
    assert 0 <= snap["rsi_14"] <= 100
    assert snap["ema_20"] > snap["ema_50"]
    assert snap["adx_14"]["adx"] > 0


@pytest.mark.asyncio
async def test_risk_gate_forwards_as_of_to_adaptive_risk_policy() -> None:
    observed_as_of = []

    class RecordingPolicy:
        async def get_effective_threshold(self, session, symbol, as_of=None):
            observed_as_of.append((symbol, as_of))
            return 14, "test_policy"

    prev = RiskPortRegistry.adaptive_risk_policy_factory
    try:
        register_adaptive_risk_policy_factory(lambda _s=None, **kw: RecordingPolicy())
        gate = RiskGate(settings={"trading": {"auto_execute_min_confluence": 14, "risk": {"min_rr_ratio": 1.5}}})
        analysis = SimpleNamespace(
            symbol="EURUSD",
            decision="buy",
            confluence_score=13,
            priced_in_score=2,
            confidence=0.80,
            decision_source="llm",
        )
        target_as_of = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
        res = await gate._check_analysis_quality_scores(analysis, session=MagicMock(), as_of=target_as_of)
        # Cannot pass R:R without full checks? No, quality scorecard fails strictly at 13 < 14!
        assert observed_as_of == [("EURUSD", target_as_of)]
        assert res[0] is False
    finally:
        RiskPortRegistry.adaptive_risk_policy_factory = prev


@hyp_settings(max_examples=25)
@given(
    raw_val=st.integers(min_value=-10, max_value=40),
    base=st.integers(min_value=12, max_value=16),
)
def test_hypothesis_adaptive_policy_clamp_never_exceeds_bounds(raw_val: int, base: int) -> None:
    policy = AdaptiveRiskPolicy(settings={"trading": {"auto_execute_min_confluence": base}})
    clamped = policy._clamp_threshold(raw_val)
    assert max(1, base - 1) <= clamped <= min(20, base + 1)


def test_specialist_consensus_distinguishes_institutional_alignment_from_crowding() -> None:
    biases = {"technical": "bullish", "macro": "bullish", "sentiment": "bullish"}
    uncrowded = compute_specialist_consensus_summary(
        biases, dealing_range_pos=0.50, retail_long_pct=48.0, cot_extreme="none"
    )
    assert uncrowded["synergy_state"] == "institutional_alignment"

    crowded_retail = compute_specialist_consensus_summary(
        biases, dealing_range_pos=0.50, retail_long_pct=78.0, cot_extreme="none"
    )
    assert crowded_retail["synergy_state"] == "crowded_unanimous_exhaustion"


@pytest.mark.asyncio
async def test_optimal_intraday_levels_resolves_latest_close_when_entry_omitted() -> None:
    session = AsyncMock()
    res_close = MagicMock()
    res_close.scalar_one_or_none.return_value = 1.0950
    session.execute = AsyncMock(return_value=res_close)

    mock_levels = {"symbol": "EURUSD", "direction": "buy", "entry_price": 1.0950, "levels": {"sl": 1.0900}}
    with patch(
        "monika.application.analysis.calculators.intraday_level_optimizer.compute_optimal_levels",
        new=AsyncMock(return_value=mock_levels),
    ) as mock_opt:
        out = await handle_get_optimal_intraday_levels({"symbol": "EURUSD"}, session=session)
    assert out["entry_price"] == pytest.approx(1.0950)
    mock_opt.assert_awaited_once()
