# ==============================================================================
# File: logging_observability/dashboard/routes/common.py
# Description: Shared State, Models, and Dependencies for Dashboard Routes
# ==============================================================================

from collections.abc import Iterator, MutableMapping
import logging
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import Depends
from pydantic import BaseModel, Field
from starlette.requests import HTTPConnection

from monika.core.container import ServiceContainer, get_container as get_global_container

from monika.core.serialization import safe_json_loads
from monika.core.streaming.live_event_hub import (
    StreamSequenceManager as StreamSequenceManager,
    _active_websockets as _active_websockets,
    _client_queues as _client_queues,
    broadcast_live_event,
    get_buffered_events_since as get_buffered_events_since,
    get_current_stream_seq as get_current_stream_seq,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Routes")

_start_time = time.time()
_DASHBOARD_KEYS_SLOT = "__dashboard_container_keys__"


def resolve_dashboard_container(app_obj: Any = None) -> ServiceContainer:
    """Resolve app.state.container from the dashboard FastAPI app, falling back to global ServiceContainer."""
    target_app = app_obj
    if target_app is None:
        api_mod = sys.modules.get("monika.interfaces.dashboard.api")
        target_app = getattr(api_mod, "app", None) if api_mod is not None else None
    state = getattr(target_app, "state", None) if target_app is not None else None
    container = getattr(state, "container", None) if state is not None else None
    if isinstance(container, ServiceContainer):
        return container
    resolved = get_global_container()
    if state is not None:
        state.container = resolved
    return resolved


def get_container(conn: HTTPConnection) -> ServiceContainer:
    """FastAPI Depends() resolver providing app.state.container for HTTP and WebSocket routes."""
    return resolve_dashboard_container(getattr(conn, "app", None))


_CONTAINER_DEP: Any = Depends(get_container)


class _ContainerDashboardProxy(MutableMapping[str, Any]):
    """MutableMapping view over app.state.container (eliminates module-global state dict)."""

    def _keys(self, container: ServiceContainer) -> set[str]:
        keys = container.get(_DASHBOARD_KEYS_SLOT)
        if not isinstance(keys, set):
            keys = set()
            container.register(_DASHBOARD_KEYS_SLOT, keys)
        return keys

    def __getitem__(self, key: str) -> Any:
        c = resolve_dashboard_container()
        if key not in self._keys(c):
            raise KeyError(key)
        return c.get(key)

    def __setitem__(self, key: str, value: Any) -> None:
        c = resolve_dashboard_container()
        self._keys(c).add(key)
        c.register(key, value)

    def __delitem__(self, key: str) -> None:
        c = resolve_dashboard_container()
        keys = self._keys(c)
        if key not in keys:
            raise KeyError(key)
        keys.discard(key)
        with c._lock:
            c._services.pop(key, None)
            c._factories.pop(key, None)

    def __iter__(self) -> Iterator[str]:
        c = resolve_dashboard_container()
        return iter(list(self._keys(c)))

    def __len__(self) -> int:
        c = resolve_dashboard_container()
        return len(self._keys(c))

    def clear(self) -> None:
        c = resolve_dashboard_container()
        keys = list(self._keys(c))
        with c._lock:
            for k in keys:
                c._services.pop(k, None)
                c._factories.pop(k, None)
            c._services.pop(_DASHBOARD_KEYS_SLOT, None)
            c._factories.pop(_DASHBOARD_KEYS_SLOT, None)


_dependencies: MutableMapping[str, Any] = _ContainerDashboardProxy()


def attach_dashboard_event_listeners(event_bus: Any) -> None:
    """Wire EventBus events to dashboard WebSocket live broadcast."""
    if event_bus is None or getattr(event_bus, "_dashboard_attached", False):
        return
    try:
        from monika.core.contracts.plugin import (
            CircuitBreakerEvent,
            OrderStateChangedEvent,
            RiskBreachEvent,
            TickPriceEvent,
        )

        async def _on_live_tick(evt: TickPriceEvent):
            await broadcast_live_event(
                "tick",
                {
                    "symbol": evt.symbol,
                    "bid": evt.bid,
                    "ask": evt.ask,
                    "spread": evt.spread,
                    "timestamp": evt.timestamp.isoformat()
                    if hasattr(evt.timestamp, "isoformat")
                    else str(evt.timestamp),
                },
            )

        async def _on_live_order(evt: OrderStateChangedEvent):
            await broadcast_live_event(
                "order_state_change",
                {
                    "order_id": evt.order_id,
                    "symbol": evt.symbol,
                    "old_state": evt.old_state,
                    "new_state": evt.new_state,
                    "details": evt.details,
                    "timestamp": evt.timestamp.isoformat()
                    if hasattr(evt.timestamp, "isoformat")
                    else str(evt.timestamp),
                },
            )

        async def _on_circuit_breaker(evt: CircuitBreakerEvent):
            await broadcast_live_event(
                "circuit_breaker",
                {
                    "component": evt.component,
                    "reason": evt.reason,
                    "is_active": evt.is_active,
                    "cooldown_seconds": evt.cooldown_seconds,
                    "timestamp": evt.timestamp.isoformat()
                    if hasattr(evt.timestamp, "isoformat")
                    else str(evt.timestamp),
                },
            )

        async def _on_risk_breach(evt: RiskBreachEvent):
            await broadcast_live_event(
                "risk_breach",
                {
                    "breach_type": evt.breach_type,
                    "symbol": evt.symbol,
                    "severity": evt.severity,
                    "details": evt.details,
                    "timestamp": evt.timestamp.isoformat()
                    if hasattr(evt.timestamp, "isoformat")
                    else str(evt.timestamp),
                },
            )

        event_bus.subscribe(TickPriceEvent, _on_live_tick, priority=1)
        event_bus.subscribe(OrderStateChangedEvent, _on_live_order, priority=1)
        event_bus.subscribe(CircuitBreakerEvent, _on_circuit_breaker, priority=1)
        event_bus.subscribe(RiskBreachEvent, _on_risk_breach, priority=1)
        setattr(event_bus, "_dashboard_attached", True)
        logger.info("[Dashboard] EventBus live feed forwarders successfully registered.")
    except Exception as e:
        logger.debug(f"[Dashboard] EventBus attachment note: {e}")


def set_dashboard_dependencies(container: Optional[ServiceContainer] = None, **kwargs: Any) -> None:
    """Register runtime agent dependencies onto app.state.container for interactive dashboard endpoints."""
    target = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    tracked = target.get(_DASHBOARD_KEYS_SLOT)
    if not isinstance(tracked, set):
        tracked = set()
        target.register(_DASHBOARD_KEYS_SLOT, tracked)
    for key, val in kwargs.items():
        tracked.add(key)
        target.register(key, val)
    eb = kwargs.get("event_bus")
    if eb is None and "agent" in kwargs:
        eb = getattr(kwargs["agent"], "event_bus", None)
    if eb is not None:
        attach_dashboard_event_listeners(eb)


def get_dashboard_dependency(name: str, *, container: Optional[ServiceContainer] = None) -> Optional[Any]:
    """Retrieve runtime agent dependency from app.state.container."""
    target = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return target.get(name)


def resolve_container_dependency(
    container: ServiceContainer,
    name: str,
    module_getter: Optional[Callable[[str], Any]] = None,
) -> Optional[Any]:
    """Resolve dependency via injected ServiceContainer (honoring explicit test patches on module_getter)."""
    if module_getter is not None and module_getter is not get_dashboard_dependency:
        return module_getter(name)
    return container.get(name)


def resolve_settings_and_agent(
    container: ServiceContainer,
    module_getter: Optional[Callable[[str], Any]] = None,
) -> tuple[Optional[dict[str, Any]], Any]:
    """Resolve `(settings, agent)` from container, checking `'agent'` then legacy `'trading_agent'`."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    getter = get_dashboard_dependency if module_getter is None else module_getter
    raw_settings = resolve_container_dependency(eff_container, "settings", getter)
    settings_dict = raw_settings if isinstance(raw_settings, dict) else None
    agent = resolve_container_dependency(eff_container, "agent", getter)
    if agent is None:
        agent = resolve_container_dependency(eff_container, "trading_agent", getter)
    return settings_dict, agent


def resolve_optional_container_port(
    container: ServiceContainer,
    name: str,
) -> Optional[Any]:
    """Resolve an optional injected port override from `app.state.container` when explicitly bound."""
    return container.get(name) if isinstance(container, ServiceContainer) else None


def _safe_json(raw: Optional[str], default: Any = None) -> Any:
    """Parse JSON text safely without returning None for typed container defaults."""
    return safe_json_loads(raw, default, fallback_raw_on_error=(default is None))


from monika.application.analysis.event_broadcaster import register_event_listener

register_event_listener(broadcast_live_event)


class TriggerCycleRequest(BaseModel):
    forced: bool = Field(default=True, description="Force execution even if scheduled time hasn't arrived")
    reason: str = Field(default="Manual trigger from Dashboard", description="Reason for triggering cycle")
    symbol: Optional[str] = Field(default=None, description="Optional target symbol for ad-hoc analysis")
    context: Optional[str] = Field(default=None, description="Ad-hoc context or specific hypothesis to analyze")


class OverrideRiskRequest(BaseModel):
    risk_percent_per_trade: Optional[float] = Field(
        default=None, ge=0.1, le=5.0, description="Risk percent per trade (e.g. 0.1 - 5.0)"
    )
    max_daily_drawdown_percent: Optional[float] = Field(
        default=None, ge=0.5, le=20.0, description="Max daily drawdown limit in % (e.g. 0.5 - 20.0)"
    )
    max_weekly_drawdown_percent: Optional[float] = Field(default=None, description="Max weekly drawdown limit in %")
    max_concurrent_positions: Optional[int] = Field(default=None, description="Max open concurrent positions")
    max_portfolio_heat_pct: Optional[float] = Field(
        default=None, ge=0.5, le=25.0, description="Max portfolio heat ceiling in % (0.5 - 25.0)"
    )
    max_lot_per_symbol: Optional[float] = Field(default=None, description="Max lot size per symbol")
    max_risk_amount_usd: Optional[float] = Field(
        None, ge=0.0, le=50000.0, description="USD risk cap per trade (0 or clear_max_risk_usd_cap=true removes cap)"
    )
    clear_max_risk_usd_cap: bool = Field(
        default=False, description="Remove fixed USD risk cap (max_risk_amount_usd=None) for pure % compounding"
    )
    auto_execute: Optional[bool] = None
    system_paused: Optional[bool] = None
    duration_seconds: Optional[int] = Field(default=None, description="TTL duration in seconds before override reverts")
    expires_at: Optional[str] = Field(default=None, description="ISO timestamp when override expires")
    reason: Optional[str] = Field(None, description="Audit reason for risk override")


class ClosePositionRequest(BaseModel):
    ticket: Optional[int] = Field(default=None, description="MT5 deal/order ticket number")
    position_id: Optional[int] = Field(default=None, description="Database Position record ID")
    paper_trade_id: Optional[int] = Field(default=None, description="PaperTradeRecord ID")
    symbol: Optional[str] = Field(default=None, description="Currency symbol")
    volume: Optional[float] = Field(default=None, gt=0.0, description="Partial volume/lots to close")
    percentage: Optional[float] = Field(
        default=None, ge=1.0, le=100.0, description="Percentage of position to close (1-100)"
    )
    reason: str = Field(default="Manual close from Dashboard", description="Closure reason")


class SteerRequest(BaseModel):
    message: str = Field(..., min_length=1, description="Steering instruction or tactical directive for analysis cycle")
    mode: Optional[str] = Field(default="steer", description="Delivery mode ('steer' or 'follow_up')")
    symbols: Optional[List[str]] = Field(default=None, description="Optional target symbols affected")


class ModifyPositionRequest(BaseModel):
    sl: Optional[float] = Field(default=None, description="New stop loss price")
    tp: Optional[float] = Field(default=None, description="New take profit price")
    comment: Optional[str] = Field(default="Mod:dashboard", description="Audit note or comment")


class TrailingOverrideRequest(BaseModel):
    atr_multiplier: Optional[float] = Field(default=None, gt=0.0, description="Trailing stop ATR multiplier (e.g. 1.5)")
    trail_atr_multiple: Optional[float] = Field(default=None, gt=0.0, description="Alias for atr_multiplier")
    breakeven_atr_multiple: Optional[float] = Field(default=None, gt=0.0, description="ATR multiple to trigger BE")
    trailing_pips: Optional[float] = Field(default=None, gt=0.0, description="Fixed trailing distance in pips")
    breakeven_pips: Optional[float] = Field(default=None, gt=0.0, description="Fixed profit in pips to trigger BE")
    enabled: bool = Field(default=True, description="Enable or disable trailing stop")
    reset_to_default: bool = Field(default=False, description="Reset trailing stop to system defaults")


class BulkBreakevenRequest(BaseModel):
    only_profit: bool = Field(default=True, description="Only move positions currently in profit to breakeven")
    symbol: Optional[str] = Field(default=None, description="Optional symbol filter, e.g. EURUSD")


class BatchCloseRequest(BaseModel):
    filter_type: str = Field(default="all", description="'all', 'profit_only', or 'loss_only'")
    symbol: Optional[str] = Field(default=None, description="Optional symbol filter")
    tickets: List[int] = Field(default_factory=list, description="Specific MT5 position tickets to close")
    reason: str = Field(default="Batch close from Dashboard")


class ManualOrderPreviewRequest(BaseModel):
    symbol: str = Field(..., min_length=1, description="Trading instrument symbol")
    direction: str = Field(default="buy", description="'buy' or 'sell'")
    order_type: str = Field(
        default="market", description="'market', 'buy_limit', 'sell_limit', 'buy_stop', or 'sell_stop'"
    )
    entry_price: Optional[float] = Field(default=None, description="Entry price (or current market price)")
    price: Optional[float] = Field(default=None, description="Alias for entry_price")
    sl: Optional[float] = Field(default=None, description="Stop loss price")
    tp: Optional[float] = Field(default=None, description="Take profit price")
    expiration_utc: Optional[str] = Field(default=None, description="Optional ISO-8601 UTC GTD expiration timestamp")
    risk_percent: Optional[float] = Field(default=None, ge=0.1, le=5.0, description="Risk percentage override")
    fixed_lots: Optional[float] = Field(default=None, gt=0.0, description="Fixed lots override")
    volume: Optional[float] = Field(default=None, gt=0.0, description="Alias for fixed_lots")


class ManualOrderSubmitRequest(BaseModel):
    symbol: str = Field(..., min_length=1)
    direction: str = Field(default="buy", description="'buy' or 'sell'")
    order_type: str = Field(
        default="buy", description="'buy', 'sell', 'market', 'buy_limit', 'sell_limit', 'buy_stop', 'sell_stop'"
    )
    lots: Optional[float] = Field(default=None, gt=0.0, description="Order volume in lots")
    volume: Optional[float] = Field(default=None, gt=0.0, description="Order volume alias")
    price: Optional[float] = Field(default=None, description="Order execution/limit/stop price")
    sl: Optional[float] = Field(default=None, description="Stop loss price")
    tp: Optional[float] = Field(default=None, description="Take profit price")
    expiration_utc: Optional[str] = Field(default=None, description="Optional ISO-8601 UTC GTD expiration timestamp")
    comment: str = Field(default="Manual:Dashboard", description="Order comment")
    is_paper: Optional[bool] = Field(default=None, description="Explicit paper trading toggle")
    preview_token: Optional[str] = Field(default=None, description="HMAC preview confirmation token")
    token_expires_at: Optional[float] = Field(default=None, description="Preview token expiration epoch seconds")


class ChartDrawingCreateRequest(BaseModel):
    timeframe: str = Field(default="H1", min_length=2, max_length=8)
    drawing_type: str = Field(..., min_length=1, max_length=32)
    points: List[Dict[str, Any]] = Field(..., min_length=1)
    style: Optional[Dict[str, Any]] = None
    label: Optional[str] = Field(default=None, max_length=200)


class ChartDrawingUpdateRequest(BaseModel):
    points: Optional[List[Dict[str, Any]]] = None
    style: Optional[Dict[str, Any]] = None
    label: Optional[str] = Field(default=None, max_length=200)
    timeframe: Optional[str] = Field(default=None, max_length=8)


class PendingOrderModifyRequest(BaseModel):
    trigger_price: Optional[float] = Field(default=None, gt=0.0)
    sl: Optional[float] = Field(default=None, gt=0.0)
    tp: Optional[float] = Field(default=None, gt=0.0)
    expiration_utc: Optional[str] = None
    clear_expiration: bool = False


class DeprecateSkillRequest(BaseModel):
    reason: Optional[str] = Field(default="Operator manual deprecation", description="Reason for deprecating skill")


class CrystallizeSkillRequest(BaseModel):
    symbol: Optional[str] = Field(default=None, description="Optional symbol filter, e.g. EURUSD")


class HarnessCycleRequest(BaseModel):
    domain: Optional[str] = Field(default="METALS__VOLATILITY_EXPANSION", description="Market domain or regime")
    k_candidates: int = Field(default=2, ge=1, le=5, description="Number of candidate proposals")


TriggerCycleRequest.model_rebuild()
OverrideRiskRequest.model_rebuild()
ClosePositionRequest.model_rebuild()
SteerRequest.model_rebuild()
ModifyPositionRequest.model_rebuild()
TrailingOverrideRequest.model_rebuild()
BulkBreakevenRequest.model_rebuild()
BatchCloseRequest.model_rebuild()
ManualOrderPreviewRequest.model_rebuild()
ManualOrderSubmitRequest.model_rebuild()
ChartDrawingCreateRequest.model_rebuild()
ChartDrawingUpdateRequest.model_rebuild()
PendingOrderModifyRequest.model_rebuild()
DeprecateSkillRequest.model_rebuild()
CrystallizeSkillRequest.model_rebuild()
HarnessCycleRequest.model_rebuild()


def _get_settings_path() -> str:
    """Resolve absolute path to settings.yaml with active profile support."""
    env_settings = os.getenv("SETTINGS_PATH")
    if env_settings and os.path.exists(env_settings):
        return os.path.abspath(env_settings)

    from monika.core.paths import _is_isolated_runtime

    if _is_isolated_runtime():
        from monika.core.config.settings import resolve_config_path

        return resolve_config_path()

    # Check for active profile marker first
    if os.path.exists("profiles/active_profile"):
        try:
            with open("profiles/active_profile", "r", encoding="utf-8") as pf:
                p_name = pf.read().strip()
                if p_name and p_name != "default":
                    cand_cfg = f"profiles/{p_name}/settings.yaml"
                    if os.path.exists(cand_cfg):
                        return os.path.abspath(cand_cfg)
        except Exception as exc:
            logger.debug("Active profile settings resolution skipped: %s", exc)

    candidates = [
        env_settings,
        "config/settings.yaml",
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
            "config",
            "settings.yaml",
        ),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return os.path.abspath(c)
    return os.path.abspath("config/settings.yaml")
