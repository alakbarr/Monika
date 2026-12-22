"""Unit tests closing edge/fallback branches across infrastructure/database, providers, data_ingestion, and llm."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_forexfactory as ff
from monika.infrastructure.data_ingestion.scrapers.macro import bank_indonesia as bi
from monika.infrastructure.data_ingestion.scrapers.news import tradingview_news as tvn
from monika.infrastructure.data_ingestion.scrapers.sentiment import fxssi_sentiment as fxssi
from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as tw
from monika.infrastructure.data_ingestion.sources import central_bank_watch as cbw
from monika.infrastructure.database import _sqlite_concurrency as sc
from monika.infrastructure.database.repositories.execution_order_store_repository import (
    SqlAlchemyExecutionOrderStoreRepository,
)
from monika.infrastructure.database.repositories.execution_sync_store_repository import (
    SqlAlchemyExecutionSyncStoreRepository,
)
from monika.infrastructure.llm.compaction import pruning as prn
from monika.infrastructure.providers import gemini_protocol as gp
from monika.infrastructure.providers.capability_resolution import context_limits as cl
from monika.infrastructure.providers import nine_router_provider as nrp


def test_infra_wave6_sync_edges() -> None:
    # context_limits.py
    assert cl.resolve_effective_context_window(None, None) > 0
    assert cl.resolve_effective_context_window("unknown-model-xyz", "gemini", settings={}, proxy_limit=64000) > 0
    assert cl.map_effort_for_model("high", model_name="unknown-model-xyz", provider_name="gemini") in (
        None,
        "low",
        "medium",
        "high",
    )

    # nine_router_provider.py
    assert isinstance(nrp.get_9router_free_model_ids(), frozenset)
    assert nrp.normalize_9router_model_name("") == ""

    # gemini_protocol.py
    assert gp.supports_gemini_xhigh_thinking("") is False

    # pruning.py
    assert prn._extract_spill_blob_id("[1,2,3]") is None

    # data_ingestion HTML/date error guards
    assert cbw._cbw_parse_html("") is None
    assert cbw._parse_cbw_expectations_html("") == [] or isinstance(cbw._parse_cbw_expectations_html(""), (list, dict))
    assert cbw._parse_cbw_yields_html("") is None
    assert tvn._parse_tv_browser_html("", 5) == []
    assert tvn._extract_tv_article_paragraphs("") == ""
    assert bi._extract_bi_rate_from_html("") is None
    assert ff._parse_forexfactory_table_html("", "https://example.com") == []
    assert tw._snowflake_to_utc("not-a-snowflake") is None
    assert fxssi.FXSSISentimentFetcher(session=None)._parse_html("") == {}


@pytest.mark.asyncio
async def test_infra_wave6_async_db_edges() -> None:
    # _sqlite_concurrency.py
    assert await sc.refresh_sqlite_session_for_write(None) is False
    fake_non_sqlite = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        in_nested_transaction=lambda: False,
    )
    assert await sc.refresh_sqlite_session_for_write(fake_non_sqlite) is False
    fake_nested = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        in_nested_transaction=lambda: True,
    )
    assert await sc.refresh_sqlite_session_for_write(fake_nested) is False

    # execution_order_store_repository.py commit_sqlite_intent_if_durable early returns
    ord_repo = SqlAlchemyExecutionOrderStoreRepository()
    assert await ord_repo.commit_sqlite_intent_if_durable(tx=SimpleNamespace()) is False
    assert await ord_repo.commit_sqlite_intent_if_durable(tx=fake_non_sqlite) is False
    assert await ord_repo.commit_sqlite_intent_if_durable(tx=fake_nested) is False

    # execution_sync_store_repository.py claim_position_closed fail-closed when session is None
    sync_repo = SqlAlchemyExecutionSyncStoreRepository()
    assert await sync_repo.claim_position_closed(1, closed_at=datetime.now(timezone.utc), tx=None) is False

    # paper_tracker_repository.py None session
    from monika.infrastructure.database.repositories.paper_tracker_repository import SqlAlchemyPaperTrackerRepository

    pt_repo = SqlAlchemyPaperTrackerRepository()
    assert await pt_repo.get_analysis_specialist_biases(1, tx=None) is None
    assert (
        await pt_repo.get_analysis_specialist_biases(
            1, tx=SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(specialist_biases_json="{bad")))
        )
        is None
    )
