"""
Test suite for TurnMarkerManager, FuzzyCommandRouter, and TradeConfirmManager.
"""

import time
import pytest
from pathlib import Path
from monika.core.primitives.turn_marker import TurnMarker, TurnMarkerManager
from monika.interfaces.telegram.fuzzy_router import FuzzyCommandRouter, TRADING_COMMAND_REGISTRY
from monika.domain.risk.approval_hub import ApprovalHub


def test_turn_marker_lifecycle(tmp_path):
    manager = TurnMarkerManager(marker_dir=tmp_path)
    marker = TurnMarker(
        session_id="sess_123",
        task_type="adhoc_analysis",
        symbol="XAUUSD",
        stage="stage2_debate",
        started_at=time.time(),
    )

    manager.record_start(marker)
    interrupted = manager.check_interrupted(max_age_seconds=60.0)
    assert interrupted is not None
    assert interrupted.session_id == "sess_123"
    assert interrupted.symbol == "XAUUSD"

    manager.clear()
    assert manager.check_interrupted() is None


def test_turn_marker_stale_discard(tmp_path):
    manager = TurnMarkerManager(marker_dir=tmp_path)
    marker = TurnMarker(
        session_id="old_sess",
        task_type="recurring_cycle",
        symbol=None,
        stage="init",
        started_at=time.time() - 1000.0,  # Old
    )
    manager.record_start(marker)
    # With max_age 100s, this should be discarded
    assert manager.check_interrupted(max_age_seconds=100.0) is None


def test_fuzzy_router_matching():
    router = FuzzyCommandRouter()

    # Tier 0: Exact
    cmd_def, sugg = router.resolve("status")
    assert cmd_def is not None
    assert cmd_def.command == "status"

    # Tier 0: Alias
    cmd_def, sugg = router.resolve("posisi")
    assert cmd_def is not None
    assert cmd_def.command == "positions"

    # Tier 1: Typo distance
    cmd_def, sugg = router.resolve("risks")
    # 'risks' is very close to 'risk' (cutoff >= 0.8)
    assert cmd_def is not None
    assert cmd_def.command == "risk"

    # Suggestions or match for further typo
    cmd_def, sugg = router.resolve("posisiku")
    assert cmd_def is not None or len(sugg) > 0


@pytest.mark.asyncio
async def test_trade_confirm_pop_before_execute():
    hub = ApprovalHub.get_instance()
    hub._requests.clear()
    req = hub.create_request(
        request_id="req_close_1",
        action="CLOSE_POSITION",
        symbol="EURUSD",
        details={"ticket": 123456},
        ttl_seconds=10.0,
    )
    ok1, _ = await hub.approve(req.request_id, operator="test")
    assert ok1 is True
    assert req.status == "approved"
    # Second resolution of same request_id must fail (one-shot guarantee)
    ok2, _ = await hub.approve(req.request_id, operator="test")
    assert ok2 is False
