# ==============================================================================
# File: application/agent/chat/pending_actions.py
# ==============================================================================

"""
PendingAction state container with presentation-anchored expiration lifecycle.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime, timedelta, timezone
import inspect
import json
import logging
import time
from typing import Any, Optional, Protocol, runtime_checkable

logger = logging.getLogger("TradingAgent.PendingActions")


@runtime_checkable
class _PendingActionListableStore(Protocol):
    def open_tx(self) -> Any: ...

    def list_pending_action_payloads(
        self, *, tx: object
    ) -> Awaitable[list[tuple[str, str]]] | list[tuple[str, str]]: ...

    def delete_pending_action(self, *, tx: object, action_id: str) -> Awaitable[int]: ...


class PendingAction:
    """Aksi yang diusulkan oleh AI dan menunggu persetujuan admin sebelum dieksekusi."""

    DEFAULT_TIMEOUT_SECONDS = 300
    DEFAULT_MAX_UNPRESENTED_SECONDS = 1800

    def __init__(
        self,
        action_id: str,
        action_type: str,
        params: dict,
        description: str,
        *,
        ttl_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        max_pending_age_seconds: int = DEFAULT_MAX_UNPRESENTED_SECONDS,
        presented_at: Optional[datetime] = None,
        created_at: Optional[datetime] = None,
        expires_at: Optional[datetime] = None,
        is_persisted: bool = False,
    ):
        self.action_id = action_id
        self.action_type = action_type
        self.params = params
        self.description = description
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.max_pending_age_seconds = max(self.ttl_seconds, int(max_pending_age_seconds))
        self.created_at = created_at or datetime.now(timezone.utc)
        self.presented_at = presented_at
        if expires_at is not None:
            self.expires_at = expires_at
        elif self.presented_at is not None:
            self.expires_at = self.presented_at + timedelta(seconds=self.ttl_seconds)
        else:
            # Delay actual confirmation countdown until UI buttons are presented, bounded by safety ceiling.
            self.expires_at = self.created_at + timedelta(seconds=self.max_pending_age_seconds)
        self.is_persisted: bool = bool(is_persisted)

    @staticmethod
    def _parse_iso_optional(raw: object) -> Optional[datetime]:
        """Parse an optional ISO timestamp, failing safely to None on corrupted payloads."""
        if not isinstance(raw, str) or not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError, TypeError:
            return None
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    def mark_presented(
        self,
        *,
        now: Optional[datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> datetime:
        """Start the interactive confirmation TTL window once buttons are shown to the operator."""
        ts = now or datetime.now(timezone.utc)
        if ttl_seconds is not None:
            self.ttl_seconds = max(1, int(ttl_seconds))
        self.presented_at = ts
        self.expires_at = ts + timedelta(seconds=self.ttl_seconds)
        return self.expires_at

    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) > self.expires_at

    def to_dict(self) -> dict:
        return {
            "action_id": self.action_id,
            "action_type": self.action_type,
            "params": self.params,
            "description": self.description,
            "ttl_seconds": self.ttl_seconds,
            "max_pending_age_seconds": self.max_pending_age_seconds,
            "created_at": self.created_at.isoformat(),
            "presented_at": self.presented_at.isoformat() if self.presented_at else None,
            "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PendingAction":
        ttl = int(data.get("ttl_seconds") or cls.DEFAULT_TIMEOUT_SECONDS)
        max_age = int(data.get("max_pending_age_seconds") or max(ttl, cls.DEFAULT_MAX_UNPRESENTED_SECONDS))
        obj = cls(
            action_id=data["action_id"],
            action_type=data["action_type"],
            params=data.get("params", {}),
            description=data.get("description", ""),
            ttl_seconds=ttl,
            max_pending_age_seconds=max_age,
            presented_at=cls._parse_iso_optional(data.get("presented_at")),
            created_at=cls._parse_iso_optional(data.get("created_at")),
            expires_at=cls._parse_iso_optional(data.get("expires_at")),
            is_persisted=True,
        )
        return obj


def resolve_pending_ttl_seconds(pending: Any, *, default: int = PendingAction.DEFAULT_TIMEOUT_SECONDS) -> int:
    """Safely extract positive integer confirmation TTL from a PendingAction or test stub."""
    raw_ttl = getattr(pending, "ttl_seconds", None)
    if isinstance(raw_ttl, int) and not isinstance(raw_ttl, bool) and raw_ttl > 0:
        return int(raw_ttl)
    return int(default)


async def mark_and_collect_pending_actions(
    agent: Any,
    primary_pending: Any,
    *,
    default_ttl: int = PendingAction.DEFAULT_TIMEOUT_SECONDS,
) -> list[tuple[Any, int]]:
    """Collect turn pending actions (primary + queued extras), start presentation TTLs, and return (item, ttl) pairs."""
    items: list[Any] = [primary_pending] if primary_pending else []
    extra_fn = getattr(agent, "pop_extra_pending_actions", None)
    if callable(extra_fn):
        extra_items = extra_fn()
        if isinstance(extra_items, (list, tuple)):
            items.extend(extra_items)

    mark_fn = getattr(agent, "mark_pending_presented", None)
    prepared: list[tuple[Any, int]] = []
    for item in items:
        item_aid = getattr(item, "action_id", None)
        if isinstance(item_aid, str) and item_aid and callable(mark_fn) and getattr(item, "presented_at", None) is None:
            mark_res = mark_fn(item_aid)
            if asyncio.iscoroutine(mark_res):
                await mark_res
        prepared.append((item, resolve_pending_ttl_seconds(item, default=default_ttl)))
    return prepared


def serialize_open_approval_item(item: Any) -> dict[str, Any]:
    """Serialize an ApprovalRequest, PendingAction, or dict into a canonical WebSocket approval payload."""
    if isinstance(item, dict):
        return dict(item)
    if isinstance(item, PendingAction):
        now_utc = datetime.now(timezone.utc)
        rem_sec = max(1, int((item.expires_at - now_utc).total_seconds()))
        return {
            **item.to_dict(),
            "status": "pending",
            "expires_in": rem_sec,
        }
    token = str(getattr(item, "token", None) or getattr(item, "action_id", "") or "")
    raw_details = getattr(item, "details", None)
    details: dict[str, Any] = dict(raw_details) if isinstance(raw_details, dict) else {}
    symbol = getattr(item, "symbol", None)
    if isinstance(symbol, str) and symbol and symbol != "ALL" and "symbol" not in details:
        details["symbol"] = symbol
    raw_status = getattr(item, "status", "pending")
    status_str = str(getattr(raw_status, "value", raw_status)).lower()
    exp_ts = getattr(item, "expires_at", None)
    rem_sec = max(1, int(float(exp_ts) - time.time())) if isinstance(exp_ts, (int, float)) else 120
    return {
        "action_id": token,
        "action_type": str(getattr(item, "action_type", "trade_proposal") or "trade_proposal"),
        "description": str(getattr(item, "description", "") or ""),
        "params": details,
        "status": status_str,
        "expires_in": rem_sec,
    }


async def list_active_persisted_pending_actions(store: Optional[Any] = None) -> list[PendingAction]:
    """Load unexpired persisted PendingAction records from database storage and prune expired ones."""
    if store is None:
        from monika.application.agent.chat.base import _get_chat_store

        store = _get_chat_store()
    if not isinstance(store, _PendingActionListableStore):
        return []
    try:
        async with store.open_tx() as tx:
            raw_res = store.list_pending_action_payloads(tx=tx)
            rows = (await raw_res) if inspect.isawaitable(raw_res) else raw_res
            active: list[PendingAction] = []
            for aid, payload in rows:
                try:
                    restored = PendingAction.from_dict(json.loads(payload))
                except ValueError, TypeError, KeyError:
                    await store.delete_pending_action(tx=tx, action_id=aid)
                    continue
                if restored.is_expired():
                    await store.delete_pending_action(tx=tx, action_id=aid)
                    continue
                active.append(restored)
            return active
    except Exception as exc:
        logger.debug(f"Could not restore persisted pending actions: {exc}")
        return []
