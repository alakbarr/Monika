# ==============================================================================
# File: scheduler/macro_data_scheduler.py
# ==============================================================================

"""
Macro Data Scheduler: Worker independen untuk ingestion data makro & sentimen berkala.

Fungsi:
1. Menjaga data makro (VIX, DXY, FRED Yields, CFTC COT, Bond Yields, EIA) dan sentimen
   (Fear & Greed, Coinglass, Binance, MyFxBook, FXSSI) selalu mutakhir (default 30 menit).
2. Terpisah dari GraphCycleScheduler (siklus 6-8 jam) sehingga NewsWatcher,
   TriggerChecker, dan Telegram ChatAgent selalu membaca data makro segar.
3. Menyediakan method `refresh_macro_data()` yang aman dan terisolasi per data source.
"""

import asyncio
import logging
import weakref
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Dict, Optional

from monika.core.validation.market_calendar import is_forex_market_closed
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort
from monika.domain.ports.scheduler_market_store_port import SchedulerMarketStorePort

logger = logging.getLogger("TradingAgent.MacroDataScheduler")


def _market_store() -> SchedulerMarketStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_market_store", SchedulerMarketStorePort)


def _ingestion_port() -> SchedulerIngestionPort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_ingestion_port", SchedulerIngestionPort)


