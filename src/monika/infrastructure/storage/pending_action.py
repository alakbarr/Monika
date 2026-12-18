# ==============================================================================
# File: infrastructure/storage/pending_action.py
# Monika 2-Phase Order Commit Protocol & Crash-Resilient Pending Action Registry
# ==============================================================================

"""
2-Phase Order Commit Protocol (Fail-Closed Architecture).

Prevents ghost orders, double-submissions, and in-flight order loss caused by
sudden OS termination, power loss, or broker network disconnects.

Phase 1: Persistent pre-dispatch marker written to disk with atomic temp+replace.
Phase 2: Broker execution acknowledgement; marker updated to COMMITTED, FAILED,
         UNCONFIRMED_DISPATCH, or AMBIGUOUS_RECONCILE_REQUIRED.
Startup Hook: Boot crash reconciler inspects broker state (positions, active orders,
         deal history) using exact `m:<16-hex-nonce>` correlation before admitting new orders.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from monika.core.paths import atomic_write_text, get_data_dir

logger = logging.getLogger("TradingAgent.Infrastructure.PendingAction")

LEGACY_PENDING_DIR = Path(".runtime/pending_orders")


def default_pending_dir() -> Path:
    """Resolve canonical data-anchored pending order directory."""
    return get_data_dir() / "pending_orders"


class PendingActionStatus(str, Enum):
    DISPATCHING = "DISPATCHING"
    COMMITTED = "COMMITTED"
    FAILED = "FAILED"
    UNCONFIRMED_DISPATCH = "UNCONFIRMED_DISPATCH"
    AMBIGUOUS_RECONCILE_REQUIRED = "AMBIGUOUS_RECONCILE_REQUIRED"


@dataclass
class BrokerPendingAction:
    client_order_id: str
    symbol: str
    action: str  # buy, sell, modify, close
    volume: float
    price: float | None = None
    sl: float | None = None
    tp: float | None = None
    order_type: str = "market"
    comment: str = ""
    timestamp: float = 0.0
    nonce: str = ""
    status: PendingActionStatus = PendingActionStatus.DISPATCHING
    broker_ticket: int | None = None
    error_message: str | None = None
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value if isinstance(self.status, PendingActionStatus) else str(self.status)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BrokerPendingAction:
        raw_status = data.get("status", PendingActionStatus.DISPATCHING.value)
        try:
            status = PendingActionStatus(raw_status)
        except ValueError:
            status = PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED
        return cls(
            client_order_id=data.get("client_order_id", ""),
            symbol=data.get("symbol", ""),
            action=data.get("action", ""),
            volume=float(data.get("volume", 0.0)),
            price=float(data["price"]) if data.get("price") is not None else None,
            sl=float(data["sl"]) if data.get("sl") is not None else None,
            tp=float(data["tp"]) if data.get("tp") is not None else None,
            order_type=data.get("order_type", "market"),
            comment=data.get("comment", ""),
            timestamp=float(data.get("timestamp", 0.0)),
            nonce=data.get("nonce", ""),
            status=status,
            broker_ticket=int(data["broker_ticket"]) if data.get("broker_ticket") is not None else None,
            error_message=data.get("error_message"),
            updated_at=float(data.get("updated_at", 0.0)),
        )


def _extract_comment(record: Any) -> str:
    if isinstance(record, dict):
        return str(record.get("comment") or "")
    return str(getattr(record, "comment", "") or "")


def _extract_ticket(record: Any) -> int | None:
    raw = record.get("ticket") if isinstance(record, dict) else getattr(record, "ticket", None)
    if raw is None and isinstance(record, dict):
        raw = record.get("order") or record.get("position_id")
    elif raw is None:
        raw = getattr(record, "order", None) or getattr(record, "position_id", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except TypeError, ValueError:
        return None


def _exact_nonce_match(action: BrokerPendingAction, comment: str) -> bool:
    """Strictly match correlation token (`m:<16-hex>` or explicit non-empty nonce >= 8 chars)."""
    nonce = (action.nonce or "").strip()
    if len(nonce) < 8 or not comment:
        return False
    marker = f"m:{nonce}"
    return marker in comment or nonce in comment


class PendingActionManager:
    """Manages file-backed 2-phase order commit lifecycle with atomic disk sync."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        using_default = base_dir is None
        self.base_dir = Path(base_dir) if base_dir is not None else default_pending_dir()
        self._ensure_dir()
        if using_default:
            self._migrate_legacy_pending_dir()

    def _ensure_dir(self) -> None:
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _migrate_legacy_pending_dir(self) -> None:
        """One-time migration scan copying any legacy `.runtime/pending_orders` markers into `data/`."""
        try:
            legacy_dir = LEGACY_PENDING_DIR.resolve()
            target_dir = self.base_dir.resolve()
            if legacy_dir == target_dir or not legacy_dir.is_dir():
                return
            for src_file in legacy_dir.glob("pending_action_*.json"):
                dst_file = target_dir / src_file.name
                if not dst_file.exists():
                    shutil.copy2(src_file, dst_file)
                src_file.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Legacy pending_orders migration notice: %s", exc)

    def _file_path(self, client_order_id: str) -> Path:
        safe_id = "".join(c for c in client_order_id if c.isalnum() or c in ("-", "_"))
        return self.base_dir / f"pending_action_{safe_id}.json"

    def _atomic_write_action(self, action: BrokerPendingAction) -> None:
        """Writes action data atomically to disk using canonical atomic_write_text."""
        target_path = self._file_path(action.client_order_id)
        self._ensure_dir()
        atomic_write_text(target_path, json.dumps(action.to_dict(), indent=2))

    def begin_action(
        self,
        symbol: str,
        action: str,
        volume: float,
        price: float | None = None,
        sl: float | None = None,
        tp: float | None = None,
        order_type: str = "market",
        comment: str = "",
        client_order_id: str | None = None,
    ) -> BrokerPendingAction:
        """
        Phase 1: Writes pre-dispatch action to persistent disk before sending order over network socket.
        """
        now = time.time()
        nonce = uuid.uuid4().hex[:16]
        if not client_order_id:
            client_order_id = f"act_{int(now * 1000)}_{symbol}_{nonce[:8]}"

        pending = BrokerPendingAction(
            client_order_id=client_order_id,
            symbol=symbol,
            action=action.lower(),
            volume=volume,
            price=price,
            sl=sl,
            tp=tp,
            order_type=order_type,
            comment=comment,
            timestamp=now,
            nonce=nonce,
            status=PendingActionStatus.DISPATCHING,
            updated_at=now,
        )
        self._atomic_write_action(pending)
        logger.info(
            "Phase 1 Order Commit Marker Created: [%s] %s %s %s (m:%s)",
            pending.client_order_id,
            pending.action.upper(),
            pending.volume,
            pending.symbol,
            nonce,
        )
        return pending

    def commit_action(self, client_order_id: str, broker_ticket: int | None = None) -> BrokerPendingAction | None:
        """Phase 2: Confirms broker filled / placed / executed the action successfully."""
        action = self.get_action(client_order_id)
        if not action:
            logger.warning("Attempted to commit non-existent pending action: %s", client_order_id)
            return None

        action.status = PendingActionStatus.COMMITTED
        action.broker_ticket = broker_ticket
        action.updated_at = time.time()
        self._atomic_write_action(action)
        logger.info("Phase 2 Order Commit Confirmed: [%s] Ticket=%s", client_order_id, broker_ticket)
        return action

    def fail_action(self, client_order_id: str, error_message: str) -> BrokerPendingAction | None:
        """Phase 2: Marks order as rejected by broker."""
        action = self.get_action(client_order_id)
        if not action:
            return None

        action.status = PendingActionStatus.FAILED
        action.error_message = error_message
        action.updated_at = time.time()
        self._atomic_write_action(action)
        logger.warning("Phase 2 Order Rejected: [%s] Reason=%s", client_order_id, error_message)
        return action

    def mark_unconfirmed(self, client_order_id: str, error_message: str) -> BrokerPendingAction | None:
        """Phase 2: Marks order as in-flight / unconfirmed due to socket timeout or connection drop."""
        action = self.get_action(client_order_id)
        if not action:
            return None

        action.status = PendingActionStatus.UNCONFIRMED_DISPATCH
        action.error_message = error_message
        action.updated_at = time.time()
        self._atomic_write_action(action)
        logger.critical("Phase 2 Order UNCONFIRMED: [%s] Disconnect/Timeout: %s", client_order_id, error_message)
        return action

    def mark_ambiguous(self, client_order_id: str, reason: str) -> BrokerPendingAction | None:
        """Marks an action as AMBIGUOUS_RECONCILE_REQUIRED (fails EffectGate closed until reconciled)."""
        action = self.get_action(client_order_id)
        if not action:
            return None

        action.status = PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED
        action.error_message = reason
        action.updated_at = time.time()
        self._atomic_write_action(action)
        logger.critical("Pending action [%s] latched AMBIGUOUS_RECONCILE_REQUIRED: %s", client_order_id, reason)
        return action

    def get_action(self, client_order_id: str) -> BrokerPendingAction | None:
        path = self._file_path(client_order_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return BrokerPendingAction.from_dict(data)
        except Exception as exc:
            logger.error("Failed to read pending action %s: %s", path, exc)
            return None

    def get_unconfirmed_actions(self) -> list[BrokerPendingAction]:
        """Scans disk for DISPATCHING, UNCONFIRMED_DISPATCH, or AMBIGUOUS_RECONCILE_REQUIRED orders."""
        if not self.base_dir.is_dir():
            return []
        unconfirmed: list[BrokerPendingAction] = []
        active_statuses = (
            PendingActionStatus.DISPATCHING,
            PendingActionStatus.UNCONFIRMED_DISPATCH,
            PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED,
        )
        for p in self.base_dir.glob("pending_action_*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                action = BrokerPendingAction.from_dict(data)
                if action.status in active_statuses:
                    unconfirmed.append(action)
            except Exception as exc:
                logger.critical("Corrupt pending action file %s (failing closed as ambiguous): %s", p, exc)
                corrupt_id = p.stem.replace("pending_action_", "", 1) or p.name
                unconfirmed.append(
                    BrokerPendingAction(
                        client_order_id=corrupt_id,
                        symbol="UNKNOWN",
                        action="unknown",
                        volume=0.0,
                        status=PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED,
                        error_message=f"Corrupt pending action file {p.name}: {exc}",
                    )
                )
        return unconfirmed

    def has_ambiguous_actions(self) -> bool:
        """True if any pending action on disk requires reconciliation before admitting new orders."""
        return any(
            act.status == PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED for act in self.get_unconfirmed_actions()
        )

    def cleanup_old_actions(self, max_age_seconds: float = 86400.0) -> int:
        """Cleans up committed or failed action files older than max_age_seconds."""
        if not self.base_dir.is_dir():
            return 0
        cleaned = 0
        now = time.time()
        for p in self.base_dir.glob("pending_action_*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                action = BrokerPendingAction.from_dict(data)
                if action.status in (PendingActionStatus.COMMITTED, PendingActionStatus.FAILED):
                    if (now - action.updated_at) > max_age_seconds:
                        p.unlink(missing_ok=True)
                        cleaned += 1
            except Exception as exc:
                logger.debug("PendingAction expired cleanup skipped for %s: %s", p, exc)
        return cleaned

    async def reconcile_at_boot(self, mt5_client: Any) -> list[dict[str, Any]]:
        """
        Inspects broker open positions, active orders, and deal history to resolve unconfirmed actions.
        Fail-closed: never marks FAILED when broker state queries fail/timeout or correlation nonce is missing;
        sets AMBIGUOUS_RECONCILE_REQUIRED instead so EffectGate locks new order dispatch.
        """
        try:
            await asyncio.to_thread(self.cleanup_old_actions)
        except Exception as clean_err:
            logger.debug("PendingAction boot cleanup skipped: %s", clean_err)
        unconfirmed = await asyncio.to_thread(self.get_unconfirmed_actions)
        if not unconfirmed:
            return []

        logger.warning("Boot crash reconciliation: found %d unconfirmed pending order(s) on disk.", len(unconfirmed))
        results: list[dict[str, Any]] = []
        now = time.time()

        if mt5_client is None:
            for act in unconfirmed:
                await asyncio.to_thread(
                    self.mark_ambiguous, act.client_order_id, "Broker client unavailable during boot reconciliation"
                )
                results.append(
                    {
                        "client_order_id": act.client_order_id,
                        "symbol": act.symbol,
                        "status": "RECONCILED_AMBIGUOUS",
                    }
                )
            return results

        for act in unconfirmed:
            if not act.nonce or len(act.nonce.strip()) < 8:
                await asyncio.to_thread(
                    self.mark_ambiguous,
                    act.client_order_id,
                    "Missing correlation nonce; manual reconciliation required",
                )
                results.append(
                    {
                        "client_order_id": act.client_order_id,
                        "symbol": act.symbol,
                        "status": "RECONCILED_AMBIGUOUS",
                    }
                )
                continue

            resolved = False
            broker_error = False

            # 1. Inspect open positions
            try:
                async with asyncio.timeout(5.0):
                    positions = await mt5_client.get_open_positions(act.symbol)
                for pos in positions or []:
                    if _exact_nonce_match(act, _extract_comment(pos)):
                        ticket = _extract_ticket(pos)
                        await asyncio.to_thread(self.commit_action, act.client_order_id, broker_ticket=ticket)
                        results.append(
                            {
                                "client_order_id": act.client_order_id,
                                "symbol": act.symbol,
                                "status": "RECONCILED_COMMITTED",
                                "ticket": ticket,
                            }
                        )
                        resolved = True
                        break
            except Exception as exc:
                broker_error = True
                logger.error("Reconciliation error querying positions for %s: %s", act.symbol, exc)

            # 2. Inspect active pending orders
            if not resolved and hasattr(mt5_client, "get_orders"):
                try:
                    async with asyncio.timeout(5.0):
                        orders = await mt5_client.get_orders(act.symbol)
                    for ord_item in orders or []:
                        if _exact_nonce_match(act, _extract_comment(ord_item)):
                            ticket = _extract_ticket(ord_item)
                            await asyncio.to_thread(self.commit_action, act.client_order_id, broker_ticket=ticket)
                            results.append(
                                {
                                    "client_order_id": act.client_order_id,
                                    "symbol": act.symbol,
                                    "status": "RECONCILED_COMMITTED",
                                    "ticket": ticket,
                                }
                            )
                            resolved = True
                            break
                except Exception as exc:
                    broker_error = True
                    logger.error("Reconciliation error querying orders for %s: %s", act.symbol, exc)

            # 3. Inspect historical deals (closed/filled quickly before boot)
            if not resolved and hasattr(mt5_client, "get_deal_history"):
                try:
                    date_from = (
                        datetime.fromtimestamp(max(0.0, act.timestamp - 60.0), tz=UTC) if act.timestamp > 0 else None
                    )
                    async with asyncio.timeout(5.0):
                        deals = await mt5_client.get_deal_history(
                            ticket=act.broker_ticket, symbol=act.symbol, date_from=date_from
                        )
                    for deal in deals or []:
                        if _exact_nonce_match(act, _extract_comment(deal)):
                            ticket = _extract_ticket(deal)
                            await asyncio.to_thread(self.commit_action, act.client_order_id, broker_ticket=ticket)
                            results.append(
                                {
                                    "client_order_id": act.client_order_id,
                                    "symbol": act.symbol,
                                    "status": "RECONCILED_COMMITTED",
                                    "ticket": ticket,
                                }
                            )
                            resolved = True
                            break
                except Exception as exc:
                    broker_error = True
                    logger.error("Reconciliation error querying deals for %s: %s", act.symbol, exc)

            if not resolved:
                if broker_error:
                    await asyncio.to_thread(
                        self.mark_ambiguous,
                        act.client_order_id,
                        "Broker state query failed or timed out during reconciliation (fail-closed)",
                    )
                    results.append(
                        {
                            "client_order_id": act.client_order_id,
                            "symbol": act.symbol,
                            "status": "RECONCILED_AMBIGUOUS",
                        }
                    )
                elif (now - act.timestamp) > 120.0:
                    await asyncio.to_thread(
                        self.fail_action,
                        act.client_order_id,
                        "Order not found in broker positions, orders, or deals after grace period",
                    )
                    results.append(
                        {
                            "client_order_id": act.client_order_id,
                            "symbol": act.symbol,
                            "status": "RECONCILED_FAILED",
                        }
                    )
                else:
                    await asyncio.to_thread(
                        self.mark_unconfirmed,
                        act.client_order_id,
                        "Recent order still indeterminate on boot",
                    )
                    results.append(
                        {
                            "client_order_id": act.client_order_id,
                            "symbol": act.symbol,
                            "status": "RECONCILED_UNCONFIRMED",
                        }
                    )

        return results


__all__ = [
    "LEGACY_PENDING_DIR",
    "BrokerPendingAction",
    "PendingActionManager",
    "PendingActionStatus",
    "default_pending_dir",
]
