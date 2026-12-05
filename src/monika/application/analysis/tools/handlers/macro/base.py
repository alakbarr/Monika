# ==============================================================================
# File: analysis/tools/handlers/macro/base.py
# ==============================================================================

"""
Base execution context and database helpers for macroeconomic tool handlers.
"""

import logging
from typing import Any, Optional, Tuple

from monika.core.primitives.async_session_lock import safe_locked_execute

logger = logging.getLogger("TradingAgent.Tools.Macro")


def _get_macro_context(args: dict, ctx: dict) -> Tuple[Optional[Any], Optional[Any], dict]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    return session, executor, settings


async def _safe_execute(session: Optional[Any], stmt: Any, max_retries: int = 2) -> Any:
    """Execute a query on session with canonical session-lock synchronization and transient retry."""
    return await safe_locked_execute(session, stmt, max_retries=max_retries, log=logger)