def get_session(*, read_only: bool = False) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerMarketStorePort."""
    if read_only:
        return _market_store().open_tx(read_only=True)
    return _market_store().open_deferred_tx()


class MacroDataScheduler:
    """
    Background worker mandiri untuk me-refresh 11 sumber data makro & sentimen.
    """

    _global_sync_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
    _default_lock: Optional[asyncio.Lock] = None
    FETCH_TIMEOUT_SECS: float = 120.0

    def _fmt_err(self, e: Exception) -> str:
        msg = str(e).strip()
        if msg:
            return msg
        if isinstance(e, TimeoutError):
            secs = getattr(self, "fetch_timeout_secs", self.FETCH_TIMEOUT_SECS)
            return f"TimeoutError (exceeded {secs:.0f}s)"
        return type(e).__name__

    @classmethod
    def _get_global_lock(cls) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if cls._default_lock is None:
                cls._default_lock = asyncio.Lock()
            return cls._default_lock
        if loop not in cls._global_sync_locks:
            cls._global_sync_locks[loop] = asyncio.Lock()
        return cls._global_sync_locks[loop]

    def __init__(self, settings: dict, recovery_event: Optional[asyncio.Event] = None):
        self.settings = settings
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        self.interval_minutes: float = float(sched_cfg.get("macro_data_refresh_minutes", 30))
        self.fetch_timeout_secs: float = float(
            sched_cfg.get("macro_data_fetch_timeout_seconds", self.FETCH_TIMEOUT_SECS)
        )
        self._running = False
        self._initial_macro_complete: Optional[asyncio.Event] = None
        self._weekend_vix_checked: bool = False
        self._stop_event = asyncio.Event()
        self._sync_lock = self._get_global_lock()
        self._last_refresh_time: Optional[datetime] = None
        self._last_results: Dict[str, Any] = {}
        self.recovery_event = recovery_event

    async def refresh_macro_data(self) -> Dict[str, Any]:
        """
        Menjalankan ingestion untuk 11 sumber data makro dan sentimen secara aman.
        """
        lock = self._get_global_lock()
        if lock.locked():
            logger.debug("MacroDataScheduler: Ingestion already in progress, skipping concurrent run.")
            return {"status": "in_progress", "reason": "already_running"}

        async with lock:
            results: Dict[str, Any] = {}
            ingestion = _ingestion_port()
            logger.info("MacroDataScheduler: Starting 30-minute macro/sentiment data ingestion...")

            # 1. Coinglass Funding
            try:
                async with asyncio.timeout(self.fetch_timeout_secs):
                    async with get_session() as session:
                        fetcher: Any = ingestion.create_macro_fetcher(
                            "coinglass_funding", session, settings=self.settings
                        )
                        fg = await fetcher.fetch()
                        results["btc_funding"] = fg
                        logger.info("MacroDataScheduler: Coinglass funding refreshed")
            except Exception as e:
                err_msg = self._fmt_err(e)
                logger.warning(f"MacroDataScheduler: Coinglass funding fetch failed: {err_msg}")
                results["btc_funding"] = {"error": err_msg}

            # 2. Binance Sentiment
            try:
                async with asyncio.timeout(self.fetch_timeout_secs):
                    async with get_session() as session:
                        fetcher = ingestion.create_macro_fetcher("binance_sentiment", session, settings=self.settings)
                        sentiment = await fetcher.fetch()
                        results["binance_sentiment"] = sentiment
                        logger.info("MacroDataScheduler: Binance retail sentiment refreshed")
            except Exception as e:
                err_msg = self._fmt_err(e)
                logger.warning(f"MacroDataScheduler: Binance sentiment fetch failed: {err_msg}")
                results["binance_sentiment"] = {"error": err_msg}

            # 10. Crypto Fear & Greed Index (24/7)
            try:
                async with asyncio.timeout(self.fetch_timeout_secs):
                    async with get_session() as session:
                        fetcher = ingestion.create_macro_fetcher("fear_greed", session, settings=self.settings)
                        fg = await fetcher.fetch()
                        results["fear_greed"] = {
                            "value": fg.get("current_value"),
                            "classification": fg.get("classification"),
                        }
                        logger.info(f"MacroDataScheduler: Fear & Greed refreshed ({fg.get('current_value')})")
            except Exception as e:
                err_msg = self._fmt_err(e)
                logger.warning(f"MacroDataScheduler: Fear & Greed fetch failed: {err_msg}")
                results["fear_greed"] = {"error": err_msg}

            if is_forex_market_closed(datetime.now(timezone.utc)):
                for tradfi_key in (
                    "myfxbook_sentiment",
                    "fxssi_sentiment",
                    "vix",
                    "fred",
                    "cftc",
                    "dxy",
                    "bond_yields",
                    "eia_oil",
                    "central_bank_watch",
                    "systemic_liquidity_and_stress",
                    "macro_docs_and_decomposition",
                    "cross_asset_macro",
                    "prediction_market",
                    "equity_earnings_calendar",
                ):
                    results[tradfi_key] = {"status": "skipped_market_closed"}
                # Allow ONE catch-up VIX fetch on weekend if DB VIX is missing or >48h stale (protects 24/7 crypto)
                if not getattr(self, "_weekend_vix_checked", False):
                    self._weekend_vix_checked = True
                    try:
                        from monika.core.container import resolve_port
                        from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort

                        cycle_store = resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)
                        async with get_session() as vix_chk_sess:
                            latest_vix: Any = await cycle_store.get_latest_vix(tx=vix_chk_sess)
                        vix_dt = getattr(latest_vix, "date", None) if latest_vix is not None else None
                        now_chk = datetime.now(timezone.utc)
                        if isinstance(vix_dt, datetime):
                            vix_utc = (
                                vix_dt.replace(tzinfo=timezone.utc)
                                if vix_dt.tzinfo is None
                                else vix_dt.astimezone(timezone.utc)
                            )
                            vix_is_stale = (now_chk - vix_utc).total_seconds() > 48 * 3600.0
                        else:
                            vix_is_stale = True
                        if vix_is_stale:
                            async with asyncio.timeout(self.fetch_timeout_secs):
                                async with get_session() as session:
                                    fetcher = ingestion.create_macro_fetcher("vix", session, settings=self.settings)
                                    n = await fetcher.fetch(period="1mo")
                                    results["vix"] = {"saved": n, "weekend_catchup": True}
                                    logger.info(f"MacroDataScheduler: Weekend VIX catch-up refreshed ({n} records)")
                    except Exception as wk_vix_err:
                        logger.debug(f"MacroDataScheduler: Weekend VIX catch-up skipped: {wk_vix_err}")
                logger.info(
                    "MacroDataScheduler: FX/TradFi market closed — hibernated TradFi scrapes (crypto kept active)."
                )
            else:
                # 3. MyFxBook Sentiment
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher(
                                "myfxbook_sentiment", session, settings=self.settings
                            )
                            sentiment = await fetcher.fetch()
                            results["myfxbook_sentiment"] = sentiment
                            if isinstance(sentiment, dict) and sentiment.get("ratios"):
                                logger.info("MacroDataScheduler: MyFxBook retail sentiment refreshed")
                            else:
                                note = (
                                    sentiment.get("status") or sentiment.get("error") or "empty"
                                    if isinstance(sentiment, dict)
                                    else "empty"
                                )
                                logger.info(f"MacroDataScheduler: MyFxBook retail sentiment unavailable ({note})")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: MyFxBook sentiment fetch failed: {err_msg}")
                    results["myfxbook_sentiment"] = {"error": err_msg}

                # 4. FXSSI Sentiment
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("fxssi_sentiment", session, settings=self.settings)
                            sentiment = await fetcher.fetch()
                            results["fxssi_sentiment"] = sentiment
                            if isinstance(sentiment, dict) and sentiment.get("ratios"):
                                logger.info("MacroDataScheduler: FXSSI retail sentiment refreshed")
                            else:
                                note = (
                                    sentiment.get("status") or sentiment.get("error") or "empty"
                                    if isinstance(sentiment, dict)
                                    else "empty"
                                )
                                logger.info(f"MacroDataScheduler: FXSSI retail sentiment unavailable ({note})")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: FXSSI sentiment fetch failed: {err_msg}")
                    results["fxssi_sentiment"] = {"error": err_msg}

                # 5. VIX (Multi-tier: Yahoo Direct, CBOE CDN, FRED, yfinance)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("vix", session, settings=self.settings)
                            n = await fetcher.fetch(period="1mo")
                            results["vix"] = {"saved": n}
                            logger.info(f"MacroDataScheduler: VIX refreshed ({n} records)")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: VIX refresh failed: {err_msg}")
                    results["vix"] = {"error": err_msg}

                # 6. FRED Treasury Yields
                try:
                    t_fred0 = asyncio.get_running_loop().time()
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("fred", session, settings=self.settings)
                            r = await fetcher.fetch_all()
                            results["fred"] = r
                            elapsed_s = asyncio.get_running_loop().time() - t_fred0
                            logger.info(f"MacroDataScheduler: FRED refreshed: {r} (in {elapsed_s:.2f}s)")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: FRED refresh failed: {err_msg}")
                    results["fred"] = {"error": err_msg}

                # 7. CFTC COT Report
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("cftc", session, settings=self.settings)
                            n = await fetcher.fetch_all()
                            results["cftc"] = {"saved": n}
                            logger.info(f"MacroDataScheduler: CFTC COT refreshed ({n} records)")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: CFTC refresh failed: {err_msg}")
                    results["cftc"] = {"error": err_msg}

                # 8. DXY (Yahoo Finance)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("dxy", session, settings=self.settings)
                            n = await fetcher.fetch(period="3mo")
                            results["dxy"] = {"saved": n}
                            logger.info(f"MacroDataScheduler: DXY refreshed ({n} records)")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: DXY refresh failed: {err_msg}")
                    results["dxy"] = {"error": err_msg}

                # 9. Bond Yields (Yahoo Finance)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("bond_yields", session, settings=self.settings)
                            r = await fetcher.fetch(period="15d", cache_ttl_sec=7200.0)
                            results["bond_yields"] = r
                            logger.info(f"MacroDataScheduler: Bond yields refreshed: {r}")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Bond yields refresh failed: {err_msg}")
                    results["bond_yields"] = {"error": err_msg}

                # 11. EIA Oil Inventory (Wed/Thu release window OR >7d post-downtime catch-up)
                try:
                    utc_weekday = datetime.now(timezone.utc).weekday()
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher("eia_oil", session, settings=self.settings)
                            should_fetch_eia = utc_weekday in (2, 3)
                            if not should_fetch_eia and hasattr(fetcher, "is_stale"):
                                should_fetch_eia = bool(await fetcher.is_stale(max_age_days=7.0))
                            if should_fetch_eia:
                                eia = await fetcher.fetch()
                                results["eia_oil"] = eia
                                logger.info("MacroDataScheduler: EIA Oil inventory refreshed")
                            else:
                                results["eia_oil"] = {"status": "skipped_outside_eia_window"}
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: EIA fetch failed: {err_msg}")
                    results["eia_oil"] = {"error": err_msg}

                # 12. Central Bank Watch Rate Expectations & Sovereign Curves (Fed, ECB, BoE, BoJ, RBA)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fetcher = ingestion.create_macro_fetcher(
                                "central_bank_watch", session, settings=self.settings
                            )
                            cbw = await fetcher.fetch_all()
                            results["central_bank_watch"] = {
                                "expectations_count": len(cbw.get("expectations", {})),
                                "yields_count": len(cbw.get("yields", {})),
                            }
                            logger.info(
                                f"MacroDataScheduler: Central Bank Watch refreshed ({len(cbw.get('expectations', {}))} banks, {len(cbw.get('yields', {}))} curves)"
                            )
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Central Bank Watch fetch failed: {err_msg}")
                    results["central_bank_watch"] = {"error": err_msg}

                # 13. Fed H.4.1 Net Liquidity, Treasury Auctions & Market Stress
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            fed_fetcher: Any = ingestion.create_macro_fetcher(
                                "fed_liquidity_h41", session, settings=self.settings
                            )
                            stress_fetcher: Any = ingestion.create_macro_fetcher(
                                "market_stress_auction", session, settings=self.settings
                            )
                            fed_res = await fed_fetcher.fetch_and_store_liquidity()
                            auc_res = await stress_fetcher.fetch_and_store_treasury_auction(tenor="10Y")
                            stress_res = await stress_fetcher.fetch_and_store_credit_and_money_market()

                        net_liq = fed_res.get("net_liquidity_billions")
                        auc_yield = auc_res.get("value")
                        results["systemic_liquidity_and_stress"] = {
                            "net_liquidity_b": net_liq,
                            "auction_yield": auc_yield,
                            "stress_metrics": len(stress_res),
                        }
                        net_liq_str = f"${net_liq:,.1f}B" if net_liq is not None else "unavailable"
                        auc_str = f"{auc_yield:.3f}%" if auc_yield is not None else "unavailable"
                        logger.info(
                            f"MacroDataScheduler: Fed Net Liquidity ({net_liq_str}) and Treasury Auction ({auc_str}) refreshed"
                        )
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Systemic liquidity refresh failed: {err_msg}")
                    results["systemic_liquidity_and_stress"] = {"error": err_msg}

                # 14. Central Bank Documents & Macro Decomposition Warmup
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            router: Any = ingestion.create_macro_fetcher(
                                "macro_trigger_router", session, settings=self.settings
                            )
                            await router.ensure_cb_document_available(bank="FED", doc_type="MINUTES")
                            await router.ensure_cb_document_available(bank="FED", doc_type="STATEMENT")
                            await router.ensure_cb_document_available(bank="ECB", doc_type="STATEMENT")
                            await router.ensure_cb_document_available(bank="BOJ", doc_type="STATEMENT")
                            await router.ensure_report_available(report_type="CPI")
                            await router.ensure_report_available(report_type="NFP")
                            await router.ensure_report_available(report_type="UMICH")
                            results["macro_docs_and_decomposition"] = {"status": "verified_and_warmed"}
                            logger.info(
                                "MacroDataScheduler: Central bank documents and macro decomposition cache warmed"
                            )
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Central bank docs warm failed: {err_msg}")
                    results["macro_docs_and_decomposition"] = {"error": err_msg}

                # 15. Cross-Asset Daily Macro Proxies (VIX3M, VVIX, TLT, SPY, HYG, SMH)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            ca_fetcher: Any = ingestion.create_macro_fetcher(
                                "cross_asset_macro", session, settings=self.settings
                            )
                            ca_res = await ca_fetcher.fetch_all(range_param="4mo")
                            results["cross_asset_macro"] = ca_res
                            logger.info(f"MacroDataScheduler: Cross-asset macro refreshed: {ca_res}")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Cross-asset macro fetch failed: {err_msg}")
                    results["cross_asset_macro"] = {"error": err_msg}

                # 15b. US Equity Earnings Blackout & Per-Ticker Yahoo RSS (12h cooldown)
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            eq_fetcher: Any = ingestion.create_macro_fetcher(
                                "equity_earnings_calendar", session, settings=self.settings
                            )
                            eq_res = await eq_fetcher.fetch_all()
                            results["equity_earnings_calendar"] = eq_res
                            logger.info(f"MacroDataScheduler: Equity earnings calendar refreshed: {eq_res}")
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Equity earnings fetch failed: {err_msg}")
                    results["equity_earnings_calendar"] = {"error": err_msg}

                # 16. Polymarket Decentralized Macro Prediction Odds
                try:
                    async with asyncio.timeout(self.fetch_timeout_secs):
                        async with get_session() as session:
                            pm_fetcher: Any = ingestion.create_macro_fetcher(
                                "prediction_market", session, settings=self.settings
                            )
                            pm_res = await pm_fetcher.ingest_and_persist()
                            results["prediction_market"] = {
                                "events_count": pm_res.get("events_count", 0),
                                "sentiment_bias": pm_res.get("sentiment_bias"),
                            }
                            logger.info(
                                f"MacroDataScheduler: Prediction market refreshed ({pm_res.get('events_count', 0)} events)"
                            )
                except Exception as e:
                    err_msg = self._fmt_err(e)
                    logger.warning(f"MacroDataScheduler: Prediction market fetch failed: {err_msg}")
                    results["prediction_market"] = {"error": err_msg}

            # 17. DefiLlama Global Stablecoin Liquidity Flows (6h TTL, 24/7 crypto liquidity)
            try:
                async with asyncio.timeout(self.fetch_timeout_secs):
                    async with get_session() as session:
                        sc_fetcher: Any = ingestion.create_macro_fetcher(
                            "stablecoin_liquidity", session, settings=self.settings
                        )
                        should_fetch_sc = True
                        if hasattr(sc_fetcher, "is_stale"):
                            should_fetch_sc = bool(await sc_fetcher.is_stale(max_age_hours=6.0))
                        if should_fetch_sc:
                            sc_res = await sc_fetcher.fetch()
                            results["stablecoin_liquidity"] = sc_res
                            logger.info(
                                f"MacroDataScheduler: Stablecoin liquidity refreshed: {sc_res.get('liquidity_regime', 'ok')}"
                            )
                        else:
                            results["stablecoin_liquidity"] = {"status": "cached_fresh_6h"}
            except Exception as e:
                err_msg = self._fmt_err(e)
                logger.warning(f"MacroDataScheduler: Stablecoin liquidity fetch failed: {err_msg}")
                results["stablecoin_liquidity"] = {"error": err_msg}

            # 18. Refresh precomputed macro cache (COT signals + economic surprise summary)
            try:
                from monika.application.analysis.prefetch.macro_preprocessor import MacroPreprocessor

                async with asyncio.timeout(self.fetch_timeout_secs):
                    async with get_session() as session:
                        await MacroPreprocessor(settings=self.settings).run_all_and_save(session)
                results["macro_precompute"] = {"status": "ok"}
                logger.info("MacroDataScheduler: Macro pre-computations refreshed.")
            except Exception as e:
                err_msg = self._fmt_err(e)
                logger.warning(f"MacroDataScheduler: Macro precompute refresh failed: {err_msg}")
                results["macro_precompute"] = {"error": err_msg}

            self._last_refresh_time = datetime.now(timezone.utc)
            self._last_results = results
            logger.info("MacroDataScheduler: Ingestion cycle completed for all sources.")
            return results

    async def start(self) -> None:
        """Loop eksekusi periodik MacroDataScheduler."""
        self._running = True
        interval_secs = max(60.0, self.interval_minutes * 60.0)
        logger.info(f"MacroDataScheduler: Started with interval={self.interval_minutes} minutes ({interval_secs}s).")

        # Initial refresh on startup (tunggu startup recovery jika ada, agar tidak bersaing CPU/network dengan bootstrap)
        if self.recovery_event:
            logger.info("MacroDataScheduler: Waiting for recovery event before initial ingestion...")
            try:
                await asyncio.wait_for(self.recovery_event.wait(), timeout=180.0)
                logger.info("MacroDataScheduler: Recovery complete, proceeding with initial ingestion.")
            except asyncio.TimeoutError:
                logger.warning("MacroDataScheduler: Recovery event timed out (180s), proceeding anyway.")
            except asyncio.CancelledError:
                return
        else:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=5)
                return
            except asyncio.TimeoutError:
                logger.debug("MacroDataScheduler initial 5s startup delay elapsed.")
            except asyncio.CancelledError:
                return

        try:
            await self.refresh_macro_data()
        except Exception as init_err:
            logger.warning(f"MacroDataScheduler: Initial ingestion error (non-fatal): {init_err}")
        finally:
            macro_evt = getattr(self, "_initial_macro_complete", None)
            if macro_evt is not None and hasattr(macro_evt, "set"):
                macro_evt.set()

        while self._running:
            try:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval_secs)
                    break
                except asyncio.TimeoutError:
                    logger.debug("MacroDataScheduler %ss sleep interval elapsed.", interval_secs)
                if not self._running:
                    break
                await self.refresh_macro_data()
            except asyncio.CancelledError:
                logger.info("MacroDataScheduler: Cancellation requested. Stopping...")
                self._running = False
                break
            except Exception as loop_err:
                logger.error(f"MacroDataScheduler: Unexpected error in run loop: {loop_err}", exc_info=True)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=30)
                    break
                except asyncio.TimeoutError:
                    logger.debug("MacroDataScheduler retry 30s sleep elapsed.")

    def stop(self) -> None:
        """Menghentikan worker."""
        self._running = False
        self._stop_event.set()
