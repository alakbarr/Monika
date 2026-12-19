from contextlib import ExitStack
from datetime import datetime, timezone
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from tests.conftest import create_mock_async_session
from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler


def _enter_extra_macro_mocks(stack: ExitStack) -> None:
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


class TestMacroDataScheduler:
    @pytest.fixture
    def settings(self):
        return {
            "trading": {
                "schedule": {"macro_data_refresh_minutes": 30},
            },
            "data_sources": {
                "fred": {"api_key": "dummy"},
                "cftc_cot": {"market": "all"},
            },
        }

    def test_macro_data_scheduler_init(self, settings):
        scheduler = MacroDataScheduler(settings)
        assert scheduler.interval_minutes == 30.0
        assert scheduler._running is False

    @pytest.mark.asyncio
    async def test_refresh_macro_data_runs_sources(self, settings):
        scheduler = MacroDataScheduler(settings)

        mock_session = create_mock_async_session()
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.macro_data_scheduler.datetime",
                MagicMock(now=MagicMock(return_value=wed_dt)),
            ),
            patch("monika.application.scheduler.macro_data_scheduler.get_session") as mock_get_session,
            patch(
                "monika.infrastructure.data_ingestion.sources.coinglass_funding.CoinglasFundingFetcher"
            ) as mock_coinglass_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment.BinanceSentimentFetcher"
            ) as mock_binance_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.MyFxBookSentimentFetcher"
            ) as mock_myfx_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.FXSSISentimentFetcher"
            ) as mock_fxssi_cls,
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.VIXFetcher") as mock_vix_cls,
            patch("monika.infrastructure.data_ingestion.sources.fred_treasury_yield.FREDDataFetcher") as mock_fred_cls,
            patch("monika.infrastructure.data_ingestion.sources.cftc_cot.CFTCCOTFetcher") as mock_cftc_cls,
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.DXYFetcher") as mock_dxy_cls,
            patch("monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher") as mock_bond_cls,
            patch("monika.infrastructure.data_ingestion.sources.fear_greed.FearGreedFetcher") as mock_fg_cls,
            patch("monika.infrastructure.data_ingestion.sources.eia_oil_inventory.EIAInventoryFetcher") as mock_eia_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher"
            ) as mock_cbw_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher.FedLiquidityH41Fetcher"
            ) as mock_fed_liq_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.MarketStressAuctionFetcher"
            ) as mock_stress_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router.MacroTriggerRouter"
            ) as mock_router_cls,
        ):
            mock_get_session.return_value.__aenter__.return_value = mock_session

            mock_cg = AsyncMock()
            mock_cg.fetch.return_value = {"funding_rate": 0.0001}
            mock_coinglass_cls.return_value = mock_cg

            mock_bn = AsyncMock()
            mock_bn.fetch.return_value = {"long_ratio": 0.65}
            mock_binance_cls.return_value = mock_bn

            mock_mf = AsyncMock()
            mock_mf.fetch.return_value = {"ratios": {"EURUSD": {"long_percent": 48.0, "short_percent": 52.0}}}
            mock_myfx_cls.return_value = mock_mf

            mock_fx = AsyncMock()
            mock_fx.fetch.return_value = {"ratios": {"EURUSD": {"long_percent": 52.0, "short_percent": 48.0}}}
            mock_fxssi_cls.return_value = mock_fx

            mock_vix = AsyncMock()
            mock_vix.fetch.return_value = 5
            mock_vix_cls.return_value = mock_vix

            mock_fred = AsyncMock()
            mock_fred.fetch_all.return_value = {"saved": 3}
            mock_fred_cls.return_value = mock_fred

            mock_cftc = AsyncMock()
            mock_cftc.fetch_all.return_value = 8
            mock_cftc_cls.return_value = mock_cftc

            mock_dxy = AsyncMock()
            mock_dxy.fetch.return_value = 10
            mock_dxy_cls.return_value = mock_dxy

            mock_bond = AsyncMock()
            mock_bond.fetch.return_value = {"10y": 4.2}
            mock_bond_cls.return_value = mock_bond

            mock_fg = AsyncMock()
            mock_fg.fetch.return_value = {"current_value": 55, "classification": "Neutral"}
            mock_fg_cls.return_value = mock_fg

            mock_eia = AsyncMock()
            mock_eia.fetch.return_value = {"crude": -1.2}
            mock_eia_cls.return_value = mock_eia

            mock_cbw = AsyncMock()
            mock_cbw.fetch_all.return_value = {"expectations": {"FED": {}}, "yields": {"US": {}}}
            mock_cbw_cls.return_value = mock_cbw

            mock_fed_liq = AsyncMock()
            mock_fed_liq.fetch_and_store_liquidity.return_value = {"net_liquidity_billions": 6000.0}
            mock_fed_liq_cls.return_value = mock_fed_liq

            mock_stress = AsyncMock()
            mock_stress.fetch_and_store_treasury_auction.return_value = {"value": 4.5}
            mock_stress.fetch_and_store_credit_and_money_market.return_value = {"oas": 1.2}
            mock_stress_cls.return_value = mock_stress

            mock_router = AsyncMock()
            mock_router.ensure_cb_document_available.return_value = True
            mock_router.ensure_report_available.return_value = True
            mock_router_cls.return_value = mock_router

            with ExitStack() as stack:
                _enter_extra_macro_mocks(stack)
                res = await scheduler.refresh_macro_data()

            assert "btc_funding" in res
            assert "binance_sentiment" in res
            assert "myfxbook_sentiment" in res
            assert "fxssi_sentiment" in res
            assert "vix" in res
            assert "fred" in res
            assert "cftc" in res
            assert "dxy" in res
            assert "bond_yields" in res
            assert "fear_greed" in res
            assert "eia_oil" in res
            assert res["vix"].get("saved") == 5
            assert res["dxy"].get("saved") == 10
            assert res["fear_greed"].get("value") == 55
            assert res["btc_funding"] == {"funding_rate": 0.0001}
            assert res["systemic_liquidity_and_stress"]["net_liquidity_b"] == 6000.0
            assert res["systemic_liquidity_and_stress"]["auction_yield"] == 4.5
            assert res["systemic_liquidity_and_stress"]["stress_metrics"] == 1

    @pytest.mark.asyncio
    async def test_refresh_macro_data_handles_unavailable_fed_liquidity(self, settings):
        scheduler = MacroDataScheduler(settings)

        mock_session = create_mock_async_session()
        wed_dt = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
        with (
            patch(
                "monika.application.scheduler.macro_data_scheduler.datetime",
                MagicMock(now=MagicMock(return_value=wed_dt)),
            ),
            patch("monika.application.scheduler.macro_data_scheduler.get_session") as mock_get_session,
            patch(
                "monika.infrastructure.data_ingestion.sources.coinglass_funding.CoinglasFundingFetcher"
            ) as mock_coinglass_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment.BinanceSentimentFetcher"
            ) as mock_binance_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment.MyFxBookSentimentFetcher"
            ) as mock_myfx_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment.FXSSISentimentFetcher"
            ) as mock_fxssi_cls,
            patch("monika.infrastructure.data_ingestion.sources.vix_yfinance.VIXFetcher") as mock_vix_cls,
            patch("monika.infrastructure.data_ingestion.sources.fred_treasury_yield.FREDDataFetcher") as mock_fred_cls,
            patch("monika.infrastructure.data_ingestion.sources.cftc_cot.CFTCCOTFetcher") as mock_cftc_cls,
            patch("monika.infrastructure.data_ingestion.sources.dxy_yfinance.DXYFetcher") as mock_dxy_cls,
            patch("monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher") as mock_bond_cls,
            patch("monika.infrastructure.data_ingestion.sources.fear_greed.FearGreedFetcher") as mock_fg_cls,
            patch("monika.infrastructure.data_ingestion.sources.eia_oil_inventory.EIAInventoryFetcher") as mock_eia_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher"
            ) as mock_cbw_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.fed_liquidity_h41_fetcher.FedLiquidityH41Fetcher"
            ) as mock_fed_liq_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.market_stress_auction_fetcher.MarketStressAuctionFetcher"
            ) as mock_stress_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router.MacroTriggerRouter"
            ) as mock_router_cls,
        ):
            mock_get_session.return_value.__aenter__.return_value = mock_session

            mock_cg = AsyncMock()
            mock_cg.fetch.return_value = {"funding_rate": 0.0001}
            mock_coinglass_cls.return_value = mock_cg

            mock_bn = AsyncMock()
            mock_bn.fetch.return_value = {"long_ratio": 0.65}
            mock_binance_cls.return_value = mock_bn

            mock_mf = AsyncMock()
            mock_mf.fetch.return_value = {"status": "waf_gated", "ratios": {}}
            mock_myfx_cls.return_value = mock_mf

            mock_fx = AsyncMock()
            mock_fx.fetch.return_value = {"status": "deferred_low_ram", "ratios": {}}
            mock_fxssi_cls.return_value = mock_fx

            mock_vix = AsyncMock()
            mock_vix.fetch.return_value = 5
            mock_vix_cls.return_value = mock_vix

            mock_fred = AsyncMock()
            mock_fred.fetch_all.return_value = {"saved": 3}
            mock_fred_cls.return_value = mock_fred

            mock_cftc = AsyncMock()
            mock_cftc.fetch_all.return_value = 8
            mock_cftc_cls.return_value = mock_cftc

            mock_dxy = AsyncMock()
            mock_dxy.fetch.return_value = 10
            mock_dxy_cls.return_value = mock_dxy

            mock_bond = AsyncMock()
            mock_bond.fetch.return_value = {"10y": 4.2}
            mock_bond_cls.return_value = mock_bond

            mock_fg = AsyncMock()
            mock_fg.fetch.return_value = {"current_value": 55, "classification": "Neutral"}
            mock_fg_cls.return_value = mock_fg

            mock_eia = AsyncMock()
            mock_eia.fetch.return_value = {"crude": -1.2}
            mock_eia_cls.return_value = mock_eia

            mock_cbw = AsyncMock()
            mock_cbw.fetch_all.return_value = {"expectations": {"FED": {}}, "yields": {"US": {}}}
            mock_cbw_cls.return_value = mock_cbw

            mock_fed_liq = AsyncMock()
            mock_fed_liq.fetch_and_store_liquidity.return_value = {
                "status": "unavailable",
                "message": "Incomplete Federal Reserve H.4.1 balance sheet data",
            }
            mock_fed_liq_cls.return_value = mock_fed_liq

            mock_stress = AsyncMock()
            mock_stress.fetch_and_store_treasury_auction.return_value = {
                "status": "unavailable",
                "message": "Auction yield unavailable for 10Y",
            }
            mock_stress.fetch_and_store_credit_and_money_market.return_value = []
            mock_stress_cls.return_value = mock_stress

            mock_router = AsyncMock()
            mock_router.ensure_cb_document_available.return_value = True
            mock_router.ensure_report_available.return_value = True
            mock_router_cls.return_value = mock_router

            with ExitStack() as stack:
                _enter_extra_macro_mocks(stack)
                res = await scheduler.refresh_macro_data()

            assert "systemic_liquidity_and_stress" in res
            stress_info = res["systemic_liquidity_and_stress"]
            assert "error" not in stress_info
            assert stress_info["net_liquidity_b"] is None
            assert stress_info["auction_yield"] is None
            assert stress_info["stress_metrics"] == 0

            # Verify fred_key from settings was passed to fetchers
            mock_fed_liq_cls.assert_called_once_with(mock_session, api_key="dummy")
            mock_stress_cls.assert_called_once_with(mock_session, api_key="dummy")

    @pytest.mark.asyncio
    async def test_refresh_macro_data_weekend_hibernates_tradfi_keeps_crypto(self, settings):
        scheduler = MacroDataScheduler(settings)
        sat_dt = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        mock_session = create_mock_async_session()
        with (
            patch(
                "monika.application.scheduler.macro_data_scheduler.datetime",
                MagicMock(now=MagicMock(return_value=sat_dt)),
            ),
            patch("monika.application.scheduler.macro_data_scheduler.get_session") as mock_get_session,
            patch(
                "monika.infrastructure.data_ingestion.sources.coinglass_funding.CoinglasFundingFetcher"
            ) as mock_cg_cls,
            patch(
                "monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment.BinanceSentimentFetcher"
            ) as mock_bn_cls,
            patch("monika.infrastructure.data_ingestion.sources.fear_greed.FearGreedFetcher") as mock_fg_cls,
            patch("monika.infrastructure.data_ingestion.sources.fred_treasury_yield.FREDDataFetcher") as mock_fred_cls,
            patch(
                "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.DefiLlamaStablecoinFetcher"
            ) as mock_sc_cls,
        ):
            mock_get_session.return_value.__aenter__.return_value = mock_session
            mock_cg_cls.return_value = AsyncMock(fetch=AsyncMock(return_value={"funding_rate": 0.0002}))
            mock_bn_cls.return_value = AsyncMock(fetch=AsyncMock(return_value={"long_ratio": 0.6}))
            mock_fg_cls.return_value = AsyncMock(
                fetch=AsyncMock(return_value={"current_value": 50, "classification": "Neutral"})
            )
            mock_sc_cls.return_value = AsyncMock(
                is_stale=AsyncMock(return_value=True),
                fetch=AsyncMock(return_value={"liquidity_regime": "neutral"}),
            )

            res = await scheduler.refresh_macro_data()

        assert res["btc_funding"] == {"funding_rate": 0.0002}
        assert res["binance_sentiment"] == {"long_ratio": 0.6}
        assert res["fear_greed"]["value"] == 50
        assert res["fred"] == {"status": "skipped_market_closed"}
        assert res["cftc"] == {"status": "skipped_market_closed"}
        assert res["vix"] == {"status": "skipped_market_closed"}
        mock_fred_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_macro_data_scheduler_start_and_stop(self, settings):
        scheduler = MacroDataScheduler(settings)
        scheduler.refresh_macro_data = AsyncMock(return_value={"status": "ok"})

        import contextlib

        task = asyncio.create_task(scheduler.start())
        await asyncio.sleep(0)
        assert scheduler._running is True
        scheduler.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert scheduler._running is False

    @pytest.mark.asyncio
    async def test_get_session_read_only_delegates_to_market_store(self):
        import contextlib

        from monika.application.scheduler import macro_data_scheduler as mds_mod
        from monika.core.container import get_container
        from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

        called: list[bool] = []

        @contextlib.asynccontextmanager
        async def _open_tx(*, read_only: bool = False):
            called.append(read_only)
            yield "ro_sess"

        fake_store = MagicMock(spec=SchedulerMarketStorePort)
        fake_store.open_tx = _open_tx
        get_container().register("scheduler_market_store", fake_store)
        async with mds_mod.get_session(read_only=True) as sess:
            assert sess == "ro_sess"
        assert called == [True]
