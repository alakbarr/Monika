"""
Verification tests for the 8 Canonical Domain Ports & UnitOfWorkPort (PR R3.1).
Ensures all 8 infrastructure adapters satisfy their runtime-checkable domain protocols,
bootstrap wires them cleanly, and SQLite WAL shrink_memory works asynchronously.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
import pytest

from monika.application.bootstrap import ensure_infra_ports_registered
from monika.domain.ports import (
    AuthAndMcpPort,
    BrokerGatewayPort,
    LlmRuntimePort,
    MarketDataFeedPort,
    ModelProviderGatewayPort,
    NotificationPort,
    PersistencePort,
    SandboxAndStoragePort,
    UnitOfWorkPort,
    get_alpha_catalog_loader,
    get_auth_mcp_port,
    get_broker_gateway_port,
    get_llm_runtime_port,
    get_market_data_feed_port,
    get_model_provider_port,
    get_notification_port,
    get_persistence_port,
    get_sandbox_storage_port,
    get_unit_of_work,
)


def test_all_8_canonical_domain_ports_wired_and_conformant() -> None:
    """Bootstrap must wire all 8 canonical domain ports with protocol-conformant adapters."""
    ensure_infra_ports_registered({})

    persistence = get_persistence_port()
    broker = get_broker_gateway_port()
    market_feed = get_market_data_feed_port()
    notification = get_notification_port()
    model_provider = get_model_provider_port()
    llm_runtime = get_llm_runtime_port()
    sandbox_storage = get_sandbox_storage_port()
    auth_mcp = get_auth_mcp_port()

    assert isinstance(persistence, PersistencePort)
    assert isinstance(broker, BrokerGatewayPort)
    assert isinstance(market_feed, MarketDataFeedPort)
    assert isinstance(notification, NotificationPort)
    assert isinstance(model_provider, ModelProviderGatewayPort)
    assert isinstance(llm_runtime, LlmRuntimePort)
    assert isinstance(sandbox_storage, SandboxAndStoragePort)
    assert isinstance(auth_mcp, AuthAndMcpPort)

    uow = get_unit_of_work()
    assert isinstance(uow, UnitOfWorkPort)

    assert get_alpha_catalog_loader() is not None
    assert callable(broker.create_broker_adapter)
    assert callable(market_feed.get_fetcher_class)
    assert callable(notification.get_notifier)
    assert callable(model_provider.get_client_for_task)
    assert llm_runtime.get_prompt_disciplines() is not None
    assert sandbox_storage.get_spill_store_facade() is not None
    assert auth_mcp.get_http_client_factory() is not None


@pytest.mark.asyncio
async def test_persistence_port_shrink_sqlite_memory_off_loop(tmp_path: Path) -> None:
    """PersistencePort.shrink_sqlite_memory must run PRAGMA shrink_memory off-loop cleanly."""
    ensure_infra_ports_registered({})
    db_file = tmp_path / "test_shrink.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('ok')")
    conn.commit()
    conn.close()

    port = get_persistence_port()
    assert await port.shrink_sqlite_memory(db_file) is True
    assert await port.shrink_sqlite_memory(tmp_path / "nonexistent.db") is False
