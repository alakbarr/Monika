# ==============================================================================
# File: tests/scheduler/test_flash_crash_detector.py
# ==============================================================================

import json
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock

from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator, Position, SystemConfig
from monika.application.scheduler.flash_crash_detector import FlashCrashDetector


@pytest.mark.asyncio
async def test_flash_crash_detection_and_blocking(db_session):
    """Memastikan deteksi lonjakan harga memenuhi dual-threshold memblokir simbol dan memperketat SL."""
    now = datetime.now(timezone.utc)
    settings = {
        "trading": {
            "asset_universe": ["XAUUSD"],
            "risk": {
                "flash_crash": {
                    "enabled": True,
                    "default_atr_multiplier": 3.0,
                    "default_min_pct_move": 1.5,
                    "lookback_minutes": 15,
                    "cooldown_minutes": 30,
                    "symbol_rules": {"XAUUSD": {"atr_multiplier": 3.0, "min_pct_move": 1.5}},
                }
            },
        }
    }

    # 1. Insert ATR H1 = 10.0
    atr_ind = TechnicalIndicator(
        symbol="XAUUSD",
        timeframe="H1",
        indicator_name="ATR_14",
        value_json=json.dumps({"atr": 10.0}),
        timestamp=now - timedelta(minutes=5),
    )
    db_session.add(atr_ind)

    # 2. Insert M15 spike candle (Range = 35.0 > 3.0 * 10.0, Move % = 35/2030 = 1.72% > 1.5%)
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            open=2000.0,
            high=2035.0,
            low=2000.0,
            close=2030.0,
            volume=5000,
        )
    )

    # 3. Insert open buy position (paper mode matches default paper_trading=True)
    pos = Position(
        symbol="XAUUSD",
        direction="buy",
        status="open",
        entry_price=2005.0,
        sl=1990.0,
        tp=2050.0,
        volume=0.1,
        mt5_ticket=12345,
        is_paper=True,
    )
    db_session.add(pos)
    await db_session.commit()

    mock_exec = MagicMock()
    mock_exec.modify_position_sl_tp = AsyncMock(return_value={"success": True})
    # Live-quote guard (added in R4) needs an awaitable in-profit quote for BUY
    mock_exec.get_current_price = AsyncMock(return_value=2020.0)
    mock_notifier = MagicMock()
    mock_notifier.send = AsyncMock()

    detector = FlashCrashDetector(settings, execution_service=mock_exec, notifier=mock_notifier)
    assert detector.is_symbol_blocked("XAUUSD") is False

    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert alerts[0]["symbol"] == "XAUUSD"
    assert alerts[0]["range_move"] == 35.0
    assert alerts[0]["multiplier"] == 3.5
    assert detector.is_symbol_blocked("XAUUSD") is True

    # Verifikasi SL diperketat ke breakeven (2005.0) dengan signature tepat
    mock_exec.modify_position_sl_tp.assert_called_once_with(
        ticket=12345, sl=2005.0, tp=2050.0, requested_by="flash_crash_detector"
    )
    mock_notifier.send.assert_called_once()


@pytest.mark.asyncio
async def test_false_positive_prevention_on_normal_crypto_volatility(db_session):
    """Memastikan fluktuasi normal kripto (1% move, 3.1x compressed ATR) TIDAK memicu false positive."""
    now = datetime.now(timezone.utc)
    settings = {
        "trading": {
            "asset_universe": ["BTCUSD"],
            "risk": {
                "flash_crash": {
                    "enabled": True,
                    "lookback_minutes": 15,
                    "symbol_rules": {"BTCUSD": {"atr_multiplier": 6.0, "min_pct_move": 4.0}},
                }
            },
        }
    }

    # Weekend compressed ATR = $250.0
    db_session.add(
        TechnicalIndicator(
            symbol="BTCUSD",
            timeframe="H1",
            indicator_name="ATR_14",
            value_json=json.dumps({"atr": 250.0}),
            timestamp=now - timedelta(minutes=5),
        )
    )

    # Move = $779.10 on $78,000 BTC (3.1x ATR, tapi hanya 0.99% move)
    db_session.add(
        PriceOHLCV(
            symbol="BTCUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            open=78000.0,
            high=78779.1,
            low=78000.0,
            close=78750.0,
            volume=1000,
        )
    )
    await db_session.commit()

    mock_notifier = MagicMock()
    mock_notifier.send = AsyncMock()

    detector = FlashCrashDetector(settings, notifier=mock_notifier)
    alerts = await detector.check(db_session)

    # Harus diabaikan (TIDAK ADA ALERT & TIDAK DIBLOKIR)
    assert len(alerts) == 0
    assert detector.is_symbol_blocked("BTCUSD") is False
    mock_notifier.send.assert_not_called()


