# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_dashboard_plugins_routes.py
# Description: Integration tests for Plugin Marketplace & Lifecycle API endpoints
# ==============================================================================

from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import monika.application.plugins.engine.installer as installer_mod
from monika.interfaces.dashboard.api import app


@pytest_asyncio.fixture
async def client(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:test_adm_key")
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(
        "plugins:\n"
        "  analysis_pipeline:\n"
        "    active: macro_to_asset\n"
        "    available:\n"
        "      macro_to_asset:\n"
        "        enabled: true\n"
        "        description: Default debate pipeline\n"
        "      technical_scalping:\n"
        "        enabled: false\n"
        "        description: High-frequency technical scalping\n"
        "  broker:\n"
        "    active: paper_trading\n"
        "    available:\n"
        "      paper_trading:\n"
        "        enabled: true\n"
        "        description: Simulated paper broker\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(installer_mod, "SETTINGS_PATH", settings_file)
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8000",
        headers={"X-API-Key": "test_adm_key"},
    ) as ac:
        yield ac


async def test_get_plugins_endpoint(client: AsyncClient):
    resp = await client.get("/api/v1/plugins")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "plugins" in data
    assert isinstance(data["plugins"], list)
    assert len(data["plugins"]) > 0


async def test_get_plugin_catalog_endpoint(client: AsyncClient):
    resp = await client.get("/api/v1/plugins/catalog")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "catalog" in data
    assert len(data["catalog"]) >= 3
    assert data["catalog"][0]["package"].startswith("monika-plugin-")


async def test_toggle_plugin_endpoint(client: AsyncClient):
    with patch("monika.interfaces.dashboard.routes.plugins.toggle_plugin_state") as mock_toggle:
        mock_toggle.return_value = (True, "Plugin toggled successfully.")

        payload = {
            "plugin_id": "technical_scalping",
            "category": "analysis_pipeline",
            "enabled": True,
        }
        resp = await client.post("/api/v1/plugins/toggle", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["plugin_id"] == "technical_scalping"
        assert data["enabled"] is True


async def test_install_plugin_validation_rejection(client: AsyncClient):
    # Attempt command injection
    payload = {"package_name": "malicious; rm -rf /"}
    resp = await client.post("/api/v1/plugins/install", json=payload)
    assert resp.status_code == 400


async def test_install_plugin_mock_success(client: AsyncClient):
    with (
        patch("monika.interfaces.dashboard.routes.plugins.validate_package_spec", return_value=(True, "")),
        patch("monika.interfaces.dashboard.routes.plugins.run_pip_install") as mock_pip,
    ):
        mock_pip.return_value = (True, "Successfully installed monika-plugin-test-1.0.0")

        payload = {"package_name": "monika-plugin-test"}
        resp = await client.post("/api/v1/plugins/install", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["package_name"] == "monika-plugin-test"
        assert "Successfully installed" in data["output"]


async def test_get_all_plugin_config_schemas(client: AsyncClient):
    resp = await client.get("/api/v1/config/plugins/schemas")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, dict)


async def test_get_specific_plugin_config_schema(client: AsyncClient):
    resp = await client.get("/api/v1/config/plugins/macro_to_asset/schema")
    assert resp.status_code == 200
    data = resp.json()
    assert "$schema" in data or "type" in data
