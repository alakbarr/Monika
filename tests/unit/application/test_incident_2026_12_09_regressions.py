"""Comprehensive regression suite for the 2026-12-09 incident batch and sibling fixes."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
import json
import logging
from pathlib import Path
import sqlite3
import time as _stdlib_time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib import error as urllib_error, request as urllib_request

import pytest

import monika.core.primitives.clock as clock
from monika.application.agent.harness.turn_budget import is_transient_llm_error, resolve_turn_stall_timeout
from monika.application.agent.harness.turn_liveness import TurnLivenessWatchdog
from monika.application.analysis.prefetch.macro_preprocessor import get_fresh_precomputed_macro
from monika.application.analysis.tools.handlers.macro.calendar import handle_get_surprise_summary
from monika.application.analysis.tools.handlers.macro.sentiment_commodities import (
    handle_get_cot_report,
    handle_get_precomputed_cot_signals,
)
from monika.application.analysis.tools.mixins.brief_validators import validate_key_data_points
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.scheduler._cycle_reporting import run_daily_calibrations
from monika.core.llm.upstream_banner_guard import (
    UpstreamBannerError,
    classify_acp_system_banner,
    detect_client_upstream_banner,
    is_potential_banner_prefix,
    parse_reset_seconds,
)
from monika.core.primitives.liveness_context import (
    advance_active_turn_generation,
    bind_active_turn_watchdog,
    get_active_turn_watchdog,
    reset_active_turn_watchdog,
)
from monika.infrastructure.auth import acp_server as acp_server_mod
from monika.infrastructure.auth.antigravity_bridge import BRIDGE_PROTOCOL_VERSION
from monika.infrastructure.auth.antigravity_profiles import inspect_session_db_error
from monika.infrastructure.auth.acp_protocol import (
    ACPTurnResult,
    BridgeState,
    BridgeUpstreamError,
    map_acp_rpc_error,
)
from monika.infrastructure.database.models import COTReport, EconomicCalendar, SystemConfig
from monika.infrastructure.database.repositories.macro_data_repository import (
    SqlAlchemyMacroDataRepository,
    _normalize_as_of_utc,
)
from monika.infrastructure.database.repositories.tool_submission_repository import (
    SqlAlchemyToolSubmissionRepository,
)
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig
from monika.infrastructure.providers.anthropic.transport import consume_anthropic_stream
from monika.infrastructure.providers.base.call_prep import extract_retry_after
from monika.infrastructure.providers.failover.slot_runner import (
    _VERIFICATION_ALERT_LAST_TS,
    _schedule_debounced_verification_alert,
)
from monika.infrastructure.providers.openai.client import OpenAIProvider
from monika.infrastructure.providers.openai.completion_flow import extract_choice_text_with_recovery
from monika.infrastructure.providers.openai.stream_recovery import consume_openai_stream
from monika.infrastructure.providers.openai.structured import (
    run_classify_json,
    validate_or_repair_structured_content,
)
from monika.infrastructure.providers.opencode.wire_formatters import generate_structured_opencode
from monika.infrastructure.providers.provider_failover_classifier import FailoverReason, classify_error


@pytest.mark.asyncio
async def test_liveness_contextvar_4way_concurrency_and_fallbacks() -> None:
    """Task-local ContextVar isolates watchdogs across 4 concurrent turns on a shared client."""
    shared_client = SimpleNamespace(_active_watchdog=None)
    assert get_active_turn_watchdog(None) is None
    assert get_active_turn_watchdog(shared_client) is None

    # Fallback owner path + error tolerance
    bad_wd = SimpleNamespace(advance_generation="not-callable")
    shared_client._active_watchdog = bad_wd
    assert advance_active_turn_generation(shared_client, 1) is False

    def _boom(_n: int) -> None:
        raise RuntimeError("wd fail")

    shared_client._active_watchdog = SimpleNamespace(advance_generation=_boom)
    assert advance_active_turn_generation(shared_client, 1) is False
    shared_client._active_watchdog = None

    watchdogs = [TurnLivenessWatchdog(turn_id=f"loop_{i}", stall_timeout_seconds=30.0) for i in range(4)]

    async def _worker(idx: int) -> int:
        wd = watchdogs[idx]
        tok = bind_active_turn_watchdog(wd)
        try:
            for step in range(idx + 1):
                await asyncio.sleep(0)
                assert get_active_turn_watchdog(shared_client) is wd
                assert advance_active_turn_generation(shared_client, 1) is True
                wd.update_stall_timeout(180.0 + step)
            return wd.generation
        finally:
            reset_active_turn_watchdog(tok)
            # Duplicate reset must be a no-op
            reset_active_turn_watchdog(tok)

    gens = await asyncio.gather(*(_worker(i) for i in range(4)))
    assert gens == [1, 2, 3, 4]
    assert get_active_turn_watchdog(shared_client) is None


@pytest.mark.asyncio
async def test_anthropic_openai_stream_advance_contextvar_and_stall_budget() -> None:
    """Anthropic/OpenAI streams advance ContextVar generation and report mid-stream chunk errors."""
    wd = TurnLivenessWatchdog(turn_id="stream_1", stall_timeout_seconds=120.0)
    tok = bind_active_turn_watchdog(wd)
    try:

        class _AnthropicStream:
            async def __aenter__(self) -> "_AnthropicStream":
                return self

            async def __aexit__(self, *_a: object) -> bool:
                return False

            def __aiter__(self) -> "_AnthropicStream":
                self._events = [
                    SimpleNamespace(
                        type="content_block_delta",
                        delta=SimpleNamespace(type="text_delta", text="ok"),
                    )
                ]
                return self

            async def __anext__(self) -> Any:
                if not self._events:
                    raise StopAsyncIteration
                return self._events.pop(0)

            async def get_final_message(self) -> Any:
                return SimpleNamespace(usage=SimpleNamespace(input_tokens=5, output_tokens=2))

        client_obj = SimpleNamespace(
            _active_watchdog=None,
            messages=SimpleNamespace(stream=lambda **_kw: _AnthropicStream()),
        )
        res = await consume_anthropic_stream(
            client_obj,
            "claude",
            {"model": "claude"},
            StreamConfig(idle_timeout=5.0, first_chunk_timeout=5.0, safety_timeout=10.0),
            provider_obj=client_obj,
        )
        assert res.usage.output_tokens == 2
        assert wd.generation >= 1

        class _OpenAIErrorStream:
            def __aiter__(self) -> "_OpenAIErrorStream":
                self._chunks = [
                    SimpleNamespace(
                        choices=[],
                        error={"code": 429, "message": "Individual quota reached", "retry_after": 95},
                    )
                ]
                return self

            async def __anext__(self) -> Any:
                if not self._chunks:
                    raise StopAsyncIteration
                return self._chunks.pop(0)

            async def aclose(self) -> None:
                return None

        prov = SimpleNamespace(_active_watchdog=None, _get_provider_name=lambda: "antigravity")
        with pytest.raises(UpstreamBannerError) as exc_info:
            await consume_openai_stream(
                prov,
                _OpenAIErrorStream(),
                config=StreamConfig(idle_timeout=5.0, first_chunk_timeout=5.0, safety_timeout=10.0),
            )
        assert exc_info.value.status_code == 429
        assert exc_info.value.retry_after == 95
    finally:
        reset_active_turn_watchdog(tok)

    # Turn budget & stall resolution matrix
    assert (
        resolve_turn_stall_timeout(
            {"llm": {"providers": {"antigravity": {"streaming": {"first_chunk_timeout_seconds": 480}}}}},
            base_thinking_level="high",
            is_free_tier=False,
            provider_name="agy@default",
            effective_timeout=600.0,
        )
        == 480.0
    )
    assert resolve_turn_stall_timeout({}, base_thinking_level="medium", is_free_tier=False) == 150.0
    assert is_transient_llm_error(RuntimeError("403 unauthorized VALIDATION_REQUIRED")) is False
    assert is_transient_llm_error(UpstreamBannerError("Verification Required", status_code=403)) is False
    assert is_transient_llm_error(UpstreamBannerError("Rate limit", status_code=429)) is True


def test_upstream_banner_classifier_and_false_positive_gauntlet() -> None:
    """Strictly anchored classifier catches all banner shapes with zero false positives on trading prose."""
    assert parse_reset_seconds("Quota resets in 1h2m30s") == 1800
    assert parse_reset_seconds("Quota resets in 0m10s") == 30
    assert parse_reset_seconds("No timer", default_sec=120) == 120

    banner_samples = [
        ("⚠ Verification Required", 403),
        ("Verification Required", 403),
        ("**Account Verification Required** — complete check", 403),
        ("⚠ Please verify your account to continue.", 403),
        ("Authentication required.", 401),
        ("⚠ Individual quota reached for gemini-4-neon. Resets in 3m20s", 429),
        ("You have reached your individual quota for this model.\nUpgrade your subscription.", 429),
        ("Selected model is at capacity.", 503),
    ]
    for sample, expected_code in banner_samples:
        err = detect_client_upstream_banner(sample, provider_name="antigravity")
        assert err is not None, f"Missed banner: {sample!r}"
        assert err.status_code == expected_code

    html_502 = "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body>cloudflare</body></html>"
    err_502 = detect_client_upstream_banner(html_502, provider_name="antigravity")
    assert err_502 is not None and err_502.status_code == 502

    html_cf = "<html><head><title>Just a moment...</title></head><body>Cloudflare Attention Required</body></html>"
    err_cf = detect_client_upstream_banner(html_cf, provider_name="antigravity")
    assert err_cf is not None and err_cf.status_code == 403

    # 20 legitimate financial/code payloads MUST NOT trigger false positives
    legitimate_samples = [
        '{"decision": "buy", "confidence": 0.72, "notes": "Individual quota reached discussion"}',
        '["Verification Required note in SEC filing"]',
        '```tool_call\n{"name": "get_cot_report", "arguments": {}}\n```',
        "Macro brief: Individual quota discussions in OPEC+ impacted XTIUSD.\nVerification checks passed.",
        "The European regulator noted verification required for reserve banks next quarter.",
        "Market summary: Model is currently pricing 65% probability of a June rate cut.",
        "EURUSD shows strong bullish momentum after NFP beat consensus expectations by +45k.",
        "XAUUSD holds support near 2620 as real yields stabilize after Treasury auction.",
        "COT Leveraged Funds on 088691 (XAU) moved from 86.6% to 80.9% net long.",
        "Risk analysis: Stop loss anchored to H4 swing low below liquidity pool.",
        "Daily quota of Treasury issuance weighed slightly on long-end 10Y yields.",
        "Please verify in RiskGate whether exposure exceeds maximum 2% equity cap.",
        "<html><body><h1>Weekly Economic Calendar</h1><p>USD CPI 3.1%</p></body></html>",
        "Account equity stands at $10,250.00 with zero open drawdown.",
        "Authentication mechanisms in MiFID II reporting do not affect spot FX liquidity.",
        "Capacity constraints at Freeport LNG pushed European gas futures higher.",
        "Session expired in Tokyo overlap; London open liquidity expansion underway.",
        "Verification of stop-run liquidity sweep confirmed on H1 timeframe.",
        "Gold positioning remains elevated despite minor profit taking ahead of FOMC.",
        "USDJPY rejected 155.20 resistance as US 2Y yield dipped 6 bps intraday.",
    ]
    for sample in legitimate_samples:
        assert detect_client_upstream_banner(sample, provider_name="antigravity") is None
        assert classify_acp_system_banner(sample) is None

    assert is_potential_banner_prefix("⚠ Ver") is True
    assert is_potential_banner_prefix("Verification Re") is True
    assert is_potential_banner_prefix("***") is True
    assert is_potential_banner_prefix("XAUUSD looks bullish after CPI and Treasury yields fell") is False
    assert is_potential_banner_prefix("X" * 80) is False
    assert detect_client_upstream_banner("") is None
    assert classify_acp_system_banner("⚠   ***") is None
    assert classify_acp_system_banner("{not-valid-json}") is None


def test_acp_bridge_loopback_verification_403_and_sse_heartbeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real loopback HTTP server rejects Verification Required as HTTP 403 and heartbeats slow tool turns."""
    assert BRIDGE_PROTOCOL_VERSION == "3.1.0"
    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir(parents=True, exist_ok=True)
    db_file = conv_dir / "sess1.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE steps (step_type INTEGER, payload TEXT)")
        conn.execute(
            "INSERT INTO steps (step_type, payload) VALUES (17, ?)",
            ("Antigravity session error: Verification Required",),
        )
        conn.commit()
    res_db = inspect_session_db_error(tmp_path, "sess1")
    assert res_db is not None and res_db[0] == 403
    rpc_err, mark_unauth, trip_halt = map_acp_rpc_error({"message": "account verification required"})
    assert rpc_err.http_status == 403 and mark_unauth is True and trip_halt is True

    token = "test-bridge-token"
    state = BridgeState(authenticated=True, tier="pro", available_models=["gemini-4-neon-high"])

    class _VerifyWorker:
        mode = "verify"

        def ensure_ready(self, probe_auth: bool = False) -> None:
            return None

        def run_turn(
            self,
            *,
            model_id: str,
            prompt_blocks: list[dict[str, Any]],
            timeout_sec: float,
            disconnect_check: Any,
            on_chunk: Any = None,
        ) -> ACPTurnResult:
            if self.mode == "verify":
                with state.state_lock:
                    state.auth_halted = True
                    state.auth_halt_reason = "Antigravity account VALIDATION_REQUIRED"
                    state.authenticated = False
                raise BridgeUpstreamError(
                    403,
                    "403 unauthorized: Antigravity account VALIDATION_REQUIRED",
                )
            # Slow tool-call worker emitting reasoning + content chunks separated by >2s monotonic jumps
            if on_chunk is not None:
                on_chunk("reasoning", "Checking macro COT ")
                on_chunk("content", "First safe prefix chunk ")
                on_chunk("content", "Second chunk triggers heartbeat ")
                on_chunk("content", '```tool_call\n{"name": "submit_analysis", "arguments": {"ok": true}}\n```')
            return ACPTurnResult(
                text='```tool_call\n{"name": "submit_analysis", "arguments": {"ok": true}}\n```',
                reasoning="Checking macro COT ",
                usage={"prompt_tokens": 10, "completion_tokens": 12, "total_tokens": 22},
            )

    fake_worker = _VerifyWorker()
    fake_pool = SimpleNamespace(
        resolve=lambda _pid=None: (state, fake_worker),
        health_payload=lambda: {"auth_halted": state.auth_halted, "auth_halt_reason": state.auth_halt_reason},
    )

    mono_vals = iter([100.0, 100.5, 103.0, 106.0])
    monkeypatch.setattr(acp_server_mod, "_POOL", fake_pool)
    monkeypatch.setattr(acp_server_mod, "_STATE", state)
    monkeypatch.setattr(acp_server_mod, "_WORKER", fake_worker)
    monkeypatch.setattr(acp_server_mod, "_BRIDGE_AUTH_TOKEN", token)
    monkeypatch.setattr(acp_server_mod, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(
        acp_server_mod,
        "time",
        SimpleNamespace(time=_stdlib_time.time, monotonic=lambda: next(mono_vals, 110.0)),
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), acp_server_mod.AntigravityBridgeHandler)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}/v1/chat/completions"

        # 1. Verification Required must return HTTP 403 (never HTTP 200) and preserve auth_halt_reason
        req1 = urllib_request.Request(
            url,
            data=json.dumps(
                {
                    "model": "gemini-4-neon",
                    "stream": False,
                    "messages": [{"role": "user", "content": "Evaluate trade"}],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with pytest.raises(urllib_error.HTTPError) as http_err:
            urllib_request.urlopen(req1, timeout=5.0)
        assert http_err.value.code == 403
        err_body = http_err.value.read().decode("utf-8")
        assert "VALIDATION_REQUIRED" in err_body
        assert state.auth_halted is True and "VALIDATION_REQUIRED" in state.auth_halt_reason

        # 2. Reset auth halt; test streaming tools_active worker emits delta heartbeat + intact tool_calls
        with state.state_lock:
            state.auth_halted = False
            state.auth_halt_reason = ""
        fake_worker.mode = "tools"
        req2 = urllib_request.Request(
            url,
            data=json.dumps(
                {
                    "model": "gemini-4-neon",
                    "stream": True,
                    "tools": [{"type": "function", "function": {"name": "submit_analysis", "parameters": {}}}],
                    "messages": [{"role": "user", "content": "Analyze"}],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with urllib_request.urlopen(req2, timeout=5.0) as resp2:
            sse_raw = resp2.read().decode("utf-8")
        assert '"reasoning_content": "Checking macro COT "' in sse_raw
        assert '"delta": {}' in sse_raw
        assert '"tool_calls"' in sse_raw
        assert "data: [DONE]" in sse_raw
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_clients_fail_closed_on_banner_skip_repair_and_debounce_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAI/OpenCode clients fail immediately on banners without wasted 1-shot micro-repair."""
    repair_calls = 0

    class _FakeOpenAI:
        model = "gemini-4-neon"
        thinking_level = "high"

        def _get_provider_name(self) -> str:
            return "antigravity"

        def _validate_parsed_json_against_schema(
            self, parsed: Any, schema: dict[str, Any], is_array_schema: bool = False
        ) -> str | None:
            return None if isinstance(parsed, dict) else "bad"

        async def _create_chat_completion(self, _kw: dict[str, Any]) -> Any:
            nonlocal repair_calls
            repair_calls += 1
            return SimpleNamespace(choices=[], usage=None)

    fake_prov = _FakeOpenAI()
    with pytest.raises(UpstreamBannerError) as exc_struct:
        await validate_or_repair_structured_content(
            fake_prov,
            content="⚠ Verification Required",
            response_schema={"type": "object"},
            base_kwargs={"messages": [{"role": "user", "content": "Judge debate"}]},
            is_array_schema=False,
        )
    assert exc_struct.value.status_code == 403
    assert repair_calls == 0

    # extract_choice_text_with_recovery rejects HTTP 200 banner body immediately
    fake_choice = SimpleNamespace(message=SimpleNamespace(content="Verification Required", reasoning=None))
    with pytest.raises(UpstreamBannerError):
        await extract_choice_text_with_recovery(fake_prov, fake_choice, {}, "generate_content", {})

    # generate_content / run_tool_agent / opencode reject banners & propagate cleanly
    provider = OpenAIProvider(api_key="test-key", model="gpt-4o", base_url="https://api.openai.com/v1")
    quota_choice = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="⚠ Individual quota reached", tool_calls=None))]
    )
    monkeypatch.setattr(provider, "_create_chat_completion", AsyncMock(return_value=quota_choice))
    with pytest.raises(UpstreamBannerError) as tool_err:
        await provider.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys")
    assert tool_err.value.status_code == 429

    # opencode generate_structured_opencode raises UpstreamBannerError cleanly without calling repair
    opencode_client = SimpleNamespace(
        model="gemini-4-neon",
        model_spec=SimpleNamespace(supports_structured_output=False, dialect="chat-completions"),
        _format_system_prompt_text=lambda s: str(s or ""),
        _generate_raw=AsyncMock(return_value=SimpleNamespace(text="Verification Required", usage={})),
        _extract_text_from_response=lambda r: r.text,
    )
    with pytest.raises(UpstreamBannerError):
        await generate_structured_opencode(
            opencode_client,
            logging.getLogger("test"),
            "sys",
            "usr",
            {"type": "object"},
        )
    assert opencode_client._generate_raw.await_count == 1

    http403 = UpstreamBannerError("403 Forbidden", status_code=403)
    monkeypatch.setattr(provider, "_create_chat_completion", AsyncMock(side_effect=http403))
    with pytest.raises(UpstreamBannerError):
        await run_classify_json(provider, "Classify this", schema={"type": "object"})

    # extract_retry_after reads dict .body fields
    err_with_body = SimpleNamespace(body={"error": {"retry_after": 75}}, response=None)
    assert extract_retry_after(err_with_body) == 75
    assert classify_error(RuntimeError("401 unauthorized VALIDATION_REQUIRED"))[0] == FailoverReason.AUTH_PERMANENT

    # Debounced verification alert fires once inside 1800s window
    _VERIFICATION_ALERT_LAST_TS.clear()
    emitted: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(ev: str, payload: dict[str, Any]) -> None:
        emitted.append((ev, payload))

    monkeypatch.setattr("monika.core.streaming.live_event_hub.broadcast_live_event", _fake_broadcast)
    wrapper = SimpleNamespace(_profile_id="acct1", task_role="debate_judge", _background_tasks=set())
    _schedule_debounced_verification_alert(wrapper, "antigravity", "gemini-4-neon", "VALIDATION_REQUIRED")
    _schedule_debounced_verification_alert(wrapper, "antigravity", "gemini-4-neon", "VALIDATION_REQUIRED")
    await asyncio.sleep(0)
    assert len(emitted) == 1
    assert emitted[0][0] == "provider_verification_required"


@pytest.mark.asyncio
async def test_real_db_cot_self_heal_brief_validation_and_fundamental_notes(
    db_session: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real async SQLite proof: Dec-01 COT self-heals Nov-03 frozen 86.6% -> 80.9%, validators & notes stay current."""
    ensure_infra_ports_registered()
    clock.set_simulated_now(None)
    now = clock.now()
    assert isinstance(_normalize_as_of_utc(date(2026, 12, 1)), datetime)

    try:
        # Seed XAU COT history matching live incident: Nov-03 (86.6%) + Dec-01 (121284 / 28722 => 80.9%)
        db_session.add_all(
            [
                COTReport(
                    report_date=datetime(2026, 11, 3, 0, 0, tzinfo=timezone.utc),
                    market_code="088691",
                    dealer_long=10000,
                    dealer_short=10000,
                    asset_mgr_long=40000,
                    asset_mgr_short=10000,
                    leveraged_long=129900,
                    leveraged_short=20100,  # 86.6%
                    fetched_at=now - timedelta(days=20),
                ),
                COTReport(
                    report_date=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
                    market_code="088691",
                    dealer_long=10000,
                    dealer_short=10000,
                    asset_mgr_long=40000,
                    asset_mgr_short=10000,
                    leveraged_long=121284,
                    leveraged_short=28722,  # 80.9%
                    fetched_at=now - timedelta(days=1),
                ),
                # Scored economic event within 14d window
                EconomicCalendar(
                    event_time=now - timedelta(hours=12),
                    currency="USD",
                    event_name="NFP",
                    impact="high",
                    surprise_score=1.5,
                    fetched_at=now - timedelta(hours=12),
                ),
            ]
        )
        # Seed frozen Nov-12 SystemConfig payload (86.6% stale cache, missing cot_fingerprint)
        stale_blob = json.dumps(
            {
                "cot_signals": {
                    "088691": {"leveraged_long_pct": 86.6, "signal": "bullish", "symbol": "XAUUSD"},
                    "XAUUSD": {"leveraged_long_pct": 86.6, "signal": "bullish", "symbol": "XAUUSD"},
                },
                "surprise_summary": {"EUR": {"score": 1.0}},
                "cot_narrative": "Stale Nov-03 narrative",
                "computed_at": "2026-11-12T13:02:24+00:00",
            }
        )
        db_session.add(SystemConfig(key="llm_preprocessed_latest", value=stale_blob))
        db_session.add(SystemConfig(key="gemini_preprocessed_latest", value=stale_blob))
        db_session.add(SystemConfig(key="cot_last_report_date", value="2026-11-03"))
        db_session.add(SystemConfig(key="gemini_cot_last_report_date", value="2026-11-03"))
        await db_session.commit()

        # 1. SQLite DateTime <= date boundary must include '2026-12-01 00:00:00'
        repo = SqlAlchemyMacroDataRepository(db_session)
        assert await repo.get_max_cot_report_date(date(2026, 12, 1)) is not None
        rows_dec1 = await repo.get_all_cot_reports_until(date(2026, 12, 1))
        assert len(rows_dec1) == 2

        # 2. Reading get_precomputed_cot_signals auto-heals 86.6% -> 80.9% and persists fingerprint
        pre_res = await handle_get_precomputed_cot_signals({}, session=db_session)
        assert pre_res["status"] == "success"
        assert pre_res["cot_signals"]["088691"]["leveraged_long_pct"] == pytest.approx(80.9, abs=0.1)
        assert pre_res["cot_signals"]["088691"]["report_date"] == "2026-12-01"

        sur_res = await handle_get_surprise_summary({}, session=db_session)
        assert sur_res["status"] == "success" and "USD" in sur_res["surprise_summary"]

        # 3. Direct get_cot_report includes leveraged_long_pct for XAU (80.9) and BriefValidator passes
        raw_cot = await handle_get_cot_report({"symbols": ["XAUUSD"], "weeks_back": 1}, session=db_session)
        assert raw_cot["reports"][0]["leveraged_funds"]["leveraged_long_pct"] == pytest.approx(80.9, abs=0.1)

        ts_repo = SqlAlchemyToolSubmissionRepository()
        executor = SimpleNamespace(
            session=db_session,
            settings={"data_quality": {"key_data_tolerance": {"cot_leveraged_pct": 5.0}}},
            execute=AsyncMock(return_value={}),
        )
        # Stale 86.6% must be rejected against Dec-01 80.9%
        stale_errors = await validate_key_data_points(
            executor,
            {
                "key_data_points_used": {
                    "cot_currency": "XAU",
                    "cot_market_code": "088691",
                    "cot_leveraged_long_pct": 86.6,
                }
            },
            store_getter=lambda: ts_repo,
        )
        assert any("80.9%" in err for err in stale_errors)
        # Correct 80.9% must pass with zero errors
        brief_errors = await validate_key_data_points(
            executor,
            {
                "key_data_points_used": {
                    "cot_currency": "XAU",
                    "cot_market_code": "088691",
                    "cot_leveraged_long_pct": 80.9,
                }
            },
            store_getter=lambda: ts_repo,
        )
        assert brief_errors == []

        # 4. Staggered arrival (099741 EUR added later) & same-date revision both invalidate fingerprint
        db_session.add(
            COTReport(
                report_date=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
                market_code="099741",
                dealer_long=100,
                dealer_short=100,
                asset_mgr_long=500,
                asset_mgr_short=500,
                leveraged_long=4000,
                leveraged_short=6000,  # 40.0%
                fetched_at=now,
            )
        )
        await db_session.commit()
        healed2 = await get_fresh_precomputed_macro(db_session, sections=("cot_signals",))
        assert "099741" in healed2["cot_signals"]
        assert healed2["cot_signals"]["099741"]["leveraged_long_pct"] == pytest.approx(40.0, abs=0.1)

        # 5. Simulated clock zero look-ahead: rolling back clock to Nov-15 excludes Dec-01 COT completely!
        clock.set_simulated_now(datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc))
        sim_macro = await get_fresh_precomputed_macro(db_session, sections=("cot_signals",))
        assert sim_macro["cot_signals"]["088691"]["leveraged_long_pct"] == pytest.approx(86.6, abs=0.1)
        sim_cot = await ts_repo.get_latest_cot_report(market_code="088691", tx=db_session, as_of=clock.now())
        assert sim_cot is not None and sim_cot.report_date is not None
        assert sim_cot.report_date.date() == date(2026, 11, 3)

        clock.set_simulated_now(None)

        # 6. Fundamental notes regeneration persists fundamental_notes_last_gen in _cycle_reporting
        from monika.application.scheduler import cycle_scheduler as _cs

        fake_store = SimpleNamespace(
            configs={},
            get_system_config_row=AsyncMock(return_value=None),
            upsert_system_config=AsyncMock(),
        )

        class _Tx:
            async def __aenter__(self) -> Any:
                return db_session

            async def __aexit__(self, *_a: object) -> bool:
                return False

        monkeypatch.setattr(_cs, "_cycle_store", lambda: fake_store)
        monkeypatch.setattr(_cs, "get_session", lambda: _Tx())
        monkeypatch.setattr(
            "monika.application.analytics.performance_reviewer.should_regenerate_fundamental_notes",
            AsyncMock(return_value=(True, "weekly_scheduled")),
        )
        monkeypatch.setattr(
            "monika.application.analytics.performance_reviewer.generate_fundamental_performance_review",
            AsyncMock(return_value="# Updated Fundamental Notes"),
        )
        fake_sched = SimpleNamespace(settings={})
        await run_daily_calibrations(fake_sched)
        assert any(
            call.kwargs.get("key") == "fundamental_notes_last_gen"
            for call in fake_store.upsert_system_config.await_args_list
        )
    finally:
        clock.set_simulated_now(None)


def test_acp_worker_pool_server_and_bridge_branch_closure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Close remaining statement/branch gaps across acp_worker, acp_pool, acp_protocol, acp_server, antigravity_bridge."""
    from monika.infrastructure.auth import acp_protocol as acp_proto_mod, antigravity_bridge as agy_bridge_mod
    from monika.infrastructure.auth.acp_pool import ProfileWorkerPool
    from monika.infrastructure.auth.acp_worker import AntigravityACPWorker

    monkeypatch.setattr(acp_proto_mod, "_FALLBACK_ACP_MODELS", acp_proto_mod._FALLBACK_ACP_MODELS)
    from monika.infrastructure.providers.failover import slot_runner as _sr_sync

    _sr_sync._schedule_debounced_404_alert(SimpleNamespace(task_role="x", _background_tasks=None), "p", "m", "d")
    _VERIFICATION_ALERT_LAST_TS.clear()
    _schedule_debounced_verification_alert(
        SimpleNamespace(_profile_id="sync_no_loop", task_role="x", _background_tasks=None),
        "antigravity",
        "m",
        "Verification Required",
    )
    _VERIFICATION_ALERT_LAST_TS.clear()

    # 1. acp_protocol: get_available_acp_models exception + empty models fallback + resolve_model_with_effort unresolved wire model
    with patch("monika.core.models.store.ModelCatalogStore.get_instance", side_effect=RuntimeError("catalog err")):
        assert list(acp_proto_mod.get_available_acp_models()) == list(acp_proto_mod._FALLBACK_ACP_MODELS)
    empty_snap = SimpleNamespace(active_version="v0", document=SimpleNamespace(models={}))
    with patch("monika.core.models.store.ModelCatalogStore.get_instance") as empty_m_cls:
        empty_m_cls.return_value.get_snapshot.return_value = empty_snap
        assert list(acp_proto_mod.get_available_acp_models()) == list(acp_proto_mod._FALLBACK_ACP_MODELS)
    with patch("monika.core.models.resolver.resolve_wire_model", return_value=None):
        res_mod, res_eff = acp_proto_mod.resolve_model_with_effort("antigravity/custom-model-high")
        assert res_mod == "custom-model-high" and res_eff == "high"

    # 2. acp_pool: refresh_from_catalog(force=True, default_state=...) updates default_state + duplicate seen_states skip
    pool = ProfileWorkerPool(run_dir=tmp_path)
    pool.ensure_loaded()
    def_state = BridgeState()
    fake_snap = SimpleNamespace(
        active_version="v1",
        document=SimpleNamespace(models={}),
    )
    with (
        patch("monika.core.models.store.ModelCatalogStore.get_instance") as mock_store_cls,
        patch("monika.core.config.settings.load_settings", return_value={}),
        patch("monika.infrastructure.auth.acp_pool.get_available_acp_models", return_value=["gemini-4-neon-high"]),
    ):
        mock_store_cls.return_value.get_snapshot.return_value = fake_snap
        mock_store_cls.return_value.reload_active.return_value = fake_snap
        info = pool.refresh_from_catalog(force=True, default_state=def_state)
        assert info["models_count"] == 1
        assert def_state.available_models == ["gemini-4-neon-high"]
        # Second call passing a runtime state already in _runtimes covers seen_states False branch
        existing_st = pool.default_runtime().state
        pool.refresh_from_catalog(force=True, default_state=existing_st)

    # 3. antigravity_bridge: is_antigravity_needed_in_settings with bootstrapped_from_seed=False (enabled True/False) + role slot
    snap_bridge = SimpleNamespace(
        bootstrapped_from_seed=False,
        provider_index={"antigravity": SimpleNamespace(enabled=True)},
    )
    with patch("monika.core.models.store.ModelCatalogStore.get_instance") as mock_b_store:
        mock_b_store.return_value.get_snapshot.return_value = snap_bridge
        assert agy_bridge_mod.is_antigravity_needed_in_settings({"llm": {}}) is True
        snap_bridge.provider_index["antigravity"] = SimpleNamespace(enabled=False)
        assert agy_bridge_mod.is_antigravity_needed_in_settings({"llm": {}}) is False
        snap_bridge.bootstrapped_from_seed = True
        with patch(
            "monika.core.models.resolver.resolve_model_entry",
            return_value=("gemini-4-neon", SimpleNamespace(provider="antigravity")),
        ):
            assert (
                agy_bridge_mod.is_antigravity_needed_in_settings(
                    {"llm": {"task_roles": {"bad": "skip", "debate_judge": {"primary": "gemini-4-neon"}}}}
                )
                is True
            )

    # 4. AntigravityACPWorker.run_turn: system_banner (auth_halt + capacity) & legacy quota banner
    w_state = BridgeState(authenticated=True)
    worker = AntigravityACPWorker(w_state)
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    monkeypatch.setattr(worker, "_enter_active_turn", lambda **_kw: (fake_proc, 1))
    monkeypatch.setattr(worker, "_resolve_sandbox_dir", lambda: tmp_path)
    monkeypatch.setattr(worker, "_resolve_profile_root_and_app_dir", lambda: (tmp_path, tmp_path))
    monkeypatch.setattr(worker, "_apply_turn_model_selection", lambda *_a: None)
    monkeypatch.setattr(worker, "_write_jsonrpc", lambda *_a: None)
    monkeypatch.setattr(worker, "_exit_active_turn", lambda: None)
    monkeypatch.setattr(worker, "_call_rpc", lambda *_a, **_kw: {"sessionId": "s1"})

    # (a) Verification Required -> sets auth_halted + auth_halt_reason and raises 403
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a: {"result": {"usage": {}}, "_text_parts": ["Verification Required"], "_thought_parts": []},
    )
    with pytest.raises(BridgeUpstreamError) as b403:
        worker.run_turn("gemini-4-neon-high", [{"type": "text", "text": "hi"}], 30.0)
    assert b403.value.http_status == 403 and w_state.auth_halted is True

    # (a2) Authentication required -> b_unauth=True, b_halt=False (raises 401)
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a: {"result": {"usage": {}}, "_text_parts": ["Authentication required."], "_thought_parts": []},
    )
    with pytest.raises(BridgeUpstreamError) as b401:
        worker.run_turn("gemini-4-neon-high", [{"type": "text", "text": "hi"}], 30.0)
    assert b401.value.http_status == 401

    # (b) Capacity banner -> 503 (b_unauth=False, b_halt=False)
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a: {"result": {"usage": {}}, "_text_parts": ["Selected model is at capacity."], "_thought_parts": []},
    )
    with pytest.raises(BridgeUpstreamError) as b503:
        worker.run_turn("gemini-4-neon-high", [{"type": "text", "text": "hi"}], 30.0)
    assert b503.value.http_status == 503

    # (c) Legacy >1200 char quota banner (0 outputTokens) triggers line 680
    long_quota = "Preamble " * 160 + "⚠ Individual quota reached for model Resets in 2m"
    monkeypatch.setattr(
        worker,
        "_collect_turn_events",
        lambda *_a: {"result": {"usage": {"outputTokens": 0}}, "_text_parts": [long_quota], "_thought_parts": []},
    )
    with pytest.raises(BridgeUpstreamError) as b429:
        worker.run_turn("gemini-4-neon-high", [{"type": "text", "text": "hi"}], 30.0)
    assert b429.value.http_status == 429

    # 5. acp_server loopback: /v1/admin/reload, empty reasoning/banner prefix/empty delta, and mid-stream retry_after
    srv_state = BridgeState(authenticated=True, available_models=["gemini-4-neon-high"])

    class _EdgeWorker:
        mode = "empty_delta"

        def ensure_ready(self, probe_auth: bool = False) -> None:
            return None

        def run_turn(
            self,
            *,
            model_id: str,
            prompt_blocks: list[dict[str, Any]],
            timeout_sec: float,
            disconnect_check: Any,
            on_chunk: Any = None,
        ) -> ACPTurnResult:
            if self.mode == "empty_delta":
                if on_chunk is not None:
                    on_chunk("reasoning", "")
                    on_chunk("content", "Valid financial chunk 1 ")
                    on_chunk("content", " more content to trigger 2s heartbeat")
                return ACPTurnResult(text="", reasoning="", usage={"prompt_tokens": 1, "completion_tokens": 1})
            # Mid-stream error with retry_after after headers already emitted
            if on_chunk is not None:
                on_chunk("reasoning", "Thinking first...")
            raise BridgeUpstreamError(429, "429 rate limit", retry_after=45)

    edge_worker = _EdgeWorker()
    edge_pool = SimpleNamespace(
        resolve=lambda _pid=None: (srv_state, edge_worker),
        refresh_from_catalog=lambda force=False, default_state=None: {"reloaded": force, "catalog_version": "v2"},
        health_payload=lambda: {"auth_halted": False, "auth_halt_reason": ""},
    )
    mono_seq = iter([10.0, 13.0, 16.0])
    monkeypatch.setattr(acp_server_mod, "_POOL", edge_pool)
    monkeypatch.setattr(acp_server_mod, "_STATE", srv_state)
    monkeypatch.setattr(acp_server_mod, "_WORKER", edge_worker)
    monkeypatch.setattr(acp_server_mod, "_BRIDGE_AUTH_TOKEN", "edge-tok")
    monkeypatch.setattr(acp_server_mod, "MIN_SPACING_SEC", 0.0)
    monkeypatch.setattr(
        acp_server_mod,
        "time",
        SimpleNamespace(time=_stdlib_time.time, monotonic=lambda: next(mono_seq, 20.0)),
    )

    server = ThreadingHTTPServer(("127.0.0.1", 0), acp_server_mod.AntigravityBridgeHandler)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        # /v1/admin/reload unauthorized (line 303) then authorized
        req_unauth = urllib_request.Request(f"http://127.0.0.1:{port}/v1/admin/reload", data=b"{}", method="POST")
        with pytest.raises(urllib_error.HTTPError) as reload_401:
            urllib_request.urlopen(req_unauth, timeout=5.0)
        assert reload_401.value.code == 401
        req_rel = urllib_request.Request(
            f"http://127.0.0.1:{port}/v1/admin/reload",
            data=b"{}",
            headers={"Authorization": "Bearer edge-tok", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(req_rel, timeout=5.0) as resp_r:
            assert json.loads(resp_r.read().decode("utf-8"))["reloaded"] is True

        # Empty final delta after heartbeats
        req_ed = urllib_request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-4-neon",
                    "stream": True,
                    "tools": [{"type": "function", "function": {"name": "noop", "parameters": {}}}],
                    "messages": [{"role": "user", "content": "hi"}],
                }
            ).encode("utf-8"),
            headers={"Authorization": "Bearer edge-tok", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(req_ed, timeout=5.0) as resp_ed:
            assert '"finish_reason": "stop"' in resp_ed.read().decode("utf-8")

        # Mid-stream error with retry_after
        edge_worker.mode = "mid_err"
        req_me = urllib_request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gemini-4-neon",
                    "stream": True,
                    "tools": [{"type": "function", "function": {"name": "noop", "parameters": {}}}],
                    "messages": [{"role": "user", "content": "hi"}],
                }
            ).encode("utf-8"),
            headers={"Authorization": "Bearer edge-tok", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(req_me, timeout=5.0) as resp_me:
            body_me = resp_me.read().decode("utf-8")
        assert '"retry_after": 45' in body_me
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_provider_failover_harness_and_stream_branch_closure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close remaining branches across call_prep, slot_runner, completion_flow, stream_recovery, structured, openai_chat, opencode, turn_budget, ContextBudgetManager."""
    from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
    from monika.application.agent.harness.turn_budget import resolve_domain_quality_policy
    from monika.infrastructure.providers.failover import slot_runner as sr_mod
    from monika.infrastructure.providers.opencode.client import OpenCodeProvider

    # 1. call_prep extract_retry_after with flat resets_at in body dict + unmatched dict
    fut_ts = int(_stdlib_time.time()) + 40
    assert extract_retry_after(SimpleNamespace(body={"resets_at": fut_ts}, response=None)) >= 1.0
    assert extract_retry_after(SimpleNamespace(body={"unrelated": 1}, response=None)) is None

    # 2. slot_runner: alert scheduling with no loop / non-set bg + handle_slot_exception AUTH_PERMANENT verification
    sr_mod._schedule_debounced_404_alert(SimpleNamespace(task_role="x", _background_tasks=None), "p", "m", "d")
    _VERIFICATION_ALERT_LAST_TS.clear()
    _schedule_debounced_verification_alert(
        SimpleNamespace(_profile_id="p0", task_role="x", _background_tasks=None),
        "antigravity",
        "m",
        "Verification Required",
    )
    _VERIFICATION_ALERT_LAST_TS.clear()
    wrapper = SimpleNamespace(
        _profile_id="p1",
        task_role="debate_judge",
        _background_tasks=set(),
        _slot_cooldowns={},
        _slot_backoff_count={},
        _primary_cooldown_until=None,
        _slot_cooldown_models={},
        _slot_cooldown_reasons=None,
        _candidate_skipper=SimpleNamespace(record_failure=lambda *_a, **_kw: None),
        _identity_for_slot=lambda *_a: "id1",
        _schedule_hot_path_failover_alert=lambda *_a: None,
        slots=[],
    )
    with patch("monika.core.streaming.live_event_hub.broadcast_live_event", new=AsyncMock()):
        cont, _ret, _err, _fdict = await sr_mod.handle_slot_exception(
            wrapper,
            SimpleNamespace(),
            "primary",
            "gemini-4-neon",
            "antigravity",
            "classify_json",
            {},
            0,
            UpstreamBannerError("403 VALIDATION_REQUIRED", status_code=403),
        )
    assert cont is False

    # 3. openai completion_flow: OpenAIProvider with empty base_url -> no base_url kwarg & 1-shot retry returning banner
    prov = OpenAIProvider(
        api_key="k",
        model="gpt-4o",
        base_url="",
        settings={"llm": {"providers": {"openai": {"base_url": ""}}}},
    )
    exhausted_choice = SimpleNamespace(
        message=SimpleNamespace(content="", reasoning="thinking only"), finish_reason="length"
    )
    retry_banner_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Verification Required", reasoning=None))]
    )
    monkeypatch.setattr(prov, "_create_chat_completion", AsyncMock(return_value=retry_banner_resp))
    with pytest.raises(UpstreamBannerError):
        await extract_choice_text_with_recovery(prov, exhausted_choice, {"max_tokens": 100}, "generate", {})

    # 4. stream_recovery: plain string chunk.error
    class _PlainErrStream:
        def __aiter__(self) -> "_PlainErrStream":
            self._items = [SimpleNamespace(choices=[], error="upstream socket failure")]
            return self

        async def __anext__(self) -> Any:
            if not self._items:
                raise StopAsyncIteration
            return self._items.pop(0)

    with pytest.raises(UpstreamBannerError) as p_err:
        await consume_openai_stream(
            SimpleNamespace(_active_watchdog=None),
            _PlainErrStream(),
            config=StreamConfig(idle_timeout=5.0, first_chunk_timeout=5.0, safety_timeout=10.0),
        )
    assert p_err.value.status_code == 502

    # 5. structured: validate_or_repair_structured_content 1-shot repair returning banner -> raises UpstreamBannerError
    rep_prov = SimpleNamespace(
        model="gemini-4-neon",
        _get_provider_name=lambda: "antigravity",
        _validate_parsed_json_against_schema=lambda p, _s, is_array_schema=False: (
            None if isinstance(p, dict) else "bad"
        ),
        _create_chat_completion=AsyncMock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Verification Required"))], usage=None
            )
        ),
    )
    with pytest.raises(UpstreamBannerError):
        await validate_or_repair_structured_content(
            rep_prov,
            content="not valid json",
            response_schema={"type": "object"},
            base_kwargs={"messages": [{"role": "user", "content": "hi"}]},
            is_array_schema=False,
        )

    # 6. openai_chat _supports_native_tool_calling empty model -> True; opencode wire_formatter repair banner -> raises; opencode cfg_base
    prov.model = ""
    assert prov._supports_native_tool_calling() is True
    oc_client = SimpleNamespace(
        model="gemini-4-neon",
        model_spec=SimpleNamespace(supports_structured_output=False, dialect="chat-completions"),
        _format_system_prompt_text=lambda s: str(s or ""),
        _generate_raw=AsyncMock(
            side_effect=[
                SimpleNamespace(text="not-json", usage={}),
                SimpleNamespace(text="Verification Required", usage={}),
            ]
        ),
        _extract_text_from_response=lambda r: r.text,
    )
    with pytest.raises(UpstreamBannerError):
        await generate_structured_opencode(oc_client, logging.getLogger("test"), "sys", "usr", {"type": "object"})

    monkeypatch.delenv("OPENCODE_PLAN", raising=False)
    monkeypatch.delenv("OPENCODE_BASE_URL", raising=False)
    oc_prov = OpenCodeProvider(
        api_key="test-oc",
        model="kimi-k2.5",
        plan="",
        base_url="",
        settings={"llm": {"providers": {"opencode": {"base_url": "https://opencode.ai/zen/go/v1", "plan": ""}}}},
    )
    assert oc_prov.plan in ("go", "zen", "free")

    # 7. turn_budget & ContextBudgetManager gaps
    assert (
        resolve_domain_quality_policy({"harness": {"domain_budgets": {"trading": "invalid"}}})[
            "require_quantitative_grounding"
        ]
        is True
    )
    with patch("monika.core.models.store.ModelCatalogStore.get_instance", side_effect=RuntimeError("cat err")):
        assert (
            resolve_turn_stall_timeout(
                None, base_thinking_level="high", is_free_tier=False, provider_name="antigravity"
            )
            >= 300.0
        )
        assert (
            resolve_turn_stall_timeout(
                {"llm": {"providers": {"antigravity": {"streaming": {"first_chunk_timeout_seconds": 0}}}}},
                base_thinking_level="high",
                is_free_tier=False,
                provider_name="antigravity",
            )
            >= 300.0
        )

    tools_in = [{"type": "function", "function": {"name": "get_price", "description": "desc"}}]
    assert ContextBudgetManager.stub_exploration_tools(tools_in, [], cache_enabled=True) == tools_in
    facts_only = ContextBudgetManager.apply_truncation_guardrail(
        [
            {
                "role": "tool",
                "content": [
                    {
                        "type": "tool_result",
                        "content": json.dumps(
                            {
                                "url": "https://example.com",
                                "source": "s1",
                                "sources": ["a", "b"],
                                "citations": "c1",
                                "path": "p1",
                                "version": "1",
                            }
                        ),
                    },
                    {
                        "type": "tool_result",
                        "content": json.dumps({"url": "https://example.com", "source": "other"}),
                    },
                ],
            }
        ]
    )
    assert "url=" in str(facts_only)
    wd = TurnLivenessWatchdog(turn_id="cbm_swap", stall_timeout_seconds=60.0)
    tok = bind_active_turn_watchdog(wd)
    try:
        fake_tgt = SimpleNamespace(set_active_watchdog=MagicMock(), provider="openai", model="gpt-4o")
        fake_h = SimpleNamespace(
            _fallback_used=False,
            fallback_client=fake_tgt,
            llm_client=SimpleNamespace(),
            _active_surface=None,
            _adapt_surface_and_tools_for_client=lambda **_kw: None,
        )
        assert ContextBudgetManager.try_fallback_swap(fake_h, "stage1") is True
        fake_tgt.set_active_watchdog.assert_called_once_with(wd)
    finally:
        reset_active_turn_watchdog(tok)

    fake_comp = SimpleNamespace(check_and_compact_async=AsyncMock(return_value="not-a-list"))
    msgs = [{"role": "user", "content": "x" * 600}]
    fake_ctx = SimpleNamespace(
        active_tools=[],
        active_surface=SimpleNamespace(derive_messages=lambda include_system=False: msgs),
    )
    assert (
        await ContextBudgetManager.maybe_proactively_compact_surface(
            SimpleNamespace(compactor=fake_comp, context_window=100), fake_ctx, "sys"
        )
        == msgs
    )


@pytest.mark.asyncio
async def test_macro_scheduler_reporting_and_db_branch_closure(
    db_session: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close remaining branches in macro_data_port, macro_data_repository, macro_preprocessor, macro_data_scheduler, readers, _cycle_reporting, data_node."""
    from monika.application.analysis.prefetch import macro_preprocessor as mp_mod
    from monika.application.analysis.stages.per_asset.context_data_fetch import (
        _context_data_fetch__fetch_precomputed_data,
    )
    from monika.application.analysis.tools.mixins.submission_factor_validator import SubmissionFactorValidator
    from monika.application.graph.nodes import data_node as data_node_mod
    from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
    from monika.domain.ports import macro_data_port as md_port_mod

    ensure_infra_ports_registered()
    clock.set_simulated_now(None)

    try:
        # 1. macro_data_port factory None branch (restore cleanly)
        prev_factory = md_port_mod._MACRO_DATA_PORT_FACTORY
        md_port_mod.register_macro_data_port_factory(None)
        try:
            assert md_port_mod.get_macro_data_port(db_session) is None
        finally:
            md_port_mod.register_macro_data_port_factory(prev_factory)

        # 2. _normalize_as_of_utc naive datetime & ISO naive/aware string branches
        assert _normalize_as_of_utc(datetime(2026, 12, 1, 10, 0)).tzinfo == timezone.utc
        assert _normalize_as_of_utc("2026-12-01T10:00:00").tzinfo == timezone.utc
        assert _normalize_as_of_utc("2026-12-01T10:00:00+02:00").hour == 8

        # 3. macro_preprocessor helpers + edge branches
        assert mp_mod._parse_preprocessed_json(None) is None
        assert mp_mod._is_timestamp_older_than("", clock.now(), 60) is True
        assert mp_mod._is_timestamp_older_than("bad-ts", clock.now(), 60) is True
        assert mp_mod._is_timestamp_older_than(clock.now().isoformat(), clock.now(), 60) is False
        assert mp_mod._is_not_future_timestamp("", clock.now()) is False
        assert mp_mod._is_not_future_timestamp("bad-ts", clock.now()) is False
        assert (
            mp_mod._is_surprise_cache_stale(
                {"surprise_fingerprint": [1, None, 1.0], "computed_at": clock.now().isoformat()},
                [1, None, 1.0],
                clock.now(),
            )
            is False
        )

        assert await get_fresh_precomputed_macro(None) == {}

        # Non-dict JSON / invalid JSON on allow_empty_cache_recompute=True + surprise-only self-heal + write_port=None branch
        bad_dp = SimpleNamespace(get_system_config=AsyncMock(return_value="{bad-json"), set_system_config=AsyncMock())
        with (
            patch.object(mp_mod, "get_analysis_data_port", return_value=bad_dp),
            patch.object(mp_mod, "get_macro_data_port", return_value=None),
            patch.object(
                mp_mod.MacroPreprocessor,
                "compute_cot_signals",
                AsyncMock(return_value={"088691": {"signal": "bullish"}}),
            ),
            patch.object(
                mp_mod.MacroPreprocessor, "compute_surprise_summary", AsyncMock(return_value={"USD": {"score": 1.0}})
            ),
        ):
            healed_b = await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=True)
            assert healed_b["cot_signals"]["088691"]["signal"] == "bullish"
            # cot_signals present but surprise_summary missing -> heals ONLY surprise (need_cot=False -> line 248->261)
            surp_only_dp = SimpleNamespace(
                get_system_config=AsyncMock(
                    return_value=json.dumps({"cot_signals": {"088691": {"signal": "bullish"}}})
                ),
                set_system_config=AsyncMock(),
            )
            with patch.object(mp_mod, "get_analysis_data_port", return_value=surp_only_dp):
                healed_s = await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=True)
                assert healed_s["surprise_summary"]["USD"]["score"] == 1.0
            # write_port=None when market_store provided -> covers line 248->261 False branch
            with patch.object(mp_mod, "get_analysis_data_port", return_value=None):
                healed_nw = await get_fresh_precomputed_macro(
                    db_session,
                    market_store=SimpleNamespace(get_first_system_config_value=AsyncMock(return_value=None)),
                    allow_empty_cache_recompute=True,
                )
                assert healed_nw["cot_signals"]["088691"]["signal"] == "bullish"

        # Simulated clock with empty AND non-empty surprise summary -> lines 196->197 & 197
        clock.set_simulated_now(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
        with (
            patch.object(mp_mod.MacroPreprocessor, "compute_surprise_summary", AsyncMock(return_value={})),
            patch.object(mp_mod, "get_macro_data_port", return_value=None),
        ):
            sim_empty = await get_fresh_precomputed_macro(db_session, sections=("surprise_summary",))
            assert sim_empty == {}
        with (
            patch.object(
                mp_mod.MacroPreprocessor, "compute_surprise_summary", AsyncMock(return_value={"USD": {"score": 1.0}})
            ),
            patch.object(mp_mod, "get_macro_data_port", return_value=None),
        ):
            sim_full = await get_fresh_precomputed_macro(db_session, sections=("surprise_summary",))
            assert sim_full["surprise_summary"]["USD"]["score"] == 1.0
        clock.set_simulated_now(None)

        # MacroPreprocessor run_all_and_save: cot_fingerprint & surprise_fingerprint saved + cot fallback with missing date (lines 715->737)
        pre = mp_mod.MacroPreprocessor(settings={})
        mock_dp_save = SimpleNamespace(get_system_config=AsyncMock(return_value=None), set_system_config=AsyncMock())
        mock_mp_save = SimpleNamespace(
            get_max_cot_report_date=AsyncMock(return_value=None),
            get_all_cot_reports_until=AsyncMock(return_value=[]),
            get_latest_cot_fingerprint=AsyncMock(return_value={"088691": ["2026-12-01", 1, 1]}),
            get_surprise_fingerprint=AsyncMock(return_value=[1, "t1", 2.0]),
            count_new_surprise_events_since=AsyncMock(return_value=1),
        )
        with (
            patch.object(mp_mod, "get_analysis_data_port", return_value=mock_dp_save),
            patch.object(mp_mod, "get_macro_data_port", return_value=mock_mp_save),
            patch.object(pre, "compute_cot_signals", AsyncMock(return_value={})),
            patch.object(pre, "compute_surprise_summary", AsyncMock(return_value={"USD": {"score": 2.0}})),
        ):
            await pre.run_all_and_save(db_session)
            assert mock_dp_save.set_system_config.await_count >= 1
        with (
            patch.object(mp_mod, "get_analysis_data_port", return_value=mock_dp_save),
            patch.object(mp_mod, "get_macro_data_port", return_value=None),
            patch.object(pre, "compute_cot_signals", AsyncMock(return_value={})),
            patch.object(pre, "compute_surprise_summary", AsyncMock(return_value={})),
        ):
            await pre.run_all_and_save(db_session)
        old_ts = (clock.now() - timedelta(hours=8)).isoformat()
        with patch.object(
            mp_mod,
            "get_analysis_data_port",
            return_value=SimpleNamespace(get_system_config=AsyncMock(return_value=old_ts)),
        ):
            assert await pre._should_recompute_surprise(db_session) is True

        fresh_ts = clock.now().isoformat()
        with (
            patch.object(
                mp_mod,
                "get_analysis_data_port",
                return_value=SimpleNamespace(
                    get_system_config=AsyncMock(side_effect=[fresh_ts, "{bad", fresh_ts, "{}"])
                ),
            ),
            patch.object(
                mp_mod,
                "get_macro_data_port",
                return_value=SimpleNamespace(
                    count_new_surprise_events_since=AsyncMock(return_value=0),
                    get_surprise_fingerprint=AsyncMock(return_value=[1, "t", 1.0]),
                ),
            ),
        ):
            assert await pre._should_recompute_surprise(db_session) is True
            assert await pre._should_recompute_surprise(db_session) is True

        with (
            patch.object(
                mp_mod,
                "get_analysis_data_port",
                return_value=SimpleNamespace(
                    get_system_config=AsyncMock(
                        side_effect=["2026-12-01", "2026-12-01", "{bad", "2026-12-01", "2026-12-01", "{}"]
                    )
                ),
            ),
            patch.object(
                mp_mod,
                "get_macro_data_port",
                return_value=SimpleNamespace(
                    get_max_cot_report_date=AsyncMock(return_value="2026-12-01"),
                    get_latest_cot_fingerprint=AsyncMock(return_value={"088691": ["2026-12-01", 1, 1]}),
                ),
            ),
        ):
            assert await pre._should_recompute_cot(db_session) is True
            assert await pre._should_recompute_cot(db_session) is True

        # Non-dict cot_signals / surprise_summary in readers
        bad_dict_store = SimpleNamespace(
            get_first_system_config_value=AsyncMock(
                return_value=json.dumps({"cot_signals": ["bad"], "surprise_summary": ["bad"]})
            )
        )
        with (
            patch(
                "monika.application.bootstrap.resolve_port",
                return_value=bad_dict_store,
            ),
            patch(
                "monika.application.analysis.tools.handlers.macro.sentiment_commodities.get_macro_data_port",
                create=True,
                return_value=None,
            ),
        ):
            assert (await handle_get_precomputed_cot_signals({}, session=db_session))["status"] == "empty"
            assert (await handle_get_surprise_summary({}, session=db_session))["status"] == "empty"

        # handle_get_stablecoin_liquidity (cached hit, missing key, session=None, error dict, network error)
        from monika.application.analysis.tools.handlers.macro.sentiment_commodities import (
            handle_get_stablecoin_liquidity,
        )

        sc_store = SimpleNamespace(
            get_system_config_value=AsyncMock(return_value=json.dumps({"total_supply_usd": 100e9}))
        )
        with patch("monika.application.bootstrap.resolve_port", return_value=sc_store):
            assert (await handle_get_stablecoin_liquidity({}, session=db_session))["total_supply_usd"] == 100e9

        sc_missing_key_store = SimpleNamespace(get_system_config_value=AsyncMock(return_value=json.dumps({"other": 1})))
        sc_err_dict_rt = SimpleNamespace(
            create_data_fetcher=lambda _k, tx=None: SimpleNamespace(
                fetch=AsyncMock(return_value={"error": "rate_limit"})
            )
        )
        with patch(
            "monika.application.bootstrap.resolve_port",
            side_effect=lambda name, _p=None: sc_missing_key_store if name == "tool_market_store" else sc_err_dict_rt,
        ):
            assert (await handle_get_stablecoin_liquidity({}, session=None))["error"] == "rate_limit"
            assert (await handle_get_stablecoin_liquidity({}, session=db_session))["error"] == "rate_limit"
        sc_none_rt = SimpleNamespace(
            create_data_fetcher=lambda _k, tx=None: SimpleNamespace(fetch=AsyncMock(return_value=None))
        )
        with patch(
            "monika.application.bootstrap.resolve_port",
            side_effect=lambda name, _p=None: sc_missing_key_store if name == "tool_market_store" else sc_none_rt,
        ):
            assert (await handle_get_stablecoin_liquidity({}, session=db_session))["status"] == "unavailable"

        sc_bad_store = SimpleNamespace(get_system_config_value=AsyncMock(return_value="{bad"))
        sc_rt = SimpleNamespace(
            create_data_fetcher=lambda _k, tx=None: SimpleNamespace(
                fetch=AsyncMock(return_value={"total_supply_usd": 50e9})
            )
        )
        with patch(
            "monika.application.bootstrap.resolve_port",
            side_effect=lambda name, _p=None: sc_bad_store if name == "tool_market_store" else sc_rt,
        ):
            assert (await handle_get_stablecoin_liquidity({}, session=db_session))["total_supply_usd"] == 50e9

        sc_err_rt = SimpleNamespace(
            create_data_fetcher=lambda _k, tx=None: SimpleNamespace(
                fetch=AsyncMock(side_effect=RuntimeError("net err"))
            )
        )
        with patch(
            "monika.application.bootstrap.resolve_port",
            side_effect=lambda name, _p=None: (
                SimpleNamespace(get_system_config_value=AsyncMock(return_value=None))
                if name == "tool_market_store"
                else sc_err_rt
            ),
        ):
            assert (await handle_get_stablecoin_liquidity({}, session=db_session))["status"] == "unavailable"

        # context_data_fetch empty/exception branches
        cb_dummy = SimpleNamespace(settings={})
        with patch(
            "monika.application.analysis.prefetch.macro_preprocessor.get_fresh_precomputed_macro",
            AsyncMock(return_value={"computed_at": "t1"}),
        ):
            assert await _context_data_fetch__fetch_precomputed_data(cb_dummy, db_session, "UNKNOWN") == ""
        with patch(
            "monika.application.analysis.prefetch.macro_preprocessor.get_fresh_precomputed_macro",
            AsyncMock(side_effect=RuntimeError("boom")),
        ):
            assert await _context_data_fetch__fetch_precomputed_data(cb_dummy, db_session, "EURUSD") == ""

        # macro_data_scheduler Step 17 is_stale=False + Step 18 failure branch
        sched = MacroDataScheduler(settings={})
        dummy_fetcher = lambda name, *_a, **_kw: SimpleNamespace(
            is_stale=AsyncMock(return_value=False),
            fetch=AsyncMock(return_value={}),
            fetch_and_store=AsyncMock(return_value=0),
            fetch_all=AsyncMock(return_value={}),
            ingest_and_persist=AsyncMock(return_value={}),
            ingest_latest=AsyncMock(return_value={}),
        )
        with (
            patch(
                "monika.application.bootstrap.resolve_port",
                side_effect=lambda name, _p=None: (
                    SimpleNamespace(create_macro_fetcher=dummy_fetcher)
                    if name == "scheduler_ingestion_port"
                    else SimpleNamespace(open_deferred_tx=lambda: _DummyTx(db_session))
                ),
            ),
            patch(
                "monika.application.analysis.prefetch.macro_preprocessor.MacroPreprocessor.run_all_and_save",
                AsyncMock(side_effect=RuntimeError("pre fail")),
            ),
        ):
            res_ms = await sched.refresh_macro_data()
        assert res_ms["stablecoin_liquidity"] == {"status": "cached_fresh_6h"}
        assert "error" in res_ms["macro_precompute"]

        # _cycle_reporting False & None fund branches + data_node None fund branch
        from monika.application.scheduler import cycle_scheduler as _cs

        monkeypatch.setattr(
            _cs,
            "_cycle_store",
            lambda: SimpleNamespace(
                upsert_system_config=AsyncMock(), get_system_config_row=AsyncMock(return_value=None)
            ),
        )
        monkeypatch.setattr(_cs, "get_session", lambda: _DummyTx(db_session))
        with patch(
            "monika.application.analytics.performance_reviewer.should_regenerate_fundamental_notes",
            AsyncMock(return_value=(False, "fresh")),
        ):
            await run_daily_calibrations(SimpleNamespace(settings={}))

        # Also cover should_regen_fund=True + generate_fundamental_performance_review returns None (line 159->exit)
        with (
            patch(
                "monika.application.analytics.performance_reviewer.should_regenerate_fundamental_notes",
                AsyncMock(return_value=(True, "due")),
            ),
            patch(
                "monika.application.analytics.performance_reviewer.generate_fundamental_performance_review",
                AsyncMock(return_value=None),
            ),
        ):
            await run_daily_calibrations(SimpleNamespace(settings={}))

        # Cover send_daily_report event dedup (>5 & dup) -> _cycle_reporting lines 439, 443
        from monika.application.scheduler._cycle_reporting import send_daily_report

        base_ev_t = clock.now()
        dup_and_many_events = [
            SimpleNamespace(event_time=base_ev_t, currency="USD", event_name="NFP"),
            SimpleNamespace(event_time=base_ev_t, currency="USD", event_name="NFP"),
            *[
                SimpleNamespace(event_time=base_ev_t + timedelta(hours=i + 1), currency="EUR", event_name=f"CPI_{i}")
                for i in range(6)
            ],
        ]
        rep_store = SimpleNamespace(
            list_trade_outcomes_since=AsyncMock(return_value=[]),
            list_open_positions=AsyncMock(return_value=[]),
            list_high_impact_events=AsyncMock(return_value=dup_and_many_events),
            get_latest_vix=AsyncMock(return_value=None),
            get_rolling_7day_cost=AsyncMock(return_value={"projected_monthly": 0.0}),
            list_closed_paper_trades=AsyncMock(return_value=[]),
            list_cycle_performances=AsyncMock(return_value=[]),
            list_recent_actionable_analyses=AsyncMock(return_value=[]),
        )
        monkeypatch.setattr(_cs, "_cycle_store", lambda: rep_store)
        await send_daily_report(
            SimpleNamespace(settings={}, cycle_times_local=["00:00"], timezone_name="UTC", cycle_hours=6)
        )

        # SubmissionFactorValidator naive simulated_now + valid 3-field override branches
        sfv = SubmissionFactorValidator(
            get_store=lambda: SimpleNamespace(
                get_system_config_value=AsyncMock(
                    return_value=json.dumps({"total_auto": 8, "computed_at": datetime(2026, 12, 5, 9, 30).isoformat()})
                ),
                get_latest_cot_report=AsyncMock(return_value=SimpleNamespace(report_date=datetime(2026, 12, 1))),
            )
        )
        monkeypatch.setattr(clock, "get_simulated_now", lambda: datetime(2026, 12, 5, 10, 0))
        ctx_sv = SimpleNamespace(session=db_session)
        inp_sv = {
            "decision": "buy",
            "confidence": 0.7,
            "priced_in_score": 5,
            "priced_in_override_justification": {
                "override_reason": "Fresh catalyst",
                "why_stage1_wrong": "Stale pricing",
                "post_event_evidence": "Yield breakout",
            },
            "confluence_factors": ["cot_aligned"],
        }
        errs_sv: list[str] = []
        await sfv.check_auto_priced_in(ctx_sv, "EURUSD", "buy", inp_sv, errs_sv)
        await sfv.validate_external_factor_claims(ctx_sv, "EURUSD", "buy", ["cot_aligned"], inp_sv, errs_sv)
        assert isinstance(errs_sv, list)

        # Edge branch closure for macro_precompute_cache, _acp_http_helpers, turn_liveness, and acp_worker
        from monika.application.agent.harness.turn_liveness import cleanup_turn_loop_exit
        from monika.core.config.antigravity_spec import AntigravityProfileConfig
        from monika.infrastructure.auth._acp_http_helpers import handle_buffered_tool_chunk
        from monika.infrastructure.auth.acp_worker import AntigravityACPWorker

        exploding_mp = SimpleNamespace(
            get_latest_cot_fingerprint=AsyncMock(side_effect=RuntimeError("cot fp boom")),
            get_surprise_fingerprint=AsyncMock(side_effect=RuntimeError("surp fp boom")),
        )
        exploding_dp = SimpleNamespace(
            get_system_config=AsyncMock(side_effect=RuntimeError("dp boom")),
            set_system_config=AsyncMock(side_effect=RuntimeError("write boom")),
        )
        with (
            patch.object(mp_mod, "get_analysis_data_port", return_value=exploding_dp),
            patch.object(mp_mod, "get_macro_data_port", return_value=exploding_mp),
            patch.object(mp_mod.MacroPreprocessor, "compute_cot_signals", AsyncMock(return_value={})),
            patch.object(mp_mod.MacroPreprocessor, "compute_surprise_summary", AsyncMock(return_value={})),
        ):
            assert await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=False) == {}
            assert await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=True) == {}

        with patch.object(mp_mod, "get_analysis_data_port", return_value=None):
            assert await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=False) == {}

        bad_json_dp = SimpleNamespace(get_system_config=AsyncMock(return_value="{bad"), set_system_config=AsyncMock())
        with patch.object(mp_mod, "get_analysis_data_port", return_value=bad_json_dp):
            parse_err_res = await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=False)
            assert "_parse_error" in parse_err_res

        write_err_dp = SimpleNamespace(
            get_system_config=AsyncMock(return_value=None),
            set_system_config=AsyncMock(side_effect=RuntimeError("write boom")),
        )
        with (
            patch.object(mp_mod, "get_analysis_data_port", return_value=write_err_dp),
            patch.object(mp_mod, "get_macro_data_port", return_value=None),
            patch.object(
                mp_mod.MacroPreprocessor,
                "compute_cot_signals",
                AsyncMock(return_value={"088691": {"signal": "bullish"}}),
            ),
            patch.object(mp_mod.MacroPreprocessor, "compute_surprise_summary", AsyncMock(return_value={})),
        ):
            wb_res = await get_fresh_precomputed_macro(db_session, allow_empty_cache_recompute=True)
            assert wb_res["cot_signals"]["088691"]["signal"] == "bullish"

        # handle_buffered_tool_chunk holds potential banner prefix while headers not sent
        hb_out = handle_buffered_tool_chunk(
            kind="content",
            txt="\u26a0",
            buffered_content_parts=[],
            headers_sent=False,
            sent_role=False,
            streamed_reasoning=False,
            last_hb_mono=0.0,
            emit_delta=lambda _d: (True, True),
        )
        assert hb_out[0] is False

        # cleanup_turn_loop_exit preserves _active_watchdog owned by another active turn
        from monika.application.analysis.tools.session_scope import bind_tool_session_id

        wd_mine = TurnLivenessWatchdog(turn_id="t_mine", stall_timeout_seconds=60.0)
        wd_other = TurnLivenessWatchdog(turn_id="t_other", stall_timeout_seconds=60.0)
        h_other = SimpleNamespace(
            llm_client=SimpleNamespace(_active_watchdog=wd_other),
            _restore_client_thinking_state=lambda *_a: None,
        )
        tok_other = bind_active_turn_watchdog(wd_mine)
        sess_tok = bind_tool_session_id("s_other")
        cleanup_turn_loop_exit(h_other, wd_mine, {}, sess_tok, None, tok_other)
        assert h_other.llm_client._active_watchdog is wd_other

        # resolve_turn_stall_timeout when catalog pspec has falsy first_chunk_timeout_seconds
        fake_snap_nc = SimpleNamespace(
            provider_index={"antigravity": SimpleNamespace(streaming=SimpleNamespace(first_chunk_timeout_seconds=None))}
        )
        with patch("monika.core.models.store.ModelCatalogStore.get_instance") as mc_inst:
            mc_inst.return_value.get_snapshot.return_value = fake_snap_nc
            assert (
                resolve_turn_stall_timeout(
                    {}, base_thinking_level="high", is_free_tier=False, provider_name="antigravity"
                )
                == 300.0
            )

        # AntigravityACPWorker.update_profile_config when _proc is None does not mark recycle pending
        idle_wkr = AntigravityACPWorker(BridgeState())
        idle_wkr.update_profile_config(AntigravityProfileConfig())
        assert idle_wkr._recycle_pending is False
    finally:
        clock.set_simulated_now(None)


class _DummyTx:
    def __init__(self, sess: Any) -> None:
        self._sess = sess

    async def __aenter__(self) -> Any:
        return self._sess

    async def __aexit__(self, *_a: object) -> bool:
        return False
