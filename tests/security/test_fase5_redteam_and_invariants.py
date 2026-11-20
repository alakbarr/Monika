# ==============================================================================
# File: tests/security/test_fase5_redteam_and_invariants.py
# Description: Red-team security regression tests + Hypothesis property-based
# invariants covering Fase 5 hardening (Browser/SSRF Proxy, MCP, Sandboxes,
# TimesFM fail-closed neural gating, Failover Skipper, Token Headroom).
# ==============================================================================

from __future__ import annotations

import base64
from datetime import datetime, timezone
import inspect
from pathlib import Path

from hypothesis import given, settings as hyp_settings, strategies as st
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.infrastructure.browser.playwright_controller import BrowserSessionError, _validate_browser_url
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy, resolve_and_validate_host
from monika.infrastructure.database.domain_models.base import Base
from monika.infrastructure.mcp.servers.filesystem_server import FilesystemMcpServer
from monika.infrastructure.ml.timesfm.quantiles import generate_statistical_quantiles
from monika.infrastructure.ml.timesfm.repository import save_neural_forecast
from monika.infrastructure.providers.backend_identity import (
    BackendIdentity,
    FailoverCandidateSkipper,
    FailureScope,
)
from monika.infrastructure.providers.capabilities import resolve_effective_max_tokens
from monika.infrastructure.sandboxes.base import BaseTerminalBackend
from monika.infrastructure.sandboxes.docker_backend import (
    DockerTerminalBackend,
    _normalize_container_path,
    _sanitize_container_env,
)
from monika.infrastructure.sandboxes.local_backend import LocalTerminalBackend
from monika.infrastructure.sandboxes.pty_bridge import PtySession


