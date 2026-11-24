"""Full-coverage unit tests for application/validation modules."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any, Optional

import pytest

from monika.application.validation.data_temporal_validator import DataTemporalValidator
from monika.application.validation.data_validator import (
    check_data_coherence,
    is_crypto_symbol,
    is_spread_acceptable,
    validate_data_freshness,
)
from monika.core.primitives import clock
from monika.domain.ports.calibration_validation_store_port import (
    FreshnessChainTimestamps,
    MacroFreshnessTimestamps,
)


class _StubValStore:
    def __init__(self) -> None:
        self.chain = FreshnessChainTimestamps()
        self.chain_exc: Optional[Exception] = None
        self.macro = MacroFreshnessTimestamps()
        self.ohlcv_ts: dict[tuple[str, str], Optional[datetime]] = {}
        self.ind_ts: dict[tuple[str, str], Optional[datetime]] = {}

    async def get_temporal_freshness_chain_timestamps(
        self, symbol: str, *, as_of: datetime, tx: object
    ) -> FreshnessChainTimestamps:
        if self.chain_exc:
            raise self.chain_exc
        return self.chain

    async def get_macro_freshness_timestamps(
        self, *, as_of: datetime, eod_cutoff: datetime, tx: object
    ) -> MacroFreshnessTimestamps:
        return self.macro

    async def get_latest_ohlcv_timestamp(
        self, symbol: str, timeframe: str, *, as_of: datetime, use_canonical: bool = True, tx: object
    ) -> Optional[datetime]:
        return self.ohlcv_ts.get((symbol, timeframe))

    async def get_latest_indicator_timestamp(
        self, symbol: str, timeframe: str, *, as_of: datetime, tx: object
    ) -> Optional[datetime]:
        return self.ind_ts.get((symbol, timeframe))


@pytest.mark.asyncio
async def test_data_temporal_validator_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _StubValStore()
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, iface, override=None: override if override is not None else store,
    )

    as_of_weekday = datetime(2026, 6, 17, 12, 0, tzinfo=UTC)  # Wednesday
    as_of_weekend = datetime(2026, 6, 20, 12, 0, tzinfo=UTC)  # Saturday

    # Missing H4 OHLCV -> incoherent
    store.chain = FreshnessChainTimestamps(h4_ohlcv=None, cot=date(2026, 6, 10))
    res_missing = await DataTemporalValidator.check_data_freshness_chain(
        None, "EURUSD", as_of=as_of_weekday, store=store
    )
    assert res_missing["coherent"] is False and res_missing["reference_h4_age_hours"] is None

    # Naive h4_ohlcv + stale date-only COT + stale naive fundamental_brief + stale weekday H4
    naive_h4 = datetime(2026, 6, 16, 12, 0)  # naive -> 24h old
    store.chain = FreshnessChainTimestamps(
        h4_ohlcv=naive_h4,
        cot=date(2026, 5, 1),
        fundamental_brief=datetime(2026, 6, 10, 0, 0),  # naive old
        vix=date(2026, 6, 16),
    )
    warn_txt = await DataTemporalValidator.validate_and_warn(None, "EURUSD", as_of=as_of_weekday, store=store)
    assert "TEMPORAL DATA COHERENCE WARNINGS" in warn_txt and "COT data" in warn_txt and "Fundamental brief" in warn_txt

    # Aware fresh COT (1 day old), invalid COT object (no .year), fresh brief, crypto & weekend FX checks
    store.chain = FreshnessChainTimestamps(
        h4_ohlcv=as_of_weekend - timedelta(hours=70),  # > 60h over weekend -> weekend stale
        cot=None,
        fundamental_brief=as_of_weekend - timedelta(hours=1),
        vix=None,
    )
    object.__setattr__(store.chain, "cot", "not_a_date")
    res_wknd_stale = await DataTemporalValidator.check_data_freshness_chain(
        None, "EURUSD", as_of=as_of_weekend, store=store
    )
    assert any("over weekend" in g for g in res_wknd_stale["gaps"])

    # Coherent weekend FX (20h old <= 60h) + fresh COT datetime
    store.chain = FreshnessChainTimestamps(
        h4_ohlcv=as_of_weekend - timedelta(hours=20),
        cot=as_of_weekend - timedelta(days=2),
        fundamental_brief=as_of_weekend - timedelta(hours=1),
    )
    assert await DataTemporalValidator.validate_and_warn(None, "EURUSD", as_of=as_of_weekend, store=store) == ""

    # Fresh weekday crypto with cot=None & brief=None (83->97, 97->109, 118->121)
    store.chain = FreshnessChainTimestamps(
        h4_ohlcv=as_of_weekday - timedelta(hours=1), cot=None, fundamental_brief=None
    )
    assert await DataTemporalValidator.validate_and_warn(None, "BTCUSD", as_of=as_of_weekday, store=store) == ""

    # Exception in validate_and_warn returns "" non-fatally + _resolve_store via bootstrap
    store.chain_exc = RuntimeError("db error")
    assert await DataTemporalValidator.validate_and_warn(None, "EURUSD", as_of=as_of_weekday) == ""


@pytest.mark.asyncio
async def test_data_validator_remaining_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _StubValStore()
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, iface, override=None: override if override is not None else store,
    )

    # 1. is_crypto_symbol equity CFD fast exit (L49)
    assert is_crypto_symbol("BTC.US") is False
    assert is_crypto_symbol("AAPL.US") is False
    assert is_crypto_symbol("BTCUSD") is True

    # 2. is_spread_acceptable all validation & unknown-symbol fallback branches (L345-397)
    bad_none: Any = None
    bad_str: Any = "bad"
    assert is_spread_acceptable("EURUSD", bad_none, 1.10) is False
    assert is_spread_acceptable("EURUSD", bad_str, 1.10) is False
    assert is_spread_acceptable("EURUSD", float("nan"), 1.10) is False
    assert is_spread_acceptable("EURUSD", 1.10, 1.09) is False  # inverted
    assert is_spread_acceptable("EURUSD", 0.0, 1.10) is False
    assert is_spread_acceptable("EURUSD", 1.1000, 1.1050) is False  # wide known spread
    assert is_spread_acceptable("EURUSD", 1.1000, 1.1001) is True
    assert is_spread_acceptable("AAPL.US", 100.0, 105.0) is False  # equity CFD fail
    assert is_spread_acceptable("AAPL.US", 100.0, 100.02) is True  # equity CFD pass
    with monkeypatch.context() as mp:
        mp.setattr("monika.domain.market.instrument_identity.resolve_instrument_identity", lambda sym: None)
        assert is_spread_acceptable("UNKNOWNX", 1.0, 1.01) is False

    # 3. validate_data_freshness naive now + naive timestamps + equity D1 closed skip + M15 skip + stale/missing cal+macro
    # Wednesday 2026-06-17 02:00 UTC naive -> forex open, US equity closed
    naive_now = datetime(2026, 6, 17, 2, 0)
    monkeypatch.setattr(clock, "now", lambda: naive_now)
    monkeypatch.setattr("monika.core.primitives.clock.now", lambda: naive_now)
    monkeypatch.setattr(sys.modules["monika.core.primitives.clock"], "now", lambda: naive_now)
    eq_recent = datetime(2026, 6, 16, 18, 0)  # naive 8h ago <= 120h
    store.ohlcv_ts = {("AAPL.US", "D1"): eq_recent, ("EURUSD", "H4"): eq_recent}
    store.ind_ts = {("AAPL.US", "D1"): eq_recent, ("EURUSD", "H4"): eq_recent}
    store.macro = MacroFreshnessTimestamps(
        latest_news=datetime(2026, 6, 16, 18, 0),  # naive
        latest_calendar=datetime(2026, 6, 10, 0, 0),  # naive stale (>2d & >7d)
        latest_vix=datetime(2026, 6, 10, 0, 0),  # naive datetime
        latest_yield=datetime(2026, 6, 10, 0, 0),  # naive datetime
        latest_dxy=datetime(2026, 6, 10, 0, 0),  # naive datetime
        latest_cot=datetime(2026, 5, 1, 0, 0),  # naive datetime
        latest_fedwatch=datetime(2026, 6, 1, 0, 0),  # naive datetime
    )
    res_req = await validate_data_freshness(
        None,
        symbols=["AAPL.US", "EURUSD"],
        timeframes=["M15", "H4", "D1"],
        require_macro_data=True,
        store=store,
    )
    assert res_req["ready"] is False and any("Economic calendar data" in e for e in res_req["errors"])

    # Empty calendar + require_macro_data=True (L218) AND stale calendar + require_macro_data=False (L214)
    store.macro = MacroFreshnessTimestamps(latest_news=naive_now, latest_calendar=datetime(2026, 6, 1, 0, 0))
    res_warn_cal = await validate_data_freshness(
        None, symbols=["AAPL.US"], timeframes=["D1"], require_macro_data=False, store=store
    )
    assert any("Economic calendar data" in w for w in res_warn_cal["warnings"])

    store.macro = MacroFreshnessTimestamps(latest_news=naive_now, latest_calendar=None)
    res_miss_cal = await validate_data_freshness(
        None, symbols=["AAPL.US"], timeframes=["D1"], require_macro_data=True, store=store
    )
    assert any("Economic calendar data is empty" in e for e in res_miss_cal["errors"])

    # 4. check_data_coherence: max_age_hours without max_ohlcv_age_hours + naive timestamps + missing OHLCV + missing Indicator
    store.ohlcv_ts = {("EURUSD", "H4"): eq_recent, ("EURUSD", "D1"): None}
    store.ind_ts = {("EURUSD", "H4"): eq_recent - timedelta(hours=10), ("EURUSD", "D1"): eq_recent}
    coh1 = await check_data_coherence(None, "EURUSD", max_age_hours=4.0, store=store)
    assert coh1["coherent"] is False and any("No OHLCV data" in x for x in coh1["issues"])

    store.ohlcv_ts[("EURUSD", "D1")] = eq_recent
    store.ind_ts[("EURUSD", "D1")] = None
    coh2 = await check_data_coherence(None, "EURUSD", max_age_hours=4.0)
    assert any("No Indicator data" in x for x in coh2["issues"])
