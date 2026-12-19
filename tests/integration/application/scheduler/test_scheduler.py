from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.application.scheduler.cycle_scheduler import CycleScheduler
from monika.infrastructure.database.models import PaperTradeRecord, SystemConfig
from tests.conftest import create_mock_async_session


class TestCycleScheduler:
    @pytest.fixture
    def settings(self):
        return {
            "trading": {
                "schedule": {"analysis_cycle_hours": 6},
                "asset_universe": ["XAUUSD", "EURUSD"],
                "mt5": {"timeframes": ["H1", "H4"]},
            },
            "gemini": {"api_key": "test"},
        }

    @pytest.fixture
    def mock_mt5(self):
        mt5 = MagicMock()
        mt5.fetch_and_save_all = AsyncMock(return_value={"fetched": 200})
        return mt5

    @pytest.fixture
    def mock_fundamental(self):
        stage = MagicMock()
        stage.run = AsyncMock(return_value={"success": True, "brief_id": 123})
        return stage

    @pytest.fixture
    def mock_per_asset(self):
        stage = MagicMock()
        stage.run_all = AsyncMock(return_value={"XAUUSD": {"decision": "buy"}})
        return stage

    @pytest.mark.asyncio
    async def test_cycle_scheduler_run_once_raises_not_implemented(self, settings):
        """Memastikan base class CycleScheduler.run_once() melempar NotImplementedError sesuai rancangan."""
        scheduler = CycleScheduler(settings)
        with pytest.raises(NotImplementedError, match="Use GraphCycleScheduler.run_once()"):
            await scheduler.run_once()

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.graph_cycle_scheduler.build_trading_graph")
    @patch("monika.infrastructure.database.db.get_session")
    @patch("monika.application.scheduler.cycle_scheduler.get_session")
    async def test_run_once_success(
        self,
        mock_cycle_get_session,
        mock_db_get_session,
        mock_build_graph,
        settings,
        mock_mt5,
        mock_fundamental,
        mock_per_asset,
    ):
        from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock())
        nested_cm = AsyncMock()
        nested_cm.__aenter__ = AsyncMock(return_value=None)
        nested_cm.__aexit__ = AsyncMock(return_value=None)
        mock_session.begin_nested = MagicMock(return_value=nested_cm)
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_cycle_get_session.return_value = mock_ctx
        mock_db_get_session.return_value = mock_ctx

        mock_graph = MagicMock()
        mock_build_graph.return_value = mock_graph

        scheduler = GraphCycleScheduler(settings, mock_mt5, mock_fundamental, mock_per_asset)
        scheduler._ensure_checkpointer_setup = AsyncMock()
        scheduler._pre_cycle_setup = AsyncMock(
            return_value={
                "should_skip": False,
                "effective_auto_execute": False,
                "weekend_symbols_override": None,
                "skip_reason": None,
            }
        )
        scheduler._handle_weekend_positions = AsyncMock()
        scheduler._update_analysis_ground_truth = AsyncMock()

        async def fake_astream(state, config):
            yield {
                "data_gathering": {
                    "summary": {
                        "price_fetch": {"fetched": 200},
                        "indicators": {"XAUUSD": True},
                        "structure": {"XAUUSD": 10},
                    }
                }
            }
            yield {"fundamental_analysis": {"summary": {"fundamental": {"success": True}}}}
            yield {
                "per_asset_analysis": {
                    "summary": {"per_asset": {"XAUUSD": {"decision": "buy"}}},
                    "actionable_trades": [{"symbol": "XAUUSD"}],
                }
            }

        mock_graph.astream = fake_astream

        summary = await scheduler.run_once(forced=True)

        assert summary["price_fetch"]["fetched"] == 200
        assert summary["indicators"]["XAUUSD"] is True
        assert summary["structure"]["XAUUSD"] == 10
        assert summary["fundamental"]["success"] is True
        assert summary["per_asset"]["XAUUSD"]["decision"] == "buy"

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.graph_cycle_scheduler.build_trading_graph")
    @patch("monika.infrastructure.database.db.get_session")
    @patch("monika.application.scheduler.cycle_scheduler.get_session")
    async def test_run_once_fundamental_failure(
        self,
        mock_cycle_get_session,
        mock_db_get_session,
        mock_build_graph,
        settings,
        mock_mt5,
        mock_fundamental,
        mock_per_asset,
    ):
        from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock())
        nested_cm = AsyncMock()
        nested_cm.__aenter__ = AsyncMock(return_value=None)
        nested_cm.__aexit__ = AsyncMock(return_value=None)
        mock_session.begin_nested = MagicMock(return_value=nested_cm)
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_cycle_get_session.return_value = mock_ctx
        mock_db_get_session.return_value = mock_ctx

        mock_graph = MagicMock()
        mock_build_graph.return_value = mock_graph

        scheduler = GraphCycleScheduler(settings, mock_mt5, mock_fundamental, mock_per_asset)
        scheduler._ensure_checkpointer_setup = AsyncMock()
        scheduler._pre_cycle_setup = AsyncMock(
            return_value={
                "should_skip": False,
                "effective_auto_execute": False,
                "weekend_symbols_override": None,
                "skip_reason": None,
            }
        )
        scheduler._handle_weekend_positions = AsyncMock()
        scheduler._update_analysis_ground_truth = AsyncMock()

        async def fake_astream(state, config):
            yield {
                "fundamental_analysis": {
                    "summary": {"fundamental": {"success": False}},
                    "should_pause": True,
                }
            }

        mock_graph.astream = fake_astream

        summary = await scheduler.run_once(forced=True)
        assert summary["fundamental"]["success"] is False

    @pytest.mark.asyncio
    @patch("monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher")
    @patch("monika.infrastructure.database.db.get_session")
    @patch("monika.application.scheduler.macro_data_scheduler.get_session")
    @patch("monika.application.scheduler.cycle_scheduler.get_session")
    @patch("monika.infrastructure.data_ingestion.sources.coinglass_funding.CoinglasFundingFetcher")
    @patch("monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment.BinanceSentimentFetcher")
    @patch("monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.MyFxBookSentimentFetcher")
    @patch("monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.FXSSISentimentFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.fear_greed.FearGreedFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.eia_oil_inventory.EIAInventoryFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.VIXFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.fred_treasury_yield.FREDDataFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.cftc_cot.CFTCCOTFetcher")
    @patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.DXYFetcher")
    @patch("monika.application.analytics.paper_tracker.PaperTracker")
    async def test_refresh_data_sources(
        self,
        mock_paper_tracker,
        mock_dxy,
        mock_cftc,
        mock_fred,
        mock_vix,
        mock_eia,
        mock_fear,
        mock_fxssi,
        mock_myfxbook,
        mock_binance,
        mock_coinglass,
        mock_cycle_get_session,
        mock_macro_get_session,
        mock_db_get_session,
        mock_bond_yields,
        mock_cbw,
        settings,
    ):
        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_session.execute = AsyncMock(return_value=MagicMock())
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_cycle_get_session.return_value = mock_ctx
        mock_macro_get_session.return_value = mock_ctx
        mock_db_get_session.return_value = mock_ctx

        vix_instance = mock_vix.return_value
        vix_instance.fetch = AsyncMock(return_value=5)

        fred_instance = mock_fred.return_value
        fred_instance.fetch_all = AsyncMock(return_value={"10Y": 1})

        cftc_instance = mock_cftc.return_value
        cftc_instance.fetch_all = AsyncMock(return_value=2)

        dxy_instance = mock_dxy.return_value
        dxy_instance.fetch = AsyncMock(side_effect=Exception("API Error"))

        mock_bond_yields.return_value.fetch = AsyncMock(return_value={"10Y": 4.1})
        mock_cbw.return_value.fetch_all = AsyncMock(return_value={"expectations": {}, "yields": {}})

        scheduler = CycleScheduler(settings)
        from contextlib import ExitStack

        with ExitStack() as stack:
            stack.enter_context(
                patch("monika.application.scheduler.macro_data_scheduler.is_forex_market_closed", return_value=False)
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher.FedLiquidityH41Fetcher",
                    return_value=AsyncMock(
                        fetch_and_store_liquidity=AsyncMock(return_value={"net_liquidity_billions": 6000.0})
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.MarketStressAuctionFetcher",
                    return_value=AsyncMock(
                        fetch_and_store_treasury_auction=AsyncMock(return_value={"value": 4.5}),
                        fetch_and_store_credit_and_money_market=AsyncMock(return_value={"oas": 1.2}),
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router.MacroTriggerRouter",
                    return_value=AsyncMock(
                        ensure_cb_document_available=AsyncMock(return_value=True),
                        ensure_report_available=AsyncMock(return_value=True),
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.cross_asset_macro_fetcher.CrossAssetMacroFetcher",
                    return_value=AsyncMock(fetch_all=AsyncMock(return_value={"saved": 0})),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.equity_earnings_calendar.EquityEarningsCalendarFetcher",
                    return_value=AsyncMock(fetch_all=AsyncMock(return_value={"saved": 0})),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.prediction_market.PredictionMarketClient",
                    return_value=AsyncMock(
                        ingest_and_persist=AsyncMock(return_value={"events_count": 0, "sentiment_bias": "neutral"})
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.DefiLlamaStablecoinFetcher",
                    return_value=AsyncMock(
                        is_stale=AsyncMock(return_value=True),
                        fetch=AsyncMock(return_value={"liquidity_regime": "neutral"}),
                    ),
                )
            )
            res = await scheduler._refresh_data_sources()

        assert res["vix"]["saved"] == 5
        assert res["fred"]["10Y"] == 1
        assert res["cftc"]["saved"] == 2
        assert "error" in res["dxy"]
        assert "API Error" in res["dxy"]["error"]

    @pytest.mark.asyncio
    @patch("monika.application.scheduler.graph_cycle_scheduler.build_trading_graph")
    @patch("monika.infrastructure.database.db.get_session")
    @patch("monika.application.scheduler.cycle_scheduler.get_session")
    async def test_run_once_data_stale(
        self,
        mock_cycle_get_session,
        mock_db_get_session,
        mock_build_graph,
        settings,
        mock_mt5,
        mock_fundamental,
        mock_per_asset,
    ):
        from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_cycle_get_session.return_value = mock_ctx
        mock_db_get_session.return_value = mock_ctx

        mock_graph = MagicMock()
        mock_build_graph.return_value = mock_graph

        scheduler = GraphCycleScheduler(settings, mock_mt5, mock_fundamental, mock_per_asset)
        scheduler._ensure_checkpointer_setup = AsyncMock()
        scheduler._pre_cycle_setup = AsyncMock(
            return_value={
                "should_skip": True,
                "skip_reason": "stale_data",
                "effective_auto_execute": False,
                "weekend_symbols_override": None,
            }
        )

        summary = await scheduler.run_once(forced=False)
        assert summary["status"] == "skipped"
        assert summary["reason"] == "stale_data"

    @pytest.mark.asyncio
    async def test_run_daily_calibrations_fault_tolerance(self, db_session, settings):
        from contextlib import asynccontextmanager

        executed_steps: list[str] = []

        @asynccontextmanager
        async def _use_test_db(*args, **kwargs):
            yield db_session

        async def _fail_strategy(*args, **kwargs):
            raise RuntimeError("Strategy DB Error")

        async def _run_cds(*args, **kwargs):
            executed_steps.append("cds")
            return {"status": "calibrated", "recommendations": ["tighten"]}

        async def _fail_adv(*args, **kwargs):
            raise ImportError("Mock import error")

        async def _run_news(*args, **kwargs):
            executed_steps.append("news")
            return {"over_classification_suspected": True, "by_impact": {"HIGH": 0.2}}

        async def _run_confidence(*args, **kwargs):
            executed_steps.append("confidence")
            return None

        async def _run_consolidate(*args, **kwargs):
            executed_steps.append("consolidate")
            return "Updated playbook"

        with (
            patch("monika.application.scheduler.cycle_scheduler.get_session", _use_test_db),
            patch("monika.application.analytics.strategy_edge_tracker.apply_disable_flags", _fail_strategy),
            patch("monika.application.calibration.cds_threshold_calibrator.run_calibration_if_due", _run_cds),
            patch(
                "monika.application.analytics.adversarial_outcome_tracker.compute_adversarial_check_correlation",
                _fail_adv,
            ),
            patch(
                "monika.application.analytics.news_classification_tracker.compute_news_classification_calibration",
                _run_news,
            ),
            patch("monika.application.calibration.confidence_calibrator.apply_calibration_correction", _run_confidence),
            patch(
                "monika.application.analysis.memory.lesson_consolidator.consolidate_lessons_to_playbook",
                _run_consolidate,
            ),
            patch(
                "monika.application.analysis.memory.lesson_consolidator.auto_promote_high_confidence_rules",
                AsyncMock(return_value=[]),
            ),
        ):
            scheduler = CycleScheduler(settings)
            # Verify that an error in one calibration step (e.g. strategy error / adversarial import error)
            # does not crash _run_daily_calibrations or prevent subsequent steps from running
            await scheduler._run_daily_calibrations()

        assert executed_steps == ["cds", "news", "confidence", "consolidate"]
        news_cfg = (
            await db_session.execute(select(SystemConfig).where(SystemConfig.key == "news_auto_tighten"))
        ).scalar_one_or_none()
        assert news_cfg is not None
        assert news_cfg.value == "1"
        lesson_cfg = (
            await db_session.execute(select(SystemConfig).where(SystemConfig.key == "lesson_consolidation_last_run"))
        ).scalar_one_or_none()
        assert lesson_cfg is not None

    def test_analysis_cycle_hours_default_is_8(self):
        scheduler = CycleScheduler({})
        assert scheduler.cycle_hours == 8.0
        assert CycleScheduler._default_times_from_interval(0) == ["07:00", "15:00", "20:00"]
        assert CycleScheduler._default_times_from_interval(8.0) == ["07:00", "15:00", "20:00"]
        assert CycleScheduler._default_times_from_interval(6.0) == ["00:00", "06:00", "12:00", "18:00"]

    @pytest.mark.asyncio
    async def test_get_symbol_paper_stats_rolling_window_20(self, settings):
        scheduler = CycleScheduler(settings)
        mock_session = create_mock_async_session()
        mock_result = MagicMock()

        records = [
            PaperTradeRecord(symbol="XAUUSD", status="closed", exit_reason="tp_hit" if i < 15 else "sl_hit")
            for i in range(20)
        ]
        mock_result.scalars.return_value.all.return_value = records
        mock_session.execute = AsyncMock(return_value=mock_result)

        stats = await scheduler._get_symbol_paper_stats(mock_session, "XAUUSD")
        assert stats["sufficient"] is True
        assert stats["trades"] == 20
        assert stats["win_rate"] == 75.0
        assert stats["blocked"] is False

        # Verify the executed SQL statement has limit 20
        stmt = mock_session.execute.call_args[0][0]
        compiled = str(stmt)
        assert "paper_trades.closed_at DESC" in compiled or "ORDER BY" in compiled.upper()
        assert "LIMIT" in compiled.upper()

    @pytest.mark.asyncio
    async def test_cycle_scheduler_start_logs_info_on_run_immediately(self, settings, caplog):
        import logging

        settings["trading"]["schedule"]["run_immediately_on_first_start"] = True
        scheduler = CycleScheduler(settings)
        run_once_calls: list[bool] = []

        async def fake_run_once(forced: bool = False):
            run_once_calls.append(forced)
            scheduler.stop()
            return {"status": "ok"}

        scheduler.run_once = fake_run_once

        with caplog.at_level(logging.INFO):
            await scheduler.start()

        assert len(run_once_calls) == 1
        assert any(
            "run_immediately_on_first_start=true — running one analysis cycle immediately on startup" in rec.message
            and rec.levelno == logging.INFO
            for rec in caplog.records
        )
        assert not any(
            "Note: analysis cycle is NOT run immediately on startup" in rec.message for rec in caplog.records
        )

    @pytest.mark.asyncio
    async def test_cycle_scheduler_start_logs_note_when_run_immediately_disabled(self, settings, caplog):
        import logging

        settings["trading"]["schedule"]["run_immediately_on_first_start"] = False
        scheduler = CycleScheduler(settings)
        run_once_calls: list[bool] = []

        async def fake_run_once(forced: bool = False):
            run_once_calls.append(forced)
            return {"status": "ok"}

        scheduler.run_once = fake_run_once

        async def fake_sleep(*args, **kwargs):
            scheduler.stop()
            return datetime.now(timezone.utc)

        with patch("monika.application.scheduler.wall_clock.sleep_until_next", side_effect=fake_sleep):
            with caplog.at_level(logging.INFO):
                await scheduler.start()

        assert run_once_calls == []
        assert any(
            "Note: analysis cycle is NOT run immediately on startup" in rec.message and rec.levelno == logging.INFO
            for rec in caplog.records
        )
        assert not any("run_immediately_on_first_start=true" in rec.message for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_should_run_session_trigger_disabled_by_config(self, settings):
        """Verify session trigger is immediately skipped when session_trigger_enabled is false."""
        from monika.application.scheduler.graph_cycle_scheduler import GraphCycleScheduler

        settings["trading"]["schedule"]["session_trigger_enabled"] = False
        scheduler = GraphCycleScheduler(settings)

        should_run, reason = await scheduler._should_run_session_trigger()
        assert should_run is False
        assert reason == "session_trigger_disabled_by_config"
