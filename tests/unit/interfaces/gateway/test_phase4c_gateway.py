from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import runpy
import sys
import time
from collections import UserDict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from monika.interfaces.gateway import agent_runtime, api_server, webhook_ingress
from monika.interfaces.gateway.webhook_normalizer import normalize_tradingview_payload


def test_acp_server_main_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.interfaces.gateway.acp_server as acp_mod

    monkeypatch.setattr("monika.application.services.acp_service.run_acp_stdio", lambda: 0)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(Path(acp_mod.__file__).resolve()), run_name="__main__")
    assert exc.value.code == 0


@pytest.mark.asyncio
async def test_agent_runtime_streams_cache_and_execute_query(monkeypatch: pytest.MonkeyPatch) -> None:
    agent_runtime.GatewayAgentRuntime.reset()
    assert agent_runtime.GatewayAgentRuntime.get_runner() is None

    # 1. generate_live_sse_stream: empty chunk skipped, text chunk emitted, None stops
    q: asyncio.Queue[str | None] = asyncio.Queue()
    await q.put("")
    await q.put("hello")
    await q.put(None)
    live_chunks = [c async for c in agent_runtime.generate_live_sse_stream("req-1", "monika", q)]
    assert len(live_chunks) == 3
    assert '"hello"' in live_chunks[0]
    assert '"finish_reason": "stop"' in live_chunks[1]
    assert live_chunks[2] == "data: [DONE]\n\n"

    # 2. generate_stream_chunks
    with patch.object(agent_runtime.asyncio, "sleep", new_callable=AsyncMock):
        static_chunks = [c async for c in agent_runtime.generate_stream_chunks("req-2", "monika", ["a", "b"])]
    assert len(static_chunks) == 4
    assert static_chunks[-1] == "data: [DONE]\n\n"

    # 3. GatewayAgentRuntime cache hit, default caller, custom caller, and LRU eviction
    created_calls: list[dict] = []

    class FakeChatAgent:
        def __init__(self, **kwargs):
            created_calls.append(kwargs)

    import monika.application.agent.chat_agent as real_chat_agent_mod
    import monika.core.config.settings as real_settings_mod

    fake_container = SimpleNamespace(get=lambda k: "exec_svc" if k == "execution_service" else None)
    monkeypatch.setattr(real_chat_agent_mod, "ChatAgent", FakeChatAgent)
    monkeypatch.setattr(real_settings_mod, "load_settings", lambda: {"cfg": True})
    monkeypatch.setattr(agent_runtime.GatewayAgentRuntime, "_MAX_CACHED_SESSIONS", 1)

    with patch("monika.core.container.get_container", return_value=fake_container):
        a1 = agent_runtime.get_default_chat_agent(is_admin=False, session_id=None)
        a1_again = agent_runtime.get_default_chat_agent(is_admin=False, session_id="")
        assert a1 is a1_again
        assert created_calls[0]["user_id"] == "api_client"

        a2 = agent_runtime.get_default_chat_agent(is_admin=True, session_id="s-2")
        assert a2 is not a1
        assert created_calls[1]["user_id"] == "api_client:s-2"
        assert len(agent_runtime.GatewayAgentRuntime._agent_instances) == 1
        agent_runtime.GatewayAgentRuntime.reset()

    # 4. execute_query with custom runner
    async def _runner(sid: str, txt: str, meta: dict) -> str:
        return f"{sid}:{txt}:{meta.get('k')}"

    agent_runtime.set_agent_runner(_runner)
    assert await agent_runtime.execute_query("s1", "hi", {"k": "v"}) == "s1:hi:v"
    agent_runtime.set_agent_runner(None)

    # 5. execute_query -> api_server resolver WITHOUT session_id param, unified path, dict & non-dict metadata
    class UnifiedAgent:
        def _resolve_domain_intent(self):
            return ("trading", "chat")

        def get_domain_client(self):
            return None

    unified = UnifiedAgent()
    monkeypatch.setattr(api_server, "get_default_chat_agent", lambda is_admin=False: unified)
    with patch(
        "monika.application.services.agent_runtime_service.AgentRuntimeFacade.run_gateway_unified_turn",
        new_callable=AsyncMock,
        return_value=("unified_reply", {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}),
    ) as mock_unified:
        meta_dict = {"messages": [{"role": "user", "content": "hi"}], "is_admin": True}
        out = await agent_runtime.execute_query("s2", "hi", meta_dict)
        assert out == "unified_reply"
        assert meta_dict["_usage_out"]["total_tokens"] == 8

        meta_userdict = UserDict({"messages": [{"role": "user", "content": "hi"}]})
        out2 = await agent_runtime.execute_query("s2", "hi", meta_userdict)  # type: ignore[arg-type]
        assert out2 == "unified_reply"
        assert mock_unified.await_count == 2

    # 6. execute_query -> api_server resolver WITH session_id param + non-unified agent + pending with/without desc
    stub_agent = MagicMock()
    stub_agent.handle = AsyncMock(
        side_effect=[
            ("base1", None),
            ("base2", SimpleNamespace(description="Close #1")),
            ("base3", SimpleNamespace(direction="BUY", symbol="EURUSD")),
        ]
    )
    monkeypatch.setattr(api_server, "get_default_chat_agent", lambda is_admin=False, session_id=None: stub_agent)
    assert await agent_runtime.execute_query("s3", "q1", {}) == "base1"
    assert "[Action Proposed]: Close #1" in await agent_runtime.execute_query("s3", "q2", {})
    assert "[Action Proposed]: BUY EURUSD" in await agent_runtime.execute_query("s3", "q3", {})

    # 7. execute_query when api_server not in sys.modules + exception path
    with patch.dict(sys.modules, {"monika.interfaces.gateway.api_server": None}):  # type: ignore[dict-item]
        with patch.object(agent_runtime, "get_default_chat_agent", side_effect=RuntimeError("boom")):
            err_reply = await agent_runtime.execute_query("s4", "q4", {})
    assert "Error processing query (error_id=" in err_reply


