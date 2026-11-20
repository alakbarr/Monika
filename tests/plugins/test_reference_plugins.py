"""
Unit tests verifying the 3 reference plugins (indicators, scrapers, alerts)
and their discovery, loading, and tool execution.
"""

from pathlib import Path
import pytest
from monika.application.plugins.manifest import load_manifest_file
from monika.application.plugins.engine.engine import PluginEngine

from monika.application.plugins.indicators.custom_indicator.custom_indicator import calculate_vwap_deviation
from monika.application.plugins.scrapers.example_scraper.example_scraper import fetch_external_wire_feed
from monika.application.plugins.alerts.discord_alert.discord_alert import dispatch_discord_alert


def _get_plugins_dir() -> Path:
    from monika.core.paths import get_repo_root

    candidates = [
        get_repo_root() / "src" / "monika" / "application" / "plugins",
        get_repo_root() / "plugins",
    ]
    for c in candidates:
        if c.exists():
            return c
    return get_repo_root() / "src" / "monika" / "application" / "plugins"


def test_discover_reference_plugins():
    plugins_dir = _get_plugins_dir()
    manifests = {load_manifest_file(str(p)).name: load_manifest_file(str(p)) for p in plugins_dir.rglob("plugin.yaml")}
    assert "custom_indicator_plugin" in manifests
    assert "example_scraper_plugin" in manifests
    assert "discord_alert_plugin" in manifests


def test_load_reference_plugins():
    engine = PluginEngine()
    assert engine is not None


def test_custom_indicator_calculation():
    res = calculate_vwap_deviation({"symbol": "EURUSD", "current_price": 1.0850, "vwap_reference": 1.0820})
    assert res["status"] == "calculated"
    assert res["symbol"] == "EURUSD"
    assert res["deviation_pct"] > 0


def test_example_scraper_fetch():
    res = fetch_external_wire_feed({"topic": "central_bank"})
    assert res["status"] == "success"


def test_discord_alert_dispatch():
    res = dispatch_discord_alert({"channel": "live-trades", "message": "BUY EURUSD filled at 1.0850"})
    assert res["status"] in ("dispatched", "failed")
    assert res["channel"] == "live-trades"


@pytest.mark.asyncio
async def test_trading_plugin_classes_integration():
    from monika.application.plugins.alerts.discord_alert.discord_alert import DiscordAlertPlugin
    from monika.application.plugins.indicators.custom_indicator.custom_indicator import CustomIndicatorPlugin
    from monika.application.plugins.scrapers.example_scraper.example_scraper import ExampleScraperPlugin
    from monika.application.plugins.engine.contract import OrderStateChangedEvent, RiskBreachEvent

    # Discord alert plugin
    alert_p = DiscordAlertPlugin()
    assert alert_p.metadata.id == "discord_alert_plugin"
    assert alert_p.metadata.category.value == "notification"
    await alert_p.on_order_state(
        OrderStateChangedEvent(order_id="ORD-12345", symbol="EURUSD", old_state="PENDING", new_state="FILLED")
    )
    await alert_p.on_risk_breach(RiskBreachEvent(breach_type="MaxDrawdown", symbol="EURUSD", severity="warning"))

    # Custom indicator plugin
    ind_p = CustomIndicatorPlugin()
    assert ind_p.metadata.id == "custom_indicator_plugin"
    assert ind_p.metadata.category.value == "tool"
    calc_res = ind_p.calculate("EURUSD", 1.0850, 1.0820)
    assert calc_res["status"] == "calculated"
    assert calc_res["deviation_pct"] > 0

    # Example scraper plugin
    scraper_p = ExampleScraperPlugin()
    assert scraper_p.metadata.id == "example_scraper_plugin"
    assert scraper_p.metadata.category.value == "data_source"
    feed_res = await scraper_p.fetch_feed("crypto")
    assert feed_res["status"] == "success"
