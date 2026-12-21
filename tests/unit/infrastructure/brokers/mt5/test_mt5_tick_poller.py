import asyncio
from unittest.mock import MagicMock, patch
import pytest

from monika.infrastructure.brokers.mt5.client import MT5Client
from monika.core.primitives.event_bus import EventBus, TickPriceEvent


@pytest.fixture
def mock_settings():
    return {
        "trading": {
            "schedule": {"tick_poller_interval_seconds": 0.05},
            "asset_universe": ["EURUSD", "GBPUSD"],
        }
    }


def test_tick_poller_lifecycle_and_deduplication(mock_settings):
    client = MT5Client(mock_settings)
    client._connected = True

    import threading

    event_bus = EventBus()
    received_events: list[TickPriceEvent] = []
    events_done = threading.Event()

    def on_tick(evt: TickPriceEvent):
        received_events.append(evt)
        if len(received_events) >= 2:
            events_done.set()

    event_bus.subscribe(TickPriceEvent, on_tick)

    # Simulated ticks
    mock_tick1 = MagicMock()
    mock_tick1.bid = 1.0850
    mock_tick1.ask = 1.0852
    mock_tick1.last = 1.0851

    mock_tick2 = MagicMock()
    mock_tick2.bid = 1.0850  # unchanged
    mock_tick2.ask = 1.0852  # unchanged
    mock_tick2.last = 1.0851

    mock_tick3 = MagicMock()
    mock_tick3.bid = 1.0855  # changed!
    mock_tick3.ask = 1.0857
    mock_tick3.last = 1.0856

    call_count = 0

    def fake_get_last_tick(sym: str):
        nonlocal call_count
        call_count += 1
        if call_count <= 1:
            return mock_tick1
        elif call_count <= 2:
            return mock_tick2
        else:
            return mock_tick3

    import sys
    from types import SimpleNamespace

    fake_mt5 = SimpleNamespace(
        symbol_info=lambda _s: None,
        symbol_select=lambda _s, _v: True,
        symbol_info_tick=fake_get_last_tick,
    )
    with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
        # Start poller with 50ms interval
        client.start_tick_poller(
            symbols=["EURUSD"],
            interval_seconds=0.05,
            event_bus=event_bus,
        )

        assert client._tick_poller_thread is not None
        assert client._tick_poller_thread.is_alive()

        # Allow worker thread to run until both events received
        assert events_done.wait(timeout=2.0)

        client.stop_tick_poller()
        assert client._tick_poller_thread is None

    # Verify deduplication
    # mock_tick1 should publish once.
    # mock_tick2 has exact same bid & ask -> deduplicated (not published).
    # mock_tick3 has new bid & ask -> published once.
    assert len(received_events) == 2
    assert received_events[0].symbol == "EURUSD"
    assert received_events[0].bid == 1.0850
    assert received_events[0].ask == 1.0852
    assert received_events[1].bid == 1.0855
    assert received_events[1].ask == 1.0857


@pytest.mark.asyncio
async def test_tick_poller_threadsafe_async(mock_settings):
    client = MT5Client(mock_settings)
    client._connected = True

    event_bus = EventBus()
    received_events: list[TickPriceEvent] = []
    tick_received = asyncio.Event()

    async def on_tick_async(evt: TickPriceEvent):
        received_events.append(evt)
        tick_received.set()

    event_bus.subscribe(TickPriceEvent, on_tick_async)

    mock_tick = MagicMock()
    mock_tick.bid = 2000.5
    mock_tick.ask = 2000.8
    mock_tick.last = 2000.6

    loop = asyncio.get_running_loop()

    import sys
    from types import SimpleNamespace

    fake_mt5 = SimpleNamespace(
        symbol_info=lambda _s: None,
        symbol_select=lambda _s, _v: True,
        symbol_info_tick=lambda _s: mock_tick,
    )
    with patch.dict(sys.modules, {"MetaTrader5": fake_mt5}):
        client.start_tick_poller(
            symbols=["XAUUSD"],
            interval_seconds=0.01,
            event_bus=event_bus,
            loop=loop,
        )

        await asyncio.wait_for(tick_received.wait(), timeout=2.0)
        client.stop_tick_poller()

    assert len(received_events) == 1
    assert received_events[0].symbol == "XAUUSD"
    assert received_events[0].bid == 2000.5
    assert received_events[0].ask == 2000.8


