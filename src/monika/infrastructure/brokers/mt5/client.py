"""
Composite MT5Client coordinating connection, market data, and execution mixins.
Canonical entry point for all MT5 broker operations and symbols.
"""

import sys
import types
from typing import Any, Optional

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

from .base import MT5ClientBase
from .connection import MT5ConnectionComponent
from .constants import (
    MT5PreemptedError,
    MT5ProfileMismatchError,
    MT5QueueExpiredError,
    PRIORITY_BACKGROUND,
    PRIORITY_CRITICAL,
    PRIORITY_NORMAL,
    PRIORITY_STANDARD,
    TIMEFRAME_MAP,
    _BROKER_SYMBOL_CACHE,
    _build_timeframe_map,
    _resolve_broker_symbol,
    logger,
)
from .execution import MT5ExecutionComponent
from .market_data import MT5MarketDataComponent
from .order_ops import (
    _cancel_order,
    _close_position,
    _get_deal_history,
    _get_open_positions,
    _get_order_history,
    _get_orders,
    _modify_position,
    _place_order,
)
from .primitives import (
    MT5_RETCODE_DESCRIPTIONS,
    _calculate_dom_vwap,
    _capture_chart_screenshot,
    _connect,
    _copy_rates_from_pos,
    _copy_rates_range,
    _copy_ticks_range,
    _disconnect,
    _get_account_info,
    _get_all_tradable_symbols,
    _get_last_tick,
    _get_symbol_info,
    _is_connected,
    _market_book_add,
    _market_book_get,
    _market_book_release,
    format_mt5_error,
)
import monika.infrastructure.brokers.mt5.connection as _conn_mod
import monika.infrastructure.brokers.mt5.constants as _const_mod
import monika.infrastructure.brokers.mt5.execution as _exec_mod
import monika.infrastructure.brokers.mt5.market_data as _md_mod
import monika.infrastructure.brokers.mt5.order_ops as _order_ops_mod
import monika.infrastructure.brokers.mt5.primitives as _prim_mod


class MT5Client(
    MT5ConnectionComponent, MT5MarketDataComponent, MT5ExecutionComponent, metaclass=ContainerSingletonMeta
):
    """Pembungkus async untuk library MetaTrader5 Python dengan dukungan Redundant Secondary Failover Gateway."""

    _singleton_key = "singleton:mt5_client"

    @classmethod
    def get_instance(cls, settings: Optional[dict[str, Any]] = None) -> "MT5Client":
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls(settings=settings or {}),
        )

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_mt5_client(settings: Optional[dict[str, Any]] = None) -> MT5Client:
    """Singleton getter untuk instance MT5Client."""
    return MT5Client.get_instance(settings=settings)


_SUBMODULES = (
    _const_mod,
    _prim_mod,
    _order_ops_mod,
    _conn_mod,
    _md_mod,
    _exec_mod,
)


class _MT5ClientModule(types.ModuleType):
    """Canonical MT5 client module synchronizing dynamic patches to submodules."""

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for mod in _SUBMODULES:
            if hasattr(mod, name):
                setattr(mod, name, value)


_current_mod = sys.modules[__name__]
_facade_mod = _MT5ClientModule(__name__, __doc__)
_facade_mod.__dict__.update(_current_mod.__dict__)
sys.modules[__name__] = _facade_mod

__all__ = [
    "MT5Client",
    "get_mt5_client",
    "MT5ClientBase",
    "MT5MixinBase",
    "MT5ConnectionComponent",
    "MT5ConnectionMixin",
    "MT5MarketDataComponent",
    "MT5MarketDataMixin",
    "MT5ExecutionComponent",
    "MT5ExecutionMixin",
    "MT5ProfileMismatchError",
    "MT5PreemptedError",
    "MT5QueueExpiredError",
    "PRIORITY_CRITICAL",
    "PRIORITY_STANDARD",
    "PRIORITY_NORMAL",
    "PRIORITY_BACKGROUND",
    "TIMEFRAME_MAP",
    "_BROKER_SYMBOL_CACHE",
    "_resolve_broker_symbol",
    "_build_timeframe_map",
    "logger",
    "format_mt5_error",
    "MT5_RETCODE_DESCRIPTIONS",
    "_market_book_add",
    "_market_book_get",
    "_market_book_release",
    "_connect",
    "_disconnect",
    "_is_connected",
    "_get_account_info",
    "_get_all_tradable_symbols",
    "_get_symbol_info",
    "_copy_rates_from_pos",
    "_copy_rates_range",
    "_get_last_tick",
    "_copy_ticks_range",
    "_calculate_dom_vwap",
    "_capture_chart_screenshot",
    "_place_order",
    "_modify_position",
    "_close_position",
    "_get_open_positions",
    "_get_orders",
    "_cancel_order",
    "_get_deal_history",
    "_get_order_history",
]

MT5ConnectionMixin = MT5ConnectionComponent
MT5ExecutionMixin = MT5ExecutionComponent
MT5MarketDataMixin = MT5MarketDataComponent
MT5MixinBase = MT5ClientBase
