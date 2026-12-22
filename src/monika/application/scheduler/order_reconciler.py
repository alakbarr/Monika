# ==============================================================================
# File: scheduler/order_reconciler.py
# ==============================================================================

"""
Active Order & Position Reconciliation Worker.
Performs periodic reconciliation between MT5 / BrokerAdapter state
and local database records (orders and positions tables).

Responsibilities:
1. Fetch real-time active orders and positions from broker/MT5.
2. Reconcile DB orders:
   - If pending order is filled in terminal, transition local DB order state to FILLED,
     spawn position record, and publish OrderStateChangedEvent to EventBus.
   - If pending order is partially filled in terminal, transition local DB order state
     to PARTIALLY_FILLED, update filled_volume, and publish OrderStateChangedEvent.
   - If pending order is cancelled/expired externally in terminal, transition local DB
     order state to CANCELLED/EXPIRED and publish OrderStateChangedEvent.
3. Reconcile DB positions:
   - If position is closed externally in terminal, update local DB record to 'closed',
     record exit price and realized PnL, register TradeOutcome, and update risk gate.
   - If position SL/TP or volume is modified externally, sync changes to DB position.
   - If untracked position exists in terminal, adopt it into DB positions.
4. Background loop orchestration:
   - Configurable interval (15-30s, default 15s).
   - Clean startup, graceful shutdown via shutdown_event, and full exception isolation.
"""

import asyncio
from datetime import datetime, timezone
from enum import Enum
import logging
from typing import Any, AsyncContextManager, Dict, List, Optional, Set, Tuple

from monika.application.scheduler._order_reconciler_helpers import (
    detect_foreign_node_tag,
    handle_foreign_node_detected,
    reconcile_missing_terminal_order,
    reconcile_once as _reconcile_once_helper,
    reconcile_positions as _reconcile_positions_helper,
)
import monika.core.primitives.clock as clock
from monika.core.primitives.event_bus import CircuitBreakerEvent, OrderStateChangedEvent, get_event_bus
from monika.core.security.device_tokens import get_or_create_node_identity
from monika.domain.entities.order_status import OrderStatus
from monika.domain.entities.payload_contracts import (
    OrderReconcileStats,
    PositionReconcileStats,
    ReconcilePassStats,
)
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

logger = logging.getLogger("TradingAgent.OrderReconciler")
_EXPORTED_SEAMS = (datetime, timezone, Set, Tuple, BrokerGatewayPort, CircuitBreakerEvent)


def _trade_store() -> SchedulerTradeStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_trade_store", SchedulerTradeStorePort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerTradeStorePort."""
    return _trade_store().open_tx(read_only=read_only)


def transactional_advisory_lock(session: Any, key: str) -> AsyncContextManager[bool]:
    """Acquire a transactional advisory lock via SchedulerTradeStorePort."""
    return _trade_store().advisory_lock_on_tx(session, key)


class ReconciliationDeltaType(str, Enum):
    """Formal delta classification for institutional audit & safety gating."""

    MATCHED = "MATCHED"
    UNKNOWN_FILL = "UNKNOWN_FILL"
    ORPHAN_ORDER = "ORPHAN_ORDER"
    MID_ORDER_AMBIGUOUS = "MID_ORDER_AMBIGUOUS"
    FOREIGN_NODE_DETECTED = "FOREIGN_NODE_DETECTED"


