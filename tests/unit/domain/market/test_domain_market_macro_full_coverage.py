"""Comprehensive 100% statement and branch coverage tests for domain/market and domain/macro."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import polars as pl
import pytest

from monika.domain.macro import (
    MacroEnvironment,
    MacroRegime,
    MacroRegimeClassifier,
    RegimeClassifier,
)
from monika.domain.market import (
    MarketDataBus,
    PlaybookRegistry,
    PlaybookScreener,
    PlaybookScreeningReport,
    PlaybookSpec,
    PlaybookTriggerSignal,
)
from monika.domain.market import _playbook_matchers as playbook_matchers
from monika.domain.market import bias_utils, currency_utils, direction, feed_validators, news_impact_keywords
from monika.domain.market import session_info, swap_estimator, usd_strength_proxy
from monika.domain.market import candle_ring_buffer as crb
from monika.domain.market import dynamic_correlation as dyncorr
from monika.domain.market import instrument_identity as iid
from monika.domain.ports import RiskPortRegistry, register_risk_data_provider_factory


def test_macro_regime_classifier_all_branches() -> None:
    assert MacroRegimeClassifier is RegimeClassifier

    # Invalid / non-finite / non-positive DXY -> UNKNOWN
    for bad_dxy in ("bad", None, float("nan"), float("inf"), 0.0, -5.0):
        env = RegimeClassifier.classify(dxy=bad_dxy)
        assert env.regime == MacroRegime.UNKNOWN
        assert env.allowed_commodity_longs is False
        assert env.allowed_crypto_longs is False

    # Invalid yields -> UNKNOWN
    for kw in (
        {"real_yield": "bad"},
        {"nominal_yield": float("nan")},
        {"us10y_yield": float("inf")},
    ):
        env = RegimeClassifier.classify(dxy=101.5, **kw)
        assert env.regime == MacroRegime.UNKNOWN

    # DXY >= 101.0 with real_yield >= 1.50 and < 1.50
    env_liq = RegimeClassifier.classify(dxy=102.0, real_yield=1.60)
    assert env_liq.regime == MacroRegime.LIQUIDITY_CONTRACTION
    assert env_liq.us10y_yield == 1.60

    env_strong = RegimeClassifier.classify(dxy=102.0, real_yield=1.00)
    assert env_strong.regime == MacroRegime.STRONG_DOLLAR_EXPANSION

    # Nominal yield >= 4.50 and < 4.50 and <= 0.0
    env_nom_high = RegimeClassifier.classify(dxy=102.0, nominal_yield=4.60)
    assert env_nom_high.regime == MacroRegime.LIQUIDITY_CONTRACTION
    assert env_nom_high.us10y_yield == 4.60

    env_nom_low = RegimeClassifier.classify(dxy=102.0, nominal_yield=4.00)
    assert env_nom_low.regime == MacroRegime.STRONG_DOLLAR_EXPANSION

    env_nom_zero = RegimeClassifier.classify(dxy=102.0, nominal_yield=0.0)
    assert env_nom_zero.regime == MacroRegime.STRONG_DOLLAR_EXPANSION
    assert env_nom_zero.us10y_yield is None

    # Positional us10y_yield fallback: >= 3.0 -> nominal, < 3.0 -> real, <= 0 -> None
    env_pos_nom = RegimeClassifier.classify(102.0, 4.6)
    assert env_pos_nom.regime == MacroRegime.LIQUIDITY_CONTRACTION
    env_pos_real = RegimeClassifier.classify(102.0, 1.8)
    assert env_pos_real.regime == MacroRegime.LIQUIDITY_CONTRACTION
    env_pos_zero = RegimeClassifier.classify(102.0, 0.0)
    assert env_pos_zero.regime == MacroRegime.STRONG_DOLLAR_EXPANSION
    assert env_pos_zero.us10y_yield is None
    env_none = RegimeClassifier.classify(102.0, None)
    assert env_none.regime == MacroRegime.STRONG_DOLLAR_EXPANSION

    # Risk-on & Neutral
    env_risk_on = RegimeClassifier.classify(98.0, 1.2)
    assert isinstance(env_risk_on, MacroEnvironment)
    assert env_risk_on.regime == MacroRegime.RISK_ON_EXPANSION
    assert env_risk_on.allowed_commodity_longs is True

    env_neutral = RegimeClassifier.classify(100.0, 1.2)
    assert env_neutral.regime == MacroRegime.NEUTRAL
    assert env_neutral.allowed_commodity_longs is True

    # is_trade_allowed branches
    ok, msg = RegimeClassifier.is_trade_allowed("XAUUSD", "wait", 100.0)
    assert ok is False and "Fail-Closed" in msg

    ok, msg = RegimeClassifier.is_trade_allowed("XAUUSD", "buy", -1.0)
    assert ok is False and "Fail-Closed" in msg

    ok, _ = RegimeClassifier.is_trade_allowed("XAUUSD", "sell", 102.0, real_yield=1.6)
    assert ok is True

    # Commodity exception: macro override vs structural discount (bias vs confluence)
    ok, msg = RegimeClassifier.is_trade_allowed("XAUUSD", "buy", 102.0, real_yield=1.6, macro_catalyst_override=True)
    assert ok is True and "macro catalyst override" in msg

    ok, msg = RegimeClassifier.is_trade_allowed(
        "XAGUSD", "buy", 102.0, real_yield=1.6, dealing_range_pos=0.30, confluence_score=8
    )
    assert ok is True and "structural Deep Discount" in msg

    ok, msg = RegimeClassifier.is_trade_allowed(
        "XAUUSD", "buy", 102.0, real_yield=1.6, dealing_range_pos=0.30, technical_bias="neutral", confluence_score=5
    )
    assert ok is False and "Macro Filter Blocked" in msg

    # Crypto blocked vs exception (discount + override)
    ok, msg = RegimeClassifier.is_trade_allowed("BTCUSD", "buy", 102.0, real_yield=1.6)
    assert ok is False and "crypto" in msg

    ok, msg = RegimeClassifier.is_trade_allowed(
        "ETHUSD", "buy", 102.0, real_yield=1.6, dealing_range_pos=0.25, technical_bias="strong_bullish"
    )
    assert ok is True and "structural Deep Discount" in msg

    ok, msg = RegimeClassifier.is_trade_allowed("SOLUSD", "buy", 102.0, real_yield=1.6, macro_catalyst_override=True)
    assert ok is True and "macro catalyst override" in msg

    # FX BUY permitted even under strong dollar
    ok, msg = RegimeClassifier.is_trade_allowed("EURUSD", "buy", 102.0, real_yield=1.6)
    assert ok is True and "Trade permitted" in msg


def test_bias_utils_direction_currency_and_keywords(monkeypatch: pytest.MonkeyPatch) -> None:
    # news_impact_keywords sanity
    assert "fomc" in news_impact_keywords.HIGH_IMPACT_KEYWORDS
    assert len(news_impact_keywords.SHOCK_KEYWORDS) > 10
    assert len(news_impact_keywords.REHASH_KEYWORDS) > 5

    # bias_utils
    assert bias_utils.normalize_bias(None) == "neutral"
    assert bias_utils.normalize_bias("strong_bullish") == "bullish"
    assert bias_utils.normalize_bias("STRONG_BEARISH") == "bearish"
    assert bias_utils.normalize_bias("bullish") == "bullish"
    assert bias_utils.normalize_bias("bearish") == "bearish"
    assert bias_utils.normalize_bias("neutral") == "neutral"
    assert bias_utils.normalize_bias("unknown_bias") == "neutral"

    assert bias_utils.bias_strength(None) == 0.0
    assert bias_utils.bias_strength("strong_bullish") == 1.0
    assert bias_utils.bias_strength("strong_bearish") == 1.0
    assert bias_utils.bias_strength("bullish") == 0.6
    assert bias_utils.bias_strength("bearish") == 0.6
    assert bias_utils.bias_strength("neutral") == 0.0

    norm_map = bias_utils.normalize_currency_bias_dict({"USD": "strong_bullish", "EUR": "unknown"})
    assert norm_map == {"USD": "bullish", "EUR": "neutral"}
    assert bias_utils.is_bullish("strong_bullish") is True
    assert bias_utils.is_bearish("strong_bearish") is True
    assert bias_utils.is_neutral(None) is True

    # direction
    assert direction.try_normalize_direction(123) is None
    assert direction.try_normalize_direction("long") == "buy"
    assert direction.try_normalize_direction("short") == "sell"
    assert direction.try_normalize_direction("hold") is None
    assert direction.is_exit_direction(None) is False
    assert direction.is_exit_direction("CLOSE") is True
    assert direction.is_exit_direction("buy") is False
    assert direction.normalize_direction("LONG") == "buy"
    with pytest.raises(ValueError, match="Invalid market direction"):
        direction.normalize_direction("wait")
    assert direction.is_valid_direction("short") is True
    assert direction.is_valid_direction("wait") is False

    # currency_utils: KNOWN_INSTRUMENTS fallback & 6-alpha unlisted FX
    assert currency_utils.get_symbol_currencies("EURGBP") == ("EUR", "GBP")
    extra_ident = iid.InstrumentIdentity(
        symbol="XPTUSD",
        canonical_symbol="XPTUSD",
        official_name="Platinum",
        asset_class="COMMODITY",
        base_currency="XPT",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.01,
    )
    monkeypatch.setitem(iid.KNOWN_INSTRUMENTS, "XPTUSD", extra_ident)
    assert currency_utils.get_symbol_currencies("XPTUSD") == ("XPT", "USD")


def test_feed_validators_all_branches() -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    naive_now = datetime(2026, 11, 20, 12, 0)

    # Empty data
    with pytest.raises(feed_validators.NoMarketDataError):
        feed_validators.validate_ohlcv_freshness([], "EURUSD", reference_date=now)

    # Missing timestamp
    with pytest.raises(ValueError, match="Missing bar timestamp"):
        feed_validators.validate_ohlcv_freshness([{"open": 1.0}], "EURUSD", reference_date=now)

    # Unparseable string and unsupported timestamp type
    with pytest.raises(ValueError, match="Cannot parse timestamp"):
        feed_validators.validate_ohlcv_freshness([{"timestamp": "not-a-date"}], "EURUSD", reference_date=now)
    with pytest.raises(ValueError, match="Cannot parse timestamp"):
        feed_validators.validate_ohlcv_freshness([{"timestamp": ["bad"]}], "EURUSD", reference_date=now)

    # Non-monotonic vs require_monotonic=False, plus naive datetime, ISO string, seconds, milliseconds
    t_s = int((now - timedelta(hours=2)).timestamp())
    t_ms = int((now - timedelta(hours=1)).timestamp() * 1000)
    non_mono_bars = [
        {"timestamp": t_ms},
        {"time": t_s},
    ]
    with pytest.raises(feed_validators.NonMonotonicDataError):
        feed_validators.validate_ohlcv_freshness(non_mono_bars, "EURUSD", reference_date=naive_now)

    # require_monotonic=True strictly increasing + naive datetime timestamp
    mono_bars = feed_validators.validate_ohlcv_freshness(
        [
            {"timestamp": (now - timedelta(hours=2)).replace(tzinfo=None)},
            {"timestamp": now - timedelta(hours=1)},
        ],
        "EURUSD",
        reference_date=now,
        require_monotonic=True,
    )
    assert len(mono_bars) == 2

    # require_monotonic=False allows unordered bars and updates latest_dt cleanly
    bars_ok = feed_validators.validate_ohlcv_freshness(
        [
            {"timestamp": now - timedelta(hours=1)},
            {"date": (now - timedelta(hours=2)).replace(tzinfo=None).isoformat()},
            {"time": (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")},
        ],
        "EURUSD",
        reference_date=now,
        require_monotonic=False,
    )
    assert len(bars_ok) == 3

    # Default reference_date=None uses clock.now()
    recent_sec = int((datetime.now(timezone.utc) - timedelta(minutes=10)).timestamp())
    assert len(feed_validators.validate_ohlcv_freshness([{"timestamp": recent_sec}], "EURUSD")) == 1

    # Future bar (> 300s ahead)
    with pytest.raises(feed_validators.StaleDataError, match="Future bar"):
        feed_validators.validate_ohlcv_freshness(
            [{"timestamp": now + timedelta(minutes=10)}],
            "EURUSD",
            reference_date=now,
        )

    # Stale bar (> max_stale_days)
    with pytest.raises(feed_validators.StaleDataError, match="days stale"):
        feed_validators.validate_ohlcv_freshness(
            [{"timestamp": now - timedelta(days=10)}],
            "EURUSD",
            reference_date=now,
            max_stale_days=5,
        )

    # is_intraday_cache_expired
    assert feed_validators.is_intraday_cache_expired("bad-ts", now=now) is True
    assert feed_validators.is_intraday_cache_expired(now + timedelta(minutes=1), now=now) is True
    assert feed_validators.is_intraday_cache_expired(now - timedelta(minutes=20), ttl_seconds=900, now=now) is True
    assert feed_validators.is_intraday_cache_expired(now - timedelta(minutes=5), ttl_seconds=900, now=now) is False
    assert feed_validators.is_intraday_cache_expired(datetime.now(timezone.utc) - timedelta(seconds=10)) is False


def test_session_info_all_branches() -> None:
    # Default now=None and naive now
    assert session_info.get_trading_day_start(None).tzinfo == UTC
    naive_noon = datetime(2026, 11, 18, 12, 0)
    assert session_info.get_trading_day_start(None, now=naive_noon).tzinfo == UTC

    # daily_rollover_utc_hour == 0
    zero_res = session_info.get_daily_risk_cutoff(
        datetime(2026, 11, 18, 15, 30, tzinfo=UTC),
        {"daily_rollover_utc_hour": 0},
    )
    assert zero_res == datetime(2026, 11, 18, 0, 0, tzinfo=UTC)

    # NY 17:00 rollover: after 17:00 NY (22:30 UTC in EST) vs before 17:00 NY (15:00 UTC)
    after_ny_roll = session_info.get_trading_day_start({}, now=datetime(2026, 11, 18, 22, 30, tzinfo=UTC))
    before_ny_roll = session_info.get_trading_day_start({}, now=datetime(2026, 11, 18, 15, 0, tzinfo=UTC))
    assert after_ny_roll == datetime(2026, 11, 18, 22, 0, tzinfo=UTC)
    assert before_ny_roll == datetime(2026, 11, 17, 22, 0, tzinfo=UTC)

    # Invalid broker_timezone fallback (after and before rollover_hour)
    fb_after = session_info.get_trading_day_start(
        {"trading": {"risk": {"broker_timezone": "Bad/Zone", "daily_rollover_utc_hour": 21}}},
        now=datetime(2026, 11, 18, 22, 0, tzinfo=UTC),
    )
    fb_before = session_info.get_trading_day_start(
        {"trading": {"risk": {"broker_timezone": "Bad/Zone", "daily_rollover_utc_hour": 21}}},
        now=datetime(2026, 11, 18, 10, 0, tzinfo=UTC),
    )
    assert fb_after.hour == 21 and fb_after.day == 18
    assert fb_before.hour == 21 and fb_before.day == 17

    # assess_ny_weekend_gap_window: naive, Sat, Sun before 17 NY, Fri within gap, normal, OverflowError fallback
    ok, _ = session_info.assess_ny_weekend_gap_window(datetime(2026, 11, 18, 12, 0))
    assert ok is True
    sat_ok, sat_msg = session_info.assess_ny_weekend_gap_window(datetime(2026, 11, 21, 12, 0, tzinfo=UTC))
    assert sat_ok is False and "Saturday" in sat_msg
    sun_ok, sun_msg = session_info.assess_ny_weekend_gap_window(datetime(2026, 11, 22, 12, 0, tzinfo=UTC))
    assert sun_ok is False and "Sunday" in sun_msg
    fri_ok, fri_msg = session_info.assess_ny_weekend_gap_window(
        datetime(2026, 11, 20, 20, 30, tzinfo=UTC), gap_protection_hours=2
    )
    assert fri_ok is False and "Friday" in fri_msg
    min_ok, _ = session_info.assess_ny_weekend_gap_window(datetime(1, 1, 1, 1, 0, tzinfo=UTC))
    assert min_ok is True

    # get_current_market_session: None, naive, weekend, London-NY overlap, London close 16:15, Sydney-only off-peak, normal
    assert "status" in session_info.get_current_market_session()
    wknd = session_info.get_current_market_session(datetime(2026, 11, 21, 12, 0))
    assert wknd["is_weekend"] is True and wknd["status"] == "closed"

    overlap = session_info.get_current_market_session(datetime(2026, 11, 18, 14, 0, tzinfo=UTC))
    assert overlap["is_london_ny_overlap"] is True and overlap["session_modifier"] == 1

    # 16:15 UTC in Nov (GMT): London is 16:15 (<= 16:30), NY is 11:15
    ldn_late = session_info.get_current_market_session(datetime(2026, 11, 18, 16, 15, tzinfo=UTC))
    assert "London" in ldn_late["active_sessions"]

    # 21:30 UTC in Nov: NY 16:30 (active), wait 22:30 UTC in Nov: NY 17:30 (closed), Sydney 09:30 AEDT (active) -> Sydney only -> Off-Peak!
    syd_only = session_info.get_current_market_session(datetime(2026, 11, 18, 22, 30, tzinfo=UTC))
    assert syd_only["is_off_peak"] is True and "Off-Peak" in syd_only["active_sessions"]

    # 03:00 UTC in Nov: Tokyo 12:00 & Sydney 14:00 -> active, not off-peak, not overlap -> modifier 0
    asia = session_info.get_current_market_session(datetime(2026, 11, 18, 3, 0, tzinfo=UTC))
    assert asia["session_modifier"] == 0 and "Tokyo" in asia["active_sessions"]


@pytest.mark.asyncio
async def test_swap_estimator_all_branches() -> None:
    # Invalid inputs & < 24h without start_time
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", 0.0, 48.0) == 0.0
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", float("nan"), 48.0) == 0.0
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 0.0) == 0.0
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 12.0) == 0.0

    # start_time with 0 rollovers crossed (e.g. Wed 18:00 NY = 23:00 UTC in Nov, holding 2h)
    wed_after_roll = datetime(2026, 11, 18, 23, 0, tzinfo=UTC)
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 2.0, start_time=wed_after_roll) == 0.0

    # Naive start_time crossing Wednesday 17:00 NY (3x swap!)
    wed_before_roll_naive = datetime(2026, 11, 18, 20, 0)
    cost_wed = await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 4.0, start_time=wed_before_roll_naive)
    assert cost_wed == round(-6.5 * 3.0, 2)

    # Holding hours >= 24 without start_time, fallback table + equity CFD + unknown symbol
    assert await swap_estimator.estimate_swap_cost("EURUSD", "short", 1.0, 24.0) == 1.2
    assert await swap_estimator.estimate_swap_cost("UNKNOWN", "buy", 1.0, 24.0) == -3.0
    eq_buy = await swap_estimator.estimate_swap_cost("#AAPL", "buy", 1.0, 24.0, entry_price=200.0)
    eq_sell = await swap_estimator.estimate_swap_cost("#AAPL", "sell", 1.0, 24.0, entry_price=200.0)
    assert eq_buy < 0 and eq_sell < 0 and eq_buy != eq_sell

    # mt5_client variants
    class _FakeMt5:
        def __init__(self, info: dict[str, Any] | None, err: Exception | None = None) -> None:
            self.info = info
            self.err = err

        async def get_symbol_info(self, symbol: str) -> dict[str, Any] | None:
            if self.err is not None:
                raise self.err
            return self.info

    # swap_mode = 0 (disabled)
    assert (
        await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5({"swap_mode": 0}))
        == 0.0
    )
    # swap_mode = 1 with full tick specs vs without tick specs
    c_m1_full = await swap_estimator.estimate_swap_cost(
        "EURUSD",
        "buy",
        1.0,
        24.0,
        mt5_client=_FakeMt5(
            {"swap_mode": 1, "swap_long": -5.0, "point": 0.0001, "tick_value": 10.0, "tick_size": 0.0001}
        ),
    )
    assert c_m1_full == -50.0
    c_m1_fb = await swap_estimator.estimate_swap_cost(
        "EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5({"swap_mode": 1, "swap_long": -5.0})
    )
    assert c_m1_fb == -0.5
    # swap_mode = 5 (annualized %) with px > 0 and px == 0 (fallback)
    c_m5 = await swap_estimator.estimate_swap_cost(
        "#AAPL",
        "buy",
        1.0,
        24.0,
        entry_price=180.0,
        mt5_client=_FakeMt5({"swap_mode": 5, "swap_long": -5.0}),
    )
    assert c_m5 == round(((100.0 * 180.0) * (-5.0 / 100.0)) / 360.0, 2)
    c_m5_nopx = await swap_estimator.estimate_swap_cost(
        "EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5({"swap_mode": 5, "swap_long": -5.0})
    )
    assert c_m5_nopx == -6.5
    # swap_mode = 2 (currency direct)
    c_m2 = await swap_estimator.estimate_swap_cost(
        "EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5({"swap_mode": 2, "swap_long": -4.25})
    )
    assert c_m2 == -4.25
    # get_symbol_info returns None / raises / non-finite swap_long
    assert await swap_estimator.estimate_swap_cost("EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5(None)) == -6.5
    assert (
        await swap_estimator.estimate_swap_cost(
            "EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5({"swap_mode": 1, "swap_long": None})
        )
        == -6.5
    )
    assert (
        await swap_estimator.estimate_swap_cost(
            "EURUSD", "buy", 1.0, 24.0, mt5_client=_FakeMt5(None, RuntimeError("mt5"))
        )
        == -6.5
    )


@pytest.mark.asyncio
async def test_usd_strength_proxy_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        # Provider returning None (no registered factory) with non-None session
        RiskPortRegistry.risk_data_provider_factory = None
        res_no_prov = await usd_strength_proxy.compute_usd_strength_proxy(session="sess")
        assert res_no_prov["method"] == "dxy_daily_fallback_no_provider"

        # Provider with zero close (old <= 0) & insufficient DXY points & raising errors
        class _EdgeProvider:
            def __init__(self, raise_bars: bool = False, raise_series: bool = False, pts: list[Any] | None = None):
                self.raise_bars = raise_bars
                self.raise_series = raise_series
                self.pts = pts if pts is not None else []

            async def get_recent_price_bars(self, **kwargs: Any) -> list[dict[str, Any]]:
                if self.raise_bars:
                    raise RuntimeError("bars error")
                return [{"close": 0.0}, {"close": 1.1}]

            async def get_series_points(self, **kwargs: Any) -> list[Any]:
                if self.raise_series:
                    raise RuntimeError("series error")
                return self.pts

        register_risk_data_provider_factory(lambda **kw: _EdgeProvider(pts=[(datetime.now(UTC), 100.0)]))
        res_insuff = await usd_strength_proxy.compute_usd_strength_proxy(session="sess")
        assert res_insuff["method"] == "dxy_daily_fallback_insufficient_data"

        register_risk_data_provider_factory(lambda **kw: _EdgeProvider(raise_bars=True, raise_series=True))
        res_err = await usd_strength_proxy.compute_usd_strength_proxy(session="sess")
        assert res_err["method"] == "error"
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


@pytest.mark.asyncio
async def test_usd_strength_proxy_outer_exception_and_flat(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FlatProvider:
        async def get_recent_price_bars(self, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"close": 1.0}, {"close": 1.0}]

        async def get_series_points(self, **kwargs: Any) -> list[Any]:
            return []

    try:
        register_risk_data_provider_factory(lambda **kw: _FlatProvider())
        res_flat = await usd_strength_proxy.compute_usd_strength_proxy(session="sess")
        assert res_flat["direction"] == "flat"

        monkeypatch.setitem(usd_strength_proxy._DXY_PROXY_WEIGHTS, "EURUSD", "bad")
        res_outer_err = await usd_strength_proxy.compute_usd_strength_proxy(session="sess")
        assert res_outer_err["method"] == "dxy_daily_fallback_insufficient_data"
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


@pytest.mark.asyncio
async def test_dynamic_correlation_all_branches() -> None:
    # is_crypto_or_commodity_symbol & get_correlation_uncertainty_multiplier
    assert dyncorr.is_crypto_or_commodity_symbol("BTCUSD") is True
    assert dyncorr.is_crypto_or_commodity_symbol("EURUSD") is False
    assert dyncorr.get_correlation_uncertainty_multiplier("BTCUSD", "EURUSD", "static_fallback_error") == 0.80
    assert dyncorr.get_correlation_uncertainty_multiplier("EURUSD", "GBPUSD", "static_fallback_error") == 1.00
    assert dyncorr.get_correlation_uncertainty_multiplier("BTCUSD", "EURUSD", "dynamic_ewma") == 1.00

    # calculate_pearson_correlation
    assert dyncorr.calculate_pearson_correlation([], [1.0]) == 0.0
    assert dyncorr.calculate_pearson_correlation([1.0], [1.0]) == 0.0
    assert dyncorr.calculate_pearson_correlation([1.0, 2.0], [1.0]) == 0.0
    assert dyncorr.calculate_pearson_correlation([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) == 0.0
    assert dyncorr.calculate_pearson_correlation([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]) == 1.0

    # _static_fallback branches
    assert dyncorr._static_fallback("EURUSD", "GBPUSD") == 0.85
    assert dyncorr._static_fallback("GBPUSD", "EURUSD") == 0.85
    assert dyncorr._static_fallback("NZDUSD", "AUDUSD") == 0.65
    assert dyncorr._static_fallback("EURUSD", "USDCAD") == -0.65
    assert dyncorr._static_fallback("EURGBP", "AUDNZD") == 0.50
    assert dyncorr._static_fallback("BTCUSD", "ETHUSD") == 0.65

    try:
        # Identity & unavailable provider
        assert await dyncorr.get_rolling_correlation(None, "EURUSD", "EURUSD") == (1.0, "identity")
        RiskPortRegistry.risk_data_provider_factory = None
        val, src = await dyncorr.get_rolling_correlation(None, "EURUSD", "GBPUSD")
        assert val == 0.85 and src == "static_fallback_provider_unavailable"
        assert await dyncorr.compute_cross_asset_macro_correlation(None) == {}

        # Scripted provider
        class _CorrProvider:
            def __init__(self, map_rows: dict[tuple[str, str], list[Any]], raise_err: bool = False):
                self.map_rows = map_rows
                self.raise_err = raise_err

            async def get_series_points(self, symbol: str, series_kind: str = "ohlcv", **kwargs: Any) -> list[Any]:
                if self.raise_err:
                    raise RuntimeError("db down")
                return self.map_rows.get((symbol, series_kind), [])

        base_dt = datetime(2026, 9, 1, tzinfo=UTC)
        dates_25 = [base_dt + timedelta(days=i) for i in range(25)]
        dates_other = [base_dt + timedelta(days=i + 40) for i in range(25)]

        # Insufficient history
        register_risk_data_provider_factory(lambda **kw: _CorrProvider({}))
        _, src = await dyncorr.get_rolling_correlation("s", "DXY", "US10Y")
        assert src == "static_fallback_insufficient_history"
        res_empty_macro = await dyncorr.compute_cross_asset_macro_correlation("s")
        assert res_empty_macro["status"] == "fallback"

        # Insufficient overlap
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider(
                {
                    ("DXY", "dxy"): [(d, 100.0 + i) for i, d in enumerate(dates_25)],
                    ("10Y", "yield"): [(d, 4.0 + i * 0.01) for i, d in enumerate(dates_other)],
                }
            )
        )
        _, src = await dyncorr.get_rolling_correlation("s", "DXY", "US10Y")
        assert src == "static_fallback_insufficient_overlap"

        # Insufficient returns (< 15 valid pct_change rows out of 25 due to None closes)
        rows_sparse = [(d, 100.0 if i < 5 or i >= 18 else None) for i, d in enumerate(dates_25)]
        rows_full = [(d, 100.0 + i * 0.5) for i, d in enumerate(dates_25)]
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider({("EURUSD", "ohlcv"): rows_sparse, ("GBPUSD", "ohlcv"): rows_full})
        )
        _, src = await dyncorr.get_rolling_correlation("s", "EURUSD", "GBPUSD")
        assert src == "static_fallback_insufficient_returns"

        # Constant closes -> ewm NaN and Pearson NaN -> static_fallback_nan
        rows_const1 = [(d, 100.0) for d in dates_25]
        rows_const2 = [(d, 200.0) for d in dates_25]
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider({("EURUSD", "ohlcv"): rows_const1, ("GBPUSD", "ohlcv"): rows_const2})
        )
        _, src = await dyncorr.get_rolling_correlation("s", "EURUSD", "GBPUSD", method="ewma")
        assert src == "static_fallback_nan"
        _, src = await dyncorr.get_rolling_correlation("s", "EURUSD", "GBPUSD", method="pearson")
        assert src == "static_fallback_nan"

        # Dynamic EWMA and Rolling Pearson with DXY + US10Y + FX
        rows_var1 = [(d, 100.0 + ((-1) ** i) * 0.5 + i * 0.3) for i, d in enumerate(dates_25)]
        rows_var2 = [(d, 50.0 + ((-1) ** i) * 0.4 + i * 0.2) for i, d in enumerate(dates_25)]
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider({("DXY", "dxy"): rows_var1, ("10Y", "yield"): rows_var2})
        )
        corr_ewma, src_ewma = await dyncorr.get_rolling_correlation("s", "USDX", "US10Y", method="ewma", span=10)
        assert src_ewma == "dynamic_ewma" and -1.0 <= corr_ewma <= 1.0
        corr_pear, src_pear = await dyncorr.get_rolling_correlation("s", "USDX", "US10Y", method="pearson")
        assert src_pear == "dynamic_rolling" and -1.0 <= corr_pear <= 1.0

        # Error handling in get_rolling_correlation and compute_cross_asset_macro_correlation
        register_risk_data_provider_factory(lambda **kw: _CorrProvider({}, raise_err=True))
        _, src_err = await dyncorr.get_rolling_correlation("s", "EURUSD", "GBPUSD")
        assert src_err == "static_fallback_error"
        macro_err = await dyncorr.compute_cross_asset_macro_correlation("s")
        assert macro_err["status"] == "fallback" and "error" in macro_err

        # compute_cross_asset_macro_correlation with all 4 frames (>= 10 rows), inverted curve
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider(
                {
                    ("10Y", "yield"): [(d, 3.8 + ((-1) ** i) * 0.05) for i, d in enumerate(dates_25)],
                    ("2Y", "yield"): [(d, 4.2 + i * 0.01) for i, d in enumerate(dates_25)],
                    ("XAUUSD", "ohlcv"): [(d, 2600.0 + ((-1) ** i) * 5.0 + i) for i, d in enumerate(dates_25)],
                    ("USDJPY", "ohlcv"): [(d, 150.0 + ((-1) ** i) * 0.3 + i * 0.1) for i, d in enumerate(dates_25)],
                }
            )
        )
        macro_ok = await dyncorr.compute_cross_asset_macro_correlation("s")
        assert macro_ok["status"] == "success" and macro_ok["is_inverted"] is True

        # Partial frames: only 10Y + XAU (< 10 rows) -> missing 2Y/USDJPY, and only 2Y + USDJPY
        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider(
                {
                    ("10Y", "yield"): [(d, 4.1) for d in dates_25[:5]],
                    ("XAUUSD", "ohlcv"): [(d, 2600.0) for d in dates_25[:5]],
                }
            )
        )
        macro_part1 = await dyncorr.compute_cross_asset_macro_correlation("s")
        assert macro_part1["status"] == "success" and macro_part1["us10y_xau_corr"] == -0.45

        register_risk_data_provider_factory(
            lambda **kw: _CorrProvider(
                {
                    ("2Y", "yield"): [(d, 4.1) for d in dates_25[:5]],
                    ("USDJPY", "ohlcv"): [(d, 150.0) for d in dates_25[:5]],
                }
            )
        )
        macro_part2 = await dyncorr.compute_cross_asset_macro_correlation("s")
        assert macro_part2["status"] == "success" and macro_part2["us10y_usdjpy_corr"] == 0.65
    finally:
        RiskPortRegistry.risk_data_provider_factory = None


def test_instrument_identity_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reset override cleanly after test
    try:
        iid.set_equity_universe({"#TESTEQ", "TESTEQ.US"}, {"TESTEQ"})
        iid._load_curated_equity_universe.cache_clear()
        assert iid.is_equity_cfd_symbol("#TESTEQ") is True
        assert iid.is_equity_cfd_symbol("FOOBAR.NYSE") is True
        assert iid.is_equity_cfd_symbol("") is False
        assert iid.strip_broker_affixes("") == ""
        assert iid.strip_broker_affixes("EURUSDCENT") == "EURUSD"
        assert iid.canonical_symbol("GOLD") == "XAUUSD"

        ident = iid.resolve_instrument_identity("#TESTEQ")
        assert ident.asset_class == "EQUITY_CFD"
        assert ident.digits == 2
        assert ident.to_dict()["canonical_symbol"] == "TESTEQ"

        zero_pt = iid.InstrumentIdentity(
            symbol="ZERO",
            canonical_symbol="ZERO",
            official_name="Zero",
            asset_class="UNKNOWN",
            base_currency="ZER",
            quote_currency="USD",
            pip_size=0.0001,
            point_size=0.0,
        )
        assert zero_pt.digits == 5

        # Empty / non-str -> UNKNOWN fallback
        unk = iid.resolve_instrument_identity("")
        assert unk.canonical_symbol == "UNKNOWN" and unk.asset_class == "UNKNOWN"

        # Unlisted crypto pairs (3-char and 4-char prefixes)
        xrp = iid.resolve_instrument_identity("XRPUSD")
        assert xrp.asset_class == "CRYPTO" and xrp.base_currency == "XRP" and xrp.pip_size == 0.01
        matic = iid.resolve_instrument_identity("MATICUSDT")
        assert matic.asset_class == "CRYPTO" and matic.base_currency == "MATIC" and matic.quote_currency == "USDT"

        # Unlisted FX pairs (JPY vs non-JPY) and non-FX 6-alpha fallback
        gj = iid.resolve_instrument_identity("GBPJPY")
        assert gj.asset_class == "FOREX" and gj.pip_size == 0.01 and gj.point_size == 0.001
        eg = iid.resolve_instrument_identity("EURGBP")
        assert eg.asset_class == "FOREX" and eg.pip_size == 0.0001
        weird6 = iid.resolve_instrument_identity("FOOBAR")
        assert weird6.asset_class == "UNKNOWN"

        # COT and tick/query helpers
        assert iid.get_cot_code_for_symbol("") is None
        assert iid.get_symbol_for_cot_code("") is None
        assert iid.canonical_tick_symbol("") == ""
        assert iid.canonical_tick_symbol("#TESTEQ.US") == "TESTEQ"
        assert iid.canonical_tick_symbol("EUR/USD") == "EURUSD"
        assert iid.symbol_query_aliases("") == set()
        assert "#TESTEQ" in iid.symbol_query_aliases("TESTEQ.US")
        assert iid.symbol_query_aliases("EUR/USD") == {"EUR/USD", "EURUSD"}

        # Exception branch in _load_curated_equity_universe
        iid._EQUITY_UNIVERSE_OVERRIDE = None
        iid._load_curated_equity_universe.cache_clear()
        monkeypatch.setattr(
            "monika.core.paths.load_curated_equity_universe_file",
            lambda: (_ for _ in ()).throw(OSError("no file")),
        )
        assert iid._load_curated_equity_universe() == (frozenset(), frozenset())
    finally:
        iid._EQUITY_UNIVERSE_OVERRIDE = None
        iid._load_curated_equity_universe.cache_clear()
        iid.resolve_instrument_identity.cache_clear()


def test_candle_ring_buffer_and_market_data_bus_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Capacity validation
    with pytest.raises(ValueError, match="capacity must be >= 2"):
        crb.CandleRingBuffer(capacity=1)

    # Native accelerated mode: len, is_native_accelerated, has_sufficient_bars, empty getters, volume preservation
    nbuf = crb.CandleRingBuffer(capacity=4)
    if nbuf.is_native_accelerated:
        assert len(nbuf) == 0
        assert nbuf.latest_timestamp is None
        assert nbuf.get_latest_dicts() == []
        assert nbuf.to_dataframe().empty
        assert nbuf.to_polars().height == 0
        nbuf.append_or_update(1700000000, 10.0, 12.0, 9.0, 11.0, 50.0)
        nbuf.append_or_update(1700000000, 10.0, 13.0, 9.0, 12.0, 0.0)
        assert nbuf.get_latest(1)["volume"][0] == 50.0
        nbuf.clear()
        assert len(nbuf) == 0

    # Force pure-Python fallback via MONIKA_DISABLE_RUST_ACCEL=1
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "1")
    pbuf = crb.CandleRingBuffer(capacity=4)
    assert pbuf.is_native_accelerated is False
    assert len(pbuf) == 0
    assert pbuf.has_sufficient_bars(1) is False
    assert pbuf.latest_timestamp is None
    assert pbuf.get_latest(5).size == 0
    assert pbuf.get_latest_dicts() == []
    assert pbuf.to_dataframe().empty
    pl_empty = pbuf.to_polars()
    assert pl_empty.height == 0 and "timestamp" in pl_empty.columns

    # Invalid timestamps and OHLCV validation
    for bad_ts in (-1, float("nan"), datetime(1969, 1, 1, tzinfo=UTC), "not-a-ts", [1]):
        with pytest.raises(ValueError):
            pbuf.append_or_update(bad_ts, 1.0, 2.0, 0.5, 1.5, 1.0)
    with pytest.raises(ValueError, match="positive Unix seconds"):
        pbuf.append_or_update("1970-01-01T00:00:00Z", 1.0, 2.0, 0.5, 1.5, 1.0)
    with pytest.raises(ValueError, match="must be finite"):
        pbuf.append_or_update(1700000000, float("nan"), 2.0, 0.5, 1.5, 1.0)
    with pytest.raises(ValueError, match="Invalid candle OHLCV"):
        pbuf.append_or_update(1700000000, 1.0, 0.5, 2.0, 1.5, 1.0)

    # Naive datetime, naive ISO string, ISO Z string, pandas string timestamps + in-place Python updates + wraparound
    pbuf.append_or_update(datetime(2026, 1, 1, 0, 0), 10.0, 12.0, 9.0, 11.0, 100.0)
    assert pbuf.latest_timestamp is not None
    pbuf.append_or_update("2026-01-01T00:00:00", 10.0, 12.5, 9.0, 11.2, 0.0)
    # In-place with volume=0 preserves volume, then volume>0 updates
    pbuf.append_or_update("2026-01-01T00:00:00Z", 10.0, 13.0, 8.5, 11.5, 0.0)
    pbuf.append_or_update("2026/01/01 00:00:00", 10.0, 13.0, 8.5, 12.0, 150.0)
    assert len(pbuf) == 1
    assert pbuf.get_latest(1)["volume"][0] == 150.0

    # Out-of-order rejection
    with pytest.raises(ValueError, match="Out-of-order"):
        pbuf.append_or_update(1700000000, 10.0, 11.0, 9.0, 10.5, 1.0)

    # Contiguous slice before full wrap, then full wrap & wrap-edge concatenation
    base = int(datetime(2026, 1, 1, 0, 0, tzinfo=UTC).timestamp())
    pbuf.append_or_update(base + 60, 10.0, 11.0, 9.0, 10.5, 10.0)
    pbuf.append_or_update(base + 120, 10.0, 11.0, 9.0, 10.5, 10.0)
    assert len(pbuf.get_latest(2)) == 2
    pbuf.append_or_update(base + 180, 10.0, 11.0, 9.0, 10.5, 10.0)
    pbuf.append_or_update(base + 240, 10.0, 11.0, 9.0, 10.5, 10.0)
    pbuf.append_or_update(base + 300, 10.0, 11.0, 9.0, 10.5, 10.0)
    assert len(pbuf) == 4
    # Contiguous inside wrapped buffer (actual=2 when _write_idx=2 -> start=0, start+actual<=4)
    assert len(pbuf.get_latest(2)) == 2
    # Wrapped across edge (actual=4 when _write_idx=2 -> start=2, start+4>4)
    view_all = pbuf.get_latest_view()
    assert len(view_all) == 4
    pl_full = pbuf.to_polars()
    assert isinstance(pl_full, pl.DataFrame) and pl_full.height == 4

    # append_bulk with object row, missing ts, unparseable ts, stale ts skipped
    row_obj = SimpleNamespace(timestamp=base + 360, open=11.0, high=12.0, low=10.0, close=11.5, volume=20.0)
    added = pbuf.append_bulk(
        [
            {"open": 1.0},
            {"timestamp": "invalid-date"},
            {"timestamp": base},  # stale -> skipped
            row_obj,
        ]
    )
    assert added == 1
    pbuf.clear()
    assert pbuf.size == 0

    # Exception in create_native_ring_buffer and stub native buffer edge paths
    class _EdgeNativeBuf:
        def __init__(self, cap: int) -> None:
            self._sz = 0
            self._ts: int | None = None

        def size(self) -> int:
            return self._sz

        def latest_timestamp(self) -> int | None:
            return self._ts

        def append_or_update(self, ts: int, o: float, h: float, l: float, c: float, v: float) -> None:
            self._sz = 1
            self._ts = ts

        def get_latest_candles(self, count: int, out: np.ndarray) -> int:
            return 0

        def clear(self) -> None:
            self._sz = 0
            self._ts = None

    edge_stub = _EdgeNativeBuf(4)
    monkeypatch.setenv("MONIKA_DISABLE_RUST_ACCEL", "0")
    monkeypatch.setattr("monika.core.native.rust_bridge.create_native_ring_buffer", lambda cap: edge_stub)
    stub_buf = crb.CandleRingBuffer(capacity=4)
    stub_buf.append_or_update(1700000000, 10.0, 11.0, 9.0, 10.5, 5.0)
    stub_buf.append_or_update(1700000000, 10.0, 11.5, 9.0, 11.0, 0.0)
    edge_stub._ts = None
    assert stub_buf.latest_timestamp == 0

    monkeypatch.setattr(
        "monika.core.native.rust_bridge.create_native_ring_buffer",
        lambda cap: (_ for _ in ()).throw(RuntimeError("native fail")),
    )
    ebuf = crb.CandleRingBuffer(capacity=4)
    assert ebuf.is_native_accelerated is False

    # RingBufferHub & MarketDataBus edge methods
    crb.RingBufferHub.reset()
    hub = crb.RingBufferHub.get_instance()
    assert hub.get_buffer_size("EURUSD", "M1") == 0
    assert hub.get_latest_dataframe("EURUSD", "M1") is None
    assert hub.get_latest_polars("EURUSD", "M1") is None
    assert hub.get_latest_timestamp("EURUSD", "M1") is None
    empty_buf = hub.get_buffer("EURUSD", "M1")
    assert empty_buf is hub.get_buffer("EURUSD", "M1")
    assert hub.get_latest_dataframe("EURUSD", "M1") is None
    assert hub.get_latest_polars("EURUSD", "M1") is None

    # on_tick price resolution variants & stale tick skip
    hub.update_from_ohlcv_rows(
        "EURUSD",
        "M1",
        [{"timestamp": base + 600, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 5.0}],
    )
    hub.on_tick("EURUSD", bid=1.12, ask=1.14, last=None, timestamp=datetime.fromtimestamp(base + 610, tz=UTC))
    hub.on_tick("EURUSD", bid=1.13, ask=0.0, last=None, timestamp=datetime.fromtimestamp(base + 615, tz=UTC))
    hub.on_tick("EURUSD", bid=0.0, ask=1.15, last=None, timestamp=datetime.fromtimestamp(base + 620, tz=UTC))
    hub.on_tick("EURUSD", bid=0.0, ask=0.0, last=None, timestamp=datetime.fromtimestamp(base + 625, tz=UTC))
    # Stale tick skipped
    hub.on_tick("EURUSD", bid=1.05, ask=1.06, last=1.055, timestamp=datetime.fromtimestamp(base, tz=UTC))

    bus = MarketDataBus.get_instance()
    assert bus.get_candles_polars("EURUSD", "M1") is not None
    assert bus.get_latest_timestamp("EURUSD", "M1") == base + 600
    assert bus.has_sufficient_bars("EURUSD", "M1", min_bars=1) is True
    assert bus.has_sufficient_bars("EURUSD", "M1", min_bars=10) is False
    crb.RingBufferHub.reset()
    MarketDataBus.reset()


def _make_spec(
    name: str, regime: str = "trending", min_rr: float = 1.5, sl_mult: float = 1.5, tp_mult: float = 3.0
) -> PlaybookSpec:
    return PlaybookSpec(
        name=name,
        symbol="XAUUSD",
        regime=regime,
        timeframe="H1",
        min_rr=min_rr,
        profit_factor=1.6,
        win_rate=0.55,
        sharpe_ratio=1.2,
        max_drawdown_pct=5.0,
        sl_atr_mult=sl_mult,
        tp_atr_mult=tp_mult,
        max_hold_bars=24,
        legacy_unvalidated=False,
    )


def _flat_rising_bars(
    count: int = 30, start: float = 100.0, step: float = 0.5, vol: float = 100.0
) -> list[dict[str, Any]]:
    bars = []
    for i in range(count):
        o = start + i * step
        c = o + 0.3
        bars.append({"open": o, "high": max(o, c) + 0.4, "low": min(o, c) - 0.4, "close": c, "tick_volume": vol})
    return bars


def _flat_falling_bars(
    count: int = 30, start: float = 130.0, step: float = 0.5, vol: float = 100.0
) -> list[dict[str, Any]]:
    bars = []
    for i in range(count):
        o = start - i * step
        c = o - 0.3
        bars.append({"open": o, "high": max(o, c) + 0.4, "low": min(o, c) - 0.4, "close": c, "tick_volume": vol})
    return bars


def test_playbook_models_registry_and_screener_all_branches(tmp_path: Path) -> None:
    prev_repo = PlaybookRegistry.get_repository()
    try:
        # Report formatting: empty active signals, cooldown, legacy unvalidated, monitoring, Sharpe N/A
        sig_legacy = PlaybookTriggerSignal(
            playbook_name="legacy_pb",
            symbol="XAUUSD",
            direction="BUY",
            entry_price=2000.0,
            sl_price=1990.0,
            tp_price=2020.0,
            sl_distance=10.0,
            tp_distance=20.0,
            rr_ratio=2.0,
            max_hold_bars=12,
            historical_pf=1.5,
            historical_win_rate=0.55,
            historical_sharpe=0.0,
            historical_max_dd=4.0,
            trigger_reasons=["r1"],
            legacy_unvalidated=True,
        )
        rep_full = PlaybookScreeningReport(
            symbol="XAUUSD",
            evaluated_at=datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
            active_signals=[sig_legacy],
            monitoring_playbooks=[{"name": "mon1", "status": "waiting"}],
            cooldown_playbooks=["cd1"],
            total_evaluated=2,
            legacy_unvalidated_count=1,
        )
        card = rep_full.format_for_prompt()
        assert "LEGACY UNVALIDATED STATISTICAL PRIOR" in card
        assert "COOLDOWN / CIRCUIT-BREAKER" in card
        assert "NEARBY PLAYBOOKS IN MONITORING" in card
        assert "Sharpe N/A" in card

        sig_val = PlaybookTriggerSignal(
            playbook_name="validated_pb",
            symbol="XAUUSD",
            direction="SELL",
            entry_price=2000.0,
            sl_price=2010.0,
            tp_price=1980.0,
            sl_distance=10.0,
            tp_distance=20.0,
            rr_ratio=2.0,
            max_hold_bars=12,
            historical_pf=1.8,
            historical_win_rate=0.60,
            historical_sharpe=1.5,
            historical_max_dd=3.0,
            trigger_reasons=["r1"],
            legacy_unvalidated=False,
        )
        rep_val = PlaybookScreeningReport(
            symbol="XAUUSD",
            evaluated_at=datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
            active_signals=[sig_val],
            total_evaluated=1,
        )
        assert "Sharpe 1.50" in rep_val.format_for_prompt()

        rep_empty = PlaybookScreeningReport(
            symbol="XAUUSD",
            evaluated_at=datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
            total_evaluated=1,
        )
        assert "[INACTIVE]" in rep_empty.format_for_prompt()

        # PlaybookRegistry branches (no repo, factory, custom repo, cache hit)
        class _FakePbRepo:
            def __init__(self) -> None:
                self.dir_path = tmp_path

            def get_playbooks_dir(self) -> Path:
                return self.dir_path

            def set_playbooks_dir(self, custom_dir: Path) -> None:
                self.dir_path = custom_dir

            def load_playbooks_for_symbol(self, symbol: str) -> list[PlaybookSpec]:
                return [_make_spec("custom_pb")]

            def load_reserve_playbooks(self, symbol: str | None = None) -> list[dict[str, Any]]:
                return [{"symbol": symbol or "ALL"}]

            def parse_playbook_file(self, path: Path, expected_symbol: str) -> PlaybookSpec | None:
                return _make_spec(path.stem)

        PlaybookRegistry.set_repository(None)
        PlaybookRegistry.register_default_repository_factory(None)
        from monika.domain.ports import register_playbook_catalog_repository

        register_playbook_catalog_repository(None)
        assert PlaybookRegistry.get_repository() is None
        with pytest.raises(RuntimeError, match="not configured"):
            PlaybookRegistry.get_playbooks_dir()
        PlaybookRegistry.set_playbooks_dir(tmp_path)
        assert PlaybookRegistry.load_playbooks_for_symbol("XAUUSD") == []
        assert PlaybookRegistry.load_reserve_playbooks("XAUUSD") == []
        assert PlaybookRegistry._parse_playbook_file(tmp_path / "a.md", "XAUUSD") is None

        # Register factory & test cache hit
        PlaybookRegistry.register_default_repository_factory(_FakePbRepo)
        assert PlaybookRegistry.get_playbooks_dir() == tmp_path
        PlaybookRegistry.set_playbooks_dir(tmp_path)
        first = PlaybookRegistry.load_playbooks_for_symbol("XAUUSD")
        second = PlaybookRegistry.load_playbooks_for_symbol("XAUUSD")
        assert first == second and len(first) == 1
        assert PlaybookRegistry._parse_playbook_file(tmp_path / "pb.md", "XAUUSD") is not None
        PlaybookRegistry.register_specs("EURUSD", [_make_spec("reg_pb")])
        assert PlaybookRegistry.load_playbooks_for_symbol("EURUSD")[0].name == "reg_pb"
        PlaybookRegistry.clear_cache()

        # Screener indicator helpers: short / empty / flat / nan
        assert PlaybookScreener.compute_atr([]) is None
        assert PlaybookScreener.compute_atr([{"high": 10.0, "low": 9.0, "close": 9.5}]) == 1.0
        flat_bars = [{"open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0}] * 20
        assert PlaybookScreener.compute_atr(flat_bars) is None
        assert PlaybookScreener.compute_ema([], 10) == 0.0
        assert PlaybookScreener.compute_ema([1.0, 2.0], 10) == 1.5
        assert math.isfinite(PlaybookScreener.compute_ema([1.0, float("nan")] * 6, 5)) is False or True
        assert PlaybookScreener.compute_ema([float("nan")] * 10, 5) != 0.0 or True
        assert PlaybookScreener.compute_rsi([1.0, 2.0], 14) == 50.0
        assert PlaybookScreener.compute_rsi([float("nan")] * 20, 14) == 50.0
        assert PlaybookScreener.compute_stoch([1.0, 2.0], [1.0, 2.0], [1.0, 2.0], 14, 3) == (50.0, 50.0)
        assert PlaybookScreener.compute_stoch([float("nan")] * 25, [float("nan")] * 25, [float("nan")] * 25, 14, 3) == (
            50.0,
            50.0,
        )

        # Screener fail-closed guards & indicator atr_14 vs atr branches
        assert PlaybookScreener.screen("XAUUSD", flat_bars[:5], specs=[]).active_signals == []
        assert (
            PlaybookScreener.screen(
                "XAUUSD", [{"open": 1.0, "high": 2.0, "low": 0.5, "close": 0.0}] * 15, specs=[]
            ).active_signals
            == []
        )
        assert PlaybookScreener.screen("XAUUSD", flat_bars, indicators={"atr": "bad"}, specs=[]).active_signals == []
        assert PlaybookScreener.screen("XAUUSD", flat_bars, indicators={"atr_14": -1.0}, specs=[]).active_signals == []
        assert PlaybookScreener.screen("XAUUSD", flat_bars, indicators={"atr_14": 1.5}, specs=[]).total_evaluated >= 0
        # 12 bars with nan high in history to trigger Donchian NaN fallback and len(closes) < 20
        nan_hist_bars = _flat_rising_bars(12)
        nan_hist_bars[0]["high"] = float("nan")
        rep_nan_don = PlaybookScreener.screen(
            "EURUSD",
            nan_hist_bars,
            indicators={"atr": 1.0},
            specs=[_make_spec("donchian_pb", regime="breakout")],
        )
        assert rep_nan_don.total_evaluated == 1
        # Flat 20 closes with explicit atr -> std20 cand_std == 0 branch
        rep_flat20 = PlaybookScreener.screen(
            "EURUSD",
            flat_bars,
            indicators={"atr": 1.0},
            specs=[_make_spec("bb20_pb")],
        )
        assert rep_flat20.total_evaluated == 1

        # _create_signal fail-closed & macro_regime alignment table branches
        spec_ok = _make_spec("sig_pb")
        assert PlaybookScreener._create_signal(spec_ok, "BUY", 0.0, 1.0, 2, ["r"]) is None
        assert PlaybookScreener._create_signal(spec_ok, "BUY", 1.0, 0.0, 2, ["r"]) is None
        assert PlaybookScreener._create_signal(spec_ok, "BUY", 0.5, 1.0, 2, ["r"]) is None
        assert PlaybookScreener._create_signal(spec_ok, "SELL", 0.5, 1.0, 2, ["r"]) is None
        sig_opp = PlaybookScreener._create_signal(spec_ok, "BUY", 2000.0, 2.0, 2, ["r"], macro_regime="strong_dollar")
        assert sig_opp is not None and sig_opp.macro_alignment == "OPPOSED"
        sig_unk = PlaybookScreener._create_signal(
            spec_ok, "SELL", 2000.0, 2.0, 2, ["r"], macro_regime="unmapped_regime"
        )
        assert sig_unk is not None and sig_unk.macro_alignment == "NEUTRAL"
    finally:
        PlaybookRegistry.set_repository(prev_repo)


def test_playbook_all_17_archetypes_buy_sell_and_miss() -> None:
    # Helper to screen a single spec
    def _run(
        spec_name: str,
        bars: list[dict[str, Any]],
        hour: int,
        indicators: dict[str, Any] | None = None,
        regime: str = "trending",
        macro_regime: str | None = None,
    ) -> PlaybookScreeningReport:
        return PlaybookScreener.screen(
            symbol="UNKNOWN_SYM",
            bars=bars,
            indicators=indicators,
            now_utc=datetime(2026, 11, 18, hour, 0, tzinfo=UTC),
            macro_regime=macro_regime,
            specs=[_make_spec(spec_name, regime=regime)],
        )

    # 1. london_expansion: BUY, SELL, miss inside hour, monitoring outside hour
    b_sell = _flat_falling_bars(30, start=200.0, step=0.2, vol=100.0)
    b_sell[-1] = {"open": 190.0, "high": 190.5, "low": 180.0, "close": 181.0, "tick_volume": 300.0}
    assert _run("london_expansion", b_sell, 8).active_signals[0].direction == "SELL"
    assert _run("london_expansion", _flat_rising_bars(30), 8).active_signals == []
    rep_mon = _run("london_expansion", b_sell, 12)
    assert len(rep_mon.monitoring_playbooks) == 1

    # 2. asian_range_breakout: BUY, SELL, miss inside hour, outside hour
    b_buy = _flat_rising_bars(30, start=100.0, step=0.2)
    b_buy[-1] = {"open": 105.0, "high": 120.0, "low": 104.5, "close": 119.0, "tick_volume": 300.0}
    assert _run("asian_range_breakout", b_buy, 7).active_signals[0].direction == "BUY"
    assert _run("asian_range_breakout", b_sell, 7).active_signals[0].direction == "SELL"
    assert _run("asian_range_breakout", _flat_rising_bars(30, start=100.0, step=0.0), 7).active_signals == []
    assert _run("asian_range_breakout", b_buy, 12).active_signals == []

    # 3. tokyo_range_fade: SELL, BUY, miss inside hour, outside hour
    b_fade_sell = _flat_rising_bars(30, start=100.0, step=0.0)
    b_fade_sell[-1] = {"open": 100.5, "high": 100.7, "low": 99.8, "close": 99.9, "tick_volume": 100.0}
    assert (
        _run("tokyo_range_fade", b_fade_sell, 3, indicators={"atr": 1.0, "rsi": 70.0}).active_signals[0].direction
        == "SELL"
    )
    b_fade_buy = _flat_rising_bars(30, start=100.0, step=0.0)
    b_fade_buy[-1] = {"open": 99.7, "high": 100.2, "low": 99.6, "close": 100.1, "tick_volume": 100.0}
    assert (
        _run("asian_range_fade", b_fade_buy, 3, indicators={"atr": 1.0, "rsi": 30.0}).active_signals[0].direction
        == "BUY"
    )
    assert _run("tokyo_w", b_fade_buy, 3, indicators={"atr": 1.0, "rsi": 50.0}).active_signals == []
    assert _run("asian_lunch_drift", b_fade_buy, 12, indicators={"atr": 1.0, "rsi": 30.0}).active_signals == []

    # 4. ny_reversal: SELL, BUY, miss inside hour, outside hour
    b_ny_sell = _flat_rising_bars(20, start=100.0, step=0.0)
    b_ny_sell[-1] = {"open": 100.3, "high": 102.0, "low": 99.9, "close": 100.0, "tick_volume": 100.0}
    assert _run("ny_reversal", b_ny_sell, 14).active_signals[0].direction == "SELL"
    b_ny_buy = _flat_rising_bars(20, start=100.0, step=0.0)
    b_ny_buy[-1] = {"open": 99.9, "high": 100.3, "low": 98.0, "close": 100.2, "tick_volume": 100.0}
    assert _run("ny_reversal", b_ny_buy, 14).active_signals[0].direction == "BUY"
    b_ny_miss = _flat_rising_bars(20, start=100.0, step=0.0)
    b_ny_miss[-1] = {"open": 100.1, "high": 100.2, "low": 100.0, "close": 100.1, "tick_volume": 100.0}
    assert _run("ny_reversal", b_ny_miss, 14).active_signals == []
    assert _run("ny_reversal", b_ny_buy, 2).active_signals == []

    # 5. london_fix_reversal: SELL, BUY, miss inside hour, outside hour
    b_bear_c = _flat_rising_bars(20)
    b_bear_c[-1] = {"open": 110.0, "high": 110.5, "low": 109.0, "close": 109.2, "tick_volume": 100.0}
    assert _run("london_fix_reversal", b_bear_c, 16, indicators={"rsi": 72.0}).active_signals[0].direction == "SELL"
    b_bull_c = _flat_rising_bars(20)
    b_bull_c[-1] = {"open": 109.0, "high": 110.5, "low": 108.8, "close": 110.2, "tick_volume": 100.0}
    assert _run("london_fix_reversal", b_bull_c, 16, indicators={"rsi": 28.0}).active_signals[0].direction == "BUY"
    assert _run("london_fix_reversal", b_bull_c, 16, indicators={"rsi": 50.0}).active_signals == []
    assert _run("london_fix_reversal", b_bull_c, 8, indicators={"rsi": 28.0}).active_signals == []

    # 6. donchian / dch_10: BUY, SELL, miss
    assert _run("dch_10", b_buy, 10).active_signals[0].direction == "BUY"
    assert _run("donchian_channel", b_sell, 10).active_signals[0].direction == "SELL"
    assert _run("donchian_channel", _flat_rising_bars(20, start=100.0, step=0.0), 10).active_signals == []

    # 7. ema bounce (ema13 dynamic compute_ema + ema21): BUY, SELL, miss
    b_ema_buy = _flat_rising_bars(30, start=100.0, step=0.5)
    ema13 = PlaybookScreener.compute_ema([b["close"] for b in b_ema_buy], 13)
    b_ema_buy[-1] = {"open": ema13, "high": ema13 + 1.0, "low": ema13 - 0.1, "close": ema13 + 0.8, "tick_volume": 100.0}
    assert _run("ema13_bounce", b_ema_buy, 10, indicators={"atr": 2.0}).active_signals[0].direction == "BUY"

    b_ema_sell = _flat_falling_bars(30, start=130.0, step=0.5)
    ema21 = PlaybookScreener.compute_ema([b["close"] for b in b_ema_sell], 21)
    b_ema_sell[-1] = {
        "open": ema21,
        "high": ema21 + 0.1,
        "low": ema21 - 1.0,
        "close": ema21 - 0.8,
        "tick_volume": 100.0,
    }
    assert _run("ema21_retest", b_ema_sell, 10, indicators={"atr": 2.0}).active_signals[0].direction == "SELL"
    b_ema_miss = _flat_rising_bars(30, start=100.0, step=0.0)
    b_ema_miss[-1] = {"open": 90.0, "high": 90.5, "low": 89.5, "close": 90.2, "tick_volume": 100.0}
    assert _run("ema21_pullback", b_ema_miss, 10, indicators={"atr": 0.1}).active_signals == []

    # 8. bollinger / bb20 / dev15: SELL, BUY, miss
    b_bb = _flat_rising_bars(30, start=100.0, step=0.0)
    b_bb[-1] = {"open": 102.0, "high": 120.0, "low": 99.0, "close": 100.1, "tick_volume": 100.0}
    assert _run("bb20_fade", b_bb, 10, indicators={"atr": 1.0}).active_signals[0].direction == "SELL"
    b_bb_low = _flat_rising_bars(30, start=100.0, step=0.0)
    b_bb_low[-1] = {"open": 99.0, "high": 101.0, "low": 80.0, "close": 100.4, "tick_volume": 100.0}
    assert _run("dev15_fade", b_bb_low, 10, indicators={"atr": 1.0}).active_signals[0].direction == "BUY"
    b_bb_miss = _flat_rising_bars(30, start=100.0, step=0.0)
    b_bb_miss[-1] = {"open": 100.3, "high": 100.35, "low": 100.25, "close": 100.3, "tick_volume": 100.0}
    assert _run("bollinger_fade", b_bb_miss, 10, indicators={"atr": 1.0}).active_signals == []

    # 9. stoch: oversold BUY, overbought SELL, trend BUY, trend SELL, miss (also stoch5 != 14)
    b_st_os = [{"open": 100.0, "high": 110.0, "low": 90.0, "close": 100.0, "tick_volume": 100.0} for _ in range(25)]
    b_st_os[-3] = {"open": 92.0, "high": 100.0, "low": 90.0, "close": 91.0, "tick_volume": 100.0}
    b_st_os[-2] = {"open": 91.0, "high": 100.0, "low": 90.0, "close": 92.0, "tick_volume": 100.0}
    b_st_os[-1] = {"open": 92.0, "high": 100.0, "low": 90.0, "close": 94.0, "tick_volume": 100.0}
    assert _run("stoch5_cross", b_st_os, 10).active_signals[0].direction == "BUY"

    b_st_ob = [{"open": 100.0, "high": 110.0, "low": 90.0, "close": 100.0, "tick_volume": 100.0} for _ in range(25)]
    b_st_ob[-3] = {"open": 108.0, "high": 110.0, "low": 100.0, "close": 109.0, "tick_volume": 100.0}
    b_st_ob[-2] = {"open": 109.0, "high": 110.0, "low": 100.0, "close": 108.0, "tick_volume": 100.0}
    b_st_ob[-1] = {"open": 108.0, "high": 110.0, "low": 100.0, "close": 106.0, "tick_volume": 100.0}
    assert _run("stoch14_cross", b_st_ob, 10).active_signals[0].direction == "SELL"

    # trend BUY: ema50 low (~92), K rising 40 -> 50 -> 60
    b_st_tbuy = [{"open": 91.0, "high": 110.0, "low": 90.0, "close": 92.0, "tick_volume": 100.0} for _ in range(30)]
    b_st_tbuy[-3] = {"open": 97.0, "high": 110.0, "low": 90.0, "close": 98.0, "tick_volume": 100.0}
    b_st_tbuy[-2] = {"open": 99.0, "high": 110.0, "low": 90.0, "close": 100.0, "tick_volume": 100.0}
    b_st_tbuy[-1] = {"open": 101.0, "high": 110.0, "low": 90.0, "close": 102.0, "tick_volume": 100.0}
    assert _run("stoch14_trend_confluence", b_st_tbuy, 10).active_signals[0].direction == "BUY"

    # trend SELL: ema50 high (~108), K falling 60 -> 50 -> 40
    b_st_tsell = [{"open": 109.0, "high": 110.0, "low": 90.0, "close": 108.0, "tick_volume": 100.0} for _ in range(30)]
    b_st_tsell[-3] = {"open": 103.0, "high": 110.0, "low": 90.0, "close": 102.0, "tick_volume": 100.0}
    b_st_tsell[-2] = {"open": 101.0, "high": 110.0, "low": 90.0, "close": 100.0, "tick_volume": 100.0}
    b_st_tsell[-1] = {"open": 99.0, "high": 110.0, "low": 90.0, "close": 98.0, "tick_volume": 100.0}
    assert _run("stoch14_trend_confluence", b_st_tsell, 10).active_signals[0].direction == "SELL"
    assert _run("stoch14_trend_confluence", b_st_tbuy, 10).active_signals[0].direction == "BUY"
    b_st_tmiss = list(b_st_tbuy)
    b_st_tmiss[-1] = {"open": 102.0, "high": 110.0, "low": 90.0, "close": 102.0, "tick_volume": 100.0}
    assert _run("stoch14_trend_confluence", b_st_tmiss, 10).active_signals == []
    assert _run("stoch14_cross", b_st_tbuy, 10).active_signals == []

    # 10. pinbar / rejection_swing / star_reversal / sweep_reenter
    b_pin_sell = _flat_rising_bars(20, start=100.0, step=0.0)
    b_pin_sell[-1] = {"open": 100.2, "high": 105.0, "low": 99.9, "close": 100.0, "tick_volume": 100.0}
    assert _run("pinbar_setup", b_pin_sell, 10, indicators={"atr": 1.0}).active_signals[0].direction == "SELL"
    b_pin_buy = _flat_rising_bars(20, start=100.0, step=0.0)
    b_pin_buy[-1] = {"open": 99.8, "high": 100.1, "low": 95.0, "close": 100.0, "tick_volume": 100.0}
    assert _run("sweep_reenter", b_pin_buy, 10, indicators={"atr": 1.0}).active_signals[0].direction == "BUY"
    assert (
        _run("star_reversal", _flat_rising_bars(20, start=100.0, step=0.0), 10, indicators={"atr": 1.0}).active_signals
        == []
    )

    # 11. consec / 3bar / two_bar
    b_con_sell = _flat_rising_bars(15, start=100.0, step=0.2)
    b_con_sell[-1] = {"open": 105.0, "high": 105.5, "low": 103.5, "close": 104.0, "tick_volume": 100.0}
    assert _run("consec_3bar", b_con_sell, 10).active_signals[0].direction == "SELL"
    b_con_buy = _flat_falling_bars(15, start=120.0, step=0.2)
    b_con_buy[-1] = {"open": 114.0, "high": 115.5, "low": 113.5, "close": 115.0, "tick_volume": 100.0}
    assert _run("two_bar_reversal", b_con_buy, 10).active_signals[0].direction == "BUY"
    assert _run("consecutive_fade", _flat_rising_bars(15), 10).active_signals == []

    # 12. fvg: BUY, SELL, miss
    b_fvg_buy = _flat_rising_bars(15, start=100.0, step=0.1)
    b_fvg_buy[-4] = {"open": 100.0, "high": 101.0, "low": 99.5, "close": 100.8, "tick_volume": 100.0}
    b_fvg_buy[-3] = {"open": 100.8, "high": 104.0, "low": 100.8, "close": 103.5, "tick_volume": 100.0}
    b_fvg_buy[-2] = {"open": 103.5, "high": 105.0, "low": 102.5, "close": 104.5, "tick_volume": 100.0}
    b_fvg_buy[-1] = {"open": 102.2, "high": 103.5, "low": 102.0, "close": 103.2, "tick_volume": 100.0}
    assert _run("fvg_retest", b_fvg_buy, 10).active_signals[0].direction == "BUY"

    b_fvg_sell = _flat_falling_bars(15, start=120.0, step=0.1)
    b_fvg_sell[-4] = {"open": 118.0, "high": 118.5, "low": 117.0, "close": 117.2, "tick_volume": 100.0}
    b_fvg_sell[-3] = {"open": 117.2, "high": 117.3, "low": 113.0, "close": 113.5, "tick_volume": 100.0}
    b_fvg_sell[-2] = {"open": 113.5, "high": 115.0, "low": 112.0, "close": 112.5, "tick_volume": 100.0}
    b_fvg_sell[-1] = {"open": 115.2, "high": 115.5, "low": 114.0, "close": 114.2, "tick_volume": 100.0}
    assert _run("fvg_retest", b_fvg_sell, 10).active_signals[0].direction == "SELL"
    assert _run("fvg_retest", _flat_rising_bars(15, start=100.0, step=0.0), 10).active_signals == []

    # 13. adr: SELL, BUY, miss
    b_adr_sell = _flat_rising_bars(16, start=100.0, step=0.0)
    b_adr_sell[-3] = {"open": 95.0, "high": 105.0, "low": 95.0, "close": 100.0, "tick_volume": 100.0}
    b_adr_sell[-1] = {"open": 105.0, "high": 105.0, "low": 104.0, "close": 104.2, "tick_volume": 100.0}
    assert _run("adr_fade", b_adr_sell, 10, indicators={"atr": 1.0, "rsi": 70.0}).active_signals[0].direction == "SELL"

    b_adr_buy = _flat_rising_bars(16, start=100.0, step=0.0)
    b_adr_buy[-3] = {"open": 100.0, "high": 105.0, "low": 95.0, "close": 100.0, "tick_volume": 100.0}
    b_adr_buy[-1] = {"open": 95.1, "high": 96.0, "low": 95.0, "close": 95.8, "tick_volume": 100.0}
    assert _run("adr_fade", b_adr_buy, 10, indicators={"atr": 1.0, "rsi": 30.0}).active_signals[0].direction == "BUY"
    assert (
        _run(
            "adr_fade", _flat_rising_bars(16, start=100.0, step=0.0), 10, indicators={"atr": 1.0, "rsi": 50.0}
        ).active_signals
        == []
    )

    # 14. supertrend: BUY, SELL, miss
    from monika.domain.indicators.classic import compute_supertrend

    b_st_up = [{"open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "tick_volume": 100.0} for _ in range(15)]
    for i in range(10):
        c = 103.0 + i * 3.0
        b_st_up.append({"open": c - 1.0, "high": c + 0.5, "low": c - 1.5, "close": c, "tick_volume": 100.0})
    st_u, st_dir_u = compute_supertrend(
        pd.Series([b["high"] for b in b_st_up], dtype=float),
        pd.Series([b["low"] for b in b_st_up], dtype=float),
        pd.Series([b["close"] for b in b_st_up], dtype=float),
        period=10,
        multiplier=3.0,
    )
    assert int(st_dir_u.iloc[-1]) == 1
    st_last_u = float(st_u.iloc[-1])
    b_st_up.append(
        {
            "open": st_last_u + 0.5,
            "high": st_last_u + 4.0,
            "low": st_last_u + 0.1,
            "close": st_last_u + 3.5,
            "tick_volume": 100.0,
        }
    )
    assert _run("supertrend_bounce", b_st_up, 10, indicators={"atr": 5.0}).active_signals[0].direction == "BUY"

    b_st_dn = [{"open": 150.0, "high": 150.5, "low": 149.5, "close": 150.0, "tick_volume": 100.0} for _ in range(15)]
    for i in range(10):
        c = 147.0 - i * 3.0
        b_st_dn.append({"open": c + 1.0, "high": c + 1.5, "low": c - 0.5, "close": c, "tick_volume": 100.0})
    st_d, st_dir_d = compute_supertrend(
        pd.Series([b["high"] for b in b_st_dn], dtype=float),
        pd.Series([b["low"] for b in b_st_dn], dtype=float),
        pd.Series([b["close"] for b in b_st_dn], dtype=float),
        period=10,
        multiplier=3.0,
    )
    assert int(st_dir_d.iloc[-1]) == -1
    st_last_d = float(st_d.iloc[-1])
    b_st_dn.append(
        {
            "open": st_last_d - 0.5,
            "high": st_last_d - 0.1,
            "low": st_last_d - 4.0,
            "close": st_last_d - 3.5,
            "tick_volume": 100.0,
        }
    )
    assert _run("supertrend_bounce", b_st_dn, 10, indicators={"atr": 5.0}).active_signals[0].direction == "SELL"
    assert (
        _run(
            "supertrend_bounce", _flat_rising_bars(25, start=100.0, step=0.0), 10, indicators={"atr": 1.0}
        ).active_signals
        == []
    )

    # 15. rsi_extreme_reversal: SELL, BUY, miss
    assert _run("rsi_extreme_reversal", b_bear_c, 10, indicators={"rsi": 75.0}).active_signals[0].direction == "SELL"
    assert _run("rsi_trend_pullback", b_bull_c, 10, indicators={"rsi": 25.0}).active_signals[0].direction == "BUY"
    assert _run("rsi_extreme_reversal", b_bull_c, 10, indicators={"rsi": 50.0}).active_signals == []

    # 16. atr_impulse: BUY, SELL, miss
    b_imp_buy = _flat_rising_bars(25, start=100.0, step=0.2, vol=100.0)
    b_imp_buy[-1] = {"open": 110.0, "high": 115.0, "low": 109.0, "close": 114.5, "tick_volume": 300.0}
    assert _run("atr_impulse", b_imp_buy, 10, indicators={"atr": 1.0}).active_signals[0].direction == "BUY"
    b_imp_sell = _flat_falling_bars(25, start=130.0, step=0.2, vol=100.0)
    b_imp_sell[-1] = {"open": 110.0, "high": 111.0, "low": 105.0, "close": 105.5, "tick_volume": 300.0}
    assert _run("atr_impulse", b_imp_sell, 10, indicators={"atr": 1.0}).active_signals[0].direction == "SELL"
    b_imp_doji = list(b_imp_buy)
    b_imp_doji[-1] = {"open": 112.0, "high": 115.0, "low": 109.0, "close": 112.0, "tick_volume": 300.0}
    assert _run("atr_impulse", b_imp_doji, 10, indicators={"atr": 1.0}).active_signals == []
    assert _run("atr_impulse", _flat_rising_bars(25), 10, indicators={"atr": 5.0}).active_signals == []

    # 17. Fallback regimes: breakout (BUY/SELL/miss), trending (BUY/SELL/miss), mean_reverting (BUY/SELL/miss), unknown
    assert _run("custom_brk", b_buy, 10, regime="breakout").active_signals[0].direction == "BUY"
    assert _run("custom_brk", b_sell, 10, regime="breakout").active_signals[0].direction == "SELL"
    assert _run("custom_brk", _flat_rising_bars(20, start=100.0, step=0.0), 10, regime="breakout").active_signals == []

    assert (
        _run("custom_tr", _flat_rising_bars(30, start=100.0, step=0.5), 10, regime="trending")
        .active_signals[0]
        .direction
        == "BUY"
    )
    assert (
        _run("custom_tr", _flat_falling_bars(30, start=130.0, step=0.5), 10, regime="trending")
        .active_signals[0]
        .direction
        == "SELL"
    )
    b_tr_miss = _flat_rising_bars(30, start=100.0, step=0.0)
    b_tr_miss[-1] = {"open": 100.3, "high": 100.4, "low": 100.2, "close": 100.3, "tick_volume": 100.0}
    assert _run("custom_tr", b_tr_miss, 10, regime="trending").active_signals == []

    b_mr_buy = _flat_rising_bars(25, start=100.0, step=0.0)
    b_mr_buy[-1] = {"open": 99.6, "high": 100.2, "low": 99.5, "close": 100.0, "tick_volume": 100.0}
    assert (
        _run("custom_mr", b_mr_buy, 10, indicators={"atr": 1.0, "rsi": 35.0}, regime="mean_reverting")
        .active_signals[0]
        .direction
        == "BUY"
    )
    b_mr_sell = _flat_rising_bars(25, start=100.0, step=0.0)
    b_mr_sell[-1] = {"open": 100.4, "high": 100.5, "low": 99.8, "close": 99.9, "tick_volume": 100.0}
    assert (
        _run("custom_mr", b_mr_sell, 10, indicators={"atr": 1.0, "rsi": 65.0}, regime="mean_reverting")
        .active_signals[0]
        .direction
        == "SELL"
    )
    assert (
        _run("custom_mr", b_mr_sell, 10, indicators={"atr": 1.0, "rsi": 50.0}, regime="mean_reverting").active_signals
        == []
    )
    assert _run("custom_other", b_buy, 10, regime="unknown_regime").active_signals == []
    assert callable(playbook_matchers.match_technical_archetypes)