def test_webhook_normalizer_all_branches() -> None:
    # bytes + JSON dict + exchange prefix + close direction + valid price/sl/tp
    res1 = normalize_tradingview_payload(
        json.dumps(
            {
                "ticker": "FX:EURUSD",
                "action": "exit",
                "volume": "0.25",
                "price": "1.10",
                "sl": "1.09",
                "tp": "1.12",
            }
        ).encode("utf-8")
    )
    assert res1["symbol"] == "EURUSD"
    assert res1["direction"] == "CLOSE"
    assert res1["event_type"] == "close_signal"
    assert res1["volume"] == 0.25
    assert res1["price"] == 1.10
    assert res1["sl"] == 1.09
    assert res1["tp"] == 1.12

    # str non-dict JSON -> comment fallback? raises missing ticker
    with pytest.raises(ValueError, match="Missing ticker/symbol"):
        normalize_tradingview_payload("[1, 2, 3]")

    # non-str/bytes/dict fallback (int) -> raises missing ticker
    with pytest.raises(ValueError, match="Missing ticker/symbol"):
        normalize_tradingview_payload(12345)  # type: ignore[arg-type]

    # key=value and key:value and # comment and plain comment_lines, sell direction, invalid numeric price/sl/tp
    raw_kv = """
# ignored comment
ticker = XAUUSD
side: short
price = bad_num
sl = bad_sl
tp = bad_tp
extra freeform note
"""
    res2 = normalize_tradingview_payload(raw_kv)
    assert res2["symbol"] == "XAUUSD"
    assert res2["direction"] == "SELL"
    assert res2["volume"] is None
    assert res2["price"] is None
    assert res2["sl"] is None
    assert res2["tp"] is None
    assert "extra freeform note" in res2["comment"]

    # Unknown action
    with pytest.raises(ValueError, match="Unknown alert action"):
        normalize_tradingview_payload({"ticker": "XAUUSD", "action": "hold"})

    # Key=value text WITHOUT freeform comment_lines (branch 46->49)
    res_no_comment = normalize_tradingview_payload("ticker=EURUSD\naction=buy")
    assert res_no_comment["symbol"] == "EURUSD"

    # Non-numeric and non-positive volume
    with pytest.raises(ValueError, match="Invalid volume"):
        normalize_tradingview_payload({"ticker": "XAUUSD", "action": "buy", "volume": "abc"})
    with pytest.raises(ValueError, match="positif"):
        normalize_tradingview_payload({"ticker": "XAUUSD", "action": "buy", "volume": 0})


