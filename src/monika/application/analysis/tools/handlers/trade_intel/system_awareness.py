# ==============================================================================
# File: analysis/tools/handlers/trade_intel/system_awareness.py
# ==============================================================================

"""
Read-only system awareness and operator-command introspection tool handlers.
"""

from __future__ import annotations

import inspect
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.handlers.trade_intel.base import logger
from monika.application.analysis.tools.registry import register_tool


async def handle_get_recent_system_messages(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Retrieve recent delivered outbound system notifications and command replies scoped by caller RBAC."""
    from monika.application.bootstrap import resolve_port
    from monika.core.security.log_redactor import redact_sensitive_text
    from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
    from monika.domain.ports.delivery_ledger_port import DeliveryLedgerPort

    uid_str = str(getattr(executor, "user_id", "") or "").strip()
    is_admin = bool(getattr(executor, "is_admin", False))
    recipient_ids: list[str] = []
    if uid_str:
        recipient_ids.append(uid_str)
    if is_admin:
        admin_env = str(os.getenv("TELEGRAM_ADMIN_CHAT_ID", "") or "").strip()
        for candidate in (admin_env, "default", "broadcast"):
            if candidate and candidate not in recipient_ids:
                recipient_ids.append(candidate)
    if not recipient_ids:
        return {"status": "empty", "count": 0, "messages": []}

    hours = max(1, min(int(args.get("hours") or 12), 168))
    limit = max(1, min(int(args.get("limit") or 5), 20))
    category = str(args.get("category") or "").strip() or None
    query = str(args.get("query") or "").strip() or None
    since_ts = datetime.now(timezone.utc).timestamp() - hours * 3600.0

    try:
        ledger = resolve_port("delivery_ledger_port", DeliveryLedgerPort)
        res = ledger.list_recent_delivered(
            recipient_ids=recipient_ids,
            since_ts=since_ts,
            category=category,
            query=query,
            limit=limit,
        )
        records = await res if inspect.isawaitable(res) else res
    except Exception as exc:
        logger.warning(f"Failed querying recent system outbound messages: {exc}")
        return {"status": "error", "error": str(exc), "messages": []}

    messages_out: list[dict[str, Any]] = []
    for rec in list(records or []):
        raw_plain = redact_sensitive_text(str(getattr(rec, "plain_text", "") or ""))
        scan_res = PromptInjectionScanner.scan(raw_plain, threshold=0.75)
        if not scan_res.is_safe:
            safe_plain = "[Content redacted by security scanner due to untrusted instructions]"
        elif scan_res.sanitized_text and scan_res.threat_score > 0.0:
            safe_plain = str(scan_res.sanitized_text)
        else:
            safe_plain = raw_plain
        deliv_ts = float(getattr(rec, "delivered_at", 0.0) or 0.0)
        messages_out.append(
            {
                "category": str(getattr(rec, "category", "system_info") or "system_info"),
                "title": str(getattr(rec, "title", "") or ""),
                "delivered_at_utc": (
                    datetime.fromtimestamp(deliv_ts, tz=timezone.utc).isoformat() if deliv_ts > 0 else None
                ),
                "plain_text": safe_plain,
                "metadata": dict(getattr(rec, "metadata", {}) or {}),
            }
        )
    return {
        "status": "success",
        "count": len(messages_out),
        "hours": hours,
        "messages": messages_out,
    }


@register_tool(
    "get_recent_system_messages",
    aliases=["get_recent_notifications", "get_recent_outbound"],
    category="SYSTEM",
    parallel_safe=True,
)
class GetRecentSystemMessagesHandler(ToolHandler):
    """ToolHandler wrapper for `handle_get_recent_system_messages`."""

    name = "get_recent_system_messages"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_recent_system_messages(args, session=session, executor=executor, **kwargs)


async def handle_list_operator_commands(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Return verified Telegram, CLI, Web Dashboard panel, and REST API specs from operator_commands SSOT."""
    from monika.core.config.operator_commands import catalog_for_operator

    is_admin = bool(getattr(executor, "is_admin", False))
    surface = str(args.get("surface") or "all").strip().lower()
    query = str(args.get("query") or "").strip() or None
    return catalog_for_operator(is_admin=is_admin, surface=surface, query=query)


@register_tool(
    "list_operator_commands",
    aliases=["list_commands", "get_operator_commands"],
    category="SYSTEM",
    parallel_safe=True,
)
class ListOperatorCommandsHandler(ToolHandler):
    """ToolHandler wrapper for `handle_list_operator_commands`."""

    name = "list_operator_commands"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_list_operator_commands(args, session=session, executor=executor, **kwargs)


__all__ = [
    "GetRecentSystemMessagesHandler",
    "ListOperatorCommandsHandler",
    "handle_get_recent_system_messages",
    "handle_list_operator_commands",
]