@pytest.mark.asyncio
async def test_true_flash_crash_on_crypto_triggers_circuit_breaker(db_session):
    """Memastikan true flash crash di kripto (> 6x ATR & > 4.0% move) terdeteksi dan memicu proteksi."""
    now = datetime.now(timezone.utc)
    settings = {
        "trading": {
            "asset_universe": ["BTCUSD"],
            "risk": {
                "flash_crash": {
                    "enabled": True,
                    "cooldown_minutes": 30,
                    "symbol_rules": {"BTCUSD": {"atr_multiplier": 6.0, "min_pct_move": 4.0}},
                }
            },
        }
    }

    db_session.add(
        TechnicalIndicator(
            symbol="BTCUSD",
            timeframe="H1",
            indicator_name="ATR_14",
            value_json=json.dumps({"atr": 400.0}),
            timestamp=now - timedelta(minutes=5),
        )
    )

    # Extreme crash move: $4,000 drop in 15m (10x ATR & 5.1% drop)
    db_session.add(
        PriceOHLCV(
            symbol="BTCUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            open=78000.0,
            high=78000.0,
            low=74000.0,
            close=74100.0,
            volume=8000,
        )
    )
    await db_session.commit()

    mock_notifier = MagicMock()
    mock_notifier.send = AsyncMock()

    detector = FlashCrashDetector(settings, notifier=mock_notifier)
    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert alerts[0]["symbol"] == "BTCUSD"
    assert alerts[0]["range_move"] == 4000.0
    assert alerts[0]["multiplier"] == 10.0
    assert alerts[0]["move_pct"] >= 5.0
    assert detector.is_symbol_blocked("BTCUSD") is True
    mock_notifier.send.assert_called_once()


@pytest.mark.asyncio
async def test_load_persisted_blocks_on_startup(db_session):
    """Memastikan status karantina yang tersimpan di SystemConfig dimuat kembali saat startup."""
    now = datetime.now(timezone.utc)
    blocked_until = now + timedelta(minutes=25)

    db_session.add(
        SystemConfig(
            key="flash_crash_blocked_EURUSD",
            value=blocked_until.isoformat(),
        )
    )
    await db_session.commit()

    detector = FlashCrashDetector({"trading": {"risk": {"flash_crash": {"enabled": True}}}})
    assert detector.is_symbol_blocked("EURUSD") is False

    await detector.load_persisted_blocks(db_session)
    assert detector.is_symbol_blocked("EURUSD") is True


class _RecordingExecutor:
    def __init__(self, current_price: float) -> None:
        self._current_price = current_price
        self.modified_calls: list[dict] = []

    async def get_current_price(self, symbol: str) -> float:
        return self._current_price

    async def modify_position_sl_tp(self, **kwargs) -> dict:
        self.modified_calls.append(kwargs)
        return {"success": True}


async def _seed_flash_crash_bars(db_session, now: datetime) -> None:
    db_session.add(
        TechnicalIndicator(
            symbol="XAUUSD",
            timeframe="H1",
            indicator_name="ATR_14",
            value_json=json.dumps({"atr": 10.0}),
            timestamp=now - timedelta(minutes=5),
        )
    )
    db_session.add(
        PriceOHLCV(
            symbol="XAUUSD",
            timeframe="M15",
            timestamp=now - timedelta(minutes=5),
            open=2000.0,
            high=2035.0,
            low=2000.0,
            close=2030.0,
            volume=5000,
        )
    )