@pytest.mark.asyncio
async def test_webhook_ingress_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    webhook_ingress.WebhookIngressRouter.reset()
    verifier = webhook_ingress.WebhookSignatureVerifier(
        primary_secret="primary_sec",
        secondary_secret="secondary_sec",
        max_drift_seconds=60.0,
    )
    assert verifier.verify_signature(b"body", "") is False
    sec_sig = verifier.compute_signature(b"body", b"secondary_sec")
    assert verifier.verify_signature(b"body", f"sha256={sec_sig}") is True
    assert verifier.verify_signature(b"body", "deadbeef") is False

    verifier_bytes = webhook_ingress.WebhookSignatureVerifier(
        primary_secret=b"p",  # type: ignore[arg-type]
        secondary_secret=None,
    )
    assert verifier_bytes.secondary_secret is None
    assert verifier_bytes.verify_signature(b"body", "wrong") is False  # secondary_secret None branch (100->105)
    verifier_bytes2 = webhook_ingress.WebhookSignatureVerifier(
        primary_secret=b"p",  # type: ignore[arg-type]
        secondary_secret=b"s",  # type: ignore[arg-type]
    )
    assert verifier_bytes2.secondary_secret == b"s"

    # Timestamp checks
    assert verifier.verify_timestamp("")[0] is False
    now = 1_700_000_000.0
    assert verifier.verify_timestamp(str(int(now * 1000)), now=now)[0] is True  # ms timestamp
    assert verifier.verify_timestamp("2023-11-14T22:13:20", now=now)[0] is True  # naive isoformat
    assert verifier.verify_timestamp("2023-11-14T22:13:20Z", now=now)[0] is True  # aware isoformat (118->120)
    assert verifier.verify_timestamp("not-a-timestamp", now=now)[0] is False
    assert verifier.verify_timestamp(str(now + 100.0), now=now)[0] is False
    assert verifier.verify_timestamp(str(now - 120.0), now=now)[0] is False

    # Router without signature enforcement and verifier=None
    router_no_auth = webhook_ingress.WebhookIngressRouter(
        verifier=None,
        enforce_signature=False,
        enforce_timestamp=False,
        nonce_db_path=tmp_path / "nonces1.db",
    )
    res_unhandled = await router_no_auth.process_event(b"", {}, now=now)
    assert res_unhandled.status == webhook_ingress.WebhookIngressStatus.UNHANDLED_EVENT
    assert res_unhandled.is_success is False

    # Payload transformer failure & invalid json
    res_bad_json = await router_no_auth.process_event(b"{bad", {}, now=now)
    assert res_bad_json.status == webhook_ingress.WebhookIngressStatus.INVALID_PAYLOAD

    res_bad_tf = await router_no_auth.process_event(
        b"ok",
        {},
        now=now + 1,
        payload_transformer=lambda _b: (_ for _ in ()).throw(ValueError("bad tf")),
    )
    assert res_bad_tf.status == webhook_ingress.WebhookIngressStatus.INVALID_PAYLOAD

    # Handler success & handler error
    async def _ok_handler(payload, headers):
        return {"ok": payload.get("v")}

    async def _err_handler(payload, headers):
        raise RuntimeError("handler boom")

    router_no_auth.register_handler("evt_ok", _ok_handler)
    res_ok = await router_no_auth.process_event(
        b"raw",
        {},
        now=now + 2,
        payload_transformer=lambda _b: {"event_type": "evt_ok", "v": 1},
    )
    assert res_ok.is_success is True

    router_no_auth.register_handler("evt_err", _err_handler)
    res_err = await router_no_auth.process_event(
        json.dumps({"event_type": "evt_err"}).encode("utf-8"),
        {},
        now=now + 3,
    )
    assert res_err.status == webhook_ingress.WebhookIngressStatus.HANDLER_ERROR

    # Enforced signature with missing verifier & invalid signature
    router_strict_no_ver = webhook_ingress.WebhookIngressRouter(
        verifier=None,
        enforce_signature=True,
        enforce_timestamp=True,
        nonce_db_path=tmp_path / "nonces2.db",
    )
    res_no_ver = await router_strict_no_ver.process_event(b"{}", {}, now=now)
    assert res_no_ver.status == webhook_ingress.WebhookIngressStatus.INVALID_SIGNATURE

    router_strict = webhook_ingress.WebhookIngressRouter(
        verifier=verifier,
        enforce_signature=True,
        enforce_timestamp=True,
        nonce_db_path=tmp_path / "nonces3.db",
    )
    res_bad_sig = await router_strict.process_event(b"{}", {"X-Signature": "wrong"}, now=now)
    assert res_bad_sig.status == webhook_ingress.WebhookIngressStatus.INVALID_SIGNATURE

    # Expired timestamp & replay via process_event (lines 235-236, 242-243)
    good_sig_empty = verifier.compute_signature(b"{}")
    res_exp_ts = await router_strict.process_event(
        b"{}",
        {"X-Signature": good_sig_empty, "X-Timestamp": str(now - 500)},
        now=now,
    )
    assert res_exp_ts.status == webhook_ingress.WebhookIngressStatus.EXPIRED_TIMESTAMP

    assert (
        await router_strict.process_event(
            b"{}",
            {"X-Signature": good_sig_empty, "X-Timestamp": str(now)},
            now=now,
        )
    ).status == webhook_ingress.WebhookIngressStatus.UNHANDLED_EVENT
    res_replay = await router_strict.process_event(
        b"{}",
        {"X-Signature": good_sig_empty, "X-Timestamp": str(now)},
        now=now,
    )
    assert res_replay.status == webhook_ingress.WebhookIngressStatus.REPLAY_DETECTED

    # Eviction + durable nonce store replay branch (lines 188, 191->192, 195-196)
    monkeypatch.setattr(webhook_ingress, "MAX_NONCE_CACHE_SIZE", 1)
    assert await router_strict._check_and_record_nonce("n1", now) is True
    assert await router_strict._check_and_record_nonce("n1", now) is False  # in-memory cache hit
    assert await router_strict._check_and_record_nonce("n2", now + 2000) is True  # cutoff eviction (line 188)
    assert await router_strict._check_and_record_nonce("n3", now + 2001) is True
    # Clear memory cache so DB replay triggers lines 195-196
    router_strict._seen_nonces.clear()
    assert await router_strict._check_and_record_nonce("n3", now + 2002) is False


