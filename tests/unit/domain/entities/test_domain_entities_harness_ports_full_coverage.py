"""Comprehensive 100% statement and branch coverage tests for domain/entities, domain/harness, and domain/ports."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from monika.domain.entities import (
    VALID_ORDER_TRANSITIONS,
    InvalidOrderStateTransitionError,
    OrderEntity,
    OrderStatus,
    PositionEntity,
    TradeTriggerEntity,
)
from monika.domain.harness import (
    ComponentType,
    HarnessComponent,
    HarnessDiff,
    HarnessViolationError,
    SurfaceSpec,
)
from monika.domain.ports import (
    analysis_repository,
    backtest_port,
    benchmark_repository,
    broker_gateway_port,
    delivery_ledger_port,
    llm_hooks,
    macro_data_port,
    mcp,
    memory_store_port,
    notifier,
    risk_ports,
    runtime_ports,
    service_dashboard_store_port,
    service_operator_store_port,
)


def test_harness_models_full_coverage() -> None:
    assert issubclass(HarnessViolationError, ValueError)
    c1 = HarnessComponent(rel_path="systemprompt.md", component_type=ComponentType.SYSTEM_PROMPT, content="hello")
    assert len(c1.checksum) == 64

    c2 = HarnessComponent(
        rel_path="guardrails.md",
        component_type=ComponentType.GUARDRAIL,
        content="rules",
        checksum="explicit-checksum",
    )
    assert c2.checksum == "explicit-checksum"

    spec = SurfaceSpec(
        name="monika",
        always_on=("systemprompt.md",),
        always_on_max_chars=1000,
        always_on_cap_reason="budget",
        skill_dir="skills",
        subagent_dir="sub_agents",
        script_dir="scripts",
        plugin_dir="plugins",
    )
    assert spec.name == "monika"

    empty_diff = HarnessDiff()
    assert empty_diff.is_empty is True
    assert empty_diff.summary() == {"added_count": 0, "modified_count": 0, "removed_count": 0}

    non_empty_diff = HarnessDiff(added={"a.md": "1"}, modified={"b.md": "2"}, removed=("c.md",))
    assert non_empty_diff.is_empty is False
    assert non_empty_diff.summary() == {"added_count": 1, "modified_count": 1, "removed_count": 1}


def test_order_status_and_order_entity_full_coverage() -> None:
    assert OrderStatus.FILLED.is_terminal is True
    assert OrderStatus.PENDING_SUBMIT.is_terminal is False
    assert OrderStatus.PENDING_SUBMIT.can_transition_to("submitted") is True
    assert OrderStatus.PENDING_SUBMIT.can_transition_to("unknown_status") is False
    assert OrderStatus.PENDING_SUBMIT.can_transition_to(cast(Any, None)) is False
    assert OrderStatus.FILLED.can_transition_to(OrderStatus.FILLED) is False
    assert OrderStatus.PENDING_SUBMIT.can_transition_to(OrderStatus.PENDING_SUBMIT) is True
    assert OrderStatus.PENDING_SUBMIT.can_transition_to(OrderStatus.ACCEPTED) is False
    assert OrderStatus.SUBMITTED in VALID_ORDER_TRANSITIONS[OrderStatus.PENDING_SUBMIT]

    # OrderEntity validator fail-closed checks
    for kwargs in (
        {"requested_volume": 0.0, "requested_price": 1.1, "order_type": "MARKET", "direction": "BUY"},
        {"requested_volume": 0.1, "requested_price": -1.0, "order_type": "MARKET", "direction": "BUY"},
        {"requested_volume": 0.1, "requested_price": 0.0, "order_type": "LIMIT", "direction": "BUY"},
        {"requested_volume": 0.1, "requested_price": 1.1, "order_type": "MARKET", "direction": "HOLD"},
    ):
        with pytest.raises(ValidationError):
            OrderEntity(symbol="EURUSD", **kwargs)

    # Market order with 0.0 price is permitted
    mkt = OrderEntity(symbol="EURUSD", order_type="MARKET", direction="BUY", requested_price=0.0, requested_volume=0.1)
    assert mkt.is_terminal is False
    assert mkt.can_transition_to(OrderStatus.INTENT_COMMITTED) is True
    assert mkt.to_dict()["symbol"] == "EURUSD"

    # Same-state transitions (allowed vs disallowed)
    evt_same = mkt.transition_to(OrderStatus.PENDING_SUBMIT, allow_same_state=True)
    assert evt_same["to_status"] == "pending_submit"
    with pytest.raises(InvalidOrderStateTransitionError, match="same state"):
        mkt.transition_to(OrderStatus.PENDING_SUBMIT, allow_same_state=False)

    # Illegal transition
    with pytest.raises(InvalidOrderStateTransitionError, match="Illegal order state transition"):
        mkt.transition_to(OrderStatus.ACCEPTED)

    # INTENT_COMMITTED sets intent_committed_at once, does not overwrite if already set
    evt_ic1 = mkt.transition_to("intent_committed", reason="lock")
    assert evt_ic1["to_status"] == "intent_committed"
    first_ic = mkt.intent_committed_at
    assert first_ic is not None
    mkt.transition_to(OrderStatus.INTENT_COMMITTED)
    assert mkt.intent_committed_at == first_ic

    # Transition to SUBMITTED then FILLED with all optional fields
    mkt.transition_to(OrderStatus.SUBMITTED)
    evt_fill = mkt.transition_to(
        OrderStatus.FILLED,
        reason="filled",
        executed_price=1.1050,
        ticket=9988,
        slippage_pips=0.2,
        filled_volume=0.1,
    )
    assert evt_fill["ticket"] == 9988
    assert mkt.settlement_committed_at is not None
    assert mkt.is_terminal is True

    # Terminal transition rejected
    with pytest.raises(InvalidOrderStateTransitionError, match="is terminal"):
        mkt.transition_to(OrderStatus.CANCELLED)

    # Transition to FILLED when settlement_committed_at already pre-populated
    preset_ts = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    pre_settled = OrderEntity(
        symbol="EURUSD",
        order_type="LIMIT",
        direction="SELL",
        requested_price=1.2,
        requested_volume=0.2,
        status=OrderStatus.SUBMITTED,
        settlement_committed_at=preset_ts,
    )
    pre_settled.transition_to(OrderStatus.FILLED)
    assert pre_settled.settlement_committed_at == preset_ts

    # from_orm: existing entity, ORM without is_paper (defaults False), ORM with is_paper=True
    assert OrderEntity.from_orm(mkt) is mkt
    orm_none = SimpleNamespace(
        symbol="GBPUSD",
        order_type="LIMIT",
        direction="BUY",
        requested_price=1.25,
        requested_volume=0.5,
    )
    ent_none = OrderEntity.from_orm(orm_none)
    assert ent_none.is_paper is False

    orm_paper = SimpleNamespace(
        symbol="GBPUSD",
        order_type="LIMIT",
        direction="BUY",
        requested_price=1.25,
        requested_volume=0.5,
        is_paper=True,
    )
    assert OrderEntity.from_orm(orm_paper).is_paper is True


def test_position_entity_full_coverage() -> None:
    for kwargs in (
        {"volume": 0.0, "entry_price": 1.1, "direction": "buy"},
        {"volume": 0.1, "entry_price": 0.0, "direction": "buy"},
        {"volume": 0.1, "entry_price": 1.1, "direction": "hold"},
        {"volume": 0.1, "entry_price": 1.1, "direction": "buy", "sl": -1.0},
        {"volume": 0.1, "entry_price": 1.1, "direction": "buy", "tp": float("nan")},
    ):
        with pytest.raises(ValidationError):
            PositionEntity(symbol="EURUSD", **kwargs)

    pos = PositionEntity(
        symbol="EURUSD", direction="sell", volume=0.2, entry_price=1.1, sl=1.12, tp=1.06, mt5_ticket=42
    )
    assert pos.ticket == 42
    assert pos.stop_loss == 1.12
    assert pos.take_profit == 1.06
    assert pos.to_dict()["symbol"] == "EURUSD"

    with pytest.raises(ValueError, match="Cannot convert None"):
        PositionEntity.from_orm(None)
    assert PositionEntity.from_orm(pos) is pos

    # Direct model_validate success with is_paper=None and is_paper=True
    orm_ok_none = SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=None)
    assert PositionEntity.from_orm(orm_ok_none).is_paper is False
    orm_ok_true = SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, entry_price=1.1, is_paper=True)
    assert PositionEntity.from_orm(orm_ok_true).is_paper is True

    # Fallback path in from_orm: missing mandatory fields
    with pytest.raises(ValueError, match="missing mandatory fields"):
        PositionEntity.from_orm(SimpleNamespace(symbol=None, direction="buy", volume=0.1, entry_price=1.1))

    # Fallback path: invalid numeric values
    with pytest.raises(ValueError, match="invalid numeric values"):
        PositionEntity.from_orm(SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1, entry_price="not-float"))

    # Fallback path: non-positive numeric values (triggered when id=callable forces fallback)
    with pytest.raises(ValueError, match="must be positive"):
        PositionEntity.from_orm(
            SimpleNamespace(id=lambda: 1, symbol="EURUSD", direction="buy", volume=-0.5, entry_price=1.1)
        )

    # Fallback path: succeeds when id=callable and ticket alias used
    orm_fb = SimpleNamespace(
        id=lambda: 1,
        ticket=777,
        symbol="XAUUSD",
        direction="BUY",
        volume=0.5,
        entry_price=2600.0,
        is_paper=None,
    )
    pos_fb = PositionEntity.from_orm(orm_fb)
    assert pos_fb.mt5_ticket == 777 and pos_fb.is_paper is False and pos_fb.direction == "buy"


@pytest.mark.asyncio
async def test_ports_simple_registries_and_delivery_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    # Touch & verify protocol conformance on service dashboard & operator store ports
    assert isinstance(service_dashboard_store_port.__all__, list)
    assert isinstance(service_operator_store_port.__all__, list)
    assert hasattr(service_dashboard_store_port, "ServiceDashboardQueryStorePort")
    assert hasattr(service_operator_store_port, "ServiceOperatorStorePort")

    # analysis_repository
    monkeypatch.setattr(analysis_repository, "_ANALYSIS_DATA_PORT_FACTORY", None)
    assert analysis_repository.get_analysis_data_port() is None
    assert analysis_repository.get_analysis_port_registry_state()["analysis_data_port"] is None
    analysis_repository.register_analysis_data_port_factory(lambda s: {"session": s})
    assert analysis_repository.get_analysis_data_port("db") == {"session": "db"}

    # backtest_port
    run_rec = backtest_port.BacktestRunRecord()
    trade_rec = backtest_port.BacktestTradeRecord()
    assert run_rec.mode == "replay" and trade_rec.direction == "buy"
    monkeypatch.setattr(backtest_port, "_BACKTEST_DATA_PORT_FACTORY", None)
    assert backtest_port.get_backtest_data_port() is None
    backtest_port.register_backtest_data_port_factory(lambda s: {"bt": s})
    assert backtest_port.get_backtest_data_port("db") == {"bt": "db"}

    # benchmark_repository
    monkeypatch.setattr(benchmark_repository, "_BENCHMARK_REPO_PORT_FACTORY", None)
    assert benchmark_repository.get_benchmark_repository_port() is None
    benchmark_repository.register_benchmark_repository_port_factory(lambda s: {"bench": s})
    assert benchmark_repository.get_benchmark_repository_port("db") == {"bench": "db"}

    # macro_data_port
    monkeypatch.setattr(macro_data_port, "_MACRO_DATA_PORT_FACTORY", None)
    assert macro_data_port.get_macro_data_port() is None
    macro_data_port.register_macro_data_port_factory(lambda s: {"macro": s})
    assert macro_data_port.get_macro_data_port("db") == {"macro": "db"}

    # memory_store_port
    monkeypatch.setattr(memory_store_port, "_MEMORY_STORE_PORT_FACTORY", None)
    assert memory_store_port.get_memory_store_port() is None
    memory_store_port.register_memory_store_port_factory(lambda s: {"mem": s})
    assert memory_store_port.get_memory_store_port("db") == {"mem": "db"}

    # notifier
    monkeypatch.setattr(notifier, "_NOTIFIER_FACTORY", None)
    assert notifier.get_notifier() is None
    notifier.register_notifier_factory(lambda: "notif_obj")
    assert notifier.get_notifier() == "notif_obj"

    # broker_gateway_port
    verdict = broker_gateway_port.RateLimitVerdict(allowed=False, reason="limit", retry_after_seconds=3.5)
    assert verdict.retry_after == 3.5

    # delivery_ledger_port
    assert delivery_ledger_port.extract_flood_wait("") is None
    assert delivery_ledger_port.extract_flood_wait("Retry after 12.5 seconds") == 12.5
    assert delivery_ledger_port.extract_flood_wait("Flood wait: 0.1") == 1.0
    assert delivery_ledger_port.extract_flood_wait("wait 9999") == 600.0
    assert delivery_ledger_port.extract_flood_wait("HTTP 429 rate limited", default=45.0) == 45.0
    assert delivery_ledger_port.extract_flood_wait("connection reset") is None
    key1 = delivery_ledger_port.compute_idempotency_key(" Telegram ", " 123 ", " hello ")
    key2 = delivery_ledger_port.compute_idempotency_key("telegram", "123", "hello")
    assert key1 == key2 and len(key1) == 64

    # llm_hooks
    saved_hooks = (
        llm_hooks.get_pseudo_tool_parser(),
        llm_hooks.get_llm_plugin_hook_emitter(),
        llm_hooks.get_prompt_section_formatter(),
        llm_hooks.get_context_fact_extractor(),
        llm_hooks.get_prompt_role_compiler(),
    )
    try:
        fn = lambda *a, **kw: None
        llm_hooks.register_pseudo_tool_parser(fn)
        llm_hooks.register_llm_plugin_hook_emitter(fn)
        llm_hooks.register_prompt_section_formatter(fn)
        llm_hooks.register_context_fact_extractor(fn)
        llm_hooks.register_prompt_role_compiler(fn)
        assert llm_hooks.get_pseudo_tool_parser() is fn
        assert llm_hooks.get_llm_plugin_hook_emitter() is fn
        assert llm_hooks.get_prompt_section_formatter() is fn
        assert llm_hooks.get_context_fact_extractor() is fn
        assert llm_hooks.get_prompt_role_compiler() is fn
    finally:
        llm_hooks.register_pseudo_tool_parser(saved_hooks[0])
        llm_hooks.register_llm_plugin_hook_emitter(saved_hooks[1])
        llm_hooks.register_prompt_section_formatter(saved_hooks[2])
        llm_hooks.register_context_fact_extractor(saved_hooks[3])
        llm_hooks.register_prompt_role_compiler(saved_hooks[4])

    # mcp
    saved_mcp = (
        mcp.get_mcp_bridge_registrar(),
        mcp.get_mcp_tool_registry(),
        mcp.get_mcp_tool_guardrail_factory(),
        mcp.get_mcp_quant_intel_handlers(),
    )
    try:
        handlers = mcp.QuantIntelHandlers()
        mcp.register_mcp_bridge_registrar(None)
        mcp.register_mcp_tool_registry(None)
        mcp.register_mcp_tool_guardrail_factory(None)
        mcp.register_mcp_quant_intel_handlers(handlers)
        assert mcp.get_mcp_bridge_registrar() is None
        assert mcp.get_mcp_tool_registry() is None
        assert mcp.get_mcp_tool_guardrail_factory() is None
        assert mcp.get_mcp_quant_intel_handlers() is handlers
    finally:
        mcp.register_mcp_bridge_registrar(saved_mcp[0])
        mcp.register_mcp_tool_registry(saved_mcp[1])
        mcp.register_mcp_tool_guardrail_factory(saved_mcp[2])
        mcp.register_mcp_quant_intel_handlers(saved_mcp[3])


@pytest.mark.asyncio
async def test_risk_ports_full_coverage() -> None:
    try:
        risk_ports.RiskPortRegistry.reset()

        # Empty defaults
        assert risk_ports.get_default_data_freshness_validator() is None
        assert risk_ports.get_default_suspended_symbols_provider() is None
        assert risk_ports.get_default_risk_data_provider() is None
        assert risk_ports.get_default_regime_classifier() is None
        assert risk_ports.get_default_timesfm_alpha_calculator() is risk_ports.DefaultTimesFMAlphaCalculator
        assert risk_ports.get_default_evt_tail_calculator() is None
        assert risk_ports.get_default_adaptive_risk_policy() is None
        assert risk_ports.get_default_unified_threshold_calculator() is None
        assert risk_ports.get_default_evidence_store() is None
        assert risk_ports.get_default_copula_tail_risk_fitter() is None
        assert risk_ports.get_default_broker_client() is None
        assert risk_ports.get_default_event_publisher() is None
        assert risk_ports.get_default_notifier() is None
        assert risk_ports.get_default_session_factory() is None
        assert risk_ports.get_default_pattern_similarity_repository() is None
        assert risk_ports.get_default_playbook_catalog_repository() is None
        assert risk_ports.get_default_audit_ledger() is None
        assert risk_ports.get_strategy_factor_family("connors_rsi2_equity") == "mean_reversion_equity"
        assert risk_ports.get_strategy_factor_family("custom_unlisted") == "trend"

        # emit_risk_hook with None, sync, async, raising
        await risk_ports.emit_risk_hook("none_hook", x=1)
        seen: list[str] = []
        risk_ports.register_risk_hook_emitter(lambda name, **kw: seen.append(name))
        await risk_ports.emit_risk_hook("sync_hook")

        async def _async_emitter(name: str, **kw: Any) -> None:
            seen.append(f"async:{name}")

        risk_ports.register_risk_hook_emitter(_async_emitter)
        await risk_ports.emit_risk_hook("h2")
        assert seen == ["sync_hook", "async:h2"]

        risk_ports.register_risk_hook_emitter(lambda name, **kw: (_ for _ in ()).throw(RuntimeError("hook fail")))
        await risk_ports.emit_risk_hook("err_hook")

        # Register & retrieve all slots
        risk_ports.register_data_freshness_validator("dfv")
        risk_ports.register_suspended_symbols_provider("ssp")
        risk_ports.register_risk_data_provider_factory(lambda session=None, settings=None: ("prov", session))
        risk_ports.register_regime_classifier("reg")
        risk_ports.register_timesfm_alpha_calculator("tfm")
        risk_ports.register_evt_tail_calculator("evt")
        risk_ports.register_adaptive_risk_policy_factory(lambda settings=None: ("arp", settings))
        risk_ports.register_unified_threshold_calculator("utc_calc")
        risk_ports.register_evidence_store_factory(lambda: "ev_store")
        risk_ports.register_copula_tail_risk_fitter("copula")
        risk_ports.register_strategy_factor_family_resolver(lambda sid: f"fam:{sid}")
        risk_ports.register_broker_client_factory(lambda settings=None: ("brk", settings))
        risk_ports.register_event_publisher("pub")
        risk_ports.register_session_factory("sf")
        risk_ports.register_pattern_similarity_repository(lambda session=None, settings=None: ("pat", session))

        assert risk_ports.get_default_data_freshness_validator() == "dfv"
        assert risk_ports.get_default_suspended_symbols_provider() == "ssp"
        assert risk_ports.get_default_risk_data_provider(session="s") == ("prov", "s")
        assert risk_ports.get_default_regime_classifier() == "reg"
        assert risk_ports.get_default_timesfm_alpha_calculator() == "tfm"
        assert risk_ports.get_default_evt_tail_calculator() == "evt"
        assert risk_ports.get_default_adaptive_risk_policy({"a": 1}) == ("arp", {"a": 1})
        assert risk_ports.get_default_unified_threshold_calculator() == "utc_calc"
        assert risk_ports.get_default_evidence_store() == "ev_store"
        assert risk_ports.get_default_copula_tail_risk_fitter() == "copula"
        assert risk_ports.get_strategy_factor_family("custom") == "fam:custom"
        assert risk_ports.get_default_broker_client("cfg") == ("brk", "cfg")
        assert risk_ports.get_default_event_publisher() == "pub"
        assert risk_ports.get_default_session_factory() == "sf"
        assert risk_ports.get_default_pattern_similarity_repository(session="s") == ("pat", "s")

        # Notifier: instance, callable factory, raising factory
        notif_inst = SimpleNamespace(send_critical=lambda msg: None)
        risk_ports.register_notifier(notif_inst)
        assert risk_ports.get_default_notifier() is notif_inst
        risk_ports.register_notifier(lambda: notif_inst)
        assert risk_ports.get_default_notifier() is notif_inst

        def _bad_notifier_factory() -> Any:
            raise RuntimeError("boom")

        risk_ports.register_notifier(_bad_notifier_factory)
        assert risk_ports.get_default_notifier() is _bad_notifier_factory

        # Playbook catalog & Audit ledger: factory/class vs instance
        pb_inst = SimpleNamespace(load_playbooks_for_symbol=lambda s: [])
        risk_ports.register_playbook_catalog_repository(lambda: pb_inst)
        assert risk_ports.get_default_playbook_catalog_repository() is pb_inst
        risk_ports.register_playbook_catalog_repository(pb_inst)
        assert risk_ports.get_default_playbook_catalog_repository() is pb_inst

        aud_inst = SimpleNamespace(append_record=lambda a, p: None)
        risk_ports.register_audit_ledger(lambda: aud_inst)
        assert risk_ports.get_default_audit_ledger() is aud_inst
        risk_ports.register_audit_ledger(aud_inst)
        assert risk_ports.get_default_audit_ledger() is aud_inst

        # DefaultTimesFMAlphaCalculator all branches
        calc = risk_ports.DefaultTimesFMAlphaCalculator
        assert calc.calculate_skew_from_quantiles({})["valid"] is False
        assert calc.calculate_skew_from_quantiles({"q10": 1.0})["valid"] is False
        assert calc.calculate_skew_from_quantiles({"q10": 2.0, "q50": 1.0, "q90": 3.0})["valid"] is False
        assert calc.calculate_skew_from_quantiles({"q10": "bad", "q50": 1.0, "q90": 2.0})["valid"] is False

        bull = calc.calculate_skew_from_quantiles({"q10": [9.0], "q50": [10.0], "q90": [13.0]})
        assert bull["valid"] is True and bull["bias"] == "BULLISH_EXPANSION"
        bear = calc.calculate_skew_from_quantiles({"q10": 7.0, "q50": 10.0, "q90": 11.0})
        assert bear["valid"] is True and bear["bias"] == "BEARISH_EXPANSION"
        neut = calc.calculate_skew_from_quantiles({"q10": 9.0, "q50": 10.0, "q90": 11.0})
        assert neut["valid"] is True and neut["bias"] == "SYMMETRIC_NEUTRAL"
        zero_low_up = calc.calculate_skew_from_quantiles({"q10": 10.0, "q50": 10.0, "q90": 11.0})
        assert zero_low_up["skew_ratio"] == 2.5
        zero_all = calc.calculate_skew_from_quantiles({"q10": 10.0, "q50": 10.0, "q90": 10.0})
        assert zero_all["skew_ratio"] == 1.0

        assert calc.get_sizing_multiplier({}, "BUY") == 1.0
        assert calc.get_sizing_multiplier(bull, "BUY") == 1.15
        assert calc.get_sizing_multiplier(bear, "BUY") == 0.80
        assert calc.get_sizing_multiplier(neut, "BUY") == 1.0
        assert calc.get_sizing_multiplier(bear, "SELL") == 1.15
        assert calc.get_sizing_multiplier(bull, "SELL") == 0.80
        assert calc.get_sizing_multiplier(neut, "SELL") == 1.0
        assert calc.get_sizing_multiplier(bull, "WAIT") == 1.0
    finally:
        risk_ports.RiskPortRegistry.reset()


@pytest.mark.asyncio
async def test_runtime_ports_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate every mutable global slot in runtime_ports via monkeypatch
    slots = [
        "_LLM_CLIENT_FACTORY",
        "_CREATE_CLIENT_FACTORY",
        "_TIMESFM_ENGINE_FACTORY",
        "_CACHE_PADDER_FN",
        "_JSON_PARSER_FN",
        "_STRUCTURED_FALLBACK_FN",
        "_VALIDATED_JSON_REPAIR_FN",
        "_SESSION_SCOPE_FACTORY",
        "_SAFE_COMMIT_FN",
        "_ENSURE_TABLES_FN",
        "_CHECK_DB_CONN_FN",
        "_MODEL_CAPABILITIES_FN",
        "_VALIDATE_ROLE_HEADROOM_FN",
        "_RESOLVE_MAX_TOKENS_FN",
        "_MAKE_ROLE_CONFIG_FN",
        "_CANDIDATE_MODELS_FN",
        "_TIER_MODELS_FN",
        "_ROUTER_MATRIX_FN",
        "_EXECUTION_DISCIPLINE_FN",
        "_ESTIMATE_TOKENS_FN",
        "_COMPRESS_BUNDLE_FN",
        "_PROMPT_COMPRESSOR_FACTORY",
        "_RESOLVE_PROMPT_TIER_FN",
        "_FILTER_TOOLS_CAPACITY_FN",
        "_TRADING_EVENT_STORE_FACTORY",
        "_ORDER_REQUEST_FACTORY",
        "_SIMULATED_BROKER_FACTORY",
        "_PIP_SIZE_FN",
        "_TRUNCATE_TO_BUDGET_FN",
        "_MODEL_DISCIPLINE_FN",
        "_TIERED_SYSTEM_PROMPT_CLS",
        "_INSTRUCTION_BUDGETER_CLS",
        "_ADAPTIVE_THINKING_ALLOCATOR_CLS",
        "_CACHE_BREAKPOINT_MANAGER_CLS",
        "_READ_SESSION_SCOPE_FACTORY",
        "_WRITE_SESSION_SCOPE_FACTORY",
        "_HARNESS_EXPERIENCE_REPO_FACTORY",
        "_COMPILE_SYSTEM_PROMPT_CAPACITY_FN",
        "_STRIP_CACHE_ANCHOR_FN",
        "_EMBEDDING_FN",
        "_MT5_CLIENT_FACTORY",
        "_COMPRESS_TOOL_PAYLOAD_FN",
        "_DATA_FEED_BREAKER_FN",
        "_RESOLVE_TASK_CLIENT_FN",
        "_CRYPTO_ORDERBOOK_FN",
        "_SOVEREIGN_SPREADS_FN",
        "_GOLD_RADAR_FN",
        "_BRENT_PRICE_FN",
        "_COST_TRACKER_CLS",
        "_QUANTIZED_ALLOCATOR_CLS",
        "_BUILD_TIERED_PROMPT_FN",
        "_CLAMP_THINKING_FN",
        "_CLAUDE_RATE_LIMITER_CLS",
    ]
    for slot in slots:
        monkeypatch.setattr(runtime_ports, slot, None)

    # Unregistered fallbacks & raises
    assert runtime_ports.get_llm_client_for_task("analyst") is None
    with pytest.raises(RuntimeError):
        runtime_ports.create_llm_client()
    assert runtime_ports.get_timesfm_engine() is None
    assert runtime_ports.pad_system_prompt_to_threshold("hi") == "hi"
    assert runtime_ports.extract_and_parse_json('{"a": 1}') == {"a": 1}
    assert runtime_ports.get_structured_fallback_runner() is None
    with pytest.raises(RuntimeError):
        await runtime_ports.invoke_validated_json_with_repair(a=1)
    with pytest.raises(RuntimeError):
        runtime_ports.get_db_session_scope()
    await runtime_ports.commit_session(None)
    await runtime_ports.ensure_db_tables()
    await runtime_ports.check_db_connectivity()
    await runtime_ports.rollback_session(None)

    for fn_raise in (
        runtime_ports.get_model_capabilities,
        runtime_ports.validate_role_token_headroom,
        runtime_ports.resolve_effective_max_tokens,
        runtime_ports.make_role_config,
        runtime_ports.compress_prompt_bundle,
        runtime_ports.create_prompt_compressor,
        runtime_ports.create_order_request,
        runtime_ports.create_simulated_broker_adapter,
        runtime_ports.create_tiered_system_prompt,
        runtime_ports.create_instruction_budgeter,
        runtime_ports.get_instruction_budgeter_cls,
        runtime_ports.get_adaptive_thinking_allocator,
        runtime_ports.get_cache_breakpoint_manager,
    ):
        with pytest.raises(RuntimeError):
            fn_raise()
    with pytest.raises(RuntimeError):
        runtime_ports.get_harness_experience_repo("sess")

    assert runtime_ports.get_candidate_models() == []
    assert runtime_ports.get_tier_models() == []
    assert runtime_ports.get_router_matrix() == {}
    assert runtime_ports.get_universal_execution_discipline() == ""
    assert runtime_ports.estimate_tokens("") == 0
    assert runtime_ports.estimate_tokens("abcdefgh") == 2
    assert runtime_ports.resolve_prompt_capacity_tier() == runtime_ports.PromptCapacityTier.STANDARD
    assert runtime_ports.filter_tool_schemas_for_capacity() == []
    assert runtime_ports.filter_tool_schemas_for_capacity(["t1"]) == ["t1"]
    assert runtime_ports.get_trading_event_store() is None
    assert runtime_ports.get_pip_size("USDJPY") == 0.01
    assert runtime_ports.get_pip_size("XAUUSD") == 0.1
    assert runtime_ports.get_pip_size("EURUSD") == 0.0001
    assert runtime_ports.truncate_to_budget("abcdefgh", 1) == "abcd"
    assert runtime_ports.get_model_discipline() is None
    assert runtime_ports.compile_system_prompt_for_capacity("sp") == "sp"
    assert runtime_ports.compile_system_prompt_for_capacity(system_prompt="sp2") == "sp2"
    assert runtime_ports.strip_cache_anchor_padding("txt") == "txt"
    assert await runtime_ports.generate_gemini_embedding("hello") is None
    assert runtime_ports.create_mt5_client() is None
    assert runtime_ports.compress_tool_payload({"k": 1}) == {"k": 1}
    assert runtime_ports.get_data_feed_circuit_breaker() is None
    assert runtime_ports.resolve_task_client_or_fallback(fallback="fb") == "fb"
    assert await runtime_ports.fetch_crypto_orderbook_snapshot("BTCUSD") is None
    assert await runtime_ports.get_sovereign_yield_spreads() == {}
    assert await runtime_ports.fetch_gold_physical_radar() is None
    assert await runtime_ports.get_brent_crude_price() is None
    assert runtime_ports.get_cost_tracker_cls() is None
    assert runtime_ports.get_quantized_thinking_allocator_cls() is None
    assert runtime_ports.build_tiered_prompt("p") == "p"
    assert runtime_ports.build_tiered_prompt() == ""
    assert runtime_ports.clamp_thinking_budget_to_answer_room(512) == 512
    assert runtime_ports.get_claude_rate_limiter_cls() is None
    assert runtime_ports.get_prompt_compressor_factory() is None

    # commit_session / rollback_session without _SAFE_COMMIT_FN (sync & async)
    sync_sess = SimpleNamespace(commit=lambda: "sync", rollback=lambda: "rb")
    await runtime_ports.commit_session(sync_sess)
    await runtime_ports.rollback_session(sync_sess)

    async def _acall() -> str:
        return "async"

    async_sess = SimpleNamespace(commit=_acall, rollback=_acall)
    await runtime_ports.commit_session(async_sess)
    await runtime_ports.rollback_session(async_sess)

    # Registered sync & async hooks
    runtime_ports.register_llm_client_factory(lambda role, s: (role, s))
    runtime_ports.register_create_client_factory(lambda *a, **kw: ("cli", a))
    runtime_ports.register_timesfm_engine_factory(lambda: "tfm")
    runtime_ports.register_cache_breakpoint_padder(lambda t, task_role="", **kw: f"{t}:pad")
    runtime_ports.register_json_extractor(lambda t: {"parsed": t})
    runtime_ports.register_structured_fallback_runner(lambda: "sfr")
    runtime_ports.register_validated_json_repair(_acall)
    runtime_ports.register_db_session_scope_factory(lambda: "db_scope")
    assert runtime_ports.get_read_session_scope() == "db_scope"
    assert runtime_ports.get_write_session_scope() == "db_scope"

    runtime_ports.register_safe_commit_fn(lambda s: "ok")
    await runtime_ports.commit_session("s1")
    runtime_ports.register_safe_commit_fn(lambda s: _acall())
    await runtime_ports.commit_session("s2")

    runtime_ports.register_ensure_tables_fn(lambda: None)
    await runtime_ports.ensure_db_tables()
    runtime_ports.register_ensure_tables_fn(_acall)
    await runtime_ports.ensure_db_tables()

    runtime_ports.register_check_db_connectivity_fn(lambda: None)
    await runtime_ports.check_db_connectivity()
    runtime_ports.register_check_db_connectivity_fn(_acall)
    await runtime_ports.check_db_connectivity()

    runtime_ports.register_provider_capability_ports(
        get_capabilities=lambda: "cap",
        validate_headroom=lambda: "head",
        resolve_max_tokens=lambda: 4096,
        make_role_config=lambda: "rc",
        get_candidates=lambda: ["m1"],
        get_tiers=lambda: ["t1"],
        get_matrix=lambda: {"a": 1},
    )
    runtime_ports.register_prompt_ports(
        execution_discipline=lambda: "disc",
        estimate_tokens=lambda t: len(t),
        compress_bundle=lambda: "comp",
        compressor_factory=lambda s: ("pc", s),
        resolve_tier=lambda: runtime_ports.PromptCapacityTier.FULL,
        filter_tools=lambda *a, **kw: ["f"],
    )
    runtime_ports.register_execution_runtime_ports(
        event_store_factory=lambda: "es",
        order_request_factory=lambda: "orq",
        simulated_broker_factory=lambda: "sba",
        pip_size_fn=lambda sym: 0.5,
    )
    runtime_ports.register_extended_prompt_and_db_ports(
        truncate_to_budget_fn=lambda t, m, **kw: t[:m],
        model_discipline_fn=lambda: "md",
        tiered_system_prompt_cls=lambda *a: "tsp",
        instruction_budgeter_cls=lambda *a: "ib",
        adaptive_thinking_allocator_cls="ata",
        cache_breakpoint_manager_cls="cbm",
        read_session_scope_factory=lambda: "rs",
        write_session_scope_factory=lambda: "ws",
        harness_experience_repo_factory=lambda s: ("her", s),
    )
    runtime_ports.register_compile_system_prompt_capacity_fn(lambda *a, **kw: "compiled")
    runtime_ports.register_strip_cache_anchor_fn(lambda t, *a, **kw: t.strip())
    runtime_ports.register_mt5_client_factory(lambda *a, **kw: "mt5")
    runtime_ports.register_prefetch_and_stage_ports(
        compress_tool_payload_fn=lambda d, *a, **kw: "ctp",
        data_feed_breaker_fn=lambda: "dfb",
        resolve_task_client_fn=lambda *a, **kw: "rtc",
        crypto_orderbook_fn=lambda sym: _acall(),
        sovereign_spreads_fn=lambda session=None: _acall(),
        gold_radar_fn=_acall,
        brent_price_fn=_acall,
        cost_tracker_cls="ctc",
        quantized_allocator_cls="qac",
        build_tiered_prompt_fn=lambda *a, **kw: "btp",
    )
    runtime_ports.register_stage_extra_ports(clamp_thinking_fn=lambda t, *a, **kw: t - 1, claude_rate_limiter_cls="crl")

    assert runtime_ports.get_llm_client_for_task("a") == ("a", None)
    assert runtime_ports.create_llm_client(1) == ("cli", (1,))
    assert runtime_ports.get_timesfm_engine() == "tfm"
    assert runtime_ports.pad_system_prompt_to_threshold("x") == "x:pad"
    assert runtime_ports.extract_and_parse_json("x") == {"parsed": "x"}
    assert runtime_ports.get_structured_fallback_runner()() == "sfr"
    assert await runtime_ports.invoke_validated_json_with_repair() == "async"
    assert runtime_ports.get_db_session_scope() == "db_scope"
    assert runtime_ports.get_model_capabilities() == "cap"
    assert runtime_ports.validate_role_token_headroom() == "head"
    assert runtime_ports.resolve_effective_max_tokens() == 4096
    assert runtime_ports.make_role_config() == "rc"
    assert runtime_ports.get_candidate_models() == ["m1"]
    assert runtime_ports.get_tier_models() == ["t1"]
    assert runtime_ports.get_router_matrix() == {"a": 1}
    assert runtime_ports.get_universal_execution_discipline() == "disc"
    assert runtime_ports.estimate_tokens("abc") == 3
    assert runtime_ports.compress_prompt_bundle() == "comp"
    assert runtime_ports.create_prompt_compressor({"k": 1}) == ("pc", {"k": 1})
    assert runtime_ports.resolve_prompt_capacity_tier() == runtime_ports.PromptCapacityTier.FULL
    assert runtime_ports.filter_tool_schemas_for_capacity() == ["f"]
    assert runtime_ports.get_trading_event_store() == "es"
    assert runtime_ports.create_order_request() == "orq"
    assert runtime_ports.create_simulated_broker_adapter() == "sba"
    assert runtime_ports.get_pip_size("EURUSD") == 0.5
    assert runtime_ports.truncate_to_budget("abcd", 2) == "ab"
    assert runtime_ports.get_model_discipline() == "md"
    assert runtime_ports.create_tiered_system_prompt() == "tsp"
    assert runtime_ports.create_instruction_budgeter() == "ib"
    assert callable(runtime_ports.get_instruction_budgeter_cls())
    assert runtime_ports.get_adaptive_thinking_allocator() == "ata"
    assert runtime_ports.get_cache_breakpoint_manager() == "cbm"
    assert runtime_ports.get_read_session_scope() == "rs"
    assert runtime_ports.get_write_session_scope() == "ws"
    assert runtime_ports.get_harness_experience_repo("s") == ("her", "s")
    assert runtime_ports.compile_system_prompt_for_capacity("x") == "compiled"
    assert runtime_ports.strip_cache_anchor_padding(" a ") == "a"

    runtime_ports.register_embedding_fn(lambda *a, **kw: [0.1, 0.2])
    assert await runtime_ports.generate_gemini_embedding("x") == [0.1, 0.2]
    runtime_ports.register_embedding_fn(lambda *a, **kw: _acall())
    assert await runtime_ports.generate_gemini_embedding("x") == "async"

    assert runtime_ports.create_mt5_client() == "mt5"
    assert runtime_ports.compress_tool_payload({}) == "ctp"
    assert runtime_ports.get_data_feed_circuit_breaker() == "dfb"
    assert runtime_ports.resolve_task_client_or_fallback() == "rtc"
    assert await runtime_ports.fetch_crypto_orderbook_snapshot("BTC") == "async"
    assert await runtime_ports.get_sovereign_yield_spreads() == "async"
    assert await runtime_ports.fetch_gold_physical_radar() == "async"
    assert await runtime_ports.get_brent_crude_price() == "async"
    assert runtime_ports.get_cost_tracker_cls() == "ctc"
    assert runtime_ports.get_quantized_thinking_allocator_cls() == "qac"
    assert runtime_ports.build_tiered_prompt("x") == "btp"
    assert runtime_ports.clamp_thinking_budget_to_answer_room(100) == 99
    assert runtime_ports.get_claude_rate_limiter_cls() == "crl"
    assert runtime_ports.get_prompt_compressor_factory() is not None