class OrderReconciler:
    """
    Active Order and Position Reconciliation Worker.
    Synchronizes in-flight order state machines and open positions with broker terminal state.
    """

    def __init__(
        self,
        settings: Optional[dict] = None,
        mt5_client: Optional[Any] = None,
        execution_service: Optional[Any] = None,
        broker_adapter: Optional[Any] = None,
        interval_seconds: float = 10.0,
        recovery_event: Optional[asyncio.Event] = None,
        shutdown_event: Optional[asyncio.Event] = None,
        dry_run: Optional[bool] = None,
    ):
        self.settings = settings or {}
        self.mt5_client = mt5_client
        self.execution_service = execution_service
        self.broker_adapter = broker_adapter
        self._recovery_event = recovery_event
        if self.broker_adapter is None and execution_service is not None:
            self.broker_adapter = getattr(execution_service, "broker_adapter", None)
        if self.mt5_client is None and execution_service is not None:
            self.mt5_client = getattr(execution_service, "mt5", None)

        raw_exec = self.settings.get("execution") if isinstance(self.settings, dict) else None
        exec_cfg = raw_exec if isinstance(raw_exec, dict) else {}
        raw_reconcile = exec_cfg.get("reconciliation")
        reconcile_cfg = raw_reconcile if isinstance(raw_reconcile, dict) else {}
        cfg_interval = reconcile_cfg.get("interval_seconds")
        if cfg_interval is None:
            cfg_interval = exec_cfg.get("reconciliation_interval_seconds")
        self.interval_seconds = max(5.0, float(cfg_interval if cfg_interval is not None else interval_seconds))
        self.submitted_grace_seconds = float(reconcile_cfg.get("submitted_grace_seconds", 45.0))
        self._running = True
        self._stop_event = shutdown_event or asyncio.Event()
        self._running_task: Optional[asyncio.Task] = None
        self._reconcile_lock = asyncio.Lock()
        raw_tag = str(self.settings.get("node_tag") or "").strip().lower()
        self.node_tag = raw_tag if len(raw_tag) == 4 else get_or_create_node_identity().node_tag
        from monika.core.config.settings import resolve_mt5_magic

        raw_magic = resolve_mt5_magic(self.settings)
        self.expected_magic = int(raw_magic if raw_magic is not None else 20250101)
        self._foreign_node_halted: bool = False
        self._foreign_node_reason: Optional[str] = None
        if dry_run is not None:
            self.dry_run = bool(dry_run)
        elif (
            isinstance(self.settings.get("trading"), dict)
            and "dry_run" in self.settings["trading"]
            and "paper_trading" not in self.settings
            and "paper_trading" not in self.settings["trading"]
        ):
            self.dry_run = bool(self.settings["trading"]["dry_run"])
        else:
            raw_tr = self.settings.get("trading") if isinstance(self.settings, dict) else None
            tr_map = raw_tr if isinstance(raw_tr, dict) else {}
            self.dry_run = resolve_paper_trading_enabled(self.settings, dry_run=bool(tr_map.get("dry_run", False)))

    @property
    def is_running(self) -> bool:
        """Indicates if reconciler worker is actively running."""
        return self._running and not self._stop_event.is_set()

    async def _is_provider_connected(self, provider: Any) -> bool:
        """Return False when provider reports disconnected; True when connected or status unavailable."""
        is_conn_fn: Any = getattr(provider, "is_connected", None)
        if callable(is_conn_fn):
            import inspect

            conn_res: Any = is_conn_fn()
            if inspect.isawaitable(conn_res):
                return bool(await conn_res)
        return True

    async def get_terminal_orders(self) -> Optional[List[dict]]:
        """Fetch active pending orders from broker adapter or MT5 client. Returns None if connection fails."""
        try:
            if self.broker_adapter and hasattr(self.broker_adapter, "get_orders"):
                orders = await self.broker_adapter.get_orders()
                if not orders and not await self._is_provider_connected(self.broker_adapter):
                    logger.warning(
                        "[OrderReconciler] Broker adapter disconnected while fetching orders; failing closed."
                    )
                    return None
                return orders
            if self.mt5_client and hasattr(self.mt5_client, "get_orders"):
                orders = await self.mt5_client.get_orders()
                if not orders and not await self._is_provider_connected(self.mt5_client):
                    logger.warning("[OrderReconciler] MT5 client disconnected while fetching orders; failing closed.")
                    return None
                return orders
        except Exception as e:
            logger.error(f"[OrderReconciler] Failed to fetch terminal orders: {e}")
            return None
        return []

    async def get_terminal_positions(self) -> Optional[List[dict]]:
        """Fetch open positions from broker adapter or MT5 client. Returns None if connection fails."""
        try:
            if self.broker_adapter and hasattr(self.broker_adapter, "get_positions"):
                positions = await self.broker_adapter.get_positions()
                if not positions and not await self._is_provider_connected(self.broker_adapter):
                    logger.warning(
                        "[OrderReconciler] Broker adapter disconnected while fetching positions; failing closed."
                    )
                    return None
                return positions
            if self.mt5_client and hasattr(self.mt5_client, "get_open_positions"):
                positions = await self.mt5_client.get_open_positions()
                if not positions and not await self._is_provider_connected(self.mt5_client):
                    logger.warning(
                        "[OrderReconciler] MT5 client disconnected while fetching positions; failing closed."
                    )
                    return None
                return positions
        except Exception as e:
            logger.error(f"[OrderReconciler] Failed to fetch terminal positions: {e}")
            return None
        return []

    async def _publish_order_event(
        self,
        order: Any,
        old_state: str,
        new_state: str,
        details: Optional[dict] = None,
    ) -> None:
        """Publish strongly typed OrderStateChangedEvent to EventBus."""
        try:
            bus = get_event_bus()
            ev_details = details or {}
            await bus.publish(
                OrderStateChangedEvent(
                    order_id=order.id,
                    symbol=order.symbol,
                    old_state=old_state,
                    new_state=new_state,
                    details=ev_details,
                )
            )
        except Exception as eb_err:
            logger.debug(f"[OrderReconciler] EventBus publish error: {eb_err}")

    async def reconcile_orders(
        self,
        session: Any,
        terminal_orders: List[dict],
        terminal_positions: List[dict],
    ) -> OrderReconcileStats:
        """
        Reconcile in-flight orders in local DB against terminal state.
        Transitions pending orders to ACCEPTED, PARTIALLY_FILLED, FILLED, or CANCELLED.
        """
        stats: OrderReconcileStats = {
            "orders_checked": 0,
            "orders_accepted": 0,
            "orders_filled": 0,
            "orders_partially_filled": 0,
            "orders_cancelled": 0,
            "foreign_node_detected": 0,
            "delta_classification": {k.value: 0 for k in ReconciliationDeltaType},
        }

        term_orders_by_ticket: Dict[int, dict] = {}
        term_orders_by_cid: Dict[str, dict] = {}
        for o in terminal_orders:
            t = o.get("ticket")
            if t is not None:
                try:
                    term_orders_by_ticket[int(t)] = o
                except (ValueError, TypeError) as exc:
                    logger.debug("OrderReconciler skipping non-integer order ticket %r: %s", t, exc)
            cid = o.get("client_order_id")
            if cid:
                term_orders_by_cid[str(cid)] = o

        term_positions_by_ticket: Dict[int, dict] = {}
        term_positions_by_identifier: Dict[int, dict] = {}
        term_positions_by_comment: Dict[str, dict] = {}
        for p in terminal_positions:
            t = p.get("ticket")
            if t is not None:
                try:
                    term_positions_by_ticket[int(t)] = p
                except (ValueError, TypeError) as exc:
                    logger.debug("OrderReconciler skipping non-integer position ticket %r: %s", t, exc)
            ident = p.get("identifier")
            if ident is not None:
                try:
                    term_positions_by_identifier[int(ident)] = p
                except (ValueError, TypeError) as exc:
                    logger.debug("OrderReconciler skipping non-integer position identifier %r: %s", ident, exc)
            comm = p.get("comment")
            if comm:
                term_positions_by_comment[str(comm)] = p

        store = _trade_store()
        db_orders: list[Any] = await store.list_inflight_live_orders(tx=session)
        known_db_tickets = {int(o.mt5_ticket) for o in db_orders if o.mt5_ticket is not None}
        known_db_cids = {str(o.client_order_id) for o in db_orders if o.client_order_id}
        for t_ord in terminal_orders:
            t_ord_ticket = t_ord.get("ticket")
            t_ord_cid = t_ord.get("client_order_id")
            try:
                t_ord_int: Optional[int] = int(t_ord_ticket) if t_ord_ticket is not None else None
            except ValueError, TypeError:
                t_ord_int = None
            if (t_ord_int is not None and t_ord_int in known_db_tickets) or (
                t_ord_cid is not None and str(t_ord_cid) in known_db_cids
            ):
                continue
            foreign_tag = detect_foreign_node_tag(self, t_ord)
            if foreign_tag is not None:
                await handle_foreign_node_detected(
                    self,
                    session,
                    store,
                    ticket=t_ord_int if t_ord_int is not None else 0,
                    symbol=str(t_ord.get("symbol") or ""),
                    foreign_tag=foreign_tag,
                    item_kind="pending_order",
                    stats=stats,
                )

        for order in db_orders:
            stats["orders_checked"] += 1
            t_ticket = int(order.mt5_ticket) if order.mt5_ticket is not None else None
            t_cid = str(order.client_order_id) if order.client_order_id else None

            matched_term_order = (
                term_orders_by_ticket.get(t_ticket)
                if t_ticket is not None
                else (term_orders_by_cid.get(t_cid) if t_cid is not None else None)
            )

            matched_term_pos = None
            if t_ticket is not None:
                matched_term_pos = term_positions_by_ticket.get(t_ticket) or term_positions_by_identifier.get(t_ticket)
            if matched_term_pos is None and t_cid:
                for c_str, p in term_positions_by_comment.items():
                    if t_cid in c_str:
                        matched_term_pos = p
                        break

            # Case 1: Order is currently still active in terminal orders
            if matched_term_order is not None:
                if order.status == OrderStatus.SUBMITTED:
                    old_st = order.status.value
                    term_ticket = matched_term_order.get("ticket")
                    term_price = matched_term_order.get("price_open")
                    evt = order.transition_to(
                        OrderStatus.ACCEPTED,
                        reason="Broker placement confirmed active in terminal",
                        ticket=term_ticket,
                        executed_price=term_price,
                        allow_same_state=True,
                    )
                    session.add(evt)
                    stats["orders_accepted"] += 1
                    await self._publish_order_event(
                        order,
                        old_st,
                        OrderStatus.ACCEPTED.value,
                        {"ticket": order.mt5_ticket, "price": term_price, "source": "reconciler"},
                    )

                vol_init = float(matched_term_order.get("volume_initial", order.requested_volume))
                vol_curr = float(matched_term_order.get("volume_current", matched_term_order.get("volume", vol_init)))
                if vol_init > vol_curr:
                    filled_vol = round(vol_init - vol_curr, 4)
                    if 0 < filled_vol < vol_init and (
                        order.status != OrderStatus.PARTIALLY_FILLED or order.filled_volume != filled_vol
                    ):
                        old_st = order.status.value
                        evt = order.transition_to(
                            OrderStatus.PARTIALLY_FILLED,
                            reason=f"Partial fill detected in terminal: {filled_vol}/{vol_init} lots",
                            ticket=matched_term_order.get("ticket"),
                            executed_price=matched_term_order.get("price_open"),
                            filled_volume=filled_vol,
                            allow_same_state=True,
                        )
                        session.add(evt)
                        stats["orders_partially_filled"] += 1
                        await self._publish_order_event(
                            order,
                            old_st,
                            OrderStatus.PARTIALLY_FILLED.value,
                            {"ticket": order.mt5_ticket, "filled_volume": filled_vol, "source": "reconciler"},
                        )
                continue

            # Case 2: Order is no longer in pending orders, BUT exists in terminal positions (FILLED)
            if matched_term_pos is not None:
                old_st = order.status.value
                fill_price = float(
                    matched_term_pos.get("price_open") or matched_term_pos.get("open_price") or order.requested_price
                )
                fill_vol = float(matched_term_pos.get("volume") or order.requested_volume)
                pos_ticket = matched_term_pos.get("ticket") or t_ticket

                evt = order.transition_to(
                    OrderStatus.FILLED,
                    reason=f"Pending order filled into terminal position #{pos_ticket}",
                    executed_price=fill_price,
                    ticket=pos_ticket,
                    filled_volume=fill_vol,
                    allow_same_state=True,
                )
                session.add(evt)
                stats["orders_filled"] += 1

                lookup_tickets = [int(t) for t in (pos_ticket, t_ticket) if t is not None]
                existing_pos: Any = await store.find_position_by_order_or_tickets(
                    order_id=order.id,
                    tickets=lookup_tickets,
                    tx=session,
                )

                created_pos: Any = None
                if existing_pos is None:
                    ord_is_paper = getattr(order, "is_paper", None)
                    created_pos = await store.create_position_record(
                        order_id=order.id,
                        analysis_id=order.analysis_id,
                        broker_ticket=pos_ticket,
                        symbol=order.symbol,
                        direction=order.direction.lower(),
                        volume=fill_vol,
                        entry_price=fill_price,
                        sl=matched_term_pos.get("sl"),
                        tp=matched_term_pos.get("tp"),
                        opened_at=matched_term_pos.get("time") or clock.now(),
                        status="open",
                        is_paper=bool(ord_is_paper) if ord_is_paper is not None else self.dry_run,
                        source_strategy_id=getattr(order, "source_strategy_id", None),
                        decision_source=getattr(order, "decision_source", None),
                        tx=session,
                        flush=True,
                    )
                    logger.info(
                        f"[OrderReconciler] Spawned Position #{pos_ticket} for filled Order {order.id} "
                        f"({order.symbol} {order.direction} {fill_vol} lots @ {fill_price})"
                    )

                target_pos_id = created_pos.id if created_pos else (existing_pos.id if existing_pos else None)

                if order.analysis_id:
                    try:
                        plan_rec: Any = await store.get_latest_trade_plan_with_legs(
                            analysis_id=int(order.analysis_id),
                            tx=session,
                        )
                        if plan_rec:
                            if plan_rec.status == "PENDING_PROBE":
                                plan_rec.status = "CONFIRMED_SCALE_IN"
                            for leg in plan_rec.legs:
                                if leg.status == "pending":
                                    leg.status = "filled"
                                    leg.position_id = target_pos_id
                                    leg.actual_entry = fill_price
                                    leg.filled_at = clock.now()
                    except Exception as tp_err:
                        logger.debug(f"[OrderReconciler] TradePlan sync note: {tp_err}")

                await self._publish_order_event(
                    order,
                    old_st,
                    OrderStatus.FILLED.value,
                    {"ticket": pos_ticket, "price": fill_price, "volume": fill_vol, "source": "reconciler"},
                )
                continue

            # Case 3: Order not in terminal orders and not in open positions
            await reconcile_missing_terminal_order(self, session, store, order, t_ticket, stats)

        return stats

    async def reconcile_positions(
        self,
        session: Any,
        terminal_positions: List[dict],
        *,
        prefetched_deals: Optional[Dict[int, List[Any]]] = None,
        prefetched_equity: Optional[float] = None,
    ) -> PositionReconcileStats:
        """
        Reconcile open positions in DB against active terminal positions.
        Detects position closures, external SL/TP/volume adjustments, and adopts untracked positions.
        """
        return await _reconcile_positions_helper(
            self,
            session,
            terminal_positions,
            prefetched_deals=prefetched_deals,
            prefetched_equity=prefetched_equity,
        )

    async def reconcile_once(self, session: Optional[Any] = None) -> ReconcilePassStats:
        """
        Execute one full reconciliation cycle across orders and positions.
        """
        return await _reconcile_once_helper(self, session=session)

    async def start(self) -> None:
        """Run the continuous reconciliation background loop."""
        logger.info(f"[OrderReconciler] Background loop started (interval: {self.interval_seconds}s)")

        if self._recovery_event:
            logger.info("[OrderReconciler] Waiting for recovery event before first reconciliation pass...")
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
                logger.info("[OrderReconciler] Recovery complete, starting reconciliation loop.")
            except asyncio.TimeoutError:
                logger.warning("[OrderReconciler] Recovery wait timed out (180s). Proceeding anyway.")

        while not self._stop_event.is_set():
            try:
                stats = await self.reconcile_once()
                if (
                    stats.get("orders_accepted", 0) > 0
                    or stats.get("orders_filled", 0) > 0
                    or stats.get("orders_cancelled", 0) > 0
                    or stats.get("positions_closed", 0) > 0
                    or stats.get("positions_modified", 0) > 0
                    or stats.get("untracked_adopted", 0) > 0
                ):
                    logger.info(f"[OrderReconciler] Reconciliation pass completed: {stats}")
            except Exception as e:
                logger.error(f"[OrderReconciler] Error in reconciliation cycle: {e}", exc_info=True)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                logger.debug("OrderReconciler %ss sleep interval elapsed.", self.interval_seconds)

    def stop(self) -> None:
        """Signal the reconciliation background loop to terminate gracefully."""
        self._running = False
        self._stop_event.set()
        logger.info("[OrderReconciler] Background loop stop requested")