def test_api_server_endpoints_and_streaming(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRADINGVIEW_PASSPHRASE", raising=False)
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("GATEWAY_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("WEBHOOK_SECONDARY_SECRET", raising=False)
    monkeypatch.delenv("GATEWAY_WEBHOOK_SECONDARY_SECRET", raising=False)
    webhook_ingress.WebhookIngressRouter.reset()
    agent_runtime.GatewayAgentRuntime.reset()

    app = api_server.create_gateway_app()
    client = TestClient(app)

    # 1. Health & models
    assert client.get("/health").status_code == 200
    assert client.get("/v1/status").status_code == 200
    models_res = client.get("/v1/models")
    assert models_res.status_code == 200
    assert len(models_res.json()["data"]) >= 1

    # 2. _webhook_http_status enum & fallback string paths
    assert api_server._webhook_http_status(webhook_ingress.WebhookIngressStatus.INVALID_SIGNATURE) == 401
    assert api_server._webhook_http_status(webhook_ingress.WebhookIngressStatus.REPLAY_DETECTED) == 409
    assert api_server._webhook_http_status(webhook_ingress.WebhookIngressStatus.INVALID_PAYLOAD) == 400
    assert api_server._webhook_http_status(webhook_ingress.WebhookIngressStatus.HANDLER_ERROR) == 500
    assert api_server._webhook_http_status("invalid_signature") == 401
    assert api_server._webhook_http_status("replay_detected") == 409
    assert api_server._webhook_http_status("invalid_payload") == 400
    assert api_server._webhook_http_status("handler_error") == 500
    assert api_server._webhook_http_status("unhandled_event") == 202

    # 3. Chat completions auth & validation failures
    env = {
        "DASHBOARD_API_KEYS": "viewer:view_k,operator:ops_k,admin:adm_k",
        "DASHBOARD_API_KEY": "",
    }
    with patch.dict("os.environ", env):
        assert (
            client.post(
                "/v1/chat/completions?token=adm_k",
                json={"messages": [{"role": "user", "content": "hi"}]},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer wrong"},
                json={"messages": [{"role": "user", "content": "hi"}]},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "view_k"},
                json={"messages": [{"role": "user", "content": "hi"}]},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={"messages": []},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={"messages": [{"role": "system", "content": "hi"}]},
            ).status_code
            == 400
        )

        # Loop guard 429
        with patch.object(api_server._api_loop_guard, "check_and_record", return_value=(False, "duplicate")):
            assert (
                client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": "ops_k"},
                    json={"messages": [{"role": "user", "content": "hi"}]},
                ).status_code
                == 429
            )

        # Non-stream with _usage_out (cached_tokens > 0 and == 0) and without _usage_out, plus tier mappings
        async def _fake_exec_usage(sid: str, msg: str, meta: dict) -> str:
            if msg == "with_usage":
                meta["_usage_out"] = {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                    "cached_tokens": 4,
                }
            elif msg == "/slash_no_cache":
                meta["_usage_out"] = {
                    "prompt_tokens": 8,
                    "completion_tokens": 2,
                    "total_tokens": 10,
                    "cached_tokens": 0,
                }
            return "ok reply"

        with (
            patch.object(api_server._api_loop_guard, "check_and_record", return_value=(True, "ok")),
            patch.object(api_server, "execute_query", side_effect=_fake_exec_usage),
        ):
            r_flash = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={
                    "model": "gemini-flash",
                    "messages": [{"role": "user", "content": "with_usage"}],
                    "metadata": {"explicit_domain": "trading", "plan_mode": False},
                },
            )
            assert r_flash.status_code == 200
            assert r_flash.json()["usage"]["prompt_tokens_details"]["cached_tokens"] == 4

            r_slash = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={
                    "model": "gemini-flash",
                    "messages": [{"role": "user", "content": "/slash_no_cache"}],
                },
            )
            assert r_slash.status_code == 200
            assert "prompt_tokens_details" not in r_slash.json()["usage"]

            r_claude = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "adm_k"},
                json={"model": "claude-sonnet", "messages": [{"role": "user", "content": "no_usage"}]},
            )
            assert r_claude.status_code == 200

            r_ds = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={"model": "deepseek-v4", "messages": [{"role": "user", "content": "no_usage"}]},
            )
            assert r_ds.status_code == 200

            # Stream via runner/stub path (get_default_chat_agent returns MagicMock -> lines 213-218)
            with patch.object(api_server, "get_default_chat_agent", return_value=MagicMock()):
                r_stream_stub = client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": "ops_k"},
                    json={"model": "other", "stream": True, "messages": [{"role": "user", "content": "stream1"}]},
                )
            assert r_stream_stub.status_code == 200
            assert "data: [DONE]" in r_stream_stub.text

        # Stream via live unified agent path (both emitted delta and fallback full reply)
        class LiveUnifiedAgent:
            def _resolve_domain_intent(self):
                return ("trading", "chat")

        async def _exec_live_delta(sid: str, msg: str, meta: dict) -> str:
            cb = meta.get("_delta_cb")
            if msg == "delta" and cb:
                await cb("")
                await cb("chunk1")
                return "chunk1"
            return "fallback_reply"

        with (
            patch.object(api_server._api_loop_guard, "check_and_record", return_value=(True, "ok")),
            patch.object(api_server, "get_default_chat_agent", return_value=LiveUnifiedAgent()),
            patch.object(api_server, "execute_query", side_effect=_exec_live_delta),
        ):
            r_live1 = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={"model": "monika-trader", "stream": True, "messages": [{"role": "user", "content": "delta"}]},
            )
            assert r_live1.status_code == 200
            assert "chunk1" in r_live1.text

            r_live2 = client.post(
                "/v1/chat/completions",
                headers={"X-API-Key": "ops_k"},
                json={"model": "monika-trader", "stream": True, "messages": [{"role": "user", "content": "nodelta"}]},
            )
            assert r_live2.status_code == 200
            assert "fallback_reply" in r_live2.text

    # 4. Webhooks: missing verifier -> 503
    assert client.post("/api/v1/webhooks/tradingview", json={"ticker": "EURUSD", "action": "buy"}).status_code == 503
    assert client.post("/api/v1/webhooks/ingress", json={"event_type": "ping"}).status_code == 503

    # 5. Webhooks with secret configured
    secret = "wh_secret_123"
    monkeypatch.setenv("WEBHOOK_SECRET", secret)
    monkeypatch.setenv("TRADINGVIEW_PASSPHRASE", "pass123")
    webhook_ingress.WebhookIngressRouter.reset()
    # Point nonce DB to tmp_path via get_instance override
    router = webhook_ingress.WebhookIngressRouter(
        verifier=webhook_ingress.WebhookSignatureVerifier(secret),
        enforce_signature=True,
        enforce_timestamp=True,
        nonce_db_path=tmp_path / "api_wh.db",
    )

    async def _tv_handler(payload, headers):
        return {"handled": payload.get("symbol")}

    router.register_handler("trade_signal", _tv_handler)
    monkeypatch.setattr(webhook_ingress, "get_webhook_router", lambda: router)

    now_ts = str(int(time.time()))
    tv_bad_pass = json.dumps({"ticker": "EURUSD", "action": "buy", "passphrase": "wrong"}).encode("utf-8")
    sig_bad_pass = hmac.new(secret.encode("utf-8"), tv_bad_pass, hashlib.sha256).hexdigest()
    assert (
        client.post(
            "/api/v1/webhooks/tradingview",
            content=tv_bad_pass,
            headers={"X-Signature": sig_bad_pass, "X-Timestamp": now_ts},
        ).status_code
        == 403
    )

    tv_ok = json.dumps({"ticker": "EURUSD", "action": "buy", "volume": 0.1, "passphrase": "pass123"}).encode("utf-8")
    sig_ok = hmac.new(secret.encode("utf-8"), tv_ok, hashlib.sha256).hexdigest()
    r_tv_ok = client.post(
        "/api/v1/webhooks/tradingview",
        content=tv_ok,
        headers={"X-Signature": sig_ok, "X-Timestamp": now_ts},
    )
    assert r_tv_ok.status_code == 202
    assert r_tv_ok.json()["signal"]["symbol"] == "EURUSD"

    # Also test TradingView webhook with empty TRADINGVIEW_PASSPHRASE (branch 301->305)
    monkeypatch.setenv("TRADINGVIEW_PASSPHRASE", "")
    tv_ok2 = json.dumps({"ticker": "XAUUSD", "action": "sell", "volume": 0.2}).encode("utf-8")
    sig_ok2 = hmac.new(secret.encode("utf-8"), tv_ok2, hashlib.sha256).hexdigest()
    r_tv_ok2 = client.post(
        "/api/v1/webhooks/tradingview",
        content=tv_ok2,
        headers={"X-Signature": sig_ok2, "X-Timestamp": now_ts},
    )
    assert r_tv_ok2.status_code == 202
    assert r_tv_ok2.json()["signal"]["symbol"] == "XAUUSD"

    # Rejected TV webhook (invalid sig -> 401)
    assert (
        client.post(
            "/api/v1/webhooks/tradingview",
            content=tv_ok,
            headers={"X-Signature": "bad", "X-Timestamp": now_ts},
        ).status_code
        == 401
    )

    # General ingress: invalid sig -> 401, valid -> 202
    gen_body = json.dumps({"event_type": "custom.evt"}).encode("utf-8")
    gen_sig = hmac.new(secret.encode("utf-8"), gen_body, hashlib.sha256).hexdigest()
    assert (
        client.post(
            "/api/v1/webhooks/ingress",
            content=gen_body,
            headers={"X-Signature": "bad", "X-Timestamp": now_ts},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/webhooks/ingress",
            content=gen_body,
            headers={"X-Signature": gen_sig, "X-Timestamp": now_ts},
        ).status_code
        == 202
    )


