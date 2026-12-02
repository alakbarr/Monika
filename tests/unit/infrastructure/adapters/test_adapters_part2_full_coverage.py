"""Full statement and branch coverage tests for infrastructure.adapters (Part 2)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.domain.ports.persistence_port import PersistencePort
from monika.infrastructure.adapters import (
    InfrastructureModelProviderAdapter,
    InfrastructureNotificationAdapter,
    InfrastructureSandboxStorageAdapter,
    SqlAlchemyCostTrackingAdapter,
    SqlAlchemyDatabaseMaintenanceAdapter,
    SqlAlchemyEventStoreAdapter,
    SqlAlchemyPersistenceAdapter,
    SqlAlchemyUnitOfWorkFactory,
)
from monika.infrastructure.adapters.scheduler_ingestion_adapter import InfrastructureSchedulerIngestionAdapter
from monika.infrastructure.adapters.tool_market_runtime_adapter import InfrastructureToolMarketRuntimeAdapter
from monika.infrastructure.adapters.tool_runtime_adapter import InfrastructureToolRuntimeAdapter
from monika.infrastructure.adapters.tool_submission_runtime_adapter import InfrastructureToolSubmissionRuntimeAdapter
from monika.infrastructure.adapters.tool_trade_intel_runtime_adapter import InfrastructureToolTradeIntelRuntimeAdapter


@pytest.mark.asyncio
async def test_model_provider_and_notification_adapters(monkeypatch: pytest.MonkeyPatch) -> None:
    mp = InfrastructureModelProviderAdapter()
    with patch(
        "monika.infrastructure.providers.llm_factory.get_client_for_task",
        side_effect=["c1", None],
    ):
        assert mp.resolve_client_for_role("r", {"a": 1}) == "c1"
        with pytest.raises(RuntimeError, match="No LLM client configured"):
            mp.resolve_client_for_role("r")

    with patch(
        "monika.infrastructure.providers.llm_factory.resolve_task_client_or_fallback",
        side_effect=["c2", None],
    ):
        assert mp.resolve_client_with_fallback("r", {"a": 1}) == "c2"
        with pytest.raises(RuntimeError, match="No LLM client or fallback"):
            mp.resolve_client_with_fallback("r")

    with patch("monika.infrastructure.providers.llm_factory.create_client", return_value="c3"):
        assert mp.create_client("openai", "gpt-4o") == "c3"

    with (
        patch(
            "monika.infrastructure.adapters.model_provider_adapter.get_model_capabilities",
            return_value=SimpleNamespace(
                context_window=8192, max_output_tokens=2048, supports_tool_choice=True, supports_native_thinking=False
            ),
        ),
        patch("monika.infrastructure.adapters.model_provider_adapter.get_candidate_models", return_value=["m1"]),
    ):
        caps = mp.get_model_capabilities("m1", provider="openai")
        assert caps.context_window == 8192
        assert mp.list_candidate_models({"a": 1}, tier="fast") == ["m1"]

    with (
        patch.object(mp, "resolve_client_with_fallback", return_value="cli"),
        patch(
            "monika.infrastructure.adapters.model_provider_adapter.invoke_validated_json_with_repair",
            AsyncMock(side_effect=[{"ok": 1}, RuntimeError("rep fail")]),
        ),
    ):
        ok_res = await mp.generate_structured_with_repair("r", "p")
        assert ok_res.succeeded is True
        err_res = await mp.generate_structured_with_repair("r", "p")
        assert err_res.succeeded is False

    # resolve_voice_client_and_keys (voice_transcription vs chat_telegram + fallback rate limiters + exceptions)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with (
        patch(
            "monika.infrastructure.providers.llm_factory.get_client_for_task",
            side_effect=["vc", RuntimeError("no cli")],
        ),
        patch("monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.get_paid_key", return_value="or-paid"),
        patch("monika.infrastructure.llm.rate_limiting.groq_rate_limiter.get_api_keys", return_value=["grq-1"]),
    ):
        v1 = mp.resolve_voice_client_and_keys({"llm": {"task_roles": {"voice_transcription": {}}}})
        assert v1["client"] == "vc" and v1["openrouter_key"] == "or-paid" and v1["groq_key"] == "grq-1"
        v2 = mp.resolve_voice_client_and_keys({})
        assert v2["client"] is None

    with (
        patch(
            "monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter.get_paid_key",
            side_effect=RuntimeError("err"),
        ),
        patch(
            "monika.infrastructure.llm.rate_limiting.groq_rate_limiter.get_api_keys", side_effect=RuntimeError("err")
        ),
    ):
        v3 = mp.resolve_voice_client_and_keys({})
        assert v3["openrouter_key"] is None and v3["groq_key"] is None

    with patch("monika.infrastructure.llm.rate_limiting.groq_rate_limiter.get_api_keys", return_value=[]):
        v4 = mp.resolve_voice_client_and_keys({"api_keys": {"openrouter": "k-or", "groq": "k-gr"}})
        assert v4["openrouter_key"] == "k-or" and v4["groq_key"] == "k-gr"
        v5 = mp.resolve_voice_client_and_keys({"api_keys": {"openrouter": "k-or"}})
        assert v5["groq_key"] is None

    # NotificationAdapter
    fake_notifier = MagicMock(
        send_info=AsyncMock(),
        send_markdown=AsyncMock(),
        send_warning=AsyncMock(),
        send_critical=AsyncMock(),
        send_proposal=AsyncMock(),
        send_cycle_summary=AsyncMock(),
        flush_outbox=AsyncMock(return_value=3),
    )
    na = InfrastructureNotificationAdapter(notifier=fake_notifier)
    assert na.notifier is fake_notifier
    assert (await na.send_info("i")).delivered is True
    assert (await na.send_markdown("m")).delivered is True
    assert (await na.send_warning("w")).delivered is True
    assert (await na.send_critical("c")).delivered is True
    assert (await na.send_proposal("p", analysis_id=1)).delivered is True
    assert (await na.send_cycle_summary({"a": 1})).delivered is True
    assert await na.flush_outbox() == 3

    for meth in ("send_info", "send_markdown", "send_warning", "send_critical", "send_proposal", "send_cycle_summary"):
        setattr(fake_notifier, meth, AsyncMock(side_effect=RuntimeError("fail")))
    assert (await na.send_info("i")).delivered is False
    assert (await na.send_markdown("m")).delivered is False
    assert (await na.send_warning("w")).delivered is False
    assert (await na.send_critical("c")).delivered is False
    assert (await na.send_proposal("p")).delivered is False
    assert (await na.send_cycle_summary({})).delivered is False

    with patch("monika.infrastructure.adapters.notification_adapter.get_notifier", return_value=fake_notifier):
        na_lazy = InfrastructureNotificationAdapter()
        assert na_lazy.notifier is fake_notifier
    with patch(
        "monika.infrastructure.adapters.notification_adapter.AgentNotifier", return_value=fake_notifier
    ) as mock_cls:
        assert na.create_notifier() is fake_notifier
        assert na.get_notifier_factory() is mock_cls


@pytest.mark.asyncio
async def test_persistence_and_sandbox_storage_adapters(tmp_path: Path) -> None:
    uow_f = SqlAlchemyUnitOfWorkFactory()
    with patch("monika.infrastructure.adapters.persistence_adapter.SqlAlchemyUnitOfWork", return_value="uow"):
        assert uow_f.create(read_only=True) == "uow"

    maint = SqlAlchemyDatabaseMaintenanceAdapter()
    fake_conn = MagicMock(execute=AsyncMock(), run_sync=AsyncMock())
    fake_conn_ctx = MagicMock(__aenter__=AsyncMock(return_value=fake_conn), __aexit__=AsyncMock(return_value=False))
    fake_sync_conn = MagicMock(exec_driver_sql=MagicMock())
    fake_sync_ctx = MagicMock(__enter__=MagicMock(return_value=fake_sync_conn), __exit__=MagicMock(return_value=False))
    fake_eng = MagicMock(
        url="sqlite:///x.db",
        begin=MagicMock(return_value=fake_conn_ctx),
        connect=MagicMock(return_value=fake_conn_ctx),
        sync_engine=MagicMock(connect=MagicMock(return_value=fake_sync_ctx)),
    )
    fake_sess = MagicMock(commit=AsyncMock())
    fake_sess_ctx = MagicMock(__aenter__=AsyncMock(return_value=fake_sess), __aexit__=AsyncMock(return_value=False))

    with (
        patch("monika.infrastructure.adapters.persistence_adapter.init_db", AsyncMock()),
        patch("monika.infrastructure.adapters.persistence_adapter.close_db", AsyncMock()),
        patch("monika.infrastructure.adapters.persistence_adapter.get_engine", return_value=fake_eng),
        patch("monika.infrastructure.adapters.persistence_adapter.get_database_url", return_value="sqlite:///x.db"),
        patch("monika.infrastructure.adapters.persistence_adapter.shrink_memory", AsyncMock(return_value=True)),
        patch("monika.infrastructure.adapters.persistence_adapter.shrink_memory_sync", return_value=True),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.backup.create_backup",
            AsyncMock(return_value={"success": True, "path": "/b"}),
        ),
        patch("monika.infrastructure.adapters.persistence_adapter.get_session", return_value=fake_sess_ctx),
        patch("monika.infrastructure.adapters.persistence_adapter.cleanup.cleanup_old_data", AsyncMock()),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.cleanup.run_post_cleanup_maintenance",
            AsyncMock(return_value={"vacuum": True}),
        ),
    ):
        await maint.initialize()
        await maint.ensure_tables()
        await maint.close()
        assert (await maint.check_health()).healthy is True
        assert await maint.compact_memory(tmp_path / "a.db") is True
        assert await maint.compact_memory(None) is True
        assert (await maint.create_backup()).succeeded is True
        assert (await maint.run_retention_cleanup()).succeeded is True

    fake_eng.connect.side_effect = RuntimeError("health fail")
    with (
        patch("monika.infrastructure.adapters.persistence_adapter.get_engine", return_value=fake_eng),
        patch("monika.infrastructure.adapters.persistence_adapter.get_database_url", return_value="postgresql://x"),
        patch("monika.infrastructure.adapters.persistence_adapter.shrink_memory_sync", return_value=False),
    ):
        assert (await maint.check_health()).healthy is False
        fake_eng.sync_engine.connect.side_effect = RuntimeError("pragma fail")
        assert maint.compact_memory_sync() is False
    with (
        patch("monika.infrastructure.adapters.persistence_adapter.get_engine", return_value=None),
        patch("monika.infrastructure.adapters.persistence_adapter.shrink_memory_sync", return_value=False),
    ):
        assert maint.compact_memory_sync() is False

    ev_ad = SqlAlchemyEventStoreAdapter()
    row = SimpleNamespace(
        id="1",
        event_type="E",
        correlation_id="c",
        causation_id="p",
        actor="a",
        payload={"x": 1},
        ts_created=datetime.now(timezone.utc),
    )
    with (
        patch("monika.infrastructure.adapters.persistence_adapter.get_session", return_value=fake_sess_ctx),
        patch("monika.infrastructure.adapters.persistence_adapter.TradingEventStore.emit", AsyncMock(return_value="1")),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.TradingEventStore.get_chain",
            AsyncMock(return_value=[row]),
        ),
    ):
        assert await ev_ad.emit_event("E", {"x": 1}) == "1"
        assert len(await ev_ad.get_event_chain("c")) == 1

    cost_ad = SqlAlchemyCostTrackingAdapter()
    with (
        patch("monika.infrastructure.adapters.persistence_adapter.get_session", return_value=fake_sess_ctx),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.CostTracker.is_budget_paused",
            AsyncMock(return_value=False),
        ),
        patch("monika.infrastructure.adapters.persistence_adapter.CostTracker.clear_budget_pause", AsyncMock()),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.CostTracker.get_rolling_7day_cost",
            AsyncMock(return_value={"total": 1.0}),
        ),
    ):
        assert await cost_ad.is_budget_paused() is False
        await cost_ad.clear_budget_pause()
        assert await cost_ad.get_rolling_7day_cost() == {"total": 1.0}

    p_ad = SqlAlchemyPersistenceAdapter()
    assert isinstance(p_ad, PersistencePort)
    assert p_ad.maintenance is not None and p_ad.events is not None and p_ad.costs is not None
    fake_lock_ctx = MagicMock(__aenter__=AsyncMock(return_value=True), __aexit__=AsyncMock(return_value=False))
    with (
        patch("monika.infrastructure.adapters.persistence_adapter.SqlAlchemyUnitOfWork", return_value="uow"),
        patch("monika.infrastructure.adapters.persistence_adapter.get_session", return_value=fake_sess_ctx),
        patch(
            "monika.infrastructure.adapters.persistence_adapter.transactional_advisory_lock", return_value=fake_lock_ctx
        ),
        patch("monika.infrastructure.adapters.persistence_adapter.SqliteWebhookNonceStore", return_value="nonce"),
    ):
        assert p_ad.unit_of_work() == "uow"
        async with p_ad.advisory_lock("k") as acq:
            assert acq is True
        assert p_ad.open_webhook_nonce_store(tmp_path / "n.db") == "nonce"

    # SandboxStorageAdapter
    fake_spill = MagicMock(
        save_text=MagicMock(return_value=SimpleNamespace(locator="/x", retrieval_hint="h", bytes_total=5)),
        load_artifact=MagicMock(side_effect=[None, "str_val", {"k": 1}]),
        cleanup_expired=MagicMock(return_value=2),
    )
    fake_ledger = MagicMock(
        append_async=AsyncMock(return_value=SimpleNamespace(record_hash="h1")),
        verify_chain_integrity=MagicMock(return_value=(True, "ok")),
        read_all=MagicMock(return_value=[1]),
    )
    ss = InfrastructureSandboxStorageAdapter(spill_store=fake_spill, audit_ledger=fake_ledger)
    assert ss.create_container_sandbox() is not None
    assert ss.save_spill_text("s", "t", "c").byte_size == 5
    assert ss.load_spill_text("a") is None
    assert ss.load_spill_text("b") == "str_val"
    assert ss.load_spill_text("c") == "{'k': 1}"
    assert ss.cleanup_expired_spills() == 2

    with (
        patch("monika.infrastructure.adapters.sandbox_storage_adapter.get_spill_store", return_value=fake_spill),
        patch(
            "monika.infrastructure.adapters.sandbox_storage_adapter.CryptographicAuditLedger", return_value=fake_ledger
        ),
        patch(
            "monika.infrastructure.adapters.sandbox_storage_adapter.record_trade_to_workspace",
            return_value={"markdown_path": "/m.md", "excel_path": "/e.xlsx"},
        ),
        patch("monika.infrastructure.adapters.sandbox_storage_adapter.check_timesfm_sidecar_health", return_value=True),
    ):
        ss_lazy = InfrastructureSandboxStorageAdapter()
        assert ss_lazy.cleanup_expired_spills() == 2
        assert ss_lazy.verify_audit_chain().entry_count == 1
        assert await ss_lazy.append_audit_record("A", {}) == "h1"
        assert ss_lazy.record_trade_journal({}, settings={"a": 1}).succeeded is True
        assert ss_lazy.is_neural_forecast_sidecar_healthy() is True

    assert (await ss.compute_neural_forecast("XAUUSD", "H1", [1.0, 2.0])).available is False
    fc_ok = await ss.compute_neural_forecast("XAUUSD", "H1", [100.0, 101.0, 102.0, 103.0], horizon=2)
    assert fc_ok.available is True and len(fc_ok.point_forecast) == 2

    with patch(
        "monika.infrastructure.adapters.sandbox_storage_adapter.generate_statistical_quantiles", return_value="not-dict"
    ):
        assert (await ss.compute_neural_forecast("XAUUSD", "H1", [1.0, 2.0, 3.0, 4.0])).available is False
    with patch(
        "monika.infrastructure.adapters.sandbox_storage_adapter.generate_statistical_quantiles",
        return_value={"bad": "not-seq"},
    ):
        assert (await ss.compute_neural_forecast("XAUUSD", "H1", [1.0, 2.0, 3.0, 4.0])).available is False


@pytest.mark.asyncio
async def test_scheduler_and_tool_adapters_full_coverage(db_session) -> None:
    sched = InfrastructureSchedulerIngestionAdapter()
    tx = MagicMock()
    for src in (
        "coinglass_funding",
        "binance_sentiment",
        "myfxbook_sentiment",
        "fxssi_sentiment",
        "vix",
        "fred",
        "cftc",
        "dxy",
        "bond_yields",
        "fear_greed",
        "eia_oil",
        "central_bank_watch",
        "fed_liquidity_h41",
        "market_stress_auction",
        "macro_trigger_router",
        "stablecoin_liquidity",
    ):
        assert sched.create_macro_fetcher(src, tx, settings={"data_sources": {"fred": {"api_key": "k"}}}) is not None
    with pytest.raises(ValueError, match="Unsupported macro fetcher"):
        sched.create_macro_fetcher("unknown", tx)

    with (
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.InvestingCalendarScraper",
            return_value="inv",
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.ForexFactoryCalendarScraper",
            return_value="ff",
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub.FinnhubCalendarScraper",
            return_value="fh",
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.fetch_forexfactory_feed_direct",
            return_value=[{"e": 1}],
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.TradingViewNewsScraper",
            return_value="tv",
        ),
        patch("monika.infrastructure.data_ingestion.scrapers.news.kitco_news.KitcoNewsScraper", return_value="kt"),
        patch("monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch.FedWatchScraper", return_value="fw"),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.TwitterWatchScraper", return_value="tw"
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.social.telegram_osint.TelegramOsintScraper",
            return_value="tg",
        ),
        patch("monika.infrastructure.sandboxes.win32_job.kill_process_tree") as mock_kill,
    ):
        assert sched.create_calendar_scraper("investing", lazy_browser=True, profile_name="p") == "inv"
        assert sched.create_calendar_scraper("investing", lazy_browser=False, profile_name=None) == "inv"
        assert sched.create_calendar_scraper("forexfactory") == "ff"
        assert sched.create_calendar_scraper("finnhub") == "fh"
        assert sched.fetch_forexfactory_direct() == [{"e": 1}]
        assert sched.fetch_forexfactory_direct(max_cache_age=60, ignore_cache=True) == [{"e": 1}]
        assert sched.fetch_forexfactory_direct(max_cache_age=None, ignore_cache=True) == [{"e": 1}]
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.afetch_forexfactory_feed_direct",
            new=AsyncMock(return_value=[{"ae": 1}]),
        ):
            assert await sched.afetch_forexfactory_direct() == [{"ae": 1}]
            assert await sched.afetch_forexfactory_direct(max_cache_age=60, ignore_cache=True) == [{"ae": 1}]
            assert await sched.afetch_forexfactory_direct(max_cache_age=None, ignore_cache=True) == [{"ae": 1}]
        assert sched.create_news_scraper("tradingview") == "tv"
        assert sched.create_news_scraper("kitco") == "kt"
        assert sched.create_news_scraper("fedwatch") == "fw"
        assert sched.create_news_scraper("twitter") == "tw"
        assert sched.create_news_scraper("telegram_osint", channels=["clashreport"]) == "tg"
        rss_list = sched.list_rss_scraper_factories({"rss_fed": {"enabled": False}})
        assert len(rss_list) == 22
        sched.kill_scraper_process_tree(123)
        mock_kill.assert_called_once_with(123)

    with pytest.raises(ValueError, match="Unsupported calendar"):
        sched.create_calendar_scraper("bad")
    with pytest.raises(ValueError, match="Unsupported news"):
        sched.create_news_scraper("bad")

    # ToolMarketRuntimeAdapter
    tmr = InfrastructureToolMarketRuntimeAdapter()
    with (
        patch("monika.infrastructure.brokers.mt5.client.get_mt5_client", return_value="cli"),
        patch(
            "monika.infrastructure.brokers.mt5_compat.ensure_mt5_module",
            side_effect=[
                None,
                MagicMock(terminal_info=MagicMock(return_value="ti")),
                MagicMock(terminal_info=MagicMock(return_value="ti")),
            ],
        ),
        patch("monika.infrastructure.brokers.mt5_compat.is_native_mt5_available", return_value=False),
        patch("monika.infrastructure.brokers.mt5_compat.is_mt5linux_available", return_value=False),
        patch("monika.infrastructure.data_ingestion.sources.validators.validate_ohlcv_freshness") as mock_val,
    ):
        assert tmr.get_broker_client() == "cli"
        assert tmr.get_broker_client({"a": 1}) == "cli"
        assert tmr.get_broker_terminal_info() is None
        assert tmr.get_broker_terminal_info(require_bridge_available=True) is None
        assert tmr.get_broker_terminal_info(require_bridge_available=False) == "ti"
        tmr.validate_ohlcv_freshness([], symbol="EURUSD", reference_date=datetime.now(timezone.utc))
        mock_val.assert_called_once()

    for src in (
        "leading_survey",
        "bps_stats",
        "coinglass_funding",
        "fear_greed",
        "eia_oil",
        "binance_sentiment",
        "myfxbook_sentiment",
        "fxssi_sentiment",
        "cftc_cot",
        "bond_yields",
        "vix",
        "dxy",
        "stablecoin_liquidity",
    ):
        assert tmr.create_data_fetcher(src, tx=tx, config={"a": 1}) is not None
    with pytest.raises(ValueError, match="Unsupported tool market data fetcher"):
        tmr.create_data_fetcher("bad")

    with (
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub.FinnhubCalendarScraper",
            return_value="fh",
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing.InvestingCalendarScraper",
            return_value="inv",
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.TwitterWatchScraper", return_value="tw"
        ),
        patch("monika.infrastructure.data_ingestion.sources.web_search.get_web_search_service", return_value="ws"),
        patch("monika.infrastructure.data_ingestion.sources.web_search.WebSearch", return_value="wsc"),
        patch("monika.infrastructure.data_ingestion.sources.web_reader.WebReader", return_value="wr"),
        patch("monika.infrastructure.data_ingestion.sources.academic_search.AcademicSearchClient", return_value="acad"),
    ):
        assert tmr.create_scraper("finnhub_calendar") == "fh"
        assert tmr.create_scraper("investing_calendar", profile_name="p") == "inv"
        assert tmr.create_scraper("investing_calendar", lazy_browser=False, profile_name=None) == "inv"
        assert tmr.create_scraper("twitter_watch") == "tw"
        assert tmr.get_web_search_service({"a": 1}) == "ws"
        assert tmr.create_web_search_client() == "wsc"
        assert tmr.create_web_reader() == "wr"
        assert tmr.create_academic_search_client() == "acad"
    with pytest.raises(ValueError, match="Unsupported tool market scraper"):
        tmr.create_scraper("bad")

    # ToolMarketRuntimeAdapter.list_recent_twitter_news (tx=db_session, query="", tx=None fail-closed, error fail-closed)
    from monika.infrastructure.database.models import NewsItem

    now_tw = datetime.now(timezone.utc)
    db_session.add(
        NewsItem(
            source="twitter",
            title="@fed: XAUUSD rallies on CPI miss",
            summary="Gold pushes higher",
            url="https://x.com/fed/1",
            currency_tags="USD,XAU",
            fetched_at=now_tw,
        )
    )
    db_session.add(
        NewsItem(
            source="rss_reuters",
            title="XAUUSD unrelated source",
            summary="Should be excluded",
            url="https://reuters.com/1",
            fetched_at=now_tw,
        )
    )
    await db_session.flush()
    tw_match = await tmr.list_recent_twitter_news(query="XAUUSD", hours_back=24, limit=10, tx=db_session)
    assert len(tw_match) == 1
    assert tw_match[0]["source"] == "twitter"
    assert len(await tmr.list_recent_twitter_news(query="", hours_back=24, limit=10, tx=db_session)) == 1
    assert await tmr.list_recent_twitter_news(query="EURUSD", hours_back=24, limit=10, tx=db_session) == []
    # LIKE wildcards '%' and '_' must be escaped (never act as match-all wildcards)
    assert await tmr.list_recent_twitter_news(query="%", hours_back=24, limit=10, tx=db_session) == []
    assert await tmr.list_recent_twitter_news(query="_", hours_back=24, limit=10, tx=db_session) == []
    # Missing DB / uninitialized sessionmaker fails closed returning []
    assert await tmr.list_recent_twitter_news(query="XAUUSD", tx=None) == []
    with patch("monika.infrastructure.database.db.get_session", side_effect=RuntimeError("db down")):
        assert await tmr.list_recent_twitter_news(query="XAUUSD", tx=None) == []

    # ToolRuntimeAdapter
    tr = InfrastructureToolRuntimeAdapter()
    with (
        patch("monika.infrastructure.sandboxes.docker_backend.DockerTerminalBackend", return_value="dk"),
        patch("monika.infrastructure.sandboxes.win32_job.create_confined_job_object", return_value=1),
        patch("monika.infrastructure.sandboxes.win32_job.assign_process_to_job", return_value=True),
        patch("monika.infrastructure.sandboxes.win32_job.terminate_and_close_job") as mock_tj,
        patch("monika.infrastructure.sandboxes.pty_query_responder.PtyQueryResponder.scan_and_reply", return_value="r"),
        patch("monika.infrastructure.sandboxes.pty_bridge.get_pty_bridge_manager", return_value="pty"),
        patch("monika.infrastructure.lsp.lsp_service.get_lsp_service", return_value="lsp"),
        patch(
            "monika.infrastructure.browser.playwright_controller.get_playwright_browser_controller", return_value="pw"
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService",
            return_value=MagicMock(search=AsyncMock(return_value={"ok": True})),
        ),
        patch(
            "monika.infrastructure.data_ingestion.sources.web_reader.WebReader",
            return_value=MagicMock(read_url=AsyncMock(side_effect=[{"ok": True}, "bad"])),
        ),
        patch(
            "monika.infrastructure.brokers.mt5_compat.ensure_mt5_module",
            return_value=MagicMock(terminal_info=MagicMock(return_value="ti")),
        ),
        patch("monika.infrastructure.brokers.mt5.client.get_mt5_client", return_value="mc"),
        patch(
            "monika.infrastructure.data_ingestion.sources.prediction_market.PredictionMarketClient",
            return_value=MagicMock(ingest_and_persist=AsyncMock(return_value={"cnt": 1})),
        ),
        patch(
            "monika.infrastructure.ml.timesfm_engine.TimesFMEngine",
            return_value=MagicMock(get_or_generate_forecast=AsyncMock(side_effect=[{"fc": 1}, None])),
        ),
    ):
        assert tr.create_docker_sandbox(image="py", memory_limit="256m", cpu_limit="1", pids_limit=16) == "dk"
        assert tr.create_win32_confined_job() == 1
        assert tr.assign_process_to_win32_job(1, object()) is True
        tr.terminate_win32_job(1)
        mock_tj.assert_called_once_with(1)
        assert tr.scan_pty_query_reply("x") == "r"
        assert tr.get_pty_bridge_manager() == "pty"
        assert tr.get_lsp_service() == "lsp"
        assert tr.get_browser_controller() == "pw"
        assert tr.is_browser_session_error(Exception("x")) is False
        assert await tr.web_search(query="q") == {"ok": True}
        assert await tr.web_search(query="q2") == {"ok": True}
        assert await tr.web_read_url("https://x") == {"ok": True}
        assert (await tr.web_read_url("https://x"))["success"] is False
        with patch(
            "importlib.import_module", side_effect=[SimpleNamespace(FAILSAFE=False), ImportError("no pyautogui")]
        ):
            assert tr.load_gui_automation_module().FAILSAFE is True
            assert tr.load_gui_automation_module() is None
        assert tr.get_terminal_info() == "ti"
        assert tr.get_broker_client() == "mc"
        assert await tr.ingest_prediction_market_odds(tx=tx) == {"cnt": 1}
        assert await tr.get_or_generate_timesfm_forecast(
            settings={}, tx=tx, symbol="XAUUSD", timeframe="H1", horizon=4
        ) == {"fc": 1}
        assert (
            await tr.get_or_generate_timesfm_forecast(settings={}, tx=tx, symbol="XAUUSD", timeframe="H1", horizon=4)
            is None
        )

    # ToolSubmissionRuntimeAdapter & ToolTradeIntelRuntimeAdapter
    tsub = InfrastructureToolSubmissionRuntimeAdapter()
    assert await tsub.condense_tool_observation(tool_name="t", tool_output=123, tx=tx, symbol=None, settings={}) == 123
    with patch(
        "monika.infrastructure.llm.tool_condenser.ToolObservationCondenser",
        return_value=MagicMock(condense_observation=AsyncMock(return_value="cond")),
    ):
        assert (
            await tsub.condense_tool_observation(tool_name="t", tool_output="raw", tx=tx, symbol="XAUUSD", settings={})
            == "cond"
        )

    tti = InfrastructureToolTradeIntelRuntimeAdapter()
    with patch("monika.infrastructure.brokers.mt5.client.get_mt5_client", return_value="mt5"):
        assert tti.get_broker_client() == "mt5"
        assert tti.get_broker_client({"a": 1}) == "mt5"
