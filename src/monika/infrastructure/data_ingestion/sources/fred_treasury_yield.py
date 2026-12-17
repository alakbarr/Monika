# ==============================================================================
# File: data_sources/fred_treasury_yield.py
# ==============================================================================

"""
Fetcher FRED Treasury Yield & Interest Rate (Async).

Mengambil data kurva yield US Treasury dan suku bunga acuan dari API
Federal Reserve Economic Data (FRED) oleh St. Louis Fed.

Dokumentasi API: https://fred.stlouisfed.org/docs/api/fred/
Memerlukan FRED_API_KEY di .env

Series yang digunakan (dari config/settings.yaml data_sources.fred.series):
  DGS2    — 2-Year Treasury Constant Maturity Rate
  DGS5    — 5-Year Treasury Constant Maturity Rate
  DGS10   — 10-Year Treasury Constant Maturity Rate
  DGS30   — 30-Year Treasury Constant Maturity Rate
  FEDFUNDS — Effective Federal Funds Rate
"""

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional

import aiohttp
from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.data_ingestion.sources._fred_client import (
    FRED_DEFAULT_BASE_DELAY_SECONDS,
    FRED_DEFAULT_MAX_CONCURRENT,
    FRED_DEFAULT_MAX_RETRIES,
    FRED_DEFAULT_MIN_INTERVAL_SECONDS,
    FRED_DEFAULT_TIMEOUT_SECONDS,
    FRED_OBSERVATIONS_URL,
    FREDClientCoordinator,
)
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry
from monika.infrastructure.database.models import (
    InterestRate,
    MacroLiquidityCreditMetric,
    TreasuryYield,
)

logger = logging.getLogger("TradingAgent.FRED")

FRED_BASE_URL = FRED_OBSERVATIONS_URL

# Pemetaan FRED series ID ke tipe/label tenor (hanya yield obligasi sejati)
TENOR_SERIES = {
    "DGS3MO",
    "DGS2",
    "DGS5",
    "DGS10",
    "DGS30",
    "DFII10",
    "T10YIE",
    "THREEFYTP10",
    "ACMTP10",
    "CUSR0000SACL1E",
}
INTEREST_RATE_SERIES = {"FEDFUNDS", "ECBDFR"}

# Pemetaan FRED macro aggregate & liquidity series ke MacroLiquidityCreditMetric
MACRO_METRIC_SERIES = {
    "WALCL": {"metric_type": "FED_WALCL", "country": "US", "unit": "USD_BILLIONS", "divisor": 1000.0},
    "RRPONTSYD": {"metric_type": "FED_ON_RRP", "country": "US", "unit": "USD_BILLIONS", "divisor": 1.0},
    "WTREGEN": {"metric_type": "FED_TGA", "country": "US", "unit": "USD_BILLIONS", "divisor": 1000.0},
    "M2SL": {"metric_type": "M2_MONEY_SUPPLY", "country": "US", "unit": "USD_BILLIONS"},
    "A191RL1Q225SBEA": {"metric_type": "US_REAL_GDP", "country": "US", "unit": "PERCENT_CHANGE"},
    "CLVMNACSCAB1GQEA19": {"metric_type": "EUROZONE_REAL_GDP", "country": "EU", "unit": "EUR_MILLIONS"},
    "ECBASSETSW": {"metric_type": "ECB_TOTAL_ASSETS", "country": "EU", "unit": "EUR_MILLIONS"},
    "GVZCLS": {"metric_type": "GOLD_IV", "country": "US", "unit": "INDEX"},
    "OVXCLS": {"metric_type": "OIL_IV", "country": "US", "unit": "INDEX"},
}

# Nama tenor yang mudah dibaca untuk yield obligasi
SERIES_TO_TENOR = {
    "DGS2": "2Y",
    "DGS5": "5Y",
    "DGS10": "10Y",
    "DGS30": "30Y",
    "DGS3MO": "3M",
    "THREEFYTP10": "10Y_TERM_PREMIUM",
    "ACMTP10": "10Y_TERM_PREMIUM",  # Backward-compatible alias (FRED official series is THREEFYTP10)
    "CUSR0000SACL1E": "SUPERCORE_CPI",
    "DFII10": "10Y_REAL",
    "T10YIE": "10Y_INFLATION",
}