def test_tick_poller_skips_when_circuit_open_and_cancels_timed_out_future(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import concurrent.futures
    import threading
    from types import SimpleNamespace
    from monika.infrastructure.brokers.mt5._market_data_ticks_dom import tick_poller_worker

    # 1. Skips poll when _process_worker.circuit_open is True
    client_open = MT5Client({"trading": {"schedule": {"tick_poller_interval_seconds": 0.01}}})
    client_open._connected = True
    client_open._process_worker = SimpleNamespace(circuit_open=True)
    stop_evt = threading.Event()
    client_open._tick_poller_stop_event = stop_evt
    polled = {"count": 0}
    monkeypatch.setattr(
        client_open,
        "_fetch_ticks_sync",
        lambda _s: polled.__setitem__("count", polled["count"] + 1) or [],
    )
    t = threading.Thread(
        target=tick_poller_worker,
        args=(client_open, ["EURUSD"], 0.01, None, None),
        daemon=True,
    )
    t.start()
    stop_evt.wait(0.05)
    stop_evt.set()
    t.join(timeout=2.0)
    assert polled["count"] == 0

    # 2. Cancels run_coroutine_threadsafe future when fut.result(timeout=5.5) times out
    client_to = MT5Client({"trading": {"schedule": {"tick_poller_interval_seconds": 0.01}}})
    client_to._connected = True
    stop_to = threading.Event()
    client_to._tick_poller_stop_event = stop_to
    fake_fut = MagicMock(spec=concurrent.futures.Future)

    def _timeout_then_stop(timeout: float = 5.5) -> list[object]:
        stop_to.set()
        raise TimeoutError("poll timeout")

    fake_fut.result.side_effect = _timeout_then_stop

    def _fake_poll(_s: list[str]) -> object:
        return object()

    monkeypatch.setattr(client_to, "_poll_ticks", _fake_poll)
    fake_loop = MagicMock(is_running=lambda: True)
    with patch("asyncio.run_coroutine_threadsafe", return_value=fake_fut):
        tick_poller_worker(client_to, ["EURUSD"], 0.01, None, fake_loop)
    fake_fut.cancel.assert_called_once()

    # 3. Drops stale (>72h) and regressed broker tick timestamps while emitting valid monotonic ticks
    import time

    now_sec = time.time()
    eb = EventBus()
    emitted_ticks: list[TickPriceEvent] = []
    eb.subscribe(TickPriceEvent, lambda evt: emitted_ticks.append(evt))

    client_ts = MT5Client({"trading": {"schedule": {"tick_poller_interval_seconds": 0.01}}})
    client_ts._connected = True
    stop_ts = threading.Event()
    client_ts._tick_poller_stop_event = stop_ts
    batches = iter(
        [
            [
                ("EURUSD", SimpleNamespace(bid=1.1, ask=1.1002, last=1.1001, time=now_sec - 300000.0)),  # stale >72h
                ("EURUSD", SimpleNamespace(bid=1.2, ask=1.2002, last=1.2001, time=now_sec - 10.0)),  # fresh
                ("EURUSD", SimpleNamespace(bid=1.3, ask=1.3002, last=1.3001, time=now_sec - 20.0)),  # regressed
            ]
        ]
    )

    def _fetch_batches(_s: list[str]):
        stop_ts.set()
        return next(batches)

    monkeypatch.setattr(client_ts, "_fetch_ticks_sync", _fetch_batches)
    tick_poller_worker(client_ts, ["EURUSD"], 0.01, eb, None)
    assert len(emitted_ticks) == 1
    assert emitted_ticks[0].bid == 1.2
