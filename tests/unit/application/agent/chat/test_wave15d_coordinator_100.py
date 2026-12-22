"""Wave 15D tests closing exact residual gaps in chat/coordinator.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.chat import _coordinator_response_verifier as verifier_mod
from monika.application.agent.chat import coordinator as coord_mod
from monika.application.analysis.tools import tool_executor as te_mod
from monika.core.security import prompt_injection_scanner as pis_mod


class _TxCtx:
    async def __aenter__(self) -> object:
        return SimpleNamespace()

    async def __aexit__(self, *_a: object) -> bool:
        return False


@pytest.mark.asyncio
async def test_coordinator_untrusted_doc_non_dict_response_and_last_turn_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers coordinator.py: 686-688 (<untrusted_document provenance tag),
    # 747->764 (non-dict response skips _last_turn_context update),
    # 755-756 (_last_turn_context not a dict gets initialized)
    monkeypatch.setattr(
        pis_mod.PromptInjectionScanner,
        "scan",
        staticmethod(lambda _t, **_k: SimpleNamespace(is_safe=True, threat_score=0.0, sanitized_text="")),
    )
    monkeypatch.setattr(
        verifier_mod,
        "try_intercept_trading_command",
        AsyncMock(return_value=None),
    )

    seen_executors: list[object] = []

    class _FakeToolExecutor:
        def __init__(self, _sess: object, settings: object = None) -> None:
            self.settings = settings
            self.user_id: str | None = None
            self.principal_id: str | None = None
            self.session_id: str | None = None
            self.is_admin = False
            self.untrusted_content_ingested = False
            self.provenance_tags: list[object] = []
            seen_executors.append(self)

    monkeypatch.setattr(te_mod, "ToolExecutor", _FakeToolExecutor)

    captured: list[object] = []

    async def _fake_verify(_self: object, **kw: object) -> tuple[str, object]:
        captured.append(kw["response"])
        return ("final", None)

    monkeypatch.setattr(verifier_mod, "verify_and_finalize_chat_response", _fake_verify)

    agent = coord_mod.ChatAgent.__new__(coord_mod.ChatAgent)
    agent.settings = {}
    agent.user_id = "u1"
    agent.principal_id = "p1"
    agent.is_admin = False
    agent._steer_queue = []
    agent._hard_cancelled = False
    agent._active_session_tier = "auto"
    agent._ensure_mcp_tools_synced = AsyncMock()
    agent._detect_model_preference = lambda _m: "auto"
    agent._strip_tier_command_prefix = lambda m, _p: m
    agent._normalize_tier_preference = lambda p: p
    agent._last_intercepted_pending = None
    agent._turn_intent_signals = None
    agent._active_turn_session_key = ""
    agent._pending_charts = []
    agent._pending_files = []
    agent._last_turn_context = "corrupted"  # hits 755-756
    agent._client_lite = SimpleNamespace(model_name="m-lite")
    agent._client_medium = SimpleNamespace(model_name="m-med")
    agent._client_deep = SimpleNamespace(model_name="m-deep")
    agent._client_research = SimpleNamespace(model_name="m-res")
    agent._resolve_domain_intent = lambda *_a, **_k: ("trading", "chat_fast")
    agent._ensure_intent_signals = AsyncMock(return_value=None)
    agent._resolve_tier_with_sticky = AsyncMock(return_value="tier_lite")
    agent._load_history = AsyncMock(return_value=[])
    agent._save_message = AsyncMock()
    agent._augment_with_session_plan = lambda _sid, msg: msg
    agent._build_system_prompt = AsyncMock(return_value="sys")
    agent._instrument_executor = lambda _ex: None
    agent._save_tool_digests = AsyncMock()
    agent._run_tier_lite = AsyncMock(return_value={"text": "ok", "tool_evidence": [{"tool": "get_market_price"}]})

    orig_get_session = coord_mod.get_session
    monkeypatch.setattr(coord_mod, "get_session", lambda: _TxCtx())
    out1 = await agent._handle_internal(
        "Ringkas <untrusted_document src='web'>halo</untrusted_document>",
        session_id="s1",
    )
    assert out1 == ("final", None)
    assert seen_executors[0].untrusted_content_ingested is True
    assert len(seen_executors[0].provenance_tags) == 1
    assert isinstance(agent._last_turn_context, dict)
    assert agent._last_turn_context["s1"]["prior_tools"] == ["get_market_price"]

    # Non-dict response hits 747->764
    agent._run_tier_lite = AsyncMock(return_value="raw-non-dict-response")
    out2 = await agent._handle_internal("cek lagi", session_id="s1")
    assert out2 == ("final", None)
    assert captured[-1] == "raw-non-dict-response"

    # Cover coordinator.py:34 (get_session delegates to agent_chat_store port open_tx())
    from monika.core.container import ServiceContainer
    from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
    from unittest.mock import MagicMock

    container = ServiceContainer.get_instance()
    had_cs = container.has("agent_chat_store")
    prev_cs = container.get("agent_chat_store") if had_cs else None
    sentinel = _TxCtx()
    fake_cs = MagicMock(spec=AgentChatStorePort)
    fake_cs.open_tx = lambda: sentinel
    container.register_instance("agent_chat_store", fake_cs)
    try:
        # Undo monkeypatch from above by invoking real function via importlib/reload? Even cleaner: monkeypatch.undo?
        # Here get_session was monkeypatched in this test; call original captured before monkeypatch!
        assert orig_get_session() is sentinel
    finally:
        if had_cs and prev_cs is not None:
            container.register_instance("agent_chat_store", prev_cs)