# ---------------------------------------------------------------------------
# 1. Browser & SSRF Enforcing Proxy Zero-Trust Guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_browser_and_ssrf_proxy_zero_trust_denials():
    for bad_url in (
        "",
        "file:///etc/passwd",
        "javascript:alert(document.cookie)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://1.1.1.1/file",
        "http://127.0.0.1:8877/health",
        "http://localhost/metrics",
        "http://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(BrowserSessionError):
            await _validate_browser_url(bad_url)

    for bad_host, bad_port in (
        ("localhost", 443),
        ("sub.localhost", 80),
        ("127.0.0.1", 443),
        ("10.0.0.5", 443),
        ("93.184.216.34", 22),
        ("93.184.216.34", 8877),
    ):
        with pytest.raises(PermissionError):
            await resolve_and_validate_host(bad_host, bad_port)

    proxy = SSRFEnforcingProxy(require_auth=True)
    port = await proxy.start()
    try:
        assert port > 0
        assert proxy.proxy_url == f"http://127.0.0.1:{port}"
        assert proxy._check_proxy_auth({}) is False
        wrong_token = base64.b64encode(b"monika:wrong").decode("ascii")
        assert proxy._check_proxy_auth({"proxy-authorization": f"Basic {wrong_token}"}) is False
        valid_token = base64.b64encode(f"{proxy.username}:{proxy.password}".encode("utf-8")).decode("ascii")
        assert proxy._check_proxy_auth({"proxy-authorization": f"Basic {valid_token}"}) is True
    finally:
        await proxy.stop()


# ---------------------------------------------------------------------------
# 2. Filesystem MCP Hardening
# ---------------------------------------------------------------------------


def test_filesystem_mcp_blocks_traversal_secrets_protected_segments_and_ro(tmp_path: Path):
    notes_dir = tmp_path / "notes"
    notes_dir.mkdir()
    note = notes_dir / "plan.md"
    note.write_text("# Daily Plan\nHold above support.", encoding="utf-8")

    (tmp_path / ".env").write_text("SECRET_KEY=123", encoding="utf-8")
    (tmp_path / "my_secret.txt").write_text("do-not-read", encoding="utf-8")
    (tmp_path / "data.db").write_text("sqlite", encoding="utf-8")
    sec_dir = tmp_path / "core" / "security"
    sec_dir.mkdir(parents=True)
    (sec_dir / "guard.py").write_text("pass", encoding="utf-8")

    ro_srv = FilesystemMcpServer(root_dir=tmp_path, read_only=True)
    ok = ro_srv.handle_tool_call("fs_read_file", {"path": "notes/plan.md"})
    assert "Hold above support." in ok["content"]

    assert "fs_write_file" not in {t["name"] for t in ro_srv.get_tool_definitions()}
    with pytest.raises(PermissionError, match="--read-only"):
        ro_srv.handle_tool_call("fs_write_file", {"path": "notes/new.md", "content": "x"})

    rw_srv = FilesystemMcpServer(root_dir=tmp_path, read_only=False)
    for blocked in (
        "../outside.txt",
        ".env",
        "my_secret.txt",
        "data.db",
        "core/security/guard.py",
        r"\\.\pipe\docker_engine",
    ):
        with pytest.raises(PermissionError):
            rw_srv.handle_tool_call("fs_read_file", {"path": blocked})
        with pytest.raises(PermissionError):
            rw_srv.handle_tool_call("fs_write_file", {"path": blocked, "content": "pwn"})


# ---------------------------------------------------------------------------
# 3. Sandboxes (PTY, Docker, Base ABC, Local confinement)
# ---------------------------------------------------------------------------


class _DummyStdin:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.writes.append(data)

    async def drain(self) -> None:
        return None


@pytest.mark.asyncio
async def test_pty_session_blocks_esc_smuggling_tab_desync_and_hardline_commands():
    stdin = _DummyStdin()
    proc = type("_Proc", (), {"stdin": stdin})()
    session = PtySession(session_id="sec-test-1", created_at=0.0, last_active=0.0, process=proc)

    # Unrecognized OSC ESC sequence dropped
    await session.write_input("\x1b]0;pwn\x07")
    assert stdin.writes == []

    # Tab desync character dropped
    await session.write_input("rm\t")
    assert stdin.writes == []

    # Safe CSI cursor sequence permitted
    await session.write_input("\x1b[A")
    assert stdin.writes == [b"\x1b[A"]
    stdin.writes.clear()

    # Hardline blocked command aborts line with Ctrl+C (\x03) instead of executing \n
    await session.write_input("rm -rf /\n")
    assert b"rm -rf /\n" not in stdin.writes
    assert stdin.writes[-1] == b"\x03"


def test_docker_and_local_sandbox_security_and_abc_contract(tmp_path: Path):
    assert inspect.isabstract(BaseTerminalBackend)
    incomplete_cls = type("_IncompleteBackend", (BaseTerminalBackend,), {})
    with pytest.raises(TypeError):
        incomplete_cls()

    local = LocalTerminalBackend(default_cwd=str(tmp_path), workspace_root=str(tmp_path))
    assert isinstance(local, BaseTerminalBackend)
    with pytest.raises((PermissionError, ValueError)):
        local.write_file(str(tmp_path.parent / "escape.txt"), "bad")

    # Docker argument injection & token checks
    with pytest.raises(ValueError):
        DockerTerminalBackend(image="--privileged")
    with pytest.raises(ValueError):
        DockerTerminalBackend(memory_limit="-1g")
    with pytest.raises(ValueError):
        DockerTerminalBackend(container_name_or_id="bad;name")

    clean_env = _sanitize_container_env(
        {
            "SAFE_VAR": "123",
            "LD_PRELOAD": "/tmp/evil.so",
            "OPENAI_API_KEY": "sk-secret",
            "BAD-KEY": "nope",
        }
    )
    assert clean_env == {"SAFE_VAR": "123"}

    with pytest.raises(ValueError):
        _normalize_container_path("/etc/passwd", require_writable_root=True)
    with pytest.raises(ValueError):
        _normalize_container_path("/work/../../etc/shadow", require_writable_root=True)
    assert _normalize_container_path("out.txt", require_writable_root=True).replace("\\", "/") == "/work/out.txt"

    backend = DockerTerminalBackend(container_name_or_id="monika_test_box")
    flags = backend._hardened_run_flags("monika-sandbox-test")
    for required_flag in (
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "65534:65534",
    ):
        assert required_flag in flags


# ---------------------------------------------------------------------------
# 4. TimesFM Fail-Closed Neural Persistence Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timesfm_save_neural_forecast_rejects_fallback_flag():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as session:
        synthetic_payload = {
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "generated_at": datetime.now(timezone.utc),
            "horizon_steps": 4,
            "quantiles": {"q10": [2600.0] * 4, "q50": [2610.0] * 4, "q90": [2620.0] * 4},
            "expected_range": 20.0,
            "quantile_skew": 0.0,
            "volatility_expansion_ratio": 1.0,
            "is_fallback": True,
        }
        with pytest.raises(ValueError, match="Refusing to persist synthetic statistical fallback"):
            await save_neural_forecast(session, synthetic_payload)
    await engine.dispose()


# ---------------------------------------------------------------------------
# 5. Hypothesis Property-Based Invariants
# ---------------------------------------------------------------------------


@hyp_settings(max_examples=40)
@given(
    budget=st.sampled_from([0, 1024, 2048, 4096, 8192, 16384]),
    requested=st.integers(min_value=256, max_value=32768),
    headroom=st.integers(min_value=1024, max_value=8192),
)
def test_property_effective_max_tokens_bounds_and_headroom(budget: int, requested: int, headroom: int):
    eff = resolve_effective_max_tokens(
        model_name="claude-sonnet-5-5",
        provider_name="anthropic",
        requested_max_tokens=requested,
        thinking_budget=budget,
        min_answer_headroom=headroom,
    )
    assert eff >= 256
    if budget == 0:
        if requested <= 8192:
            assert eff == requested
    else:
        assert eff >= min(budget + headroom, 65536)

    # Provider ceiling invariant (DeepSeek direct capped at 8192)
    ds_eff = resolve_effective_max_tokens(
        model_name="deepseek-chat",
        provider_name="deepseek",
        requested_max_tokens=requested,
        thinking_budget=budget,
    )
    assert 1 <= ds_eff <= 8192


@hyp_settings(max_examples=30)
@given(
    paid_model=st.sampled_from(["openai/gpt-5", "anthropic/claude-opus-4", "google/gemini-3.1-pro-preview"]),
    free_model=st.sampled_from(["openrouter/free", "meta-llama/llama-4-maverick:free"]),
    secret_key=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=8, max_size=24),
)
def test_property_failover_skipper_spares_free_on_billing_blackout(
    paid_model: str,
    free_model: str,
    secret_key: str,
):
    skipper = FailoverCandidateSkipper(ttl_seconds=120.0)
    paid_id = BackendIdentity.create(
        "openrouter", paid_model, api_key=secret_key, endpoint_url="https://openrouter.ai/api/v1"
    )
    free_id = BackendIdentity.create(
        "openrouter", free_model, api_key=secret_key, endpoint_url="https://openrouter.ai/api/v1"
    )

    skipper.record_failure(paid_id, FailureScope.CREDENTIAL, billing_only=True)
    assert skipper.should_skip(paid_id)[0] is True
    assert skipper.should_skip(free_id)[0] is False

    # True auth revocation (billing_only=False) skips both
    skipper.record_failure(paid_id, FailureScope.CREDENTIAL, billing_only=False)
    assert skipper.should_skip(free_id)[0] is True

    # Success clears credential blackout
    skipper.record_success(paid_id)
    assert skipper.should_skip(paid_id)[0] is False
    assert skipper.should_skip(free_id)[0] is False


@hyp_settings(max_examples=25)
@given(
    base_price=st.floats(min_value=1.05, max_value=5000.0, allow_nan=False, allow_infinity=False),
    horizon=st.integers(min_value=1, max_value=24),
)
def test_property_statistical_quantiles_monotonic_per_horizon(base_price: float, horizon: int):
    df = pd.DataFrame({"close": [base_price * (1.0 + 0.001 * ((i % 5) - 2)) for i in range(60)]})
    q = generate_statistical_quantiles(df, covariates=None, horizon_steps=horizon, symbol="EURUSD")
    keys = ["q10", "q20", "q30", "q40", "q50", "q60", "q70", "q80", "q90"]
    assert all(len(q[k]) == horizon for k in keys)
    for step in range(horizon):
        vals = [q[k][step] for k in keys]
        assert vals == sorted(vals), f"Quantile crossing at step {step}: {vals}"
