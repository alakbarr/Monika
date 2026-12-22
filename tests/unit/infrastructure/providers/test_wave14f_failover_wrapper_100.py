"""Wave 14F tests closing exact residual gaps in failover/wrapper.py."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.infrastructure.providers import capabilities as caps_mod
from monika.infrastructure.providers.failover import wrapper as wrap_mod


def test_fallback_wrapper_supports_vision_and_set_active_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 138-141 (supports_vision), 199 (slot_client is None skip), 202 (callable set_active_watchdog)
    monkeypatch.setattr(
        caps_mod,
        "get_model_capabilities",
        lambda _m: SimpleNamespace(supports_vision=True),
    )
    w = wrap_mod.FallbackClientWrapper.__new__(wrap_mod.FallbackClientWrapper)
    w.model = "gemini-2.5-flash"
    w.primary = "gemini-2.5-flash"
    assert w.supports_vision is True

    recorded: list[object] = []
    wd = object()
    slot_callable = SimpleNamespace(set_active_watchdog=lambda x: recorded.append(x))
    slot_attr = SimpleNamespace()
    w._slot_clients = {
        "none_slot": ("p", None),
        "callable_slot": ("p", slot_callable),
        "attr_slot": ("p", slot_attr),
    }
    w.set_active_watchdog(wd)
    assert w._active_watchdog is wd
    assert recorded == [wd]
    assert getattr(slot_attr, "_active_watchdog", None) is wd