def _flash_crash_settings() -> dict:
    return {
        "trading": {
            "asset_universe": ["XAUUSD"],
            "risk": {
                "flash_crash": {
                    "enabled": True,
                    "default_atr_multiplier": 3.0,
                    "default_min_pct_move": 1.5,
                    "lookback_minutes": 15,
                    "cooldown_minutes": 30,
                    "symbol_rules": {"XAUUSD": {"atr_multiplier": 3.0, "min_pct_move": 1.5}},
                }
            },
        }
    }


@pytest.mark.asyncio
async def test_protect_open_positions_tightens_sl_for_profit_buy(db_session):
    """Flash crash check tightens in-profit BUY position SL to breakeven via public check()."""
    now = datetime.now(timezone.utc)
    await _seed_flash_crash_bars(db_session, now)
    db_session.add(
        Position(
            symbol="XAUUSD",
            direction="buy",
            status="open",
            entry_price=2005.0,
            sl=1990.0,
            tp=2050.0,
            volume=0.1,
            mt5_ticket=111,
            is_paper=True,
        )
    )
    await db_session.commit()

    rec_exec = _RecordingExecutor(current_price=2020.0)
    detector = FlashCrashDetector(_flash_crash_settings(), execution_service=rec_exec)
    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert detector.is_symbol_blocked("XAUUSD") is True
    assert rec_exec.modified_calls == [
        {"ticket": 111, "sl": 2005.0, "tp": 2050.0, "requested_by": "flash_crash_detector"}
    ]


@pytest.mark.asyncio
async def test_protect_open_positions_skips_losing_buy(db_session):
    """BUY losing (current < entry) tidak boleh diperketat ke breakeven."""
    now = datetime.now(timezone.utc)
    await _seed_flash_crash_bars(db_session, now)
    db_session.add(
        Position(
            symbol="XAUUSD",
            direction="buy",
            status="open",
            entry_price=2005.0,
            sl=1990.0,
            tp=2050.0,
            volume=0.1,
            mt5_ticket=222,
            is_paper=True,
        )
    )
    await db_session.commit()

    rec_exec = _RecordingExecutor(current_price=1990.0)
    detector = FlashCrashDetector(_flash_crash_settings(), execution_service=rec_exec)
    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert rec_exec.modified_calls == []


@pytest.mark.asyncio
async def test_protect_open_positions_skips_position_without_ticket(db_session):
    """Posisi tanpa mt5_ticket dilewati tanpa error."""
    now = datetime.now(timezone.utc)
    await _seed_flash_crash_bars(db_session, now)
    db_session.add(
        Position(
            symbol="XAUUSD",
            direction="buy",
            status="open",
            entry_price=2005.0,
            sl=1990.0,
            tp=2050.0,
            volume=0.1,
            mt5_ticket=None,
            is_paper=True,
        )
    )
    await db_session.commit()

    rec_exec = _RecordingExecutor(current_price=2020.0)
    detector = FlashCrashDetector(_flash_crash_settings(), execution_service=rec_exec)
    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert rec_exec.modified_calls == []


@pytest.mark.asyncio
async def test_protect_open_positions_sells_tighten_above_entry(db_session):
    """SELL in-profit (current < entry) -> SL diperketat ke entry."""
    now = datetime.now(timezone.utc)
    await _seed_flash_crash_bars(db_session, now)
    db_session.add(
        Position(
            symbol="XAUUSD",
            direction="sell",
            status="open",
            entry_price=2005.0,
            sl=2020.0,
            tp=1990.0,
            volume=0.1,
            mt5_ticket=333,
            is_paper=True,
        )
    )
    await db_session.commit()

    rec_exec = _RecordingExecutor(current_price=2000.0)
    detector = FlashCrashDetector(_flash_crash_settings(), execution_service=rec_exec)
    alerts = await detector.check(db_session)

    assert len(alerts) == 1
    assert rec_exec.modified_calls == [
        {"ticket": 333, "sl": 2005.0, "tp": 1990.0, "requested_by": "flash_crash_detector"}
    ]


