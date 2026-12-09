from __future__ import annotations

import asyncio
import json
import runpy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from monika.application.services.config_management_service import PaperGraduationGateError
from monika.core.security.http_auth import LOCAL_SESSION_COOKIE_NAME, LocalAdminTokenManager
from monika.interfaces.dashboard import api as api_mod
from monika.interfaces.dashboard import auth as auth_mod
from monika.interfaces.dashboard import middleware as mw_mod
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes import backtest as backtest_mod
from monika.interfaces.dashboard.routes import benchmark as benchmark_mod
from monika.interfaces.dashboard.routes import common as common_mod
from monika.interfaces.dashboard.routes import mcp_server as mcp_mod
from monika.interfaces.dashboard.routes import uploads as uploads_mod


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for var in (
        "DASHBOARD_API_KEY",
        "DASHBOARD_AUTH_TOKEN",
        "DASHBOARD_PORT",
        "DASHBOARD_HOST",
        "DASHBOARD_ALLOWED_IPS",
        "DASHBOARD_ALLOWED_ORIGINS",
        "SETTINGS_PATH",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SETTINGS_PATH", str(tmp_path / "settings.yaml"))
    common_mod._dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    mcp_mod._active_mcp_sessions.clear()
    yield
    common_mod._dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    mcp_mod._active_mcp_sessions.clear()


# ---------------------------------------------------------------------------
# api.py
# ---------------------------------------------------------------------------


async def test_api_lifespan_and_exception_handlers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_app = FastAPI()
    fake_app.state.container = None
    with patch(
        "monika.application.services.onboarding_service.OnboardingService.run_dashboard_startup_recovery",
        new_callable=AsyncMock,
    ) as mock_rec:
        async with api_mod._dashboard_lifespan(fake_app):
            assert fake_app.state.container is not None
        async with api_mod._dashboard_lifespan(fake_app):
            assert fake_app.state.container is not None
        assert mock_rec.await_count == 2
    assert api_mod._get_settings_path().endswith("settings.yaml")

    assert api_mod._sanitize_http_detail({"a": ["ok", "sk-proj-SecretValue1234567890abcd"], "n": 42})["n"] == 42
    assert api_mod._sanitize_http_detail(123) == 123

    fake_req = MagicMock(spec=Request)
    fake_req.method = "GET"
    fake_req.url = SimpleNamespace(path="/boom")

    r_http = await api_mod.global_exception_handler(fake_req, StarletteHTTPException(status_code=418, detail="teapot"))
    assert r_http.status_code == 418

    r_val = await api_mod.global_exception_handler(fake_req, RequestValidationError([{"loc": ("body",), "msg": "bad"}]))
    assert r_val.status_code == 422

    r_err = await api_mod.global_exception_handler(fake_req, RuntimeError("unexpected"))
    assert r_err.status_code == 500
    assert json.loads(bytes(r_err.body))["detail"] == "Internal server error"


async def test_api_setup_page_and_submit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    html_file = tmp_path / "static_setup.html"
    html_file.write_text("<html>setup</html>", encoding="utf-8")

    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        spa_dist = tmp_path / "spa_dist"
        spa_dist.mkdir()
        (spa_dist / "index.html").write_text("<html>spa</html>", encoding="utf-8")
        monkeypatch.setattr(api_mod, "_FRONTEND_DIST", spa_dist)
        monkeypatch.setattr(api_mod, "_SETUP_HTML_PATH", html_file)

        res_redirect = await client.get("/setup", headers={"X-API-Key": "adm_k"}, follow_redirects=False)
        assert res_redirect.status_code == 307
        assert res_redirect.headers["location"] == "/?onboarding=1"

        res_legacy = await client.get("/setup?legacy=1", headers={"X-API-Key": "adm_k"})
        assert res_legacy.status_code == 200

        monkeypatch.setattr(api_mod, "_FRONTEND_DIST", tmp_path / "no_spa_dist")
        res_ok = await client.get("/setup", headers={"X-API-Key": "adm_k"})
        assert res_ok.status_code == 200

        monkeypatch.setattr(api_mod, "_SETUP_HTML_PATH", tmp_path / "missing.html")
        res_404 = await client.get("/setup", headers={"X-API-Key": "adm_k"})
        assert res_404.status_code == 404

        res_bad_json = await client.post(
            "/api/v1/setup/submit",
            headers={"X-API-Key": "adm_k", "Content-Type": "application/json"},
            content=b"{not-json",
        )
        assert res_bad_json.status_code == 400

        with patch(
            "monika.application.services.onboarding_service.OnboardingService.submit_web_setup",
            new_callable=AsyncMock,
            side_effect=PaperGraduationGateError("gate blocked", closed_trades=3, win_rate_pct=40.0),
        ):
            res_gate = await client.post(
                "/api/v1/setup/submit",
                headers={"X-API-Key": "adm_k"},
                json={"paper_trading": {"enabled": False}},
            )
            assert res_gate.status_code == 403
            assert res_gate.json()["status"] == "graduation_blocked"

        with patch(
            "monika.application.services.onboarding_service.OnboardingService.submit_web_setup",
            new_callable=AsyncMock,
            side_effect=RuntimeError("disk full"),
        ):
            res_500 = await client.post(
                "/api/v1/setup/submit",
                headers={"X-API-Key": "adm_k"},
                json={"paper_trading": {"enabled": True}},
            )
            assert res_500.status_code == 500

        with patch(
            "monika.application.services.onboarding_service.OnboardingService.submit_web_setup",
            new_callable=AsyncMock,
            return_value={"status": "success", "message": "saved"},
        ):
            res_200 = await client.post(
                "/api/v1/setup/submit",
                headers={"X-API-Key": "adm_k"},
                json={"paper_trading": {"enabled": True}},
            )
            assert res_200.status_code == 200


async def test_api_run_dashboard_and_async(monkeypatch: pytest.MonkeyPatch):
    with patch("uvicorn.run") as mock_uv:
        api_mod.run_dashboard(host="127.0.0.1", port=9001, reload=False)
        api_mod.run_dashboard(host="127.0.0.1", port=9002, reload=True)
        assert mock_uv.call_count == 2

    with patch("uvicorn.run") as mock_uv_main:
        runpy.run_module("monika.interfaces.dashboard.api", run_name="__main__")
        assert mock_uv_main.call_count == 1

    class _ImmediateServer:
        def __init__(self, config):
            self.config = config
            self.should_exit = False

        async def serve(self):
            return None

    with patch("uvicorn.Server", _ImmediateServer):
        await api_mod.run_dashboard_async(host="127.0.0.1", port=9003, shutdown_event=None)
        ev = asyncio.Event()
        await api_mod.run_dashboard_async(host="127.0.0.1", port=9004, shutdown_event=ev)

    class _WaitForShutdownServer:
        def __init__(self, config):
            self.should_exit = False

        async def serve(self):
            while not self.should_exit:
                await asyncio.sleep(0.01)

    ev2 = asyncio.Event()
    with patch("uvicorn.Server", _WaitForShutdownServer):
        t = asyncio.create_task(api_mod.run_dashboard_async(host="127.0.0.1", port=9005, shutdown_event=ev2))
        await asyncio.sleep(0.02)
        ev2.set()
        await t

    class _FailingServer:
        def __init__(self, config):
            self.should_exit = False

        async def serve(self):
            raise OSError("port in use")

    with patch("uvicorn.Server", _FailingServer):
        with pytest.raises(OSError, match="Failed to run dashboard server"):
            await api_mod.run_dashboard_async(host="127.0.0.1", port=9006, shutdown_event=asyncio.Event())

        ev_set = asyncio.Event()
        ev_set.set()
        await api_mod.run_dashboard_async(host="127.0.0.1", port=9007, shutdown_event=ev_set)


# ---------------------------------------------------------------------------
# middleware.py & auth.py
# ---------------------------------------------------------------------------


async def test_middleware_branches_and_spa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_qp = await client.get("/api/v1/auth/status?token=adm_k")
        assert r_qp.status_code == 401

    monkeypatch.setenv("DASHBOARD_ALLOWED_IPS", "10.0.0.0/24,192.168.1.5,bad_cidr/99,weird_host")
    remote_transport = ASGITransport(app=api_mod.app, client=("10.0.0.5", 50000))
    async with AsyncClient(transport=remote_transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/auth/status", headers={"X-API-Key": "adm_k"})).status_code == 200
        assert (await client.get("/static/test.js")).status_code in (200, 404)

    exact_transport = ASGITransport(app=api_mod.app, client=("192.168.1.5", 50000))
    async with AsyncClient(transport=exact_transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/auth/status", headers={"X-API-Key": "adm_k"})).status_code == 200

    bad_cidr_transport = ASGITransport(app=api_mod.app, client=("bad_cidr/99", 50000))
    assert mw_mod.verify_api_key_request
    # Invalid IP in allowed_ips matching exact string via exception path inside loop
    req_bad_cidr = MagicMock(spec=Request)
    req_bad_cidr.client = SimpleNamespace(host="198.51.100.7")
    req_bad_cidr.headers = {"X-API-Key": "adm_k"}
    req_bad_cidr.url = SimpleNamespace(path="/api/v1/auth/status")
    req_bad_cidr.method = "GET"
    req_bad_cidr.query_params = {}
    req_bad_cidr.cookies = {}
    req_bad_cidr.state = SimpleNamespace()
    monkeypatch.setenv("DASHBOARD_ALLOWED_IPS", "not/a/cidr,198.51.100.7")
    assert (
        await mw_mod.verify_api_key_request(req_bad_cidr, AsyncMock(return_value=JSONResponse({"ok": True})))
    ).status_code == 200

    monkeypatch.setenv("DASHBOARD_ALLOWED_IPS", "10.0.0.0/24,192.168.1.5,bad_cidr/99,weird_host")
    del bad_cidr_transport

    blocked_transport = ASGITransport(app=api_mod.app, client=("203.0.113.10", 50000))
    async with AsyncClient(transport=blocked_transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/auth/status", headers={"X-API-Key": "adm_k"})).status_code == 403

    monkeypatch.delenv("DASHBOARD_ALLOWED_IPS", raising=False)
    monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
    async with AsyncClient(transport=blocked_transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/auth/status")).status_code == 403

    fake_req = MagicMock(spec=Request)
    fake_req.client = SimpleNamespace(host="weird_host")
    fake_req.headers = {"X-API-Key": "adm_k"}
    fake_req.url = SimpleNamespace(path="/api/v1/auth/status")
    fake_req.method = "GET"
    fake_req.query_params = {}
    fake_req.cookies = {}
    fake_req.state = SimpleNamespace()
    monkeypatch.setenv("DASHBOARD_ALLOWED_IPS", "weird_host")
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    resp = await mw_mod.verify_api_key_request(fake_req, AsyncMock(return_value=JSONResponse({"ok": True})))
    assert resp.status_code == 200

    monkeypatch.delenv("DASHBOARD_ALLOWED_IPS", raising=False)
    monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
    local_token = LocalAdminTokenManager.get_or_create_token()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_bad_hdr = await client.get("/api/v1/auth/status", headers={"X-API-Key": "wrong_local"})
        assert r_bad_hdr.status_code == 401

        r_bad_cookie = await client.get("/api/v1/auth/status", cookies={LOCAL_SESSION_COOKIE_NAME: "wrong_cookie"})
        assert r_bad_cookie.status_code == 200
        assert r_bad_cookie.json()["authenticated"] is False

        r_good_cookie = await client.get("/api/v1/auth/status", cookies={LOCAL_SESSION_COOKIE_NAME: local_token})
        assert r_good_cookie.status_code == 200
        assert r_good_cookie.json()["authenticated"] is True
        assert r_good_cookie.json()["auth_mode"] == "local_session"

        r_csrf_sfs = await client.post(
            "/api/v1/actions/unsuspend",
            cookies={LOCAL_SESSION_COOKIE_NAME: local_token},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert r_csrf_sfs.status_code == 403

        r_csrf_orig = await client.post(
            "/api/v1/actions/unsuspend",
            cookies={LOCAL_SESSION_COOKIE_NAME: local_token},
            headers={"Origin": "https://attacker.example"},
        )
        assert r_csrf_orig.status_code == 403

        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.DashboardTradingService.unsuspend_symbols",
            new_callable=AsyncMock,
            return_value=[],
        ):
            r_cookie_ok_post = await client.post(
                "/api/v1/actions/unsuspend",
                cookies={LOCAL_SESSION_COOKIE_NAME: local_token},
                headers={"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"},
                json={},
            )
            assert r_cookie_ok_post.status_code == 200

        r_no_cred = await client.get("/api/v1/auth/status")
        assert r_no_cred.status_code == 200
        assert r_no_cred.json()["authenticated"] is False

        r_unauth_protected = await client.get("/api/v1/overview")
        assert r_unauth_protected.status_code == 401

    repo_sim = tmp_path / "repo"
    (repo_sim / "pyproject.toml").parent.mkdir(parents=True, exist_ok=True)
    (repo_sim / "pyproject.toml").write_text("", encoding="utf-8")
    dist_dir = repo_sim / "frontend" / "dist"
    (dist_dir / "assets").mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<html>SPA</html>", encoding="utf-8")
    (dist_dir / "hello.txt").write_text("hi", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log(1);", encoding="utf-8")
    nested = repo_sim / "src" / "monika" / "interfaces" / "dashboard" / "api.py"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("", encoding="utf-8")

    assert mw_mod.resolve_frontend_dist(nested) == dist_dir
    assert mw_mod.resolve_frontend_dist(tmp_path / "no_repo" / "api.py").name == "dist"

    spa_app = FastAPI()
    mw_mod.mount_frontend_spa(spa_app, tmp_path / "absent_dist")
    mw_mod.mount_frontend_spa(spa_app, dist_dir)
    async with AsyncClient(transport=ASGITransport(app=spa_app), base_url="http://test") as spa_client:
        assert (await spa_client.get("/")).status_code == 200
        assert (await spa_client.get("/hello.txt")).text == "hi"
        assert (await spa_client.get("/some/unknown/route")).text == "<html>SPA</html>"
        assert (await spa_client.get("/api/missing")).status_code == 404


async def test_require_owner_dep_branches():
    assert auth_mod.require_owner_dep is require_owner_dep
    req_ok = SimpleNamespace(state=SimpleNamespace(authenticated=True))
    assert require_owner_dep(req_ok) is None

    for bad_state in (SimpleNamespace(), SimpleNamespace(authenticated=False), SimpleNamespace(authenticated=None)):
        with pytest.raises(Exception) as exc_unauth:
            require_owner_dep(SimpleNamespace(state=bad_state))
        assert exc_unauth.value.status_code == 401


# ---------------------------------------------------------------------------
# routes/common.py
# ---------------------------------------------------------------------------


async def test_routes_common_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_app = SimpleNamespace(state=SimpleNamespace(container=None))
    resolved = common_mod.resolve_dashboard_container(fake_app)
    assert fake_app.state.container is resolved
    assert common_mod.resolve_dashboard_container(fake_app) is resolved
    assert common_mod.resolve_dashboard_container(SimpleNamespace()) is not None
    assert common_mod.get_container(SimpleNamespace(app=fake_app)) is resolved
    assert common_mod._safe_json(None, default={"d": 1}) == {"d": 1}

    proxy = common_mod._dependencies
    proxy["alpha"] = 111
    assert proxy["alpha"] == 111
    assert list(proxy) == ["alpha"]
    assert len(proxy) == 1
    del proxy["alpha"]
    assert len(proxy) == 0
    with pytest.raises(KeyError):
        _ = proxy["missing"]
    with pytest.raises(KeyError):
        del proxy["missing"]

    assert common_mod.get_dashboard_dependency("missing_dep", container=resolved) is None
    assert common_mod.resolve_container_dependency(resolved, "x") is None
    assert common_mod.resolve_container_dependency(resolved, "x", module_getter=lambda k: f"m:{k}") == "m:x"
    assert common_mod._safe_json('{"a": 1}') == {"a": 1}
    assert common_mod._safe_json("{bad", default={}) == {}
    assert common_mod._safe_json("{bad") == "{bad"

    # set_dashboard_dependencies with non-set _DASHBOARD_KEYS_SLOT and without event_bus on agent
    resolved.register(common_mod._DASHBOARD_KEYS_SLOT, "corrupted")
    common_mod.set_dashboard_dependencies(container=resolved, agent=SimpleNamespace())

    common_mod.attach_dashboard_event_listeners(None)
    common_mod.attach_dashboard_event_listeners(SimpleNamespace(_dashboard_attached=True))

    subscribed: list[tuple[type, object]] = []

    class FakeBus:
        def subscribe(self, evt_cls, handler, priority=1):
            subscribed.append((evt_cls, handler))

    fake_bus = FakeBus()
    with patch("monika.interfaces.dashboard.routes.common.broadcast_live_event", new_callable=AsyncMock) as mock_bcast:
        common_mod.set_dashboard_dependencies(agent=SimpleNamespace(event_bus=fake_bus))
        assert len(subscribed) == 4
        from monika.core.contracts.plugin import (
            CircuitBreakerEvent,
            OrderStateChangedEvent,
            RiskBreachEvent,
            TickPriceEvent,
        )

        for evt_cls, handler in subscribed:
            if evt_cls is TickPriceEvent:
                await handler(SimpleNamespace(symbol="EURUSD", bid=1.1, ask=1.2, spread=0.1, timestamp="2026-01-01"))
            elif evt_cls is OrderStateChangedEvent:
                await handler(
                    SimpleNamespace(
                        order_id="1", symbol="EURUSD", old_state="a", new_state="b", details={}, timestamp="t"
                    )
                )
            elif evt_cls is CircuitBreakerEvent:
                await handler(
                    SimpleNamespace(component="llm", reason="r", is_active=True, cooldown_seconds=5, timestamp="t")
                )
            elif evt_cls is RiskBreachEvent:
                await handler(
                    SimpleNamespace(breach_type="dd", symbol="EURUSD", severity="high", details={}, timestamp="t")
                )
        assert mock_bcast.await_count == 4

    bad_bus = MagicMock()
    bad_bus._dashboard_attached = False
    bad_bus.subscribe.side_effect = RuntimeError("subscribe failed")
    common_mod.attach_dashboard_event_listeners(bad_bus)

    monkeypatch.chdir(tmp_path)
    (tmp_path / "profiles" / "alpha").mkdir(parents=True)
    (tmp_path / "profiles" / "alpha" / "settings.yaml").write_text("x: 1\n", encoding="utf-8")
    (tmp_path / "profiles" / "active_profile").write_text("alpha", encoding="utf-8")
    assert common_mod._get_settings_path().endswith("settings.yaml")

    (tmp_path / "profiles" / "active_profile").write_text("default", encoding="utf-8")
    assert common_mod._get_settings_path().endswith("settings.yaml")

    (tmp_path / "profiles" / "active_profile").write_text("nonexistent_prof", encoding="utf-8")
    assert common_mod._get_settings_path().endswith("settings.yaml")

    (tmp_path / "profiles" / "active_profile").unlink()
    (tmp_path / "profiles" / "active_profile").mkdir()
    assert common_mod._get_settings_path().endswith("settings.yaml")

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "settings.yaml").write_text("x: 1\n", encoding="utf-8")
    assert common_mod._get_settings_path() == str((tmp_path / "config" / "settings.yaml").resolve())


# ---------------------------------------------------------------------------
# system.py, tokens.py, uploads.py, mcp_server.py, plugins.py, backtest.py, benchmark.py
# ---------------------------------------------------------------------------


async def test_system_tokens_and_uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from monika.interfaces.dashboard.routes.system import _parse_iso_datetime

    assert _parse_iso_datetime(12345) is None
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")

    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        assert (await client.get("/api/v1/metrics")).status_code == 200
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_llm_quota_summary",
            new_callable=AsyncMock,
            return_value={
                "active_providers": ["gemini"],
                "providers": {"gemini": {"configured": True, "quota_type": "rate_limited"}},
                "slots": {
                    "gemini:flash": {"provider": "gemini", "tier": "flash", "used": 1, "remaining": 99, "max_rpd": 100},
                    "gemini:flash_lite": {
                        "provider": "gemini",
                        "tier": "flash_lite",
                        "used": 0,
                        "remaining": 100,
                        "max_rpd": 100,
                    },
                },
                "timestamp": "2026-01-01T00:00:00Z",
            },
        ):
            assert (await client.get("/api/v1/llm-quota")).status_code == 200
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_llm_quota_summary",
            new_callable=AsyncMock,
            side_effect=RuntimeError("quota err"),
        ):
            assert (await client.get("/api/v1/llm-quota")).status_code == 500
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_vix_history",
            new_callable=AsyncMock,
            return_value=[],
        ):
            assert (await client.get("/api/v1/vix")).status_code == 200
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_latest_brief",
            new_callable=AsyncMock,
            return_value={"status": "unavailable"},
        ):
            assert (await client.get("/api/v1/brief")).status_code == 200

        # local-session branches
        assert (await client.post("/api/v1/auth/local-session")).status_code == 403
        monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
        async with AsyncClient(transport=transport, base_url="http://test") as anon_c:
            assert (
                await anon_c.post("/api/v1/auth/local-session", headers={"Sec-Fetch-Site": "cross-site"})
            ).status_code == 403
            assert (
                await anon_c.post("/api/v1/auth/local-session", headers={"Origin": "https://evil.example"})
            ).status_code == 403
            r_ls = await anon_c.post("/api/v1/auth/local-session")
            assert r_ls.status_code == 200

        async with AsyncClient(
            transport=ASGITransport(app=api_mod.app, client=("198.51.100.99", 50000)),
            base_url="http://test",
        ) as remote_c:
            assert (await remote_c.post("/api/v1/auth/local-session")).status_code == 403

        from fastapi import HTTPException
        from monika.interfaces.dashboard.routes import system as system_mod

        remote_req = SimpleNamespace(client=SimpleNamespace(host="198.51.100.99"), headers={})
        with pytest.raises(HTTPException) as exc_rem:
            await system_mod.create_local_admin_session(remote_req)
        assert exc_rem.value.status_code == 403

        # shutdown fallback os.kill path & mark_clean_shutdown error path
        monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
        api_mod.app.state.shutdown_event = None
        api_mod.app.state.server = None
        with (
            patch(
                "monika.application.agent.task_registry.mark_clean_shutdown",
                side_effect=RuntimeError("flag err"),
            ),
            patch("os.kill") as mock_kill,
        ):
            r_sd = await client.post("/api/v1/actions/shutdown", headers={"X-API-Key": "adm_k"})
            assert r_sd.status_code == 200
            await asyncio.sleep(0.55)
            mock_kill.assert_called_once()

        ev_sd = asyncio.Event()
        srv_sd = SimpleNamespace(should_exit=False)
        api_mod.app.state.shutdown_event = ev_sd
        api_mod.app.state.server = srv_sd
        r_sd_ev = await client.post("/api/v1/actions/shutdown", headers={"X-API-Key": "adm_k"})
        assert r_sd_ev.status_code == 200
        await asyncio.sleep(0.55)
        assert ev_sd.is_set() is True
        assert srv_sd.should_exit is True
        api_mod.app.state.shutdown_event = None
        api_mod.app.state.server = None

        # tokens endpoints
        with (
            patch(
                "monika.application.analytics.token_auditor.TokenAuditor.get_summary",
                new_callable=AsyncMock,
                return_value={"total_tokens": 0, "total_cost_usd": 0.0},
            ),
            patch(
                "monika.application.analytics.token_auditor.TokenAuditor.get_role_breakdown",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "monika.application.analytics.token_auditor.TokenAuditor.get_subsystem_breakdown",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "monika.application.analytics.token_auditor.TokenAuditor.get_symbol_breakdown",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "monika.application.analytics.token_auditor.TokenAuditor.get_recent_logs",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            assert (await client.get("/api/v1/tokens/summary")).status_code == 200
            assert (await client.get("/api/v1/tokens/roles")).status_code == 200
            assert (await client.get("/api/v1/tokens/subsystems")).status_code == 200
            assert (await client.get("/api/v1/tokens/symbols")).status_code == 200
            assert (await client.get("/api/v1/tokens/recent")).status_code == 200

        # uploads endpoints
        r_empty = await client.post(
            "/api/v1/uploads",
            files={"file": ("empty.png", BytesIO(b""), "image/png")},
        )
        assert r_empty.status_code == 400

        monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 5)
        r_big = await client.post(
            "/api/v1/uploads",
            files={"file": ("big.png", BytesIO(b"1234567"), "image/png")},
        )
        assert r_big.status_code == 413

        monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 1024 * 1024)
        with patch.object(uploads_mod, "store_validated_upload", side_effect=ValueError("bad format")):
            assert (
                await client.post("/api/v1/uploads", files={"file": ("x.png", BytesIO(b"abc"), "image/png")})
            ).status_code == 400
        with patch.object(uploads_mod, "store_validated_upload", side_effect=RuntimeError("corrupt")):
            assert (
                await client.post("/api/v1/uploads", files={"file": ("x.png", BytesIO(b"abc"), "image/png")})
            ).status_code == 400
        with patch.object(
            uploads_mod,
            "store_validated_upload",
            return_value={
                "upload_id": "up-1",
                "locator": "spill://up-1",
                "mime_type": "image/png",
                "bytes_total": 3,
                "width": 10,
                "height": 10,
                "sha256": "deadbeef",
            },
        ):
            r_up_ok = await client.post("/api/v1/uploads", files={"file": ("x.png", BytesIO(b"abc"), "image/png")})
            assert r_up_ok.status_code == 200


async def test_mcp_plugins_backtest_benchmark(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    transport = ASGITransport(app=api_mod.app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test", headers={"X-API-Key": "adm_k"}) as client:
        # mcp_server
        with (
            patch(
                "monika.interfaces.dashboard.routes.mcp_server.ObservabilityQueryService.get_mcp_dispatcher"
            ) as mock_get_disp,
            patch(
                "monika.interfaces.dashboard.routes.mcp_server.ObservabilityQueryService.reset_mcp_dispatcher"
            ) as mock_rst_disp,
        ):
            fake_disp = MagicMock()
            fake_disp.get_tool_list.return_value = [{"name": "t1"}]
            fake_disp.handle_request = AsyncMock(return_value={"jsonrpc": "2.0", "id": 1, "result": {}})
            mock_get_disp.return_value = fake_disp

            assert mcp_mod.get_dispatcher() is fake_disp
            mcp_mod.McpDispatcherRuntime.reset()
            mock_rst_disp.assert_called_once()

            r_tools = await client.get("/api/v1/mcp/tools")
            assert r_tools.status_code == 200 and r_tools.json()["count"] == 1

            r_bad_json = await client.post(
                "/api/v1/mcp/messages", content=b"{bad", headers={"Content-Type": "application/json"}
            )
            assert r_bad_json.status_code == 400

            q_ok: asyncio.Queue = asyncio.Queue(maxsize=2)
            mcp_mod._active_mcp_sessions["s1"] = q_ok
            r_q = await client.post("/api/v1/mcp/messages?sessionId=s1", json={"jsonrpc": "2.0", "id": 1})
            assert r_q.status_code == 202

            q_full: asyncio.Queue = asyncio.Queue(maxsize=1)
            q_full.put_nowait({"already": "full"})
            mcp_mod._active_mcp_sessions["sfull"] = q_full
            r_full = await client.post("/api/v1/mcp/messages?sessionId=sfull", json={"jsonrpc": "2.0", "id": 1})
            assert r_full.status_code == 202

            r_direct = await client.post("/api/v1/mcp/messages", json={"jsonrpc": "2.0", "id": 1})
            assert r_direct.status_code == 200

            fake_disp.handle_request = AsyncMock(return_value=None)
            r_notif = await client.post("/api/v1/mcp/messages", json={"jsonrpc": "2.0", "method": "notify"})
            assert r_notif.status_code == 204
            r_notif_sse = await client.post(
                "/api/v1/mcp/messages?sessionId=s1", json={"jsonrpc": "2.0", "method": "notify"}
            )
            assert r_notif_sse.status_code == 202

            # SSE max sessions 503
            mcp_mod._active_mcp_sessions.clear()
            for i in range(mcp_mod.MAX_ACTIVE_MCP_SESSIONS):
                mcp_mod._active_mcp_sessions[f"dummy-{i}"] = asyncio.Queue()
            assert (await client.get("/api/v1/mcp/sse")).status_code == 503
            mcp_mod._active_mcp_sessions.clear()

            # SSE event generator direct exercise (message -> timeout keepalive -> disconnect)
            fake_req = MagicMock(spec=Request)
            fake_req.state = SimpleNamespace(authenticated=True)
            fake_req.is_disconnected = AsyncMock(side_effect=[False, False, True])
            sse_resp = await mcp_mod.mcp_sse_endpoint(fake_req)
            sid = next(iter(mcp_mod._active_mcp_sessions))
            mcp_mod._active_mcp_sessions[sid].put_nowait({"hello": "world"})
            real_wait_for = asyncio.wait_for

            async def _fast_timeout(coro, timeout=None):
                if isinstance(timeout, (int, float)) and timeout >= 10.0:
                    coro.close()
                    raise asyncio.TimeoutError()
                return await real_wait_for(coro, timeout=timeout)

            gen = sse_resp.body_iterator
            chunks = [await gen.__anext__(), await gen.__anext__()]
            with patch("asyncio.wait_for", side_effect=_fast_timeout):
                chunks.append(await gen.__anext__())
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()
            assert "event: endpoint" in chunks[0]
            assert "event: message" in chunks[1]
            assert "keep-alive" in chunks[2]

        # plugins error & uninstall branches
        with patch(
            "monika.interfaces.dashboard.routes.plugins.list_all_plugins_status", side_effect=RuntimeError("db")
        ):
            assert (await client.get("/api/v1/plugins")).status_code == 500
        with patch("monika.interfaces.dashboard.routes.plugins.get_community_catalog", side_effect=RuntimeError("net")):
            assert (await client.get("/api/v1/plugins/catalog")).status_code == 500
        with patch("monika.interfaces.dashboard.routes.plugins.toggle_plugin_state", return_value=(False, "nope")):
            r_tog = await client.post("/api/v1/plugins/toggle", json={"plugin_id": "x", "enabled": True})
            assert r_tog.json()["status"] == "error"
        with (
            patch("monika.interfaces.dashboard.routes.plugins.toggle_plugin_state", return_value=(True, "ok")),
            patch("monika.interfaces.dashboard.routes.plugins.list_all_plugins_status", return_value=[]),
            patch("monika.interfaces.dashboard.routes.plugins.broadcast_live_event", side_effect=RuntimeError("ws")),
        ):
            assert (
                await client.post("/api/v1/plugins/toggle", json={"plugin_id": "x", "enabled": True})
            ).status_code == 200
        with (
            patch("monika.interfaces.dashboard.routes.plugins.validate_package_spec", return_value=(True, "")),
            patch("monika.interfaces.dashboard.routes.plugins.run_pip_install", return_value=(True, "ok")),
            patch("monika.interfaces.dashboard.routes.plugins.list_all_plugins_status", return_value=[]),
            patch("monika.interfaces.dashboard.routes.plugins.broadcast_live_event", side_effect=RuntimeError("ws")),
        ):
            assert (
                await client.post("/api/v1/plugins/install", json={"package_name": "monika-plugin-a"})
            ).status_code == 200
        assert (await client.post("/api/v1/plugins/uninstall", json={"package_name": "bad;rm"})).status_code == 400
        with (
            patch("monika.interfaces.dashboard.routes.plugins.validate_package_spec", return_value=(True, "")),
            patch("monika.interfaces.dashboard.routes.plugins.run_pip_uninstall", return_value=(True, "removed")),
            patch("monika.interfaces.dashboard.routes.plugins.list_all_plugins_status", return_value=[]),
            patch("monika.interfaces.dashboard.routes.plugins.broadcast_live_event", side_effect=RuntimeError("ws")),
        ):
            assert (
                await client.post("/api/v1/plugins/uninstall", json={"package_name": "monika-plugin-a"})
            ).status_code == 200

        # backtest missing branches
        with patch(
            "monika.interfaces.dashboard.routes.backtest.BacktestService.get_run_details",
            new_callable=AsyncMock,
            return_value=None,
        ):
            assert (await client.get("/api/v1/backtest/runs/99999")).status_code == 404
        with patch(
            "monika.interfaces.dashboard.routes.backtest.BacktestService.execute_backtest",
            new_callable=AsyncMock,
            return_value=7,
        ):
            await backtest_mod._execute_background_backtest(7, "full", 10000.0, 6)
        with patch(
            "monika.interfaces.dashboard.routes.backtest.BacktestService.execute_backtest",
            new_callable=AsyncMock,
            side_effect=RuntimeError("fail"),
        ):
            await backtest_mod._execute_background_backtest(7, "full", 10000.0, 6)

        # benchmark all endpoints & fallbacks
        with (
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.list_tasks",
                return_value={"total": 0, "tasks": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.list_models",
                return_value={"models": [], "tiers": {}, "router_matrix": {}},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.list_runs",
                new_callable=AsyncMock,
                return_value={"total": 0, "runs": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.get_run_detail",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.compare_task",
                new_callable=AsyncMock,
                return_value={"task_id": "t1", "total_evaluations": 0, "comparisons": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.get_quadrant",
                new_callable=AsyncMock,
                return_value={"run_id": 1, "points": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.get_leaderboard",
                new_callable=AsyncMock,
                return_value={"run_id": None, "leaderboard": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.prepare_run_params",
                return_value={
                    "tasks": ["t1"],
                    "models": ["m1"],
                    "judge_model": "j",
                    "reference_model": "r",
                    "use_fixtures": True,
                },
            ),
            patch("fastapi.BackgroundTasks.add_task"),
        ):
            assert (await client.get("/api/v1/benchmark/tasks")).status_code == 200
            assert (await client.get("/api/v1/benchmark/models")).status_code == 200
            assert (await client.get("/api/v1/benchmark/runs")).status_code == 200
            assert (await client.get("/api/v1/benchmark/runs/1")).status_code == 404
            assert (await client.get("/api/v1/benchmark/compare?task_id=t1")).status_code == 200
            assert (await client.get("/api/v1/benchmark/quadrant/1")).status_code == 200
            assert (await client.get("/api/v1/benchmark/leaderboard")).status_code == 200
            assert (await client.post("/api/v1/benchmark/run", json={"task_id": "t1"})).status_code == 200

        with (
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.get_run_detail",
                new_callable=AsyncMock,
                return_value={"run": {"id": 1, "status": "completed"}, "results": []},
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.list_runs",
                new_callable=AsyncMock,
                side_effect=RuntimeError("no tbl"),
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.compare_task",
                new_callable=AsyncMock,
                side_effect=RuntimeError("no tbl"),
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.get_leaderboard",
                new_callable=AsyncMock,
                side_effect=RuntimeError("no tbl"),
            ),
            patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.execute_benchmark",
                new_callable=AsyncMock,
            ),
        ):
            assert (await client.get("/api/v1/benchmark/runs/1")).status_code == 200
            assert (await client.get("/api/v1/benchmark/runs")).json() == {"total": 0, "runs": []}
            assert (await client.get("/api/v1/benchmark/compare?task_id=t1")).json()["total_evaluations"] == 0
            assert (await client.get("/api/v1/benchmark/leaderboard")).json() == {"run_id": None, "leaderboard": []}
            await benchmark_mod._execute_background_benchmark(["t1"], ["m1"], None, "j", "r", 2, None, True)
            # Direct calls hitting non-int Query defaults
            fake_req = SimpleNamespace(state=SimpleNamespace(authenticated=True))
            list_runs_fn = benchmark_mod.list_benchmark_runs
            compare_fn = benchmark_mod.compare_task_benchmarks
            with patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.list_runs",
                new_callable=AsyncMock,
                return_value={"total": 0, "runs": []},
            ):
                await list_runs_fn(fake_req, limit=Query(default="bad"), offset=Query(default="bad"))
            with patch(
                "monika.application.services.benchmark_query_service.BenchmarkQueryService.compare_task",
                new_callable=AsyncMock,
                return_value={"task_id": "t1", "total_evaluations": 0, "comparisons": []},
            ):
                await compare_fn(fake_req, task_id="t1", limit=Query(default="bad"))


@pytest.mark.asyncio
async def test_antigravity_profiles_endpoint_rbac_and_status(monkeypatch: pytest.MonkeyPatch) -> None:
    from httpx import ASGITransport, AsyncClient
    from monika.interfaces.dashboard import api as api_mod

    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_k")
    transport = ASGITransport(app=api_mod.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated blocked when API key configured
        r_unauth = await client.get("/api/v1/antigravity/profiles")
        assert r_unauth.status_code == 401

        # Authenticated owner allowed
        with patch(
            "monika.application.services.dashboard_query_service.DashboardQueryService.get_antigravity_profiles_summary",
            new_callable=AsyncMock,
            return_value={
                "bridge_running": True,
                "bridge_healthy": True,
                "bridge_version": "3.0.0",
                "default_profile": "default",
                "profiles": [
                    {
                        "profile_id": "default",
                        "auth_method": "oauth-personal",
                        "storage_mode": "isolated_file",
                        "enabled": True,
                        "healthy": True,
                        "authenticated": True,
                        "auth_halted": False,
                        "tier": "Google AI Pro",
                        "active_sessions": 0,
                        "max_concurrent": 2,
                        "cooldown_remaining": 0.0,
                        "message": "ok",
                    }
                ],
                "timestamp": "2026-11-25T00:00:00+00:00",
            },
        ):
            r_vw = await client.get("/api/v1/antigravity/profiles", headers={"X-API-Key": "adm_k"})
            assert r_vw.status_code == 200
            body = r_vw.json()
            assert body["bridge_running"] is True
            assert body["bridge_healthy"] is True
            assert body["bridge_version"] == "3.0.0"
            assert body["profiles"][0]["profile_id"] == "default"
            assert body["profiles"][0]["storage_mode"] == "isolated_file"

        # Service returns offline fallback cleanly when bridge health fails
        from monika.application.services.dashboard_query_service import DashboardQueryService

        with patch(
            "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
            side_effect=RuntimeError("probe fail"),
        ):
            offline_summary = await DashboardQueryService.get_antigravity_profiles_summary()
            assert offline_summary["bridge_running"] is False
            assert offline_summary["bridge_healthy"] is False

        # Cover load_settings error, live profile mapping, and non-dict health fallback
        with (
            patch("monika.core.config.settings.load_settings", side_effect=RuntimeError("cfg err")),
            patch(
                "monika.application.services.dashboard_query_service.resolve_port",
                return_value=SimpleNamespace(
                    check_antigravity_bridge_health=lambda: {
                        "running": True,
                        "healthy": True,
                        "version": "3.0.0",
                        "profiles": {
                            "default": {
                                "auth_method": "oauth-personal",
                                "storage_mode": "isolated_file",
                                "enabled": True,
                                "healthy": True,
                                "authenticated": True,
                                "auth_halted": False,
                                "tier": "Google AI Pro",
                                "active_sessions": 1,
                                "max_concurrent": 2,
                                "cooldown_remaining": 0.0,
                                "message": "ok",
                            }
                        },
                    }
                ),
            ),
        ):
            live_summary = await DashboardQueryService.get_antigravity_profiles_summary()
            assert live_summary["bridge_running"] is True
            assert live_summary["profiles"][0]["healthy"] is True

        with patch(
            "monika.application.services.dashboard_query_service.resolve_port",
            return_value=SimpleNamespace(check_antigravity_bridge_health=lambda: None),
        ):
            non_dict_summary = await DashboardQueryService.get_antigravity_profiles_summary()
            assert non_dict_summary["bridge_running"] is False
