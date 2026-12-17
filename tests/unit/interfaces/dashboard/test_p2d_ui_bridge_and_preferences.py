from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest
import yaml

from monika.application.analysis.tools.handlers import ui_control_tools as ui_tool_mod
from monika.core.config._schemas_platform import UiPreferencesConfig
from monika.core.config.schemas import TradingAgentConfig
from monika.core.container import get_container
from monika.core.security.http_auth import LocalAdminTokenManager
from monika.domain.ports.ui_bridge_port import UiBridgeCommandResult, UiBridgePort
from monika.interfaces.dashboard.routes import config as config_routes
from monika.interfaces.dashboard.routes.ws import agent_chat as ac_mod
from monika.interfaces.dashboard.ui_bridge_adapter import (
    InterfacesUiBridgeAdapter,
    load_persisted_ui_preferences,
    save_persisted_ui_preferences,
)
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


def test_ui_preferences_schema_validation_and_dedup() -> None:
    cfg = UiPreferencesConfig(
        theme="dark",
        active_tab="trading_terminal",
        selected_symbol=" xauusd ",
        chart_timeframe="M15",
        indicators=["EMA", "rsi", "ema", "smc_bos"],
    )
    assert cfg.selected_symbol == "XAUUSD"
    assert cfg.indicators == ["ema", "rsi", "smc_bos"]

    empty_sym = UiPreferencesConfig(selected_symbol="   ")
    assert empty_sym.selected_symbol is None

    root_cfg = TradingAgentConfig.model_validate({"ui_preferences": {"theme": "dark", "active_tab": "chat"}})
    assert root_cfg.ui_preferences is not None and root_cfg.ui_preferences.theme == "dark"

    with pytest.raises(ValueError):
        UiPreferencesConfig(active_tab="<script>alert(1)</script>")
    with pytest.raises(ValueError):
        UiPreferencesConfig(selected_symbol="EUR/USD!")
    with pytest.raises(ValueError):
        UiPreferencesConfig(indicators=["valid", "bad;drop"])


