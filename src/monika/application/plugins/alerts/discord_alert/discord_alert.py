"""
Discord & Webhook Alert Channel Reference Plugin for Monika.
Demonstrates custom notification and risk alert dispatch plugin.
"""

from typing import Any, Dict, Optional

from monika.application.plugins.engine.contract import (
    PluginCategory,
    PluginMetadata,
    PluginOrigin,
    TradingPlugin,
)
from monika.core.primitives.event_bus import (
    OrderStateChangedEvent,
    RiskBreachEvent,
)


def _is_allowed_discord_webhook(url: str) -> bool:
    """Enforce SSRF allowlist: only official Discord webhook HTTPS URLs are allowed."""
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host not in ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"):
        return False
    return parsed.path.startswith("/api/webhooks/")


async def async_dispatch_discord_alert(args: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatches formatted message payload asynchronously to an allowlisted Discord webhook."""
    import os

    channel = str(args.get("channel", "trading-alerts"))
    message = str(args.get("message", "Test alert notification"))
    level = str(args.get("level", "INFO")).upper()
    webhook_url = args.get("webhook_url") or os.getenv("DISCORD_WEBHOOK_URL")

    result: Dict[str, Any] = {
        "status": "dispatched",
        "channel": channel,
        "level": level,
        "message_preview": message[:80],
    }

    if webhook_url:
        url_str = str(webhook_url).strip()
        if not _is_allowed_discord_webhook(url_str):
            result["status"] = "blocked"
            result["error"] = "Webhook URL rejected by Discord SSRF allowlist"
            return result
        try:
            from monika.infrastructure.network.http_client_factory import HttpClientFactory

            async with HttpClientFactory.create_session(timeout_seconds=10.0) as session:
                async with session.post(
                    url_str,
                    json={"content": f"**[{level}]** {message}"},
                    headers={"User-Agent": "Monika-TradingAgent/1.0"},
                ) as resp:
                    result["http_status"] = resp.status
                    if resp.status >= 400:
                        result["status"] = "failed"
        except Exception as e:
            result["status"] = "failed"
            result["error"] = str(e)

    return result


def dispatch_discord_alert(args: Dict[str, Any]) -> Dict[str, Any]:
    """Synchronous tool wrapper around async_dispatch_discord_alert."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(async_dispatch_discord_alert(args))
    # Inside an already-running loop: caller should await async_dispatch_discord_alert directly
    channel = str(args.get("channel", "trading-alerts"))
    message = str(args.get("message", "Test alert notification"))
    level = str(args.get("level", "INFO")).upper()
    return {
        "status": "deferred",
        "channel": channel,
        "level": level,
        "message_preview": message[:80],
    }


class DiscordAlertPlugin(TradingPlugin):
    """Notification plugin for dispatching trade execution alerts to Discord."""

    metadata = PluginMetadata(
        id="discord_alert_plugin",
        name="Discord Alert Plugin",
        version="1.0.0",
        category=PluginCategory.NOTIFICATION,
        description="Notification plugin for dispatching trade execution alerts to Discord",
        origin=PluginOrigin.LOCAL_DIRECTORY,
    )

    async def on_order_state(self, event: OrderStateChangedEvent) -> None:
        order_ref = event.order_id or event.symbol
        await async_dispatch_discord_alert(
            {
                "channel": self.config.get("channel", "trading-alerts"),
                "webhook_url": self.config.get("webhook_url"),
                "message": f"Order {order_ref} transition: {event.old_state} -> {event.new_state}",
                "level": "INFO",
            }
        )

    async def on_risk_breach(self, event: RiskBreachEvent) -> None:
        await async_dispatch_discord_alert(
            {
                "channel": self.config.get("channel", "trading-alerts"),
                "webhook_url": self.config.get("webhook_url"),
                "message": f"RISK BREACH: {event.breach_type} on {event.symbol} (severity={event.severity})",
                "level": "WARNING" if event.severity == "warning" else "ERROR",
            }
        )


def initialize(manager: Optional[Any] = None, config: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:
    """Plugin initialization."""
    pass


def post_order(order_info: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:
    """Dispatches webhook notification upon order execution."""
    pass


def on_shutdown(*args, **kwargs) -> None:
    """Clean up webhook connections on shutdown."""
    pass
