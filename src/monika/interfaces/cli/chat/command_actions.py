"""
Action Commands (/mode, /close, /be, /unsuspend, /cycle) for Monika CLI Chat.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

import aiohttp
from rich.markup import escape

logger = logging.getLogger("TradingAgent.CLI.Chat.Actions")


async def post_api(router: Any, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """Send HTTP POST request to dashboard API."""
    url = f"{router.api_url}{endpoint}"
    headers = router._build_headers()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4.0)) as session:
            async with session.post(url, json=payload or {}, headers=headers) as resp:
                try:
                    data = await resp.json()
                    msg = data.get("message") or data.get("detail") or f"HTTP {resp.status}"
                except Exception:
                    msg = await resp.text() or f"HTTP {resp.status}"
                return resp.status < 400, str(msg)
    except Exception as e:
        return False, str(e)


async def _call_post_api(router: Any, endpoint: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    if callable(getattr(router, "_post_api", None)):
        post_fn = getattr(router, "_post_api")
        return await post_fn(endpoint, payload)
    return await post_api(router, endpoint, payload)


async def handle_mode_command(router: Any, arg: str) -> None:
    """Inspect or switch trading execution mode (PAPER vs LIVE)."""
    tokens = arg.strip().lower().split()
    if not tokens:
        current = router.prompt_manager.active_mode.upper()
        router.renderer.render_notice(
            f"Current execution mode: [bold]{current}[/]. Use '/mode paper' or '/mode live confirm' to switch.",
            level="info",
        )
        return

    target_mode = tokens[0]
    if target_mode not in ("paper", "live"):
        router.renderer.render_notice("Usage: /mode [paper | live confirm]", level="warn")
        return

    if target_mode == "live" and (len(tokens) < 2 or tokens[1] != "confirm"):
        router.renderer.render_notice(
            "Switching to LIVE mode requires explicit confirmation: type '/mode live confirm' (or '/mode live confirm --force <reason>' for audited override).",
            level="warn",
        )
        return

    force_override = "--force" in tokens
    override_reason = ""
    if force_override:
        force_idx = tokens.index("--force")
        raw_tokens = arg.strip().split()
        if force_idx + 1 < len(raw_tokens):
            override_reason = " ".join(raw_tokens[force_idx + 1 :]).strip()
        if len(override_reason) < 5:
            router.renderer.render_notice(
                "Audited override requires a reason (min 5 chars): /mode live confirm --force <reason>",
                level="error",
            )
            return

    mode_upper = target_mode.upper()
    headers = router._build_headers()
    payload: dict[str, Any] = {
        "settings": {
            "paper_trading": {"enabled": (mode_upper == "PAPER")},
            "trading": {"paper_trading": {"enabled": (mode_upper == "PAPER")}},
        }
    }
    if force_override:
        payload["force_graduation_override"] = True
        payload["override_reason"] = override_reason
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as session:
            async with session.put(
                f"{router.api_url}/api/v1/config/settings",
                json=payload,
                headers=headers,
            ) as resp:
                if resp.status >= 400:
                    err_body = await resp.text()
                    router.renderer.render_notice(
                        f"Failed to switch mode to {mode_upper} (HTTP {resp.status}): {escape(err_body[:200])}",
                        level="error",
                    )
                    return
    except Exception as exc:
        router.renderer.render_notice(
            f"Failed to reach Dashboard API for mode switch: {escape(str(exc))}", level="error"
        )
        return

    router.prompt_manager.update_telemetry(mode=mode_upper)
    router.renderer.render_notice(f"Trading execution mode switched to [bold]{mode_upper}[/].", level="success")


async def handle_close_command(router: Any, arg: str) -> None:
    """Close specific position ticket, all positions, or positions for a symbol."""
    target = arg.strip()
    if not target:
        router.renderer.render_notice("Usage: /close <ticket | all | SYMBOL>", level="warn")
        return

    if target.lower() == "all":
        ok, msg = await _call_post_api(router, "/api/v1/actions/close-batch", {"reason": "Manual close all from CLI"})
        level = "success" if ok else "error"
        text = "All active positions queued for closure." if ok else f"Failed to close all positions: {escape(msg)}"
        router.renderer.render_notice(text, level=level)
    elif target.isdigit():
        ticket = int(target)
        ok, msg = await _call_post_api(
            router, "/api/v1/actions/close-position", {"ticket": ticket, "reason": "Manual close from CLI"}
        )
        level = "success" if ok else "error"
        text = (
            f"Position ticket #{ticket} closed successfully."
            if ok
            else f"Failed to close ticket #{ticket}: {escape(msg)}"
        )
        router.renderer.render_notice(text, level=level)
    else:
        symbol = target.upper()
        ok, msg = await _call_post_api(router, f"/api/v1/actions/kill-symbol/{symbol}", {})
        level = "success" if ok else "error"
        text = (
            f"All positions for {escape(symbol)} liquidated."
            if ok
            else f"Failed to close positions for {escape(symbol)}: {escape(msg)}"
        )
        router.renderer.render_notice(text, level=level)


async def handle_be_command(router: Any, arg: str) -> None:
    """Apply breakeven stop loss for ticket or all profitable positions."""
    target = arg.strip()
    if not target or target.lower() == "all":
        ok, msg = await _call_post_api(router, "/api/v1/actions/bulk-breakeven", {"only_profit": True})
        level = "success" if ok else "error"
        text = "Bulk breakeven applied to all profitable positions." if ok else f"Bulk breakeven failed: {escape(msg)}"
        router.renderer.render_notice(text, level=level)
    elif target.isdigit():
        ticket = int(target)
        ok, msg = await _call_post_api(router, f"/api/v1/positions/{ticket}/breakeven", {})
        level = "success" if ok else "error"
        text = (
            f"Stop loss moved to breakeven for ticket #{ticket}."
            if ok
            else f"Breakeven failed for ticket #{ticket}: {escape(msg)}"
        )
        router.renderer.render_notice(text, level=level)
    else:
        router.renderer.render_notice("Usage: /be [ticket | all]", level="warn")


async def handle_unsuspend_command(router: Any) -> None:
    """Resume trading operations and clear emergency kill/pause flags."""
    ok, msg = await _call_post_api(router, "/api/v1/actions/resume", {})
    level = "success" if ok else "error"
    text = (
        "Trading desk resumed. Emergency pause/kill flags cleared."
        if ok
        else f"Failed to resume trading desk: {escape(msg)}"
    )
    router.renderer.render_notice(text, level=level)


async def handle_cycle_command(router: Any, arg: str) -> None:
    """Trigger immediate analysis and trading cycle."""
    symbol = arg.strip().upper() if arg.strip() else None
    payload: Dict[str, Any] = {
        "forced": True,
        "reason": "Triggered via CLI /cycle",
        "context": "Triggered via CLI /cycle",
    }
    if symbol:
        payload["symbol"] = symbol
    ok, msg = await _call_post_api(router, "/api/v1/actions/trigger-cycle", payload)
    level = "success" if ok else "error"
    sym_desc = f" for {escape(symbol)}" if symbol else ""
    text = f"Analysis & trading cycle triggered{sym_desc}." if ok else f"Failed to trigger cycle: {escape(msg)}"
    router.renderer.render_notice(text, level=level)
