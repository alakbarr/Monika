# ==============================================================================
# File: tests/unit/domain/execution/test_state_machine_mutation_hardening.py
# Description: Outcome-asserting mutation hardening tests for OrderStateMachine
# ==============================================================================

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from monika.domain.entities.order_status import InvalidOrderStateTransitionError, OrderStatus
from monika.domain.execution.state_machine import OrderStateMachine


def test_validate_filled_volume_boundaries_and_messages() -> None:
    """Reject non-finite/bool/negative/over-fill with exact errors and allow 0.0 and req+1e-12."""
    order = SimpleNamespace(requested_volume=1.0)
    assert OrderStateMachine._validate_filled_volume(order, 0.0) == 0.0
    assert OrderStateMachine._validate_filled_volume(order, 1.0 + 1e-12) == pytest.approx(1.0 + 1e-12)

    bool_vol: Any = True
    with pytest.raises(InvalidOrderStateTransitionError, match=r"Invalid filled_volume=True: must be finite numeric"):
        OrderStateMachine._validate_filled_volume(order, bool_vol)

    with pytest.raises(InvalidOrderStateTransitionError, match=r"Invalid filled_volume=-0.1: must be finite and >= 0"):
        OrderStateMachine._validate_filled_volume(order, -0.1)

    with pytest.raises(
        InvalidOrderStateTransitionError,
        match=r"Over-fill rejected: filled_volume \(1\.01\) exceeds requested_volume \(1\.0\)",
    ):
        OrderStateMachine._validate_filled_volume(order, 1.01)


def test_transition_delegates_all_fields_to_entity_transition_to() -> None:
    """Forward every field faithfully when order exposes transition_to."""
    captured: dict[str, Any] = {}

    class _Entity:
        requested_volume = 2.0

        def transition_to(self, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {"delegated": True, **kwargs}

    result = OrderStateMachine.transition(
        _Entity(),
        OrderStatus.PARTIALLY_FILLED,
        reason="partial fill",
        executed_price=1.2345,
        ticket=987654,
        slippage_pips=0.4,
        filled_volume=0.5,
        allow_same_state=False,
    )
    assert result["delegated"] is True
    assert captured == {
        "new_status": OrderStatus.PARTIALLY_FILLED,
        "reason": "partial fill",
        "executed_price": 1.2345,
        "ticket": 987654,
        "slippage_pips": 0.4,
        "filled_volume": 0.5,
        "allow_same_state": False,
    }


def test_transition_in_memory_payload_and_optional_attrs() -> None:
    """Verify exact payload keys, attribute updates, and no-create guards when attrs absent."""
    order = SimpleNamespace(
        id=77,
        status=OrderStatus.SUBMITTED,
        requested_volume=1.0,
        executed_price=None,
        ticket=None,
        slippage_pips=None,
        filled_volume=None,
    )
    payload = OrderStateMachine.transition(
        order,
        "partially_filled",
        reason="broker fill",
        executed_price=2650.25,
        ticket=42001,
        slippage_pips=0.3,
        filled_volume=0.4,
    )
    assert payload == {
        "order_id": 77,
        "from_status": "submitted",
        "to_status": "partially_filled",
        "reason": "broker fill",
        "executed_price": 2650.25,
        "ticket": 42001,
        "slippage_pips": 0.3,
        "filled_volume": 0.4,
    }
    assert order.status == OrderStatus.PARTIALLY_FILLED
    assert order.executed_price == 2650.25
    assert order.ticket == 42001
    assert order.slippage_pips == 0.3
    assert order.filled_volume == 0.4

    # Same-state disallowed raises; different valid transition with allow_same_state=False succeeds
    with pytest.raises(InvalidOrderStateTransitionError, match="same state"):
        OrderStateMachine.transition(order, OrderStatus.PARTIALLY_FILLED, allow_same_state=False)

    bare = SimpleNamespace(id=88, status="submitted", requested_volume=1.0)
    payload_bare = OrderStateMachine.transition(
        bare,
        OrderStatus.ACCEPTED,
        executed_price=1.1,
        ticket=12,
        slippage_pips=0.2,
        filled_volume=0.1,
        allow_same_state=False,
    )
    assert payload_bare["order_id"] == 88
    assert payload_bare["from_status"] == "submitted"
    assert payload_bare["to_status"] == "accepted"
    assert not hasattr(bare, "executed_price")
    assert not hasattr(bare, "ticket")
    assert not hasattr(bare, "slippage_pips")
    assert not hasattr(bare, "filled_volume")

    # Passing None values leaves existing attributes unchanged
    OrderStateMachine.transition(
        order,
        OrderStatus.FILLED,
        executed_price=None,
        ticket=None,
        slippage_pips=None,
        filled_volume=None,
    )
    assert order.executed_price == 2650.25
    assert order.ticket == 42001
    assert order.slippage_pips == 0.3
    assert order.filled_volume == 0.4


async def test_transition_order_state_handler_and_fallback() -> None:
    """Verify transition_order_state validates volume and forwards all arguments cleanly."""
    prev_handler = OrderStateMachine._lifecycle_handler
    captured: dict[str, Any] = {}

    async def _handler(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"handled": True, **kwargs}

    order = SimpleNamespace(id=99, status=OrderStatus.SUBMITTED, requested_volume=1.0)
    try:
        OrderStateMachine.set_lifecycle_handler(_handler)
        with pytest.raises(InvalidOrderStateTransitionError, match="Over-fill rejected"):
            await OrderStateMachine.transition_order_state(
                session="sess_obj",
                order=order,
                new_status=OrderStatus.FILLED,
                filled_volume=2.0,
            )

        out = await OrderStateMachine.transition_order_state(
            session="sess_obj",
            order=order,
            new_status=OrderStatus.PARTIALLY_FILLED,
            reason="partial",
            details={"venue": "mt5"},
            executed_price=1.085,
            ticket=555,
            slippage_pips=0.1,
            filled_volume=0.25,
        )
        assert out["handled"] is True
        assert captured == {
            "session": "sess_obj",
            "order": order,
            "new_status": OrderStatus.PARTIALLY_FILLED,
            "reason": "partial",
            "details": {"venue": "mt5"},
            "executed_price": 1.085,
            "ticket": 555,
            "slippage_pips": 0.1,
            "filled_volume": 0.25,
        }

        OrderStateMachine.set_lifecycle_handler(None)
        fallback = await OrderStateMachine.transition_order_state(
            session="sess_obj",
            order=order,
            new_status=OrderStatus.PARTIALLY_FILLED,
            reason="fallback_reason",
            executed_price=1.09,
            ticket=777,
            slippage_pips=0.2,
            filled_volume=0.5,
        )
        assert fallback == {
            "order_id": 99,
            "from_status": "submitted",
            "to_status": "partially_filled",
            "reason": "fallback_reason",
            "executed_price": 1.09,
            "ticket": 777,
            "slippage_pips": 0.2,
            "filled_volume": 0.5,
        }
    finally:
        OrderStateMachine.set_lifecycle_handler(prev_handler)