@pytest.mark.asyncio
async def test_api_server_webhook_body_read_error_and_stream_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRADINGVIEW_PASSPHRASE", raising=False)
    fake_req = MagicMock()
    fake_req.body = AsyncMock(side_effect=RuntimeError("stream broken"))

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc1:
        await api_server.tradingview_webhook(fake_req)
    assert exc1.value.status_code == 400

    with pytest.raises(HTTPException) as exc2:
        await api_server.general_webhook_ingress(fake_req)
    assert exc2.value.status_code == 400

    # Cover early stream close cancelling driver_task (lines 204-209)
    class LiveUnifiedAgent:
        def _resolve_domain_intent(self):
            return ("trading", "chat")

    started = asyncio.Event()

    async def _slow_exec(*_a, **_kw) -> str:
        started.set()
        await asyncio.sleep(10)
        return "late"

    mock_http_req = MagicMock()
    mock_http_req.client = SimpleNamespace(host="127.0.0.1")
    mock_http_req.headers = {"X-API-Key": "ops_k"}
    mock_http_req.query_params = {}
    mock_http_req.state = SimpleNamespace()

    with (
        patch.dict("os.environ", {"DASHBOARD_API_KEYS": "operator:ops_k", "DASHBOARD_API_KEY": ""}),
        patch.object(api_server._api_loop_guard, "check_and_record", return_value=(True, "ok")),
        patch.object(api_server, "get_default_chat_agent", return_value=LiveUnifiedAgent()),
        patch.object(api_server, "execute_query", side_effect=_slow_exec),
    ):
        resp = await api_server.chat_completions(
            api_server.ChatCompletionRequest(
                model="monika-trader",
                stream=True,
                messages=[api_server.ChatMessage(role="user", content="hi")],
            ),
            mock_http_req,
        )
        await started.wait()
        # Drive one step of body_iterator? Wait: _generate_live_sse_stream awaits token_queue.get(),
        # so wrap it with a task or close after starting iteration via asyncio.create_task
        iter_task = asyncio.create_task(resp.body_iterator.__anext__())  # type: ignore[attr-defined]
        await asyncio.sleep(0.02)
        iter_task.cancel()
        try:
            await iter_task
        except asyncio.CancelledError, StopAsyncIteration:
            pass
        await resp.body_iterator.aclose()  # type: ignore[attr-defined]
