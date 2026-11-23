# ==============================================================================
# File: tests/execution/test_ea_bridge_contract.py
# Description: Wave 5B uniform 240s/15s EA watchdog & MQL5 safety contract tests
# ==============================================================================

from __future__ import annotations

import time
from pathlib import Path

from monika.application.agent.monitors import process_guardian
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import (
    EA_STALE_THRESHOLD_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    HeartbeatManager,
)
from monika.infrastructure.brokers.ea_bridge.watchdog import EAWatchdog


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
