"""Verification tests for the 8 Canonical Strongly-Typed Domain Ports (PR R3.1)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from monika.application.bootstrap import register_canonical_ports_in_container
from monika.core.container import ServiceContainer
from monika.core.errors.taxonomy import ErrorClassifier, FailoverReason
from monika.core.llm import (
    CacheBreakpointManager,
    DataFetchDeduplicator,
    compress_tool_payload,
    extract_and_parse_json,
    get_universal_execution_discipline,
)
from monika.domain.market.feed_validators import validate_ohlcv_freshness
from monika.domain.ports import (
    AlphaCatalogPort,
    AuthAndMcpPort,
    BrokerClockPort,
    BrokerClockSnapshot,
    BrokerGatewayPort,
    BrokerHealthPort,
    BrokerPort,
    CostTrackingPort,
    DatabaseMaintenancePort,
    EventStorePort,
    FeedCircuitSnapshot,
    GraphCheckpointPort,
    LlmRuntimePort,
    MarketDataFeedPort,
    ModelCapabilitySpec,
    ModelProviderGatewayPort,
    NeuralForecastSummary,
    NotificationPort,
    OrderFlowPort,
    OrderIdempotencyPort,
    OrderRateThrottlerPort,
    PersistencePort,
    RateLimitVerdict,
    SandboxAndStoragePort,
    SpillArtifactRecord,
    UnitOfWorkFactoryPort,
    UnitOfWorkPort,
    WebhookNonceStorePort,
)


def _make_wired_container() -> ServiceContainer:
    container = ServiceContainer()
    register_canonical_ports_in_container(container)
    return container


def test_all_8_canonical_ports_wired_via_service_container_without_singletons():
    """All 8 canonical domain ports and sub-ports are resolved from an isolated ServiceContainer."""
    c1 = _make_wired_container()
    c2 = _make_wired_container()

    persistence = c1.get("persistence_port")
    uow_factory = c1.get("uow_factory")
    broker = c1.get("broker_gateway_port")
    market_feed = c1.get("market_data_feed_port")
    notification = c1.get("notification_port")
    model_provider = c1.get("model_provider_port")
    llm_runtime = c1.get("llm_runtime_port")
    sandbox_storage = c1.get("sandbox_storage_port")
    auth_mcp = c1.get("auth_mcp_port")
    alpha_catalog = c1.get("alpha_catalog_port")

    assert isinstance(persistence, PersistencePort)
    assert isinstance(uow_factory, UnitOfWorkFactoryPort)
    assert isinstance(persistence.maintenance, DatabaseMaintenancePort)
    assert isinstance(persistence.events, EventStorePort)
    assert isinstance(persistence.costs, CostTrackingPort)
    assert isinstance(persistence.unit_of_work(read_only=True), UnitOfWorkPort)

    assert isinstance(broker, BrokerGatewayPort)
    assert isinstance(broker.clock, BrokerClockPort)
    assert isinstance(broker.health, BrokerHealthPort)
    assert isinstance(broker.idempotency, OrderIdempotencyPort)
    assert isinstance(broker.throttler, OrderRateThrottlerPort)
    assert isinstance(broker.order_flow, OrderFlowPort)

    assert isinstance(market_feed, MarketDataFeedPort)
    assert isinstance(notification, NotificationPort)
    assert isinstance(model_provider, ModelProviderGatewayPort)
    assert isinstance(llm_runtime, LlmRuntimePort)
    assert isinstance(sandbox_storage, SandboxAndStoragePort)
    assert isinstance(auth_mcp, AuthAndMcpPort)
    assert isinstance(auth_mcp.checkpoints, GraphCheckpointPort)
    assert isinstance(alpha_catalog, AlphaCatalogPort)

    # Distinct containers construct independent adapter instances (no hidden global port singleton)
    assert persistence is not c2.get("persistence_port")
    assert broker is not c2.get("broker_gateway_port")


@pytest.mark.asyncio
async def test_persistence_port_compact_memory_and_nonce_store(tmp_path: Path):
    """PersistencePort executes real WAL memory compaction and durable anti-replay nonce storage."""
    container = _make_wired_container()
    persistence: PersistencePort = container.get("persistence_port")

    db_path = tmp_path / "wal_maintenance.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, val TEXT)")
        conn.execute("INSERT INTO probe (val) VALUES ('ok')")
        conn.commit()
    finally:
        conn.close()

    compacted = await persistence.maintenance.compact_memory(db_path=db_path)
    assert compacted is True

    nonce_store = persistence.open_webhook_nonce_store(tmp_path / "nonces.db")
    assert isinstance(nonce_store, WebhookNonceStorePort)
    assert nonce_store.check_and_record("nonce-abc", now=1000.0, cutoff=700.0) is True
    assert nonce_store.check_and_record("nonce-abc", now=1001.0, cutoff=700.0) is False


@pytest.mark.asyncio
async def test_broker_market_provider_storage_and_catalog_typed_behaviors(tmp_path: Path):
    """Typed port operations return immutable Domain DTOs and concrete typed sub-protocols."""
    container = _make_wired_container()
    broker: BrokerGatewayPort = container.get("broker_gateway_port")
    feed: MarketDataFeedPort = container.get("market_data_feed_port")
    provider: ModelProviderGatewayPort = container.get("model_provider_port")
    storage: SandboxAndStoragePort = container.get("sandbox_storage_port")
    auth_mcp: AuthAndMcpPort = container.get("auth_mcp_port")

    sim_broker = broker.create_simulated_broker(initial_balance=25000.0, atr_slippage_pips=0.2)
    assert isinstance(sim_broker, BrokerPort)

    clock_snap = broker.clock.get_clock_snapshot({"broker": {"utc_offset_hours": 2}})
    assert isinstance(clock_snap, BrokerClockSnapshot)
    assert isinstance(clock_snap.offset_seconds, int)

    idem_key = broker.idempotency.generate_key(symbol="EURUSD", direction="BUY", entry_price=1.1000)
    acquired, reason = await broker.idempotency.acquire_lock(
        idem_key,
        symbol="EURUSD",
        direction="BUY",
        ttl_seconds=5.0,
        require_durable=False,
    )
    assert acquired is True
    assert reason is None
    await broker.idempotency.release_lock(idem_key)

    verdict = await broker.throttler.acquire(category="orders")
    assert isinstance(verdict, RateLimitVerdict)
    assert verdict.allowed is True

    feed.record_feed_heartbeat("vix")
    circuit = feed.check_feed_circuit("vix")
    assert isinstance(circuit, FeedCircuitSnapshot)
    assert circuit.feed_name == "vix"

    caps = provider.get_model_capabilities("gemini-2.5-pro", provider="gemini")
    assert isinstance(caps, ModelCapabilitySpec)
    assert caps.context_window > 0
    assert caps.max_output_tokens > 0

    forecast = await storage.compute_neural_forecast("EURUSD", "H1", [1.10, 1.11, 1.12, 1.13, 1.14, 1.15], horizon=4)
    assert isinstance(forecast, NeuralForecastSummary)
    assert forecast.available is True
    assert len(forecast.quantiles) > 0

    catalog_dict = auth_mcp.alpha_catalog.load_catalog_dict()
    assert isinstance(catalog_dict, dict)

    # Verify spill artifact roundtrip on isolated SpillStore instance
    from monika.infrastructure.adapters.sandbox_storage_adapter import InfrastructureSandboxStorageAdapter
    from monika.infrastructure.storage.spill_store import SpillStore

    isolated_storage = InfrastructureSandboxStorageAdapter(spill_store=SpillStore(base_dir=tmp_path / "spills"))
    rec = isolated_storage.save_spill_text("sess-1", "market_scan", "payload-content-xyz")
    assert isinstance(rec, SpillArtifactRecord)
    assert isolated_storage.load_spill_text(rec.artifact_id) == "payload-content-xyz"


def test_relocated_pure_stateless_utilities_in_core_and_domain():
    """Pure non-I/O logic lives directly in core/ and domain/ with backward-compatible infra shims."""
    classified = ErrorClassifier.classify(RuntimeError("429 rate limit exceeded"))
    assert classified.reason in (
        FailoverReason.RATE_LIMIT,
        FailoverReason.RATE_LIMIT_API,
        FailoverReason.HARD_QUOTA_EXHAUSTED,
        FailoverReason.UNKNOWN,
    )

    parsed = extract_and_parse_json('```json\n{"signal": "BUY", "confidence": 0.85}\n```')
    assert parsed == {"signal": "BUY", "confidence": 0.85}

    dedup = DataFetchDeduplicator()
    assert dedup is not None
    assert callable(compress_tool_payload)
    assert isinstance(get_universal_execution_discipline(), str)
    assert CacheBreakpointManager is not None
    bars = [{"timestamp": "2026-11-23T00:00:00Z", "close": 1.10}]
    from datetime import datetime, timezone

    assert (
        validate_ohlcv_freshness(bars, "EURUSD", reference_date=datetime(2026, 11, 23, 1, 0, tzinfo=timezone.utc))
        == bars
    )

    # Backward-compatible re-export shims still match canonical identity
    from monika.infrastructure.credentials.error_taxonomy import ErrorClassifier as InfraErrorClassifier
    from monika.infrastructure.data_ingestion.sources.validators import (
        validate_ohlcv_freshness as infra_validate_ohlcv_freshness,
    )
    from monika.infrastructure.providers.base.json_parsing import extract_and_parse_json as infra_extract_json

    assert InfraErrorClassifier is ErrorClassifier
    assert infra_validate_ohlcv_freshness is validate_ohlcv_freshness
    assert infra_extract_json is extract_and_parse_json