@pytest.mark.asyncio
async def test_flash_crash_monotonic_deques_and_capacity_eviction():
    """Verify O(1) monotonic tick extrema tracking across expiration, maxlen=600 eviction, and rebuild."""
    from collections import deque
    from types import SimpleNamespace

    detector = FlashCrashDetector(_flash_crash_settings())
    base_t = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    # 1. Pre-populated history triggers monotonic rebuild path including pops
    detector._tick_history = {
        "XAUUSD": deque(
            [
                (base_t, 2010.0),
                (base_t + timedelta(seconds=1), 2000.0),
                (base_t + timedelta(seconds=2), 2020.0),
                (base_t + timedelta(seconds=3), 2015.0),
            ],
            maxlen=600,
        )
    }
    # New tick triggers neither breach (< threshold) while updating cached extrema
    await detector.on_tick(SimpleNamespace(symbol="XAUUSD", timestamp=base_t + timedelta(seconds=4), last=2012.0))
    assert detector._tick_min_deques["XAUUSD"][0][1] == pytest.approx(2000.0)
    assert detector._tick_max_deques["XAUUSD"][0][1] == pytest.approx(2020.0)

    # 2. Cutoff expiration evicts old 2000.0 low and 2020.0 high from deques
    later = base_t + timedelta(minutes=20)
    await detector.on_tick(SimpleNamespace(symbol="XAUUSD", timestamp=later, last=2011.0))
    assert len(detector._tick_history["XAUUSD"]) == 1
    assert detector._tick_min_deques["XAUUSD"][0][1] == pytest.approx(2011.0)
    assert detector._tick_max_deques["XAUUSD"][0][1] == pytest.approx(2011.0)

    # 3. Capacity maxlen=600 eviction removes spike at tick 0 after 600 subsequent stable ticks
    await detector.on_tick(
        SimpleNamespace(symbol="EURUSD", timestamp=base_t, last=1.2000)
    )  # initial high (below default 2% vs itself)
    for k in range(1, 601):
        px = 1.1900 + (0.0001 if k % 2 == 0 else -0.0001)
        await detector.on_tick(SimpleNamespace(symbol="EURUSD", timestamp=base_t + timedelta(milliseconds=k), last=px))
    assert len(detector._tick_history["EURUSD"]) == 600
    assert detector._tick_max_deques["EURUSD"][0][1] < 1.2000

    # 4. __new__ instance without __init__ attributes initializes deques lazily
    bare = FlashCrashDetector.__new__(FlashCrashDetector)
    bare.enabled = True
    bare.settings = {}
    bare.lookback_minutes = 15
    bare.cooldown_minutes = 30
    bare.symbol_rules = {}
    bare.default_atr_multiplier = 5.0
    bare.default_min_pct_move = 2.0
    bare._blocked_symbols = {}
    await bare.on_tick(SimpleNamespace(symbol="GBPUSD", timestamp=base_t, last=1.2500))
    assert len(bare._tick_history["GBPUSD"]) == 1


@pytest.mark.asyncio
async def test_flash_crash_on_tick_uses_anchor_denominator_and_symbol_scope(monkeypatch: pytest.MonkeyPatch):
    """Ensure severe drop move_pct uses anchor price (not collapsed close) and sets symbol scope."""
    from types import SimpleNamespace

    from monika.core.primitives.event_bus import CircuitBreakerEvent, reset_event_bus

    bus = reset_event_bus()
    captured: list[CircuitBreakerEvent] = []
    bus.subscribe(CircuitBreakerEvent, lambda evt: captured.append(evt))

    det = FlashCrashDetector(settings={"trading": {"risk": {"flash_crash": {"lookback_minutes": 15}}}})
    det.check = AsyncMock(return_value=[])
    det.get_latest_atr = AsyncMock(return_value=1.0)
    det._protect_open_positions = AsyncMock()

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = MagicMock()
    monkeypatch.setattr("monika.application.scheduler.flash_crash_detector.get_session", lambda: mock_ctx)

    t0 = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    await det.on_tick(SimpleNamespace(symbol="XAUUSD", timestamp=t0, last=2500.0))
    # Drop from 2500 -> 500 is an 80.00% drop (NOT 400.00% inflated by collapsed denominator)
    await det.on_tick(SimpleNamespace(symbol="XAUUSD", timestamp=t0 + timedelta(seconds=5), last=500.0))

    assert len(captured) == 1
    assert captured[0].component == "flash_crash:XAUUSD"
    assert captured[0].scope == "symbol"
    assert captured[0].symbol == "XAUUSD"
    assert "80.00%" in captured[0].reason
