"""Comprehensive safety, anti-compounding, concentration, and Hypothesis tests for Hybrid + Classic-8 + Profile-B."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from monika.core.config.risk_defaults import get_timesfm_config
from monika.core.config.strategy_profiles import CLASSIC_ASSET_UNIVERSE
from monika.domain.execution.order_creator import OrderCreator
from monika.domain.risk.portfolio_correlation_gate import (
    _get_usd_directional_delta,
    check_single_proposal_concentration,
    fetch_open_exposure_positions,
    filter_correlated_proposals,
)
from monika.domain.risk.portfolio_optimizer import get_asset_group
from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.database.models import OrderStatus, PaperTradeRecord


def _hybrid_8_profile_b_settings(metals_mult: float = 1.5) -> dict:
    return {
        "trading": {
            "decision_mode": "hybrid",
            "asset_universe": list(CLASSIC_ASSET_UNIVERSE),
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "timesfm": {"enabled": True, "sidecar_url": "http://127.0.0.1:8002", "device": "cpu"},
            "risk": {
                "risk_percent_per_trade": 2.0,
                "dynamic_risk_scaling": False,
                "dynamic_risk_max_pct": 2.0,
                "max_risk_amount_usd": None,
                "max_daily_drawdown_percent": 10.5,
                "daily_drawdown_limit": 10.5,
                "max_weekly_drawdown_percent": 18.0,
                "max_portfolio_heat_pct": 21.5,
                "max_concurrent_positions": 14,
                "us_equity_max_concurrent": 12,
                "metals_max_concurrent": 2,
                "metals_risk_multiplier": metals_mult,
                "max_daily_trades": 30,
                "min_rr_ratio": 1.5,
                "correlation_limit": 3,
                "vix_risk_adjustment": True,
                "slot_decay_weights": [1.0, 0.85, 0.7, 0.6, 0.5, 0.45, 0.4, 0.35, 0.32, 0.3, 0.28, 0.28],
            },
        }
    }


@pytest.mark.asyncio
async def test_position_sizer_blocks_double_compounding_and_upside_fx_creep():
    """Ensure XAUUSD caps at 3.0% (never 3.45%/3.75%) and FX/Oil/BTC cap strictly <= 2.0%."""
    settings = _hybrid_8_profile_b_settings(metals_mult=1.5)
    sizer = PositionSizer(settings)

    # 1. XAUUSD concordant (1.25x) + metals_risk_multiplier (1.5x) must NOT compound to 3.75%
    xau_res = await sizer.calculate_with_session(
        session=None,
        symbol="XAUUSD",
        direction="buy",
        entry_price=2600.0,
        stop_loss=2580.0,
        take_profit=2640.0,
        account_equity=10000.0,
        risk_percent_override=2.0,
        signal_risk_multiplier=1.25,
        slot_decay_multiplier=1.5,
        enforce_risk_ceiling=True,
        deterministic_quant=True,
        is_paper=True,
    )
    assert xau_res.is_valid
    assert xau_res.risk_percent <= 3.0 + 1e-6

    # 2. FX / Oil / BTC concordant (1.25x) or positive TimesFM/regime skew must NOT exceed 2.0%
    for sym, entry, sl, tp in [
        ("EURUSD", 1.0800, 1.0750, 1.0900),
        ("XTIUSD", 70.0, 68.5, 73.0),
        ("BTCUSD", 90000.0, 88500.0, 93000.0),
    ]:
        with patch(
            "monika.domain.ports.get_default_regime_classifier",
            return_value=lambda *_a, **_kw: {"size_multiplier": 1.10, "regime": "TREND", "composite_quality": 1.0},
        ):
            fx_res = await sizer.calculate_with_session(
                session=None,
                symbol=sym,
                direction="buy",
                entry_price=entry,
                stop_loss=sl,
                take_profit=tp,
                account_equity=10000.0,
                risk_percent_override=2.0,
                signal_risk_multiplier=1.25,
                enforce_risk_ceiling=True,
                vix_level=14.0,
                is_paper=True,
            )
        assert fx_res.is_valid
        assert fx_res.risk_percent <= 2.0 + 1e-6

    # 3. Equity slot-decay (< 1.0) MUST stay intact even with concordant signal multiplier > 1.0
    eq_res = await sizer.calculate_with_session(
        session=None,
        symbol="#ABBV",
        direction="buy",
        entry_price=180.0,
        stop_loss=175.0,
        take_profit=190.0,
        account_equity=50000.0,
        risk_percent_override=2.0,
        signal_risk_multiplier=1.15,
        slot_decay_multiplier=0.50,
        enforce_risk_ceiling=True,
        deterministic_quant=True,
        is_paper=True,
    )
    assert eq_res.is_valid
    assert eq_res.risk_percent <= 2.0 * 0.50 + 1e-6


@hyp_settings(max_examples=80, deadline=None)
@given(
    sig_mult=st.floats(min_value=0.3, max_value=2.0, allow_nan=False, allow_infinity=False),
    slot_mult=st.floats(min_value=0.25, max_value=2.0, allow_nan=False, allow_infinity=False),
    symbol=st.sampled_from(list(CLASSIC_ASSET_UNIVERSE) + ["#ABBV"]),
)
def test_hypothesis_profile_b_bounded_risk_ceiling(sig_mult: float, slot_mult: float, symbol: str):
    settings = _hybrid_8_profile_b_settings(metals_mult=1.5)
    sizer = PositionSizer(settings)
    eff_pct, ceiling = sizer._resolve_bounded_risk_percent(
        2.0,
        settings["trading"]["risk"],
        symbol,
        signal_mult=sig_mult,
        slot_decay_mult=slot_mult,
        enforce_ceiling=True,
    )
    assert ceiling is not None
    assert eff_pct <= ceiling + 1e-9
    expected_max = 3.0 if (symbol == "XAUUSD" and slot_mult > 1.0) else 2.0
    if slot_mult < 1.0 and symbol != "XAUUSD":
        expected_max = min(expected_max, 2.0 * slot_mult)
    assert eff_pct <= expected_max + 1e-9


@pytest.mark.asyncio
async def test_paper_trade_record_enforces_energy_and_usd_concentration_in_risk_gate(db_session):
    """Prove XTIUSD open in PaperTradeRecord blocks XBRUSD even via single-symbol RiskGate path."""
    settings = _hybrid_8_profile_b_settings()
    gate = RiskGate(settings=settings)
    now = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)

    db_session.add(
        PaperTradeRecord(
            symbol="XTIUSD",
            direction="buy",
            entry_price=70.0,
            stop_loss=68.5,
            take_profit=73.0,
            initial_stop_loss=68.5,
            initial_risk_pct=2.0,
            opened_at=now,
            status="open",
        )
    )
    await db_session.commit()

    # Single-symbol RiskGate correlation/concentration check must reject XBRUSD (ENERGY cap = 1)
    # even when rolling correlation is neutralized to 0.0
    with patch(
        "monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.0, "test"))
    ):
        ok_xbr, reason_xbr = await gate._check_correlation(db_session, "XBRUSD", "buy", is_paper=True)
        assert ok_xbr is False
        assert "ENERGY" in reason_xbr

        # Buying EURUSD is NOT falsely blocked by XTIUSD in USD net exposure (Energy USD delta = 0)
        ok_eur, _ = await gate._check_correlation(db_session, "EURUSD", "buy", is_paper=True)
        assert ok_eur is True

    # Batch filter_correlated_proposals in paper mode also sees PaperTradeRecord
    kept, rejected = await filter_correlated_proposals(
        db_session,
        [("XBRUSD", {"decision": "buy", "confidence": 0.9})],
        settings=settings,
        is_paper=True,
    )
    assert kept == []
    assert len(rejected) == 1
    assert "ENERGY" in rejected[0][2]


def test_broker_aliases_and_commodity_usd_delta_isolation():
    assert get_asset_group("USOIL") == "ENERGY"
    assert get_asset_group("UKOIL.m") == "ENERGY"
    assert get_asset_group("GOLD") == "METALS"
    assert _get_usd_directional_delta("XTIUSD", "buy") == 0
    assert _get_usd_directional_delta("XBRUSD", "sell") == 0
    assert _get_usd_directional_delta("BTCUSD", "buy") == 0
    assert _get_usd_directional_delta("EURUSD", "buy") == -1
    assert _get_usd_directional_delta("XAUUSD", "buy") == -1


@hyp_settings(max_examples=80, deadline=None)
@given(
    proposals=st.lists(
        st.tuples(st.sampled_from(CLASSIC_ASSET_UNIVERSE), st.sampled_from(["buy", "sell"])),
        min_size=1,
        max_size=15,
    )
)
def test_hypothesis_classic8_concentration_invariants(proposals):
    settings = _hybrid_8_profile_b_settings()
    accepted: list[dict] = []
    for sym, direction in proposals:
        ok, _ = check_single_proposal_concentration(
            symbol=sym,
            direction=direction,
            open_positions=accepted,
            max_usd_exposure=3,
            settings=settings,
        )
        if ok:
            accepted.append({"symbol": sym, "direction": direction})

    energy_cnt = sum(1 for p in accepted if get_asset_group(p["symbol"]) == "ENERGY")
    crypto_cnt = sum(1 for p in accepted if get_asset_group(p["symbol"]) == "CRYPTO")
    metals_cnt = sum(1 for p in accepted if get_asset_group(p["symbol"]) == "METALS")
    usd_maj_cnt = sum(1 for p in accepted if get_asset_group(p["symbol"]) == "USD_MAJORS")
    net_usd = sum(_get_usd_directional_delta(p["symbol"], p["direction"]) for p in accepted)

    assert energy_cnt <= 1
    assert crypto_cnt <= 1
    assert metals_cnt <= 2
    assert usd_maj_cnt <= 3
    assert abs(net_usd) <= 3


def test_get_timesfm_config_handles_none_and_nested_dict():
    assert get_timesfm_config(None) == {}
    assert get_timesfm_config({"trading": None}) == {}
    merged = get_timesfm_config(
        {
            "trading": {"timesfm": {"enabled": True, "sidecar_url": "http://127.0.0.1:8002", "device": "cpu"}},
            "timesfm": {"sidecar_timeout": 4.0},
        }
    )
    assert merged["sidecar_url"] == "http://127.0.0.1:8002"
    assert merged["device"] == "cpu"
    assert merged["sidecar_timeout"] == 4.0


@pytest.mark.asyncio
async def test_fetch_open_exposure_positions_excludes_inflight_order_id(db_session):
    """Prove lock-held concentration recheck excludes the order currently being submitted."""
    settings = _hybrid_8_profile_b_settings()
    now = datetime(2026, 11, 17, 10, 0, tzinfo=timezone.utc)

    db_session.add(
        PaperTradeRecord(
            symbol="EURUSD",
            direction="buy",
            entry_price=1.10,
            stop_loss=1.09,
            take_profit=1.12,
            initial_stop_loss=1.09,
            initial_risk_pct=2.0,
            opened_at=now,
            status="open",
        )
    )
    xti_order = OrderCreator.create_order(
        symbol="XTIUSD",
        order_type="market",
        direction="buy",
        requested_price=70.0,
        requested_volume=0.1,
        analysis_id=None,
        is_paper=True,
    )
    xti_order.status = OrderStatus.SUBMITTED
    db_session.add(xti_order)
    await db_session.commit()

    # Without excluding xti_order.id, self-counting triggers ENERGY (2 > 1) false block
    with_self = await fetch_open_exposure_positions(db_session, is_paper=True)
    ok_self, reason_self = check_single_proposal_concentration(
        symbol="XTIUSD",
        direction="buy",
        open_positions=with_self,
        max_usd_exposure=3,
        settings=settings,
    )
    assert ok_self is False
    assert "ENERGY" in reason_self

    # Excluding xti_order.id preserves EURUSD exposure while allowing XTIUSD
    without_self = await fetch_open_exposure_positions(db_session, is_paper=True, exclude_order_id=xti_order.id)
    ok_excl, _ = check_single_proposal_concentration(
        symbol="XTIUSD",
        direction="buy",
        open_positions=without_self,
        max_usd_exposure=3,
        settings=settings,
    )
    assert ok_excl is True

    # A separate concurrent XBRUSD order STILL blocks XTIUSD
    xbr_order = OrderCreator.create_order(
        symbol="XBRUSD",
        order_type="market",
        direction="buy",
        requested_price=75.0,
        requested_volume=0.1,
        analysis_id=None,
        is_paper=True,
    )
    xbr_order.status = OrderStatus.SUBMITTED
    db_session.add(xbr_order)
    await db_session.commit()

    with_other = await fetch_open_exposure_positions(db_session, is_paper=True, exclude_order_id=xti_order.id)
    ok_other, reason_other = check_single_proposal_concentration(
        symbol="XTIUSD",
        direction="buy",
        open_positions=with_other,
        max_usd_exposure=3,
        settings=settings,
    )
    assert ok_other is False
    assert "ENERGY" in reason_other
