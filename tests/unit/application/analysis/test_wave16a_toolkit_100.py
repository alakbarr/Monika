"""Wave 16A tests closing exact residual gaps in mt5_trader_toolkit.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.tools.handlers import mt5_trader_toolkit as mtt_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_scan_watchlist_setups_explicit_list_discovery_error_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers mt5_trader_toolkit.py: 440->470 (non-empty universe_input), 466-467 (discover raises),
    # 469 (empty universe fallback)
    from monika.application.analysis.scanner import multitf_opportunity_scanner as scan_mod

    seen_universes: list[object] = []

    async def _fake_scan(_store: object, **kw: object) -> dict[str, object]:
        seen_universes.append(kw["universe"])
        return {"scanned_count": 1, "candidates": [], "rejected": []}

    monkeypatch.setattr(scan_mod, "load_and_scan_from_store", _fake_scan)

    container = ServiceContainer.get_instance()
    fake_store = MagicMock(spec=ToolMarketStorePort)
    fake_rt = MagicMock(spec=ToolMarketRuntimePort)
    fake_rt.get_broker_client = lambda: SimpleNamespace()
    fake_gw = MagicMock(spec=BrokerGatewayPort)
    fake_gw.discover_broker_universe = AsyncMock(side_effect=RuntimeError("broker down"))

    had_s, prev_s = _swap(container, "tool_market_store", fake_store)
    had_r, prev_r = _swap(container, "tool_market_runtime_port", fake_rt)
    had_g, prev_g = _swap(container, "broker_gateway_port", fake_gw)
    try:
        # Case 1: explicit list skips broker discovery (440->470)
        res1 = await mtt_mod.handle_scan_watchlist_setups(
            {"symbols": ["EURUSD"], "universe_mode": "mt5_liquid"},
            session=SimpleNamespace(),
        )
        assert res1["status"] == "success" and seen_universes[0] == ["EURUSD"]

        # Case 2: empty discovery -> exception caught (466-467) -> default fallback universe (469)
        res2 = await mtt_mod.handle_scan_watchlist_setups(
            {"universe_mode": "mt5_liquid"},
            session=SimpleNamespace(),
        )
        assert res2["status"] == "success" and "EURUSD" in seen_universes[1]
    finally:
        _restore(container, "tool_market_store", had_s, prev_s)
        _restore(container, "tool_market_runtime_port", had_r, prev_r)
        _restore(container, "broker_gateway_port", had_g, prev_g)