# Label bank untuk suku bunga (BOE, BOJ, RBA live rates are primary via CentralBankWatch)
SERIES_TO_BANK = {
    "FEDFUNDS": "FED",
    "ECBDFR": "ECB",
}

# Series yang telah dihentikan oleh FRED/OECD (digantikan oleh CentralBankWatch)
DISCONTINUED_SERIES = {"BOERUKM", "IRSTCB01JPM156N"}


class FREDDataFetcher:
    """
    Mengambil data treasury yield dan suku bunga dari API FRED.

    Dijalankan harian. Melewati observasi yang sudah tersimpan (berdasarkan tanggal).
    Menangani nilai '.' dari FRED untuk observasi yang kosong.
    """

    def __init__(self, session: AsyncSession, config: dict, api_key: Optional[str] = None):
        """
        Args:
            session: Async SQLAlchemy session.
            config: data_sources.fred section from settings.yaml.
            api_key: FRED API key. Defaults to FRED_API_KEY env var.
        """
        self.session = session
        self.api_key = api_key if api_key is not None else os.getenv("FRED_API_KEY", "")
        self.api_url = config.get("api_url", FRED_BASE_URL)
        self.series_map: dict[str, str] = config.get("series", {})  # {label: series_id}
        self.max_retries: int = max(1, int(config.get("max_retries", FRED_DEFAULT_MAX_RETRIES)))
        self.base_delay: float = max(0.0, float(config.get("base_delay_seconds", FRED_DEFAULT_BASE_DELAY_SECONDS)))
        self.request_timeout: int = max(1, int(config.get("request_timeout_seconds", FRED_DEFAULT_TIMEOUT_SECONDS)))
        self.prefetch_timeout: float = max(1.0, float(config.get("prefetch_timeout_seconds", 60.0)))
        self.max_concurrent: int = max(1, int(config.get("max_concurrent", FRED_DEFAULT_MAX_CONCURRENT)))
        self.min_request_interval: float = max(
            0.0, float(config.get("min_request_interval_seconds", FRED_DEFAULT_MIN_INTERVAL_SECONDS))
        )
        self.timeout = aiohttp.ClientTimeout(total=self.request_timeout, connect=6, sock_connect=6)
        self._active_http_session: Optional[aiohttp.ClientSession] = None
        self._obs_cache: BoundedLRUCache[str, list[dict]] = BoundedLRUCache(maxsize=200, default_ttl_seconds=3600.0)
        self._run_attempted: dict[str, list[dict[str, Any]]] = {}
        self._run_failed_series: set[str] = set()
        self._prefetch_timed_out: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def fetch_all(self) -> dict[str, int]:
        """
        Mengambil semua series FRED yang dikonfigurasi.

        Returns:
            Dict dengan keys 'treasury' dan 'interest_rates', berisi jumlah baris baru yang disimpan.
        """
        if not self.api_key:
            logger.error("FRED_API_KEY is not set. Skipping FRED data fetch.")
            return {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}

        treasury_saved = 0
        rate_saved = 0
        macro_saved = 0
        self._run_attempted = {}
        self._run_failed_series = set()
        self._prefetch_timed_out = False

        from monika.infrastructure.network.http_client_factory import HttpClientFactory

        coordinator = FREDClientCoordinator.get_instance()
        coordinator.configure(
            max_concurrent=self.max_concurrent,
            min_interval_seconds=self.min_request_interval,
        )

        http_client = await HttpClientFactory.get_instance().get_public_session()
        self._active_http_session = http_client
        active_series = {lbl: s_id for lbl, s_id in self.series_map.items() if s_id not in DISCONTINUED_SERIES}
        try:

            async def _preload(s_id: str, lim: int) -> tuple[str, list[dict]]:
                return s_id, await self._call_fred(s_id, limit=lim)

            tasks = [
                _preload(
                    s_id,
                    1 if (s_id in INTEREST_RATE_SERIES or lbl.endswith("_rate")) else (12 if s_id == "WALCL" else 45),
                )
                for lbl, s_id in active_series.items()
            ]
            try:
                async with asyncio.timeout(self.prefetch_timeout):
                    results = await asyncio.gather(*tasks, return_exceptions=True)
            except TimeoutError, asyncio.TimeoutError:
                self._prefetch_timed_out = True
                logger.warning(
                    f"FRED prefetch timed out ({self.prefetch_timeout:.0f}s budget); "
                    "proceeding with completed series only."
                )
                results = []

            for res in results:
                if isinstance(res, tuple):
                    if res[1]:
                        self._obs_cache.put(res[0], res[1])
                else:
                    logger.warning(f"FRED concurrent prefetch note: {res}")

            for label, series_id in self.series_map.items():
                if series_id in DISCONTINUED_SERIES:
                    continue
                try:
                    if series_id in MACRO_METRIC_SERIES or label.startswith("macro_") or label.startswith("liquidity_"):
                        spec = MACRO_METRIC_SERIES.get(
                            series_id,
                            {"metric_type": label.upper(), "country": "US", "unit": "USD_BILLIONS"},
                        )
                        n = await self._fetch_macro_metric(series_id, spec)
                        macro_saved += n
                    elif (
                        series_id in TENOR_SERIES
                        or label.startswith("treasury_")
                        or label.startswith("real_yield_")
                        or label.startswith("inflation_expectation_")
                    ):
                        tenor = SERIES_TO_TENOR.get(series_id)
                        if not tenor:
                            tenor = label.split("_")[-1].upper()
                        n = await self._fetch_treasury_series(series_id, tenor)
                        treasury_saved += n
                    elif series_id in INTEREST_RATE_SERIES or label.endswith("_rate"):
                        bank = SERIES_TO_BANK.get(series_id)
                        if not bank:
                            bank = label.split("_")[0].upper()
                        n = await self._fetch_interest_rate(series_id, bank)
                        rate_saved += n
                    else:
                        logger.warning(f"Unknown FRED series: {series_id} ({label})")

                except Exception as e:
                    logger.error(f"FRED fetch failed for {series_id}: {e}")
                    try:
                        await self.session.rollback()
                    except Exception as rb_exc:
                        logger.debug("Session rollback failed during FRED series %s cleanup: %s", series_id, rb_exc)
        finally:
            failed_series = sorted(self._run_failed_series)
            self._active_http_session = None
            self._run_attempted = {}
            self._run_failed_series = set()
            self._prefetch_timed_out = False

        if failed_series:
            logger.warning(
                f"FRED partial/full degradation: {len(failed_series)}/{len(active_series)} series failed: {failed_series}"
            )

        logger.info(
            f"FRED fetch complete. Treasury: {treasury_saved} new, Interest rates: {rate_saved} new, Macro metrics: {macro_saved} new."
        )
        total_saved = treasury_saved + rate_saved + macro_saved
        all_failed = bool(active_series) and total_saved == 0 and len(failed_series) >= len(active_series)
        if not all_failed:
            try:
                from monika.infrastructure.data_ingestion.sources.circuit_breaker import record_feed_heartbeat

                record_feed_heartbeat(
                    "fred",
                    metadata={
                        "treasury_saved": treasury_saved,
                        "rate_saved": rate_saved,
                        "macro_saved": macro_saved,
                        "failed_series_count": len(failed_series),
                    },
                )
            except Exception as exc:
                logger.debug("FRED fetch telemetry recording skipped: %s", exc)
        return {"treasury": treasury_saved, "interest_rates": rate_saved, "macro_metrics": macro_saved}

    # ------------------------------------------------------------------
    # Internal — Treasury Yields
    # ------------------------------------------------------------------

    async def _fetch_treasury_series(self, series_id: str, tenor: str) -> int:
        """Mengambil data terbaru untuk satu series treasury. Mengembalikan jumlah baris yang disimpan."""
        observations = await self._call_fred(series_id, limit=45)
        parsed_entries: list[tuple[datetime, float]] = []
        for obs in observations:
            date = self._parse_date(obs.get("date", ""))
            if not date:
                continue
            value_str = obs.get("value", ".")
            if not value_str or value_str in (".", "ND", "nd"):
                continue  # FRED menggunakan '.' atau 'ND' untuk data yang kosong
            try:
                yield_pct = float(value_str)
            except ValueError, TypeError:
                logger.debug(f"Skipping non-numeric FRED treasury yield value: {value_str}")
                continue
            parsed_entries.append((date, yield_pct))

        saved = 0
        if parsed_entries:
            candidate_dates = [dt for dt, _ in parsed_entries]
            existing_res = await self.session.execute(
                select(TreasuryYield.date)
                .where(TreasuryYield.tenor == tenor)
                .where(TreasuryYield.date.in_(candidate_dates))
            )
            existing_days = {dt.date() for dt in existing_res.scalars().all() if dt is not None}

            with self.session.no_autoflush:
                for date, yield_pct in parsed_entries:
                    obs_day = date.date()
                    if obs_day in existing_days:
                        continue
                    existing_days.add(obs_day)
                    self.session.add(TreasuryYield(tenor=tenor, yield_percent=yield_pct, date=date))
                    saved += 1

        if saved:
            await self.session.commit()
            logger.info(f"Treasury {tenor}: saved {saved} new observations")
        else:
            await self.session.rollback()

        return saved

    # ------------------------------------------------------------------
    # Internal — Interest Rates
    # ------------------------------------------------------------------

    async def _fetch_interest_rate(self, series_id: str, bank: str) -> int:
        """Mengambil data suku bunga terbaru. Mengembalikan 1 jika baris baru disimpan."""
        observations = await self._call_fred(series_id, limit=1)
        if not observations:
            return 0

        obs = observations[0]
        value_str = obs.get("value", ".")
        if not value_str or value_str in (".", "ND", "nd"):
            return 0

        effective_date = self._parse_date(obs.get("date", ""))
        if not effective_date:
            return 0
        try:
            rate_pct = float(value_str)
        except ValueError, TypeError:
            logger.debug(f"Skipping non-numeric FRED interest rate value: {value_str}")
            return 0

        # Lewati jika sudah tersimpan untuk tanggal ini
        exists = await self.session.execute(
            select(InterestRate.id)
            .where(InterestRate.bank == bank)
            .where(InterestRate.effective_date == effective_date)
            .limit(1)
        )
        if exists.scalar_one_or_none() is not None:
            logger.debug(f"Interest rate {bank} already up-to-date ({effective_date.date()})")
            await self.session.rollback()
            return 0

        record = InterestRate(
            bank=bank,
            rate_percent=rate_pct,
            effective_date=effective_date,
            next_meeting_date=None,  # tidak tersedia langsung dari FRED
        )
        self.session.add(record)
        await self.session.commit()
        logger.info(f"Interest rate saved: {bank} = {rate_pct}% ({effective_date.date()})")
        return 1

    # ------------------------------------------------------------------
    # Internal — Macro Liquidity & Aggregate Metrics
    # ------------------------------------------------------------------

    async def _fetch_macro_metric(self, series_id: str, spec: dict) -> int:
        """Mengambil data makro/likuiditas dan menyimpannya ke MacroLiquidityCreditMetric."""
        obs_limit = 12 if series_id == "WALCL" else 45
        observations = await self._call_fred(series_id, limit=obs_limit)
        metric_type = spec["metric_type"]
        country = spec.get("country", "US")
        unit = spec.get("unit", "USD_BILLIONS")
        divisor = max(float(spec.get("divisor", 1.0) or 1.0), 1e-12)

        parsed_entries: list[tuple[datetime, float]] = []
        for obs in observations:
            date_val = self._parse_date(obs.get("date", ""))
            if not date_val:
                continue
            value_str = obs.get("value", ".")
            if not value_str or value_str in (".", "ND", "nd"):
                continue
            try:
                val = float(value_str) / divisor
            except ValueError, TypeError:
                logger.debug(f"Skipping non-numeric FRED macro value for {metric_type}: {value_str}")
                continue
            parsed_entries.append((datetime(date_val.year, date_val.month, date_val.day, tzinfo=timezone.utc), val))

        saved = 0
        if parsed_entries:
            candidate_dates = [dt for dt, _ in parsed_entries]
            existing_res = await self.session.execute(
                select(MacroLiquidityCreditMetric.record_date).where(
                    MacroLiquidityCreditMetric.metric_type == metric_type,
                    MacroLiquidityCreditMetric.country == country,
                    MacroLiquidityCreditMetric.record_date.in_(candidate_dates),
                )
            )
            existing_days = {dt.date() for dt in existing_res.scalars().all() if dt is not None}

            with self.session.no_autoflush:
                for record_dt, val in parsed_entries:
                    obs_day = record_dt.date()
                    if obs_day in existing_days:
                        continue
                    existing_days.add(obs_day)
                    self.session.add(
                        MacroLiquidityCreditMetric(
                            metric_type=metric_type,
                            country=country,
                            record_date=record_dt,
                            value=val,
                            unit=unit,
                        )
                    )
                    saved += 1

        if saved:
            await self.session.commit()
            logger.info(f"Macro metric {metric_type} ({country}): saved {saved} new observations")
        else:
            await self.session.rollback()

        return saved

    # ------------------------------------------------------------------
    # HTTP helper
    # ------------------------------------------------------------------

    async def _call_fred(
        self,
        series_id: str,
        limit: int = 10,
    ) -> list[dict]:
        """Memanggil endpoint observasi FRED. Mengembalikan daftar dictionary observasi."""
        if series_id in self._run_attempted:
            return self._run_attempted[series_id]

        cached_obs = self._obs_cache.get(series_id)
        if cached_obs is not None:
            self._run_attempted[series_id] = cached_obs
            return cached_obs

        if self._prefetch_timed_out:
            self._run_failed_series.add(series_id)
            self._run_attempted[series_id] = []
            return []

        observations = await FREDClientCoordinator.get_instance().fetch_observations(
            series_id,
            self.api_key,
            limit=limit,
            api_url=self.api_url,
            session=self._active_http_session,
            fetch_fn=fetch_with_retry,
            max_retries=self.max_retries,
            base_delay=self.base_delay,
            timeout=self.request_timeout,
        )
        if observations is None:
            logger.error(f"FRED API fetch failed for {series_id}")
            self._run_failed_series.add(series_id)
            self._run_attempted[series_id] = []
            return []

        if observations:
            self._obs_cache.put(series_id, observations)
            self._run_failed_series.discard(series_id)
        self._run_attempted[series_id] = observations
        return observations

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_date(date_str: str) -> Optional[datetime]:
        """Mengubah format 'YYYY-MM-DD' ke timezone-aware UTC datetime."""
        if not date_str:
            return None
        try:
            return datetime.strptime(date_str.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            logger.warning(f"Cannot parse FRED date: {date_str}")
            return None


# ---------------------------------------------------------------------------
# Quick standalone test
# ---------------------------------------------------------------------------


async def _test():
    import os

    from monika.core.paths import load_monika_dotenv
    from monika.infrastructure.database.db import get_session, init_db

    load_monika_dotenv()
    await init_db()

    from monika.core.config.settings import load_settings

    settings = load_settings()
    fred_config = settings["data_sources"]["fred"]

    async with get_session() as session:
        fetcher = FREDDataFetcher(session, fred_config)
        result = await fetcher.fetch_all()
        logger.info("Saved: %s", result)

        # Verify treasury
        rows = await session.execute(select(TreasuryYield).limit(5))
        for r in rows.scalars().all():
            logger.info("  Treasury %s: %s%% (%s)", r.tenor, r.yield_percent, r.date.date())

        # Verify interest rates
        rows2 = await session.execute(select(InterestRate).limit(5))
        for r in rows2.scalars().all():
            logger.info("  Rate %s: %s%% (%s)", r.bank, r.rate_percent, r.effective_date.date())


if __name__ == "__main__":
    import sys

    if sys.platform == "win32":
        asyncio.run(_test(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(_test())