@pytest.mark.asyncio
async def test_ui_bridge_headless_persistence_validation_and_port_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(
        yaml.safe_dump({"paper_trading": {"enabled": True}, "trading": {"symbol": "EURUSD"}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {})
    monkeypatch.setattr(ac_mod, "_active_websockets", set())

    app = assemble_unified_dashboard_app()
    assert app is not None
    registered = get_container().get_port("ui_bridge_port")
    assert isinstance(registered, UiBridgePort)

    # Fail-closed when unregistered
    get_container().set_port("ui_bridge_port", None)
    try:
        unreg = await ui_tool_mod.invoke_ui_bridge(ui_tool_mod.UiBridgeInput(action="get_ui_state"))
        assert unreg["status"] == "ERROR"
    finally:
        get_container().set_port("ui_bridge_port", registered)

    adapter = InterfacesUiBridgeAdapter(settings_path_resolver=lambda: settings_file)
    assert (await adapter.get_current_preferences())["theme"] == "light"

    # Set theme dark -> headless persisted
    res_theme = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="set_theme", theme="dark"),
        port_override=adapter,
    )
    assert res_theme["status"] == "SUCCESS"
    assert res_theme["mode"] == "headless_persisted"
    assert res_theme["persisted"] is True
    assert res_theme["ui_state"]["theme"] == "dark"

    # Navigate tab via alias & direct
    res_tab = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="navigate_tab", tab="terminal"),
        port_override=adapter,
    )
    assert res_tab["ui_state"]["active_tab"] == "trading_terminal"

    # Chart view (symbol + timeframe) & indicator toggles
    res_chart = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="set_chart_view", symbol="EUR/USD", timeframe="H1"),
        port_override=adapter,
    )
    assert res_chart["ui_state"]["selected_symbol"] == "EURUSD"
    assert res_chart["ui_state"]["chart_timeframe"] == "H1"

    # Toggle indicator off then on then via alias
    res_toggle_off = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="toggle_indicator", indicator="ema", enabled=False),
        port_override=adapter,
    )
    assert "ema" not in res_toggle_off["ui_state"]["indicators"]
    res_toggle_flip = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="toggle_indicator", indicator="rsi"),
        port_override=adapter,
    )
    assert "rsi" in res_toggle_flip["ui_state"]["indicators"]
    res_toggle_off_flip = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="toggle_indicator", indicator="rsi"),
        port_override=adapter,
    )
    assert "rsi" not in res_toggle_off_flip["ui_state"]["indicators"]
    res_toggle_on_explicit = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="toggle_indicator", indicator="bb", enabled=True),
        port_override=adapter,
    )
    assert "bollinger" in res_toggle_on_explicit["ui_state"]["indicators"]
    # Already enabled explicit=True preserves without duplicate
    res_toggle_same = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="toggle_indicator", indicator="bollinger", enabled=True),
        port_override=adapter,
    )
    assert res_toggle_same["ui_state"]["indicators"].count("bollinger") == 1

    # refresh_drawings valid (with & without optional filters) & get_ui_state headless
    assert (
        await ui_tool_mod.invoke_ui_bridge(
            ui_tool_mod.UiBridgeInput(action="refresh_drawings", symbol="EURUSD", timeframe="H4"),
            port_override=adapter,
        )
    )["status"] == "SUCCESS"
    assert (
        await ui_tool_mod.invoke_ui_bridge(
            ui_tool_mod.UiBridgeInput(action="refresh_drawings"),
            port_override=adapter,
        )
    )["status"] == "SUCCESS"

    state_res = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="get_ui_state"),
        port_override=adapter,
    )
    assert state_res["status"] == "SUCCESS"
    assert state_res["ui_state"]["theme"] == "dark"

    # Headless capture_chart_canvas fails closed clearly
    cap_headless = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="capture_chart_canvas"),
        port_override=adapter,
    )
    assert cap_headless["status"] == "ERROR" and cap_headless["mode"] == "failed"

    # Reject unknown / invalid inputs fail-closed
    for bad_call in (
        ("eval_js", {}),
        ("set_theme", {"theme": "neon"}),
        ("navigate_tab", {"tab": "javascript:alert(1)"}),
        ("set_chart_view", {}),
        ("set_chart_view", {"symbol": "BAD$SYM"}),
        ("set_chart_view", {"timeframe": "H99"}),
        ("toggle_indicator", {"indicator": "nonexistent_ind"}),
        ("refresh_drawings", {"symbol": "BAD$SYM"}),
        ("refresh_drawings", {"timeframe": "BAD"}),
    ):
        err_r = await adapter.execute_command(action=bad_call[0], payload=bad_call[1])
        assert err_r.ok is False and err_r.mode == "failed"

    # Verify non-UI settings were never corrupted
    raw_disk = yaml.safe_load(settings_file.read_text(encoding="utf-8"))
    assert raw_disk["paper_trading"]["enabled"] is True
    assert load_persisted_ui_preferences(settings_file)["theme"] == "dark"
    # Non-dict settings file fallback & empty non-existent path coverage
    missing_file = tmp_path / "missing.yaml"
    assert load_persisted_ui_preferences(missing_file)["theme"] == "light"
    await save_persisted_ui_preferences({"theme": "dark"}, missing_file)
    assert load_persisted_ui_preferences(missing_file)["theme"] == "dark"

    # handle_ui_bridge JSON serialization over DI port
    get_container().set_port("ui_bridge_port", adapter)
    try:
        json_out = json.loads(
            await ui_tool_mod.handle_ui_bridge(ui_tool_mod.UiBridgeInput(action="set_theme", theme="light"))
        )
        assert json_out["status"] == "SUCCESS" and json_out["ui_state"]["theme"] == "light"
    finally:
        get_container().set_port("ui_bridge_port", registered)


@pytest.mark.asyncio
async def test_ui_bridge_live_ws_dispatch_ack_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(yaml.safe_dump({"paper_trading": {"enabled": True}}), encoding="utf-8")
    adapter = InterfacesUiBridgeAdapter(settings_path_resolver=lambda: settings_file)

    # Dead/broken WS skipped + live WS sends ui_command and resolves ACK future
    async def _broken_send(_payload: object) -> None:
        raise RuntimeError("socket closed")

    sent_payloads: list[dict[str, object]] = []

    async def _good_send(payload: dict[str, object]) -> None:
        sent_payloads.append(payload)
        cmd_id = str(payload.get("command_id") or "")
        fut = ac_mod._pending_ui_acks.get(cmd_id)
        if fut is not None and not fut.done():
            fut.set_result(
                {
                    "type": "ui_state",
                    "command_id": cmd_id,
                    "ok": True,
                    "state": {"theme": "dark", "active_tab": "trading_terminal"},
                    "snapshot": {"width": 1200, "height": 600},
                }
            )

    class _FakeWs:
        def __init__(self, fn) -> None:
            self.send_json = fn

    broken_ws = _FakeWs(_broken_send)
    good_ws = _FakeWs(_good_send)
    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {broken_ws: (None, "fp1", None), good_ws: (None, "fp2", None)})

    live_res = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="capture_chart_canvas"),
        port_override=adapter,
    )
    assert live_res["status"] == "SUCCESS"
    assert live_res["mode"] == "live_realtime"
    assert live_res["clients_notified"] == 1
    assert live_res["ui_state"]["canvas_snapshot"]["width"] == 1200

    # Minimal ACK without state/snapshot dict covers falsy merge branches cleanly
    async def _minimal_ack_send(payload: dict[str, object]) -> None:
        cmd_id = str(payload.get("command_id") or "")
        fut = ac_mod._pending_ui_acks.get(cmd_id)
        if fut is not None and not fut.done():
            fut.set_result({"type": "ui_state", "command_id": cmd_id, "ok": True, "state": None, "snapshot": None})

    minimal_ws = _FakeWs(_minimal_ack_send)
    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {minimal_ws: (None, "fp-min", None)})
    min_res = await ui_tool_mod.invoke_ui_bridge(
        ui_tool_mod.UiBridgeInput(action="get_ui_state"),
        port_override=adapter,
    )
    assert min_res["status"] == "SUCCESS" and min_res["mode"] == "live_realtime"

    # Timeout path + dead socket only -> sent=0 path
    async def _silent_send(payload: dict[str, object]) -> None:
        sent_payloads.append(payload)

    silent_ws = _FakeWs(_silent_send)
    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {silent_ws: (None, "fp3", None)})
    sent_t, ack_t = await ac_mod.dispatch_ui_command_to_ws(
        {"command_id": "cmd-timeout-1", "action": "get_ui_state"},
        await_ack=True,
        timeout_seconds=0.02,
    )
    assert sent_t == 1 and ack_t is None

    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {broken_ws: (None, "fp4", None)})
    sent_0, ack_0 = await ac_mod.dispatch_ui_command_to_ws(
        {"command_id": "cmd-dead-1", "action": "get_ui_state"},
        await_ack=True,
        timeout_seconds=0.05,
    )
    assert sent_0 == 0 and ack_0 is None

    # No-ack fire-and-forget broadcast
    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {silent_ws: (None, "fp3", None)})
    sent_na, ack_na = await ac_mod.dispatch_ui_command_to_ws(
        {"command_id": "cmd-noack", "action": "hydrate_preferences"},
        await_ack=False,
    )
    assert sent_na == 1 and ack_na is None


