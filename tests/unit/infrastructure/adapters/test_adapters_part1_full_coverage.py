"""Full statement and branch coverage tests for infrastructure.adapters (Part 1)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.adapters import (
    DurableGraphCheckpointAdapter,
    FileAlphaCatalogAdapter,
    InfrastructureAuthMcpAdapter,
    InfrastructureBrokerClockAdapter,
    InfrastructureBrokerGatewayAdapter,
    InfrastructureBrokerHealthAdapter,
    InfrastructureLlmRuntimeAdapter,
    InfrastructureMarketDataFeedAdapter,
    InfrastructureOrderFlowAdapter,
    InfrastructureOrderIdempotencyAdapter,
    InfrastructureOrderRateThrottlerAdapter,
)
from monika.infrastructure.adapters.agent_chat_runtime_adapter import InfrastructureAgentChatRuntimeAdapter
from monika.infrastructure.adapters.agent_runtime_ops_adapter import InfrastructureAgentRuntimeOpsAdapter
from monika.infrastructure.adapters.diagnostics_runtime_adapter import InfrastructureDiagnosticsRuntimeAdapter
from monika.infrastructure.adapters.graph_runtime_adapter import InfrastructureGraphRuntimeAdapter


@pytest.mark.asyncio
async def test_agent_chat_runtime_adapter_full_coverage() -> None:
    # With injected model_provider (success, "No LLM client configured" -> None, other RuntimeError -> raise)
    mp = MagicMock()
    mp.resolve_client_for_role.return_value = "cli-1"
    a_mp = InfrastructureAgentChatRuntimeAdapter(model_provider=mp)
    assert a_mp.get_client_for_task("analyst", {"a": 1}) == "cli-1"

    mp.resolve_client_for_role.side_effect = RuntimeError("No LLM client configured for role")
    assert a_mp.get_client_for_task("analyst") is None

    mp.resolve_client_for_role.side_effect = RuntimeError("other failure")
    with pytest.raises(RuntimeError, match="other failure"):
        a_mp.get_client_for_task("analyst")

    # Without model_provider -> delegates to llm_factory
    a = InfrastructureAgentChatRuntimeAdapter()
    with patch("monika.infrastructure.providers.llm_factory.get_client_for_task", return_value="cli-2"):
        assert a.get_client_for_task("analyst") == "cli-2"

    # record_trade_to_workspace (dict vs non-dict)
    with patch(
        "monika.infrastructure.storage.journal_helper.record_trade_to_workspace",
        return_value={"obsidian_path": "/a.md", "excel_path": "/a.xlsx", "error": None},
    ):
        res = await a.record_trade_to_workspace({"k": 1}, {"sym": "EURUSD"})
        assert res.obsidian_path == "/a.md" and res.excel_path == "/a.xlsx"

    with patch("monika.infrastructure.storage.journal_helper.record_trade_to_workspace", return_value="bad"):
        res_bad = await a.record_trade_to_workspace(None, {})
        assert res_bad.obsidian_path is None

    # initialize_mcp_servers
    fake_mcp = MagicMock(initialize_servers=AsyncMock())
    with patch("monika.infrastructure.mcp.client.McpClientManager.get_instance", return_value=fake_mcp):
        await a.initialize_mcp_servers({"x": 1})
    fake_mcp.initialize_servers.assert_awaited_once()

    # filter_tool_schemas_for_capacity, resolve_prompt_capacity_tier, pad_system_prompt_to_threshold
    with (
        patch("monika.infrastructure.llm.prompt_tiers.filter_tool_schemas_for_capacity", return_value=[{"name": "t1"}]),
        patch("monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier", return_value="standard"),
        patch(
            "monika.core.llm.cache_breakpoint_manager.CacheBreakpointManager.pad_system_prompt_to_threshold",
            return_value="padded",
        ),
    ):
        assert a.filter_tool_schemas_for_capacity([{"name": "t1"}], model_name="m", settings={"x": 1}) == [
            {"name": "t1"}
        ]
        assert a.resolve_prompt_capacity_tier(model_name="m") == "standard"
        assert a.pad_system_prompt_to_threshold("sys", settings={"x": 1}) == "padded"


def test_agent_runtime_ops_adapter_full_coverage() -> None:
    ops = InfrastructureAgentRuntimeOpsAdapter()
    with patch("monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier", return_value="standard"):
        assert ops.resolve_prompt_capacity_tier(model_name="gpt-4o", settings={"a": 1}) == "standard"
        assert ops.resolve_compact_tool_budget_if_needed(model_name="gpt-4o") is None

    from monika.domain.ports.runtime_ports import PromptCapacityTier

    with (
        patch(
            "monika.infrastructure.llm.prompt_tiers.resolve_prompt_capacity_tier",
            return_value=PromptCapacityTier.COMPACT,
        ),
        patch("monika.infrastructure.llm.prompt_tiers.resolve_adaptive_compact_tool_budget", return_value=8),
        patch("monika.infrastructure.llm.prompt_tiers.compile_system_prompt_for_capacity", return_value="compiled"),
        patch("monika.infrastructure.llm.prompt_tiers.filter_tool_schemas_for_capacity", return_value=[{"name": "x"}]),
    ):
        assert ops.resolve_compact_tool_budget_if_needed(model_name="small", settings={"a": 1}) == 8
        assert ops.compile_system_prompt_for_capacity("p", model_name="m", settings={"a": 1}) == "compiled"
        assert ops.filter_tool_schemas_for_capacity([{"name": "x"}], model_name="m", settings={"a": 1}) == [
            {"name": "x"}
        ]

    with patch("monika.infrastructure.llm.context_compaction.ContextCompactionEngine", return_value="cce"):
        assert ops.create_context_compaction_engine(settings={"a": 1}, domain_profile="trading") == "cce"

    roles_base, roles_zero = ops.get_adaptive_thinking_role_sets()
    assert isinstance(roles_base, frozenset) and isinstance(roles_zero, frozenset)

    with (
        patch("monika.infrastructure.llm.adaptive_thinking.resolve_turn_thinking_budget", return_value=1024),
        patch("monika.infrastructure.llm.adaptive_thinking.clamp_thinking_budget_to_answer_room", return_value=512),
        patch("monika.infrastructure.providers.capabilities.resolve_effective_max_tokens", return_value=4096),
        patch("monika.infrastructure.providers.capabilities.validate_role_token_headroom", return_value={"ok": True}),
    ):
        assert ops.resolve_turn_thinking_budget(turn=1, called_tools=[], base_thinking="low") == 1024
        assert ops.clamp_thinking_budget_to_answer_room(1000, 2048) == 512
        assert (
            ops.resolve_effective_max_tokens(
                model_name="m", provider_name="p", requested_max_tokens=None, thinking_budget=0, thinking_level="low"
            )
            == 4096
        )
        assert ops.validate_role_token_headroom({}) == {"ok": True}

    with (
        patch(
            "monika.infrastructure.providers.llm_factory.LLMFactory",
            return_value=MagicMock(_resolve_provider=MagicMock(return_value="openai")),
        ),
        patch(
            "monika.infrastructure.providers.nine_router_provider.NineRouterProvider.ensure_running", return_value=True
        ),
        patch(
            "monika.infrastructure.auth.antigravity_bridge_launcher.ensure_antigravity_bridge_running",
            return_value="agy",
        ),
        patch(
            "monika.infrastructure.auth.antigravity_bridge.check_antigravity_bridge_health",
            return_value={"healthy": True},
        ),
    ):
        assert ops.create_llm_factory({}) is not None
        assert ops.resolve_model_provider(settings={}, model_name="gpt-4o", role_cfg={}, slot="primary") == "openai"
        assert ops.ensure_ninerouter_running() is True
        assert ops.ensure_antigravity_bridge_running() == "agy"
        assert ops.check_antigravity_bridge_health() == {"healthy": True}

    assert isinstance(ops.get_groq_model_aliases(), dict)

    with (
        patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module"),
        patch("monika.infrastructure.brokers.mt5_compat.is_native_mt5_available", side_effect=[True, False, False]),
        patch("monika.infrastructure.brokers.mt5_compat.is_mt5linux_available", side_effect=[True, False]),
    ):
        assert ops.probe_broker_library_mode() == "native Windows"
        assert ops.probe_broker_library_mode() == "Linux RPC bridge"
        assert ops.probe_broker_library_mode() == "fallback"

    with (
        patch("monika.infrastructure.brokers.mt5.client.MT5Client", return_value="mt5c"),
        patch("monika.infrastructure.browser.stealth_helpers.prune_browser_profile_caches") as mock_prune,
        patch(
            "monika.infrastructure.browser.playwright_controller.peek_playwright_browser_controller", return_value=None
        ),
        patch("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", return_value="notif"),
    ):
        assert ops.create_broker_client({}) == "mt5c"
        ops.prune_browser_profile_caches()
        assert ops.create_notifier() == "notif"

    fake_ctrl = MagicMock(prune_idle=AsyncMock(return_value=True), close=AsyncMock())
    with (
        patch("monika.infrastructure.browser.stealth_helpers.prune_browser_profile_caches"),
        patch(
            "monika.infrastructure.browser.playwright_controller.peek_playwright_browser_controller",
            return_value=fake_ctrl,
        ),
    ):
        ops.prune_browser_profile_caches()

    async def _run_prune_with_loop() -> None:
        with (
            patch("monika.infrastructure.browser.stealth_helpers.prune_browser_profile_caches"),
            patch(
                "monika.infrastructure.browser.playwright_controller.peek_playwright_browser_controller",
                return_value=fake_ctrl,
            ),
        ):
            ops.prune_browser_profile_caches()
            await asyncio.sleep(0)
            assert await ops.arecycle_idle_browser_runtime() is True
            await ops.aclose_browser_runtime()
        with patch(
            "monika.infrastructure.browser.playwright_controller.peek_playwright_browser_controller",
            return_value=None,
        ):
            assert await ops.arecycle_idle_browser_runtime() is False
            await ops.aclose_browser_runtime()

    asyncio.run(_run_prune_with_loop())
    assert fake_ctrl.prune_idle.await_count == 2
    fake_ctrl.prune_idle.assert_any_await(idle_ttl_seconds=0.0)
    fake_ctrl.close.assert_awaited_once()

    assert ops.get_spill_store_symbol("SpillRef") is not None
    with pytest.raises(AttributeError):
        ops.get_spill_store_symbol("ForbiddenAttr")
    ref = ops.create_spill_ref(locator="a", bytes_total=10, omitted_bytes=0, retrieval_hint="h")
    assert ref.locator == "a"

    from monika.infrastructure.browser import playwright_controller as pw_mod
    from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as tw_mod

    cfg_fn = getattr(ops, "configure_browser_runtime")
    cfg_fn("not-a-mapping")
    assert ops.configure_browser_runtime({"browser_idle_ttl_seconds": 30, "twitter_quarantine_ttl_hours": 8}) is None
    assert ops.configure_browser_runtime({"twitter_quarantine_ttl_hours": True}) is None
    assert pw_mod.get_playwright_browser_controller()._idle_ttl_seconds == 30.0
    assert tw_mod._DEFAULT_QUARANTINE_TTL_HOURS == 8
    ops.configure_browser_runtime(
        {
            "browser_idle_ttl_seconds": 60,
            "min_browser_free_ram_mb": 350,
            "browser_tier_mode": "auto",
            "twitter_quarantine_ttl_hours": 6,
        }
    )


@pytest.mark.asyncio
async def test_auth_mcp_adapter_full_coverage(tmp_path: Path) -> None:
    cat = FileAlphaCatalogAdapter()
    with (
        patch(
            "monika.infrastructure.adapters.auth_mcp_adapter.AlphaCatalogLoader.load_catalog_dict",
            return_value={"a": 1},
        ),
        patch(
            "monika.infrastructure.adapters.auth_mcp_adapter.AlphaCatalogLoader.hydrate_factor_registry", return_value=3
        ),
        patch(
            "monika.infrastructure.adapters.auth_mcp_adapter.AlphaCatalogLoader.read_factor_source", return_value="code"
        ),
        patch(
            "monika.infrastructure.adapters.auth_mcp_adapter.AlphaCatalogLoader.discover_factor_sources",
            return_value=[],
        ),
        patch(
            "monika.infrastructure.adapters.auth_mcp_adapter.AlphaCatalogLoader.load_factor_compute", return_value="fn"
        ),
    ):
        assert cat.load_catalog_dict() == {"a": 1}
        assert cat.hydrate_factor_registry() == 3
        assert cat.read_factor_source(tmp_path / "f.py") == "code"
        assert cat.discover_factor_sources(tmp_path) == []
        assert cat.load_factor_compute("m", tmp_path / "f.py") == "fn"

    # DurableGraphCheckpointAdapter (injected & lazy SqliteCheckpointSaver)
    fake_saver = MagicMock(aprune_disk_checkpoints=AsyncMock(return_value=2), aget_tuple=AsyncMock(return_value=("t",)))
    cp = DurableGraphCheckpointAdapter(saver=fake_saver)
    assert await cp.prune_checkpoints() == 2
    assert await cp.has_checkpoint("tid") is True

    with patch("monika.infrastructure.adapters.auth_mcp_adapter.SqliteCheckpointSaver", return_value=fake_saver):
        cp_lazy = DurableGraphCheckpointAdapter()
        assert await cp_lazy.has_checkpoint("tid") is True

    # InfrastructureAuthMcpAdapter
    fake_mcp = MagicMock()
    fake_http = MagicMock()
    adapter = InfrastructureAuthMcpAdapter(
        checkpoints_port=cp, alpha_catalog_port=cat, mcp_manager=fake_mcp, http_factory=fake_http
    )
    assert adapter.checkpoints is cp
    assert adapter.alpha_catalog is cat

    with (
        patch("monika.infrastructure.adapters.auth_mcp_adapter.get_oauth_tokens", return_value=None),
        patch("monika.infrastructure.adapters.auth_mcp_adapter.get_oauth_accounts", return_value=["acc1"]),
    ):
        st_no_tok = adapter.get_auth_status("codex")
        assert st_no_tok.authenticated is True and st_no_tok.account_count == 1

    with (
        patch("monika.infrastructure.adapters.auth_mcp_adapter.get_oauth_tokens", return_value={"access_token": "t"}),
        patch("monika.infrastructure.adapters.auth_mcp_adapter.get_oauth_accounts", return_value=[]),
        patch("monika.infrastructure.adapters.auth_mcp_adapter.get_token_expiry_timestamp", return_value=123.0),
        patch("monika.infrastructure.adapters.auth_mcp_adapter.is_token_expiring", return_value=False),
        patch("monika.infrastructure.adapters.auth_mcp_adapter.list_authenticated_providers", return_value=["codex"]),
    ):
        st_tok = adapter.get_auth_status("codex")
        assert st_tok.authenticated is True and st_tok.expires_at_epoch == 123.0
        assert adapter.list_authenticated_providers() == ["codex"]

    fake_mcp.call_tool = AsyncMock(return_value={"content": "ok"})
    assert (await adapter.invoke_mcp_tool("srv", "tl", {"a": 1})).succeeded is True
    fake_mcp.call_tool = AsyncMock(return_value="raw-str")
    assert (await adapter.invoke_mcp_tool("srv", "tl", {})).content == "raw-str"
    fake_mcp.call_tool = AsyncMock(side_effect=RuntimeError("mcp err"))
    assert (await adapter.invoke_mcp_tool("srv", "tl", {})).succeeded is False

    fake_pw = MagicMock()
    fake_pw.navigate = AsyncMock(return_value=SimpleNamespace(url="https://x", title="T", text_excerpt="txt"))
    with patch(
        "monika.infrastructure.adapters.auth_mcp_adapter.get_playwright_browser_controller", return_value=fake_pw
    ):
        assert (await adapter.navigate_browser("s1", "https://x")).succeeded is True
    fake_pw.navigate = AsyncMock(side_effect=RuntimeError("nav err"))
    with patch(
        "monika.infrastructure.adapters.auth_mcp_adapter.get_playwright_browser_controller", return_value=fake_pw
    ):
        assert (await adapter.navigate_browser("s1", "https://x")).succeeded is False

    fake_lsp = MagicMock(
        query=AsyncMock(
            return_value=SimpleNamespace(locations=[{"path": "a.py", "line": 3, "character": 1, "preview": "x"}])
        )
    )
    with patch("monika.infrastructure.adapters.auth_mcp_adapter.get_lsp_service", return_value=fake_lsp):
        locs = await adapter.query_lsp("hover", tmp_path / "a.py")
        assert len(locs) == 1

    fake_http.fetch_public_url = AsyncMock(return_value=(200, "text/plain", b"hello"))
    assert (await adapter.fetch_public_url("https://example.com")).succeeded is True
    fake_http.fetch_public_url = AsyncMock(side_effect=RuntimeError("http err"))
    assert (await adapter.fetch_public_url("https://example.com")).succeeded is False


@pytest.mark.asyncio
async def test_broker_gateway_adapter_full_coverage() -> None:
    clk = InfrastructureBrokerClockAdapter()
    with patch(
        "monika.infrastructure.adapters.broker_gateway_adapter.BrokerTimeResolver.resolve_offset_seconds",
        return_value=7200,
    ):
        snap = clk.get_clock_snapshot({"a": 1})
        assert snap.offset_seconds == 7200

    hb = MagicMock(check_ea_alive=MagicMock(return_value=(False, -1)))
    hlth = InfrastructureBrokerHealthAdapter(heartbeat_manager=hb)
    with (
        patch(
            "monika.infrastructure.adapters.broker_gateway_adapter.mt5_compat.is_native_mt5_available",
            return_value=False,
        ),
        patch(
            "monika.infrastructure.adapters.broker_gateway_adapter.mt5_compat.is_mt5linux_available", return_value=False
        ),
        patch("monika.infrastructure.adapters.broker_gateway_adapter.HeartbeatManager", return_value=hb),
    ):
        hs = await hlth.probe_health()
        assert hs.backend == "simulated" and hs.watchdog_age_seconds is None
        assert hlth.check_watchdog_alive() == (False, -1)
        assert hlth.check_watchdog_alive_for_path("/tmp/mt5") == (False, -1)
        assert hlth.check_watchdog_alive_for_path(None) == (False, -1)

    guard = MagicMock(
        generate_key=MagicMock(return_value="k1"),
        acquire_lock=AsyncMock(return_value=(True, "ok")),
        mark_completed=AsyncMock(),
        mark_failed=AsyncMock(),
        release_lock=AsyncMock(),
    )
    idem = InfrastructureOrderIdempotencyAdapter(guard=guard)
    assert idem.generate_key(symbol="EURUSD", direction="buy") == "k1"
    assert await idem.acquire_lock("k1", "EURUSD", "buy") == (True, "ok")
    await idem.mark_completed("k1", 10, {"a": 1})
    await idem.mark_failed("k1", "err")
    await idem.release_lock("k1")

    throt = MagicMock(
        acquire=AsyncMock(return_value=SimpleNamespace(allowed=True, reason="", retry_after=0.0)),
        wait_and_acquire=AsyncMock(return_value=SimpleNamespace(allowed=False, reason="limit", retry_after=2.0)),
    )
    t_ad = InfrastructureOrderRateThrottlerAdapter(throttler=throt)
    assert (await t_ad.acquire()).allowed is True
    assert (await t_ad.wait_and_acquire()).retry_after_seconds == 2.0

    dom = MagicMock()
    flow = InfrastructureOrderFlowAdapter(dom_adapter=dom)
    dom.check_dom_support = AsyncMock(return_value=False)
    assert (await flow.fetch_snapshot("EURUSD")).dom_supported is False
    dom.check_dom_support = AsyncMock(return_value=True)
    dom.fetch_dom_books = AsyncMock(return_value=[])
    assert (await flow.fetch_snapshot("EURUSD")).levels_count == 0
    dom.fetch_dom_books = AsyncMock(
        return_value=[
            SimpleNamespace(volume_real=10.0, volume=0.0, type=2),
            SimpleNamespace(volume_real=0.0, volume=5.0, type=1),
            SimpleNamespace(volume_real=0.0, volume=1.0, type=99),
        ]
    )
    snap_flow = await flow.fetch_snapshot("EURUSD")
    assert snap_flow.bid_volume == 10.0 and snap_flow.ask_volume == 5.0

    gw = InfrastructureBrokerGatewayAdapter(
        clock_port=clk,
        health_port=hlth,
        idempotency_port=idem,
        throttler_port=t_ad,
        order_flow_port=flow,
    )
    assert (
        gw.clock is clk
        and gw.health is hlth
        and gw.idempotency is idem
        and gw.throttler is t_ad
        and gw.order_flow is flow
    )

    with patch(
        "monika.infrastructure.adapters.broker_gateway_adapter.create_broker_adapter_from_settings", return_value="sim"
    ):
        assert gw.resolve_broker({}) == "sim"
    assert gw.create_simulated_broker() is not None
    assert gw.create_named_broker("simulated", initial_balance=5000.0) is not None
    with patch("monika.infrastructure.brokers.mt5_live_adapter.MT5LiveAdapter", return_value="live"):
        assert gw.create_named_broker("live") == "live"
        assert gw.create_live_broker(MagicMock(), settings={}) == "live"
    with patch("monika.infrastructure.brokers.mt5_remote_gateway_adapter.MT5RemoteGatewayAdapter", return_value="rgw"):
        assert gw.create_named_broker("remote_gateway") == "rgw"
    with patch("monika.infrastructure.brokers.ibkr_adapter.IBKRBrokerAdapter", return_value="ibkr"):
        assert gw.create_named_broker("ibkr") == "ibkr"
    with pytest.raises(ValueError, match="Unsupported named broker"):
        gw.create_named_broker("unknown")

    with patch("monika.infrastructure.brokers.mt5.client.MT5Client", return_value="cli"):
        assert gw.create_terminal_client({}) == "cli"
    assert gw.create_heartbeat_manager() is not None
    assert gw.create_rate_throttler({}) is not None
    assert gw.is_live_terminal_broker(gw.create_simulated_broker()) is False
    fake_cli = MagicMock(_run=AsyncMock(return_value=[{"ticket": 1}]))
    assert await gw.fetch_terminal_deal_history(fake_cli, 1) == [{"ticket": 1}]


@pytest.mark.asyncio
async def test_diagnostics_graph_llm_market_adapters_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # DiagnosticsRuntimeAdapter
    diag = InfrastructureDiagnosticsRuntimeAdapter()
    with (
        patch(
            "monika.infrastructure.brokers.mt5_compat.ensure_mt5_module",
            return_value=SimpleNamespace(__version__="5.0"),
        ),
        patch("monika.infrastructure.brokers.mt5_compat.is_native_mt5_available", return_value=True),
        patch("monika.infrastructure.brokers.mt5_compat.is_mt5linux_available", return_value=False),
    ):
        p_ok = diag.probe_broker_terminal_sdk()
        assert p_ok.native_available is True and p_ok.version == "5.0"
    with patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module", side_effect=RuntimeError("sdk err")):
        assert diag.probe_broker_terminal_sdk().error == "sdk err"

    with (
        patch("monika.infrastructure.auth.find_agy_binary", return_value="/usr/bin/agy"),
        patch(
            "monika.infrastructure.auth.check_antigravity_bridge_health",
            side_effect=[{"healthy": True, "tier": "pro"}, {"healthy": False}],
        ),
        patch(
            "monika.infrastructure.auth.probe_agy_cli_auth_status",
            return_value={"authenticated": True, "tier": "free", "message": "ok"},
        ),
        patch("monika.infrastructure.auth.get_oauth_tokens", return_value=None),
        patch("monika.infrastructure.auth.get_codex_cli_auth_path", return_value="/tmp/missing_codex.json"),
    ):
        assert diag.inspect_cli_auth_providers().agy_bridge_healthy is True
        assert diag.inspect_cli_auth_providers().agy_cli_authenticated is True
    with (
        patch("monika.infrastructure.auth.find_agy_binary", return_value=None),
        patch("monika.infrastructure.auth.get_oauth_tokens", return_value=None),
        patch("monika.infrastructure.auth.get_codex_cli_auth_path", return_value="/tmp/missing_codex.json"),
    ):
        assert diag.inspect_cli_auth_providers().agy_binary is None

    with patch(
        "monika.infrastructure.brokers.mt5.broker_time.BrokerTimeResolver.get_configured_offset_hours", return_value=2.0
    ):
        assert diag.get_configured_broker_offset_hours({}) == 2.0

    # probe_database_and_migrations: success & error
    fake_sess = MagicMock()
    fake_sess.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # SELECT 1
            RuntimeError("no pg_stat_activity"),
            RuntimeError("no alembic"),
        ]
    )
    fake_ctx = MagicMock(__aenter__=AsyncMock(return_value=fake_sess), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///test.db")
    with (
        patch("monika.infrastructure.database.db.init_db", AsyncMock()),
        patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx),
    ):
        db_res = await diag.probe_database_and_migrations()
        assert db_res.connected is True and db_res.alembic_table_missing is True

    fake_sess.execute = AsyncMock(
        side_effect=[
            MagicMock(),
            MagicMock(fetchall=MagicMock(return_value=[])),
            MagicMock(scalar_one_or_none=MagicMock(return_value="rev1")),
        ]
    )
    with (
        patch("monika.infrastructure.database.db.init_db", AsyncMock()),
        patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx),
    ):
        db_res2 = await diag.probe_database_and_migrations()
        assert db_res2.alembic_version == "rev1"

    with patch("monika.infrastructure.database.db.init_db", AsyncMock(side_effect=RuntimeError("db down"))):
        assert (await diag.probe_database_and_migrations()).connected is False
    with patch("monika.infrastructure.database.db.init_db", AsyncMock(side_effect=TimeoutError())):
        assert (await diag.probe_database_and_migrations()).error == "TimeoutError"

    # check_price_ohlcv_integrity: sqlite missing/no col/dup, postgres missing/ok, error
    fake_sess.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    fake_sess.execute = AsyncMock(return_value=MagicMock(scalar=MagicMock(return_value=0)))
    with patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx):
        assert (await diag.check_price_ohlcv_integrity()).table_exists is False

    fake_sess.execute = AsyncMock(
        side_effect=[
            MagicMock(scalar=MagicMock(return_value=1)),
            MagicMock(fetchall=MagicMock(return_value=[(0, "symbol")])),
        ]
    )
    with patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx):
        assert (await diag.check_price_ohlcv_integrity()).canonical_column_exists is False

    fake_sess.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    fake_sess.execute = AsyncMock(return_value=MagicMock(scalar=MagicMock(return_value=0)))
    with patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx):
        assert (await diag.check_price_ohlcv_integrity()).table_exists is False

    fake_sess.execute = AsyncMock(
        side_effect=[
            MagicMock(scalar=MagicMock(return_value=1)),
            MagicMock(scalar=MagicMock(return_value=1)),
            MagicMock(scalar=MagicMock(return_value=0)),
        ]
    )
    with patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx):
        pg_ok = await diag.check_price_ohlcv_integrity()
        assert pg_ok.canonical_column_exists is True and pg_ok.duplicate_groups == 0

    with patch("monika.infrastructure.database.db.get_session", side_effect=RuntimeError("probe fail")):
        assert (await diag.check_price_ohlcv_integrity()).error == "probe fail"

    with (
        patch(
            "monika.infrastructure.database.repositories.delivery_ledger_repo.SqlAlchemyDeliveryLedgerRepository"
        ) as mock_dl,
        patch(
            "monika.infrastructure.mcp.client.McpClientManager.get_instance",
            return_value=MagicMock(call_tool=AsyncMock(side_effect=[{"ok": True}, "non-dict"])),
        ),
        patch("monika.infrastructure.providers.provider_registry.ProviderRegistry.register") as mock_reg,
    ):
        mock_dl.return_value.count_dead_letters = AsyncMock(return_value=4)
        assert await diag.count_delivery_dead_letters() == 4
        assert await diag.call_mcp_tool("s", "t", {}) == {"ok": True}
        assert (await diag.call_mcp_tool("s", "t", {}))["ok"] is False
        diag.register_llm_provider_plugin("p1", object())
        mock_reg.assert_called_once()

    with patch("monika.infrastructure.mcp.client.McpClientManager.get_instance", return_value=None):
        assert (await diag.call_mcp_tool("s", "t", {}))["ok"] is False

    # GraphRuntimeAdapter (with and without injected ports)
    notif_port = MagicMock(
        send_info=AsyncMock(),
        send_warning=AsyncMock(),
        send_critical=AsyncMock(),
        send_proposal=AsyncMock(),
    )
    llm_rt_port = MagicMock(create_graph_checkpoint_saver=MagicMock(return_value="cp-port"))
    mp_port = MagicMock(resolve_client_for_role=MagicMock(side_effect=["cli-mp", RuntimeError("none")]))
    gr_inj = InfrastructureGraphRuntimeAdapter(
        model_provider_port=mp_port, notification_port=notif_port, llm_runtime_port=llm_rt_port
    )
    assert gr_inj.get_client_for_task("r") == "cli-mp"
    assert gr_inj.get_client_for_task("r") is None
    assert gr_inj.create_checkpoint_saver("a.db") == "cp-port"
    await gr_inj.send_info("i")
    await gr_inj.send_warning("w")
    await gr_inj.send_critical("c")
    await gr_inj.send_trade_proposal("p", analysis_id=1)

    gr_def = InfrastructureGraphRuntimeAdapter()
    fake_n_inst = MagicMock(
        send_info=AsyncMock(), send_warning=AsyncMock(), send_critical=AsyncMock(), send_proposal=AsyncMock()
    )
    fake_n_cls = MagicMock(return_value=fake_n_inst, build_trade_proposal_keyboard=MagicMock(return_value="kb"))
    with (
        patch("monika.infrastructure.providers.llm_factory.get_client_for_task", return_value="cli-def"),
        patch(
            "monika.infrastructure.providers.capabilities.resolve_effective_role_params",
            return_value=SimpleNamespace(
                raw_max_tokens=4000,
                effective_max_tokens=2000,
                thinking_level="low",
                thinking_budget=500,
                canonical_role="analyst",
            ),
        ),
        patch("monika.infrastructure.providers.capabilities.resolve_stale_timeout_floor", return_value=30.0),
        patch("monika.infrastructure.llm.context_tracker.get_context_tracker", return_value=MagicMock()),
        patch(
            "monika.infrastructure.graph.checkpointers.sqlite_checkpointer.SqliteCheckpointSaver",
            return_value="cp-sqlite",
        ),
        patch("monika.infrastructure.notifications.telegram_notifier.AgentNotifier", fake_n_cls),
    ):
        assert gr_def.get_client_for_task("r") == "cli-def"
        assert (
            gr_def.resolve_effective_role_params(
                task_role="r",
                model_name="m",
                provider_name="p",
                role_config={},
                thinking_level="low",
                settings={"s": 1},
            ).effective_max_tokens
            == 2000
        )
        assert gr_def.resolve_stale_timeout_floor() == 30.0
        gr_def.record_context_usage(input_tokens=1, output_tokens=2, step="s")
        assert gr_def.create_checkpoint_saver("b.db") == "cp-sqlite"
        await gr_def.send_info("i")
        await gr_def.send_warning("w")
        await gr_def.send_critical("c")
        await gr_def.send_trade_proposal("p", analysis_id=2)

    # LlmRuntimeAdapter
    tracker_mock = MagicMock(
        get_used_tokens=MagicMock(return_value=10),
        max_context_window=100,
        get_utilization_ratio=MagicMock(return_value=0.1),
        get_cache_hit_rate=MagicMock(return_value=0.5),
        is_approaching_limit=MagicMock(return_value=False),
        reset=MagicMock(),
    )
    llm_ad = InfrastructureLlmRuntimeAdapter(context_tracker=tracker_mock)
    with patch(
        "monika.infrastructure.adapters.llm_runtime_adapter.generate_gemini_embedding",
        AsyncMock(side_effect=[None, [0.1, 0.2]]),
    ):
        assert await llm_ad.generate_embedding("hi", settings={"a": 1}) is None
        emb = await llm_ad.generate_embedding("hi")
        assert emb is not None and emb.dimensions == 2

    with patch(
        "monika.infrastructure.adapters.llm_runtime_adapter.CreditBalanceTracker.get_full_credit_report",
        AsyncMock(side_effect=[{"p1": {"error": "low"}, "p2": {"ok": True}, "skip": "x"}, "not-dict"]),
    ):
        rep = await llm_ad.get_credit_balance_report()
        assert rep.healthy is False
        rep2 = await llm_ad.get_credit_balance_report()
        assert rep2.healthy is True and rep2.providers == {}

    with patch(
        "monika.infrastructure.adapters.llm_runtime_adapter.ToolObservationCondenser",
        return_value=MagicMock(condense_observation=AsyncMock(return_value="short")),
    ):
        cond = await llm_ad.condense_tool_observation("bash", "long raw text", settings={"a": 1})
        assert cond.was_spilled is True

    assert llm_ad.get_context_usage().used_tokens == 10
    llm_ad.reset_context_tracker(cycle_id="c1")
    with (
        patch("monika.infrastructure.llm.cache_warmer.CacheWarmer", return_value="cw"),
        patch("monika.infrastructure.graph.checkpointers.sqlite_checkpointer.SqliteCheckpointSaver", return_value="cp"),
        patch(
            "monika.infrastructure.llm.rate_limiting.gemini_rate_limiter.GeminiRateLimiter",
            return_value=MagicMock(get_usage=AsyncMock(return_value={"used": 1})),
        ) as mock_grl,
    ):
        mock_grl._ensure_initialized = AsyncMock()
        assert llm_ad.create_cache_warmer({}) == "cw"
        assert llm_ad.create_graph_checkpoint_saver("c.db") == "cp"
        usage_d = await llm_ad.get_llm_quota_usage(tx=object())
        assert "Gemini Flash" in usage_d["slots"]
        mock_grl.return_value.get_usage = AsyncMock(return_value={"used": 0, "max_rpd": 500})
        with patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEY": "",
                "GEMINI_API_KEYS": "",
                "GEMINI_PAID_API_KEY": "",
                "OPENROUTER_API_KEY": "sk-or-live",
            },
            clear=False,
        ):
            usage_non_gem = await llm_ad.get_llm_quota_usage(tx=object())
            assert usage_non_gem["slots"] == {}
            assert "openrouter" in usage_non_gem["active_providers"]

    await llm_ad.run_timesfm_universe_forecasts(
        settings={}, symbols=["XAUUSD"], tx=object()
    )  # non-AsyncSession -> early return
    from sqlalchemy.ext.asyncio import AsyncSession

    fake_asess = MagicMock(spec=AsyncSession)
    fake_tfm_on = MagicMock(enabled=True, generate_and_store_universe_forecasts=AsyncMock())
    fake_tfm_off = MagicMock(enabled=False, generate_and_store_universe_forecasts=AsyncMock())
    with patch("monika.infrastructure.ml.timesfm_engine.TimesFMEngine", side_effect=[fake_tfm_on, fake_tfm_off]):
        await llm_ad.run_timesfm_universe_forecasts(settings={}, symbols=["XAUUSD"], tx=fake_asess)
        await llm_ad.run_timesfm_universe_forecasts(settings={}, symbols=["XAUUSD"], tx=fake_asess)
    fake_tfm_on.generate_and_store_universe_forecasts.assert_awaited_once()

    # MarketDataFeedAdapter
    mkt = InfrastructureMarketDataFeedAdapter(
        search_service=MagicMock(
            search=AsyncMock(
                return_value={
                    "provider": "tavily",
                    "results": ["skip", {"title": "T", "url": "https://u", "snippet": "S", "published_date": "2026"}],
                }
            )
        ),
        web_reader=MagicMock(read_url=AsyncMock(side_effect=["bad", {"content": "body", "status_code": 200}])),
        academic_client=MagicMock(
            search_papers=AsyncMock(
                return_value={
                    "papers": ["skip", {"title": "P", "link": "https://a", "abstract": "abs", "published": "2026"}]
                }
            )
        ),
        prediction_client=MagicMock(
            fetch_macro_events=AsyncMock(
                return_value=["skip", {"id": "1", "title": "Q", "probability": 0.6, "volume": 100.0}]
            )
        ),
    )
    assert len(await mkt.search_web("q")) == 1
    assert (await mkt.read_web_url("https://u")).succeeded is False
    assert (await mkt.read_web_url("https://u")).succeeded is True
    assert len(await mkt.search_academic("q")) == 1
    assert len(await mkt.fetch_prediction_markets()) == 1
    fake_brk = MagicMock(
        check_feed=MagicMock(return_value={"is_stale": False, "age_seconds": 1.0, "reason": "ok"}),
        is_tripped=MagicMock(return_value=False),
        record_feed_heartbeat=MagicMock(),
        trip=MagicMock(return_value=True),
    )
    with (
        patch(
            "monika.infrastructure.adapters.market_data_feed_adapter.get_data_feed_circuit_breaker",
            return_value=fake_brk,
        ),
        patch(
            "monika.infrastructure.adapters.market_data_feed_adapter.prune_stale_test_profiles",
            return_value=2,
        ),
    ):
        assert mkt.check_feed_circuit("f1").age_seconds == 1.0
        mkt.record_feed_heartbeat("f1", metadata={"a": 1})
        assert mkt.trip_feed_circuit("f1", "stale") is True
        assert mkt.reap_stale_scraper_profiles() == 2
