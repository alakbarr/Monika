# ==============================================================================
# File: application/services/webhook_signal_service.py
# Description: Verified Webhook Signal Service (Proposal-First, RiskGate-Bound)
# ==============================================================================

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.streaming.sanitizer import sanitize_telegram_html
from monika.infrastructure.database.db import AsyncSessionLocal
from monika.infrastructure.database.models import ActivityLog, TradeTrigger, UserMarketIntel
from monika.infrastructure.database.webhook_nonce_store import SqliteWebhookNonceStore

logger = logging.getLogger("TradingAgent.Application.WebhookSignalService")

MAX_GENERIC_PAYLOAD_BYTES = 16 * 1024


def create_webhook_nonce_store(db_path: Any) -> SqliteWebhookNonceStore:
    """Factory creating durable SQLite WAL nonce store via infrastructure."""
    return SqliteWebhookNonceStore(db_path)


class WebhookSignalService:
    """Processes authenticated webhook alerts without ever bypassing RiskGate."""

    def __init__(
        self,
        *,
        settings_getter: Optional[Callable[[], dict[str, Any]]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
        notifier_getter: Optional[Callable[[], Any]] = None,
        broadcaster: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        trading_service_cls: Optional[Any] = None,
    ) -> None:
        self._settings_getter = settings_getter
        self._session_factory = session_factory or AsyncSessionLocal
        self._notifier_getter = notifier_getter
        self._broadcaster = broadcaster
        self._trading_service_cls = trading_service_cls

    def _load_settings(self) -> dict[str, Any]:
        if self._settings_getter is not None:
            raw = self._settings_getter()
            return dict(raw) if isinstance(raw, dict) else {}
        from monika.core.config.settings import load_settings

        return load_settings()

    async def _broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        if self._broadcaster is not None:
            res = self._broadcaster(event_type, data)
            if res is not None and hasattr(res, "__await__"):
                await res
            return
        try:
            from monika.application.analysis.event_broadcaster import emit_analysis_event_async

            await emit_analysis_event_async(event_type, data)
        except Exception as err:
            logger.debug("[WebhookSignalService] Broadcast skipped: %s", err)

    async def _notify_operator(self, message: str, *, trigger_id: Optional[int] = None) -> None:
        notifier = self._notifier_getter() if self._notifier_getter else None
        if notifier is None:
            return
        safe_msg = sanitize_telegram_html(redact_sensitive_text(message))
        try:
            if trigger_id is not None and hasattr(notifier, "send_proposal"):
                await notifier.send_proposal(safe_msg)
            elif hasattr(notifier, "send_info"):
                await notifier.send_info(safe_msg)
        except Exception as err:
            logger.debug("[WebhookSignalService] Notifier skipped: %s", err)

    async def handle_trade_signal(self, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Handle verified 'trade_signal': always proposal-first ('pending_approval') or intel-only."""
        symbol = str(payload.get("symbol") or "").strip().upper()
        direction = str(payload.get("direction") or "").strip().upper()
        if not symbol or direction not in ("BUY", "SELL"):
            raise ValueError("trade_signal requires valid symbol and BUY/SELL direction.")

        settings = self._load_settings()
        trading_cfg = settings.get("trading", {}) if isinstance(settings.get("trading"), dict) else {}
        mode = str(trading_cfg.get("webhook_execution_mode", "proposal_only") or "proposal_only").strip().lower()
        now = datetime.now(timezone.utc)
        strategy = redact_sensitive_text(str(payload.get("strategy") or "TradingView Webhook"))[:120]
        comment = redact_sensitive_text(str(payload.get("comment") or f"Webhook:{symbol}:{direction}"))[:400]
        price_val = payload.get("price")
        sl_val = payload.get("sl")
        tp_val = payload.get("tp")

        if mode == "intel_only":
            async with self._session_factory() as session:
                intel = UserMarketIntel(
                    symbol=symbol,
                    intel_text=f"[WEBHOOK SIGNAL] {direction} {symbol} @ {price_val or 'MKT'} ({strategy}): {comment}",
                    source="webhook",
                    is_active=True,
                    created_at=now,
                    expires_at=now + timedelta(hours=6),
                )
                session.add(intel)
                session.add(
                    ActivityLog(
                        category="webhook",
                        description=f"Webhook intel recorded for {symbol} {direction} (mode=intel_only)",
                        actor="webhook_ingress",
                    )
                )
                await session.commit()
            await self._broadcast(
                "webhook_signal",
                {"symbol": symbol, "direction": direction, "mode": "intel_only", "timestamp": now.isoformat()},
            )
            await self._notify_operator(f"[WEBHOOK INTEL] {direction} {symbol} ({strategy})")
            return {"status": "intel_recorded", "symbol": symbol, "direction": direction}

        # Default & canonical safe mode: create TradeTrigger pending operator/RiskGate approval
        trigger_price = float(price_val) if price_val is not None else 0.0
        trigger_id: Optional[int] = None
        is_paper_only = bool(
            settings.get("paper_trading", {}).get("enabled", True)
            if isinstance(settings.get("paper_trading"), dict)
            else True
        )
        condition_payload = {
            "source": "webhook",
            "symbol": symbol,
            "direction": direction,
            "price": trigger_price,
            "sl": float(sl_val) if sl_val is not None else None,
            "tp": float(tp_val) if tp_val is not None else None,
            "strategy": strategy,
            "comment": comment,
            "is_paper_only": is_paper_only,
            "approval_state": "pending_approval",
            "expires_at": (now + timedelta(hours=4)).isoformat(),
        }
        async with self._session_factory() as session:
            trigger = TradeTrigger(
                asset_analysis_id=None,
                trigger_type="webhook_signal",
                condition_json=json.dumps(condition_payload),
                status="pending",
                created_at=now,
            )
            session.add(trigger)
            await session.flush()
            trigger_id = getattr(trigger, "id", None)
            session.add(
                ActivityLog(
                    category="webhook",
                    description=f"Webhook TradeTrigger #{trigger_id} created ({direction} {symbol}, pending_approval)",
                    actor="webhook_ingress",
                )
            )
            await session.commit()

        await self._broadcast(
            "trade_trigger_created",
            {
                "trigger_id": trigger_id,
                "symbol": symbol,
                "direction": direction,
                "status": "pending_approval",
                "source": "webhook",
                "timestamp": now.isoformat(),
            },
        )
        await self._notify_operator(
            f"[WEBHOOK PROPOSAL #{trigger_id}] {direction} {symbol} | SL={sl_val} | TP={tp_val} | Status: pending_approval",
            trigger_id=trigger_id,
        )
        return {"status": "pending_approval", "trigger_id": trigger_id, "symbol": symbol, "direction": direction}

    async def handle_close_signal(self, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Handle verified 'close_signal': advisory only unless webhook_allow_close_position=True."""
        symbol = str(payload.get("symbol") or "").strip().upper()
        now = datetime.now(timezone.utc)
        settings = self._load_settings()
        trading_cfg = settings.get("trading", {}) if isinstance(settings.get("trading"), dict) else {}
        allow_close = bool(trading_cfg.get("webhook_allow_close_position", False))

        ticket_raw = payload.get("ticket") or (payload.get("raw_payload") or {}).get("ticket")
        closed_ok = False
        if allow_close and ticket_raw is not None:
            svc_cls = self._trading_service_cls
            if svc_cls is None:
                from monika.application.services.trading_service import TradingService

                svc_cls = TradingService
            async with self._session_factory() as session:
                closed_ok = bool(await svc_cls.close_position(session, ticket=int(ticket_raw), actor="webhook_close"))

        async with self._session_factory() as session:
            session.add(
                ActivityLog(
                    category="webhook",
                    description=(
                        f"Webhook close_signal for {symbol or 'ANY'} ticket={ticket_raw} "
                        f"(auto_close={allow_close}, closed={closed_ok})"
                    ),
                    actor="webhook_ingress",
                )
            )
            await session.commit()

        await self._broadcast(
            "webhook_close_signal",
            {
                "symbol": symbol,
                "ticket": ticket_raw,
                "executed": closed_ok,
                "timestamp": now.isoformat(),
            },
        )
        await self._notify_operator(f"[WEBHOOK CLOSE SIGNAL] Symbol={symbol or 'N/A'} | executed={closed_ok}")
        return {"status": "closed" if closed_ok else "advisory", "symbol": symbol, "executed": closed_ok}

    async def handle_generic_event(self, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Audit-log generic verified webhook payloads up to 16 KB."""
        event_type = str(payload.get("event_type") or payload.get("type") or "generic")[:64]
        if event_type in ("trade_signal", "close_signal"):
            return {"status": "delegated"}
        serialized = json.dumps(payload, default=str)[:MAX_GENERIC_PAYLOAD_BYTES]
        sanitized = redact_sensitive_text(serialized)
        now = datetime.now(timezone.utc)
        async with self._session_factory() as session:
            session.add(
                ActivityLog(
                    category="webhook",
                    description=f"Webhook event '{event_type}': {sanitized[:300]}",
                    actor="webhook_ingress",
                )
            )
            await session.commit()
        await self._broadcast(
            "webhook_event",
            {"event_type": event_type, "timestamp": now.isoformat()},
        )
        return {"status": "logged", "event_type": event_type}

    def register_with_router(self, router: Any) -> None:
        """Register canonical signal handlers onto WebhookIngressRouter."""
        router.register_handler("trade_signal", self.handle_trade_signal)
        router.register_handler("close_signal", self.handle_close_signal)
        router.register_handler("*", self.handle_generic_event)


__all__ = [
    "MAX_GENERIC_PAYLOAD_BYTES",
    "WebhookSignalService",
    "create_webhook_nonce_store",
]