def test_ui_preferences_rest_endpoints_and_ws_ui_state_handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(yaml.safe_dump({"paper_trading": {"enabled": True}}), encoding="utf-8")
    monkeypatch.setattr(config_routes, "_resolve_settings_path", lambda: str(settings_file))
    monkeypatch.setattr(ac_mod, "_active_chat_sessions", {})
    monkeypatch.setattr(ac_mod, "_active_websockets", set())

    monkeypatch.setattr(
        LocalAdminTokenManager, "get_token_path", classmethod(lambda cls: tmp_path / "runtime_admin_token")
    )
    monkeypatch.setattr(LocalAdminTokenManager, "_boot_token", None)
    monkeypatch.setattr(LocalAdminTokenManager, "_boot_path", None)
    app = assemble_unified_dashboard_app()
    token = LocalAdminTokenManager.get_or_create_token()
    admin_hdr = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # GET /ui-preferences (Viewer allowed)
        r_get = client.get("/api/v1/config/ui-preferences", headers=admin_hdr)
        assert r_get.status_code == 200
        assert r_get.json()["preferences"]["theme"] == "light"

        # PUT valid update
        r_put = client.put(
            "/api/v1/config/ui-preferences",
            json={
                "theme": "dark",
                "active_tab": "trading_terminal",
                "selected_symbol": "XAUUSD",
                "chart_timeframe": "H1",
            },
            headers=admin_hdr,
        )
        assert r_put.status_code == 200
        assert r_put.json()["preferences"]["theme"] == "dark"
        assert r_put.json()["preferences"]["selected_symbol"] == "XAUUSD"

        # Invalid active_tab & invalid symbol -> 422
        r_bad_tab = client.put(
            "/api/v1/config/ui-preferences",
            json={"active_tab": "unknown_tab_xyz"},
            headers=admin_hdr,
        )
        assert r_bad_tab.status_code == 422
        r_bad_sym = client.put(
            "/api/v1/config/ui-preferences",
            json={"selected_symbol": "BAD$SYM"},
            headers=admin_hdr,
        )
        assert r_bad_sym.status_code == 422

        # Re-read confirms persisted
        r_get2 = client.get("/api/v1/config/ui-preferences", headers=admin_hdr)
        assert r_get2.json()["preferences"]["theme"] == "dark"

    # WebSocket incoming ui_state updates _latest_ui_state & resolves pending ACK
    async def _verify_ws_ui_state() -> None:
        fut: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        ac_mod._pending_ui_acks["ws-ack-1"] = fut
        with TestClient(app) as client_ws:
            with client_ws.websocket_connect("/ws/agent-chat", headers=admin_hdr) as ws:
                hello = json.loads(ws.receive_text())
                assert hello["type"] == "connection_established"
                ws.send_text(
                    json.dumps(
                        {
                            "type": "ui_state",
                            "command_id": "ws-ack-1",
                            "ok": True,
                            "state": {"theme": "dark", "active_tab": "chat"},
                        }
                    )
                )
                ws.send_text("ping")
                assert ws.receive_text() == "pong"
        assert ac_mod.get_latest_live_ui_state()["theme"] == "dark"

    asyncio.run(_verify_ws_ui_state())
