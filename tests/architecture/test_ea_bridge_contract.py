# ==============================================================================
# File: tests/execution/test_ea_bridge_contract.py
# Description: Wave 5B uniform 240s/15s EA watchdog & MQL5 safety contract tests
# ==============================================================================

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from unittest.mock import patch

from monika.application.agent.monitors import process_guardian
from monika.core.primitives.constants import AI_MAGIC_NUMBER
from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus
from monika.infrastructure.adapters.broker_gateway_adapter import InfrastructureBrokerGatewayAdapter
from monika.infrastructure.brokers.ea_bridge import heartbeat_writer
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import (
    EA_STALE_THRESHOLD_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    HeartbeatManager,
)
from monika.infrastructure.brokers.ea_bridge.watchdog import EAWatchdog
from monika.infrastructure.brokers.mt5.client import MT5Client


def test_uniform_240s_and_15s_contract_constants_and_docs():
    """Verify uniform 240s dead-man's switch & 15s cadence across Python, Guardian, ADR-003, and MQL5 EA."""
    assert HEARTBEAT_INTERVAL_SECONDS == 15
    assert EA_STALE_THRESHOLD_SECONDS == 240
    assert process_guardian.HEARTBEAT_STALE_THRESHOLD_SECONDS == 240.0

    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    adr_text = (repo_root / "docs" / "adr" / "ADR-003-independent-guardian-watchdog-process.md").read_text(
        encoding="utf-8"
    )
    assert "stale > 240s" in adr_text

    mq5_text = (repo_root / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5").read_text(
        encoding="utf-8"
    )
    assert "HEARTBEAT_TIMEOUT_SECONDS = 240;" in mq5_text
    assert "CHECK_INTERVAL_SECONDS    = 15;" in mq5_text
    assert "MAX_FUTURE_SKEW_SECONDS" in mq5_text
    assert "CountRemainingAIPositionsAndOrders" in mq5_text
    assert "AtomicWriteCommonText" in mq5_text
    assert "FileMove(" in mq5_text
    assert "JsonEscape(" in mq5_text
    assert "SymbolSelect(sym, true)" in mq5_text
    assert "else if(res.retcode == 10010)" in mq5_text


def test_heartbeat_and_watchdog_fail_closed_on_future_clock_skew(tmp_path: Path):
    """Negative stale lags (< -30s) fail closed and trip EAWatchdog."""
    hb = HeartbeatManager(mt5_common_path=str(tmp_path))
    wd = EAWatchdog(heartbeat_manager=hb, stale_threshold_seconds=240.0)
    assert wd.last_stale_seconds == -1

    future_ts = int(time.time()) + 90
    hb.ea_heartbeat_file.write_text(str(future_ts), encoding="utf-8")

    alive, stale = hb.check_ea_alive()
    assert alive is False
    assert stale <= -80

    healthy, wd_stale = wd.check_now()
    assert healthy is False
    assert wd_stale <= -80
    assert wd.is_alive is False


def test_ai_magic_number_default_and_runtime_mismatch_fail_closed(tmp_path: Path):
    """Assert canonical AI_MAGIC_NUMBER matches MQL5 EA default and mismatch trips fail-closed."""
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    mq5_text = (repo_root / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5").read_text(
        encoding="utf-8"
    )
    match = re.search(r"input\s+int\s+AI_MAGIC_NUMBER\s*=\s*(\d+)\s*;", mq5_text)
    assert match is not None
    assert int(match.group(1)) == AI_MAGIC_NUMBER == 20250101
    assert 'IntegerToString((long)TimeGMT()) + "|magic=" + IntegerToString(AI_MAGIC_NUMBER)' in mq5_text

    adapter = InfrastructureBrokerGatewayAdapter()
    hb = adapter.create_heartbeat_manager(common_path=str(tmp_path), expected_magic=AI_MAGIC_NUMBER)
    assert isinstance(hb, HeartbeatManager)
    wd = hb.get_watchdog()
    assert isinstance(wd, EAWatchdog)

    # Matching magic passes cleanly
    now_ts = int(time.time())
    hb.ea_heartbeat_file.write_text(f"{now_ts}|magic={AI_MAGIC_NUMBER}", encoding="utf-8")
    ok, _ = wd.check_now()
    assert ok is True
    assert wd.is_alive is True
    assert hb.last_ea_magic == AI_MAGIC_NUMBER

    # Mismatched magic fails closed and emits CircuitBreakerEvent
    events: list[CircuitBreakerEvent] = []
    bus = get_event_bus()
    with patch.object(bus, "publish_nowait", side_effect=lambda evt: events.append(evt)):
        hb.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=999999", encoding="utf-8")
        healthy, _ = wd.check_now()

    assert healthy is False
    assert wd.is_alive is False
    assert hb.last_ea_magic == 999999
    assert hb.last_failure_reason is not None and "mismatch" in hb.last_failure_reason
    assert len(events) == 1
    assert events[0].component == "MQL5_EA_Bridge"
    assert events[0].is_active is True
    assert "mismatch" in events[0].reason


def test_chart_objects_json_schema_parity(tmp_path: Path, monkeypatch):
    """Verify exact JSON schema parity between AIAgent_EA ExportActiveChartObjects() and MT5Client.get_chart_objects()."""
    repo_root = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
    mq5_text = (repo_root / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5").read_text(
        encoding="utf-8"
    )
    fn_start = mq5_text.index("void ExportActiveChartObjects()")
    fn_body = mq5_text[fn_start:]

    for expected_key in (
        '\\"symbol\\"',
        '\\"timeframe\\"',
        '\\"timestamp\\"',
        '\\"objects\\"',
        '\\"name\\"',
        '\\"type\\"',
        '\\"price1\\"',
        '\\"price2\\"',
        '\\"time1\\"',
        '\\"time2\\"',
        '\\"color\\"',
    ):
        assert expected_key in fn_body
    assert 'string fileName = "chart_objects_" + sym + ".json";' in fn_body

    payload = {
        "symbol": "EURUSD",
        "timeframe": "PERIOD_H1",
        "timestamp": 1700000000,
        "objects": [
            {
                "name": "Resistance_1",
                "type": "OBJ_HLINE",
                "price1": 1.09500,
                "price2": 0.0,
                "time1": 1700000000,
                "time2": 0,
                "color": "255,0,0",
            }
        ],
    }
    (tmp_path / "chart_objects_EURUSD.json").write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(heartbeat_writer, "_DEFAULT_MT5_COMMON", str(tmp_path))
    MT5Client.reset()
    try:
        client = MT5Client(settings={})
        res = client.get_chart_objects("EURUSD")
        assert res["status"] == "success"
        assert res["symbol"] == "EURUSD"
        assert res["timeframe"] == "PERIOD_H1"
        assert res["timestamp"] == 1700000000
        assert len(res["objects"]) == 1
        assert set(res["objects"][0].keys()) == {"name", "type", "price1", "price2", "time1", "time2", "color"}
        assert client.get_chart_objects("USDJPY")["status"] == "not_found"
    finally:
        MT5Client.reset()
