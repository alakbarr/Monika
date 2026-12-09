# ==============================================================================
# File: tests/test_phase1_critical_fixes.py
# Description: Regression & Unit Tests for Phase 1 Critical Security & UI/UX Bugfixes
# ==============================================================================

import inspect
from typing import Any
import pytest
from unittest.mock import AsyncMock, MagicMock
from fastapi import HTTPException, Request

from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.telegram.chat_agent import ChatAgent


def test_voice_safety_gate_lot_parsing_does_not_capture_price():
    """Verify price levels are NEVER parsed as lot sizes in voice commands."""
    transcript = "beli XAUUSD di 2350 sl 2340 tp 2370"
    proposal = VoiceSafetyGate.extract_trade_intent(transcript)
    assert proposal.is_trade_command is True
    assert proposal.symbol == "XAUUSD"
    assert proposal.action == "BUY"
    assert proposal.lots is None  # Fail-closed when explicit lot is omitted (never 0.01 or 2350.0)
    assert proposal.error is not None

    with_lot = VoiceSafetyGate.extract_trade_intent("beli XAUUSD 0.05 lot di 2350 sl 2340 tp 2370")
    assert with_lot.lots == 0.05
    assert with_lot.stop_loss == 2340.0
    assert with_lot.take_profit == 2370.0


def test_voice_safety_gate_valid_lot_parsing():
    """Verify explicit lot/volume keywords are correctly parsed and bounded."""
    # Pattern 1: <number> lot
    prop1 = VoiceSafetyGate.extract_trade_intent("beli XAUUSD 0.25 lot")
    assert prop1.lots == 0.25

    # Pattern 2: volume <number>
    prop2 = VoiceSafetyGate.extract_trade_intent("jual EURUSD volume 1.5")
    assert prop2.lots == 1.5

    # Pattern 3: comma decimal "0,5 lot"
    prop3 = VoiceSafetyGate.extract_trade_intent("beli GBPUSD 0,5 lot")
    assert prop3.lots == 0.5

    # Pattern 4: absurd values (>100 lots) are rejected fail-closed
    prop4 = VoiceSafetyGate.extract_trade_intent("beli XAUUSD 500 lot")
    assert prop4.lots is None
    assert prop4.error is not None


def test_require_owner_dep_fails_closed_without_request_auth():
    """Verify require_owner_dep raises 401 when request.state.authenticated is missing or False."""
    mock_request = MagicMock(spec=Request)
    mock_request.state = MagicMock()
    mock_request.state.authenticated = False
    mock_request.state.is_localhost = True

    with pytest.raises(HTTPException) as exc_info:
        require_owner_dep(mock_request)
    assert exc_info.value.status_code == 401


def test_require_owner_dep_allows_authenticated_owner():
    """Verify require_owner_dep permits requests with request.state.authenticated=True."""
    mock_request = MagicMock(spec=Request)
    mock_request.state = MagicMock()
    mock_request.state.authenticated = True
    mock_request.state.is_localhost = False

    assert require_owner_dep(mock_request) is None


def test_require_owner_dep_fails_closed_when_state_attribute_absent():
    """Verify missing authenticated attribute on request.state fails closed with 401."""

    class _BareState:
        pass

    class _BareRequest:
        state = _BareState()

    bare_req: Any = _BareRequest()
    with pytest.raises(HTTPException) as exc_info:
        require_owner_dep(bare_req)
    assert exc_info.value.status_code == 401


def test_chat_agent_last_streamed_tracking():
    """Verify ChatAgent tracks streaming state correctly."""
    mock_settings = {"telegram": {"admin_id": 123}}
    agent = ChatAgent(user_id=123, settings=mock_settings)
    assert agent.was_last_turn_streamed is False