async def _fetch_deals_once(
    reconciler: Any,
    ticket: int,
    symbol: Optional[str],
    opened_at: Any,
    now_utc: datetime,
) -> List[Any]:
    """Fetch broker closing deals for ``ticket`` once (with wide-window symbol fallback)."""
    deals: List[Any] = []
    try:
        if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deal_history"):
            deals = list(await asyncio.wait_for(reconciler.broker_adapter.get_deal_history(ticket), timeout=10.0) or [])
        elif reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deals"):
            deals = list(await asyncio.wait_for(reconciler.broker_adapter.get_deals(ticket), timeout=10.0) or [])
        elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "_run"):
            from monika.core.container import resolve_port

            deals = list(
                await asyncio.wait_for(
                    resolve_port("broker_gateway_port", BrokerGatewayPort).fetch_terminal_deal_history(
                        reconciler.mt5_client, ticket
                    ),
                    timeout=10.0,
                )
                or []
            )
    except Exception:
        deals = []

    if not deals and symbol:
        try:
            from datetime import timedelta

            open_ref = opened_at or now_utc
            if open_ref is not None and open_ref.tzinfo is None:
                open_ref = open_ref.replace(tzinfo=timezone.utc)
            since_dt = open_ref - timedelta(days=1) if open_ref is not None else None
            until_dt = now_utc + timedelta(hours=1)
            raw_sym_deals = None
            if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_deal_history"):
                raw_sym_deals = await asyncio.wait_for(
                    reconciler.broker_adapter.get_deal_history(symbol=symbol, date_from=since_dt, date_to=until_dt),
                    timeout=10.0,
                )
            elif reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_deal_history"):
                raw_sym_deals = await asyncio.wait_for(
                    reconciler.mt5_client.get_deal_history(symbol=symbol, date_from=since_dt, date_to=until_dt),
                    timeout=10.0,
                )
            if raw_sym_deals:
                deals = [
                    d
                    for d in raw_sym_deals
                    if getattr(d, "position_id", None) == ticket
                    or getattr(d, "order", None) == ticket
                    or (isinstance(d, dict) and (d.get("position_id") == ticket or d.get("order") == ticket))
                ]
        except Exception as wide_err:
            logger.debug("OrderReconciler wide-window deal fallback skipped for #%s: %s", ticket, wide_err)
    return deals


