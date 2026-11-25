"""Tests for lazy multi-profile ProfileWorkerPool and Bridge v3 health/routing."""

from __future__ import annotations

from pathlib import Path

import pytest

from monika.core.config.antigravity_spec import AntigravityProfileConfig
from monika.infrastructure.auth.acp_pool import ProfileWorkerPool
from monika.infrastructure.auth.acp_protocol import BRIDGE_PROTOCOL_VERSION, BridgeUpstreamError


def test_profile_worker_pool_routing_and_health(tmp_path: Path) -> None:
    pool = ProfileWorkerPool(
        profiles={
            "default": AntigravityProfileConfig(auth_method="oauth-personal", enabled=True),
            "vertex": AntigravityProfileConfig(
                auth_method="agent-platform",
                gcp_project="p1",
                gcp_location="us-central1",
                enabled=True,
            ),
            "disabled_p": AntigravityProfileConfig(auth_method="oauth-personal", enabled=False),
        },
        run_dir=tmp_path,
    )

    rt_def = pool.get_runtime(None)
    assert rt_def.profile_id == "default"
    rt_vtx = pool.get_runtime("vertex")
    assert rt_vtx.profile_id == "vertex"
    assert rt_vtx.paths.profile_root != rt_def.paths.profile_root

    with pytest.raises(BridgeUpstreamError) as exc_bad:
        pool.get_runtime("../bad")
    assert exc_bad.value.http_status == 400

    with pytest.raises(BridgeUpstreamError) as exc_miss:
        pool.get_runtime("unknown")
    assert exc_miss.value.http_status == 404

    with pytest.raises(BridgeUpstreamError) as exc_dis:
        pool.get_runtime("disabled_p")
    assert exc_dis.value.http_status == 503

    rt_vtx.state.authenticated = True
    rt_vtx.state.tier = "enterprise"
    health = pool.health_payload(0.0, "/usr/bin/agy")
    assert health["version"] == BRIDGE_PROTOCOL_VERSION
    assert health["default_profile"] == "default"
    assert health["profiles"]["vertex"]["healthy"] is True
    assert health["profiles"]["default"]["healthy"] is False
    assert health["profiles"]["disabled_p"]["enabled"] is False
    pool.shutdown_all()


def test_profile_worker_pool_lazy_load_boot_and_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import patch

    # load_from_settings=True with load_settings error falls back to default
    with patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("cfg fail")):
        pool_err = ProfileWorkerPool(load_from_settings=True, run_dir=tmp_path / "r1")
        assert pool_err.default_runtime().profile_id == "default"

    # load_from_settings=False then lazy ensure_loaded() updates existing default & adds new profile
    pool_lazy = ProfileWorkerPool(load_from_settings=False, run_dir=tmp_path / "r2")
    cfg_payload = {
        "llm": {
            "providers": {
                "antigravity": {
                    "profiles": {
                        "default": {"auth_method": "gemini-api-key", "api_key_env": "ANTIGRAVITY_KEY_DEF"},
                        "extra": {"auth_method": "gemini-api-key", "api_key_env": "ANTIGRAVITY_KEY_EXT"},
                    }
                }
            }
        }
    }
    with patch("monika.core.config.settings.load_settings", return_value=cfg_payload):
        rt_extra = pool_lazy.get_runtime("extra")
        assert rt_extra.profile_id == "extra"
        assert pool_lazy.default_runtime().spec.auth_method == "gemini-api-key"

    # probe_default_on_boot enabled & disabled
    with patch.object(
        pool_lazy.default_runtime().worker, "ensure_ready", return_value={"authenticated": True}
    ) as mock_ready:
        pool_lazy.probe_default_on_boot()
        mock_ready.assert_called_once_with(probe_auth=True)

    pool_lazy._runtimes["default"].spec = AntigravityProfileConfig(enabled=False)
    pool_lazy.probe_default_on_boot()

    # health_payload fallback when default is disabled (both healthy & unhealthy extra), _rebuild_runtimes_locked idempotent, shutdown_all error
    pool_lazy._rebuild_runtimes_locked({"default": AntigravityProfileConfig(enabled=False)})
    rt_extra.state.authenticated = True
    health_fb = pool_lazy.health_payload(0.0, "/usr/bin/agy")
    assert health_fb["healthy"] is True

    rt_extra.state.authenticated = False
    health_fb2 = pool_lazy.health_payload(0.0, "/usr/bin/agy")
    assert health_fb2["healthy"] is False

    monkeypatch.setattr(rt_extra.worker, "shutdown", lambda: (_ for _ in ()).throw(RuntimeError("sd2")))
    pool_lazy.shutdown_all()