async def fetch_close_deals_with_retry(
    reconciler: Any,
    ticket: int,
    symbol: Optional[str] = None,
    opened_at: Any = None,
    *,
    now_utc: Optional[datetime] = None,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.05,
) -> List[Any]:
    """Fetch broker closing deals outside DB write transactions, retrying up to ``max_attempts`` when empty."""
    ref_now = now_utc or clock.now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        deals = await _fetch_deals_once(reconciler, ticket, symbol, opened_at, ref_now)
        if deals:
            return deals
        if attempt + 1 < attempts and retry_delay_seconds > 0.0:
            await asyncio.sleep(retry_delay_seconds)
    return []


async def fetch_broker_equity(reconciler: Any) -> Optional[float]:
    """Fetch broker account equity outside DB write transactions."""
    try:
        if reconciler.broker_adapter and hasattr(reconciler.broker_adapter, "get_account_info"):
            acct = await reconciler.broker_adapter.get_account_info()
            return acct.get("equity") if acct else None
        if reconciler.mt5_client and hasattr(reconciler.mt5_client, "get_account_info"):
            acct = await reconciler.mt5_client.get_account_info()
            return acct.get("equity") if acct else None
    except Exception as exc:
        logger.debug("OrderReconciler equity lookup skipped: %s", exc)
    return None


__all__ = ["OrderReconciler", "fetch_broker_equity", "fetch_close_deals_with_retry"]
