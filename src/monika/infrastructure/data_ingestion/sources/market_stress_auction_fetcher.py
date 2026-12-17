# ==============================================================================
# File: data_sources/market_stress_auction_fetcher.py
# ==============================================================================

"""
Market Stress, Treasury Auctions & Foreign Capital Flows Ingestion Engine (Async).
Ingests US Treasury auction tails, Bid-to-Cover, foreign indirect bidding demand,
ICE BofA US High Yield Option-Adjusted Spread (HY OAS), and SOFR.
Persists records to `macro_liquidity_credit_metrics` table.
"""

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.infrastructure.data_ingestion.sources._fred_client import FREDClientCoordinator
from monika.infrastructure.llm.rate_limiting.http_retry import _DEFAULT_SSL_CONTEXT
from monika.infrastructure.database.models import MacroLiquidityCreditMetric
from monika.infrastructure.database.safe_ops import safe_commit, safe_upsert
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.MarketStressAuctionFetcher")

TREASURY_DIRECT_API = "https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json"

TENOR_TERM_MAP = {
    "2Y": "2-Year",
    "3Y": "3-Year",
    "5Y": "5-Year",
    "7Y": "7-Year",
    "10Y": "10-Year",
    "20Y": "20-Year",
    "30Y": "30-Year",
}


def _normalize_utc_day(dt: datetime) -> datetime:
    """Normalize datetime to midnight UTC so daily credit/funding series upsert idempotently."""
    aware = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_fred_obs_date(raw_date: Any) -> Optional[datetime]:
    """Parse FRED YYYY-MM-DD observation date string into midnight UTC datetime."""
    text_val = str(raw_date or "").strip()
    if not text_val:
        return None
    try:
        return datetime.strptime(text_val, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_fred_series(obs: Any, *, scale: float, digits: int) -> list[tuple[Optional[datetime], float]]:
    """Parse FRED observations list into (obs_date_utc_or_None, scaled_float) newest-first."""
    parsed: list[tuple[Optional[datetime], float]] = []
    if not isinstance(obs, list):
        return parsed
    for row in obs:
        if not isinstance(row, dict):
            continue
        raw_v = row.get("value")
        if not raw_v:
            continue
        try:
            val = round(float(raw_v) * scale, digits)
        except (ValueError, TypeError) as exc:
            logger.debug("Skipping invalid market stress metric %r: %s", raw_v, exc)
            continue
        parsed.append((_parse_fred_obs_date(row.get("date")), val))
    return parsed


class MarketStressAuctionFetcher:
    """Fetcher for debt auctions, credit risk spreads, and money market funding stress."""

    def __init__(self, session: AsyncSession, api_key: Optional[str] = None):
        self.session = session
        self.api_key = api_key

    async def fetch_and_store_treasury_auction(
        self,
        tenor: str = "10Y",
        record_date: Optional[datetime] = None,
        high_yield: Optional[float] = None,
        when_issued_yield: Optional[float] = None,
        bid_to_cover: Optional[float] = None,
        indirect_bidder_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Fetches live Treasury auction results from TreasuryDirect API or stores provided results,
        including auction tail, bid-to-cover, and foreign indirect bidder demand.
        Fails closed if auction yield is unavailable — never fabricates fallback yields.
        """
        tenor_clean = tenor.strip().upper()
        target_term = TENOR_TERM_MAP.get(tenor_clean, f"{tenor_clean}-Year")
        dt_record = record_date

        h_yield = high_yield
        wi_yield = when_issued_yield
        b_cover = bid_to_cover
        ind_pct = indirect_bidder_pct

        # Live TreasuryDirect Ingestion if values are not provided
        if h_yield is None or b_cover is None or ind_pct is None:
            try:
                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
                http_client = await HttpClientFactory.get_instance().get_public_session()
                async with http_client.get(
                    TREASURY_DIRECT_API,
                    headers=headers,
                    ssl=_DEFAULT_SSL_CONTEXT,
                    timeout=aiohttp.ClientTimeout(total=12),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        if isinstance(data, list):
                            # Filter notes/bonds matching tenor
                            candidates = [
                                d
                                for d in data
                                if d.get("securityType") in ("Note", "Bond", "TIPS")
                                and d.get("securityTerm") == target_term
                            ]
                            if candidates:
                                top = candidates[0]
                                if h_yield is None and top.get("highYield"):
                                    try:
                                        h_yield = float(top["highYield"])
                                    except (ValueError, TypeError) as exc:
                                        logger.debug(
                                            "Invalid Treasury auction highYield %r: %s", top.get("highYield"), exc
                                        )
                                if b_cover is None and top.get("bidToCoverRatio"):
                                    try:
                                        b_cover = float(top["bidToCoverRatio"])
                                    except (ValueError, TypeError) as exc:
                                        logger.debug(
                                            "Invalid Treasury auction bidToCoverRatio %r: %s",
                                            top.get("bidToCoverRatio"),
                                            exc,
                                        )
                                if ind_pct is None:
                                    total_acc = float(top.get("totalAccepted") or 0)
                                    ind_acc = float(top.get("indirectBidderAccepted") or 0)
                                    if total_acc > 0 and ind_acc > 0:
                                        ind_pct = round((ind_acc / total_acc) * 100.0, 1)
                                if dt_record is None and top.get("issueDate"):
                                    try:
                                        dt_record = datetime.fromisoformat(top["issueDate"]).replace(
                                            tzinfo=timezone.utc
                                        )
                                    except Exception as exc:
                                        logger.debug(
                                            "Invalid Treasury auction issueDate %r: %s", top.get("issueDate"), exc
                                        )
                                ind_display = f"{ind_pct}%" if ind_pct is not None else "N/A"
                                logger.info(
                                    f"Live TreasuryDirect fetched for {tenor_clean} ({target_term}): Yield={h_yield}%, BTC={b_cover}, Indirect={ind_display}"
                                )
            except Exception as e:
                err_msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                logger.warning(f"TreasuryDirect live fetch failed: {err_msg}")

        if h_yield is None:
            logger.warning(f"Treasury auction data unavailable for {tenor_clean}. Failing closed.")
            return {
                "status": "unavailable",
                "metric_type": f"TREASURY_AUCTION_{tenor_clean}",
                "message": f"Auction yield unavailable for {tenor_clean}",
            }

        tail_bps = round((h_yield - wi_yield) * 100.0, 2) if wi_yield is not None else None
        dt_record = dt_record or clock.now()

        regime = "NORMAL"
        if tail_bps is not None and ind_pct is not None:
            if tail_bps <= 0.0 and ind_pct >= 65.0:
                regime = "STRONG_DEMAND"
            elif tail_bps > 1.0:
                regime = "WEAK_TAIL"

        meta = {
            "tenor": tenor_clean,
            "when_issued_yield": wi_yield,
            "tail_bps": tail_bps,
            "bid_to_cover": b_cover,
            "indirect_bidder_pct": ind_pct,
            "dealer_pct": round(max(0.0, 100.0 - ind_pct - 15.0), 1) if ind_pct is not None else None,
            "source": "TreasuryDirect_Live",
        }

        metric_key = f"TREASURY_AUCTION_{tenor_clean}"

        stmt_prev = (
            select(MacroLiquidityCreditMetric)
            .where(
                MacroLiquidityCreditMetric.metric_type == metric_key,
                MacroLiquidityCreditMetric.country == "US",
            )
            .order_by(MacroLiquidityCreditMetric.record_date.desc())
            .limit(1)
        )
        prev_record = (await self.session.execute(stmt_prev)).scalars().first()
        prev_val = prev_record.value if prev_record else None
        chg_val = round(h_yield - prev_val, 3) if prev_val is not None else None

        rec = {
            "metric_type": metric_key,
            "country": "US",
            "record_date": dt_record,
            "value": h_yield,
            "previous_value": prev_val,
            "change_value": chg_val,
            "unit": "PERCENT",
            "regime": regime,
            "metadata_json": json.dumps(meta),
            "fetched_at": clock.now(),
        }

        await safe_upsert(
            session=self.session,
            model=MacroLiquidityCreditMetric,
            values=rec,
            index_elements=["metric_type", "country", "record_date"],
            update_cols=["value", "previous_value", "change_value", "regime", "metadata_json", "fetched_at"],
        )
        await safe_commit(self.session)

        tail_str = f"{tail_bps:+.1f} bps" if tail_bps is not None else "N/A"
        ind_str = f"{ind_pct:.1f}%" if ind_pct is not None else "N/A"
        logger.info(f"Ingested {metric_key} Auction: High Yield {h_yield:.3f}%, Tail {tail_str}, Indirects {ind_str}")
        return rec

    async def fetch_and_store_credit_and_money_market(
        self,
        record_date: Optional[datetime] = None,
        hy_oas_override: Optional[float] = None,
        sofr_override: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """
        Stores ICE BofA High Yield OAS credit spreads and SOFR overnight rate.
        Fetches live daily history from FRED API if available. Fails closed if data is unavailable.
        """
        fallback_day = _normalize_utc_day(record_date or clock.now())
        api_key = self.api_key or os.getenv("FRED_API_KEY", "")

        hy_oas = hy_oas_override
        sofr = sofr_override
        hy_series: list[tuple[Optional[datetime], float]] = []
        sofr_series: list[tuple[Optional[datetime], float]] = []

        # Live FRED Ingestion for Credit Risk & Overnight Funding (30d daily history)
        if (hy_oas is None or sofr is None) and api_key:
            try:
                http_client = await HttpClientFactory.get_instance().get_public_session()
                coordinator = FREDClientCoordinator.get_instance()
                if hy_oas is None:
                    obs_hy = await coordinator.fetch_observations(
                        "BAMLH0A0HYM2",
                        api_key,
                        limit=30,
                        session=http_client,
                    )
                    if obs_hy is not None:
                        hy_series = _parse_fred_series(obs_hy, scale=100.0, digits=1)
                        if hy_series:
                            hy_oas = hy_series[0][1]
                            logger.info(f"Live FRED HY OAS fetched: {hy_oas} bps ({len(hy_series)} obs)")

                if sofr is None:
                    obs_sofr = await coordinator.fetch_observations(
                        "SOFR",
                        api_key,
                        limit=30,
                        session=http_client,
                    )
                    if obs_sofr is not None:
                        sofr_series = _parse_fred_series(obs_sofr, scale=1.0, digits=2)
                        if sofr_series:
                            sofr = sofr_series[0][1]
                            logger.info(f"Live FRED SOFR fetched: {sofr}% ({len(sofr_series)} obs)")
            except Exception as e:
                logger.warning(f"FRED live credit fetch failed: {e}")

        # Backfill older dated daily observations (oldest -> newest) before persisting latest point
        for m_type, series_pts, unit, digits, is_hy in (
            ("ICE_BOFA_HY_OAS", hy_series[1:], "BPS", 1, True),
            ("SOFR_RATE", sofr_series[1:], "PERCENT", 2, False),
        ):
            dated_pts = sorted(((d, v) for d, v in series_pts if d is not None), key=lambda p: p[0])
            prev_v: Optional[float] = None
            for obs_dt, obs_val in dated_pts:
                chg_v = round(obs_val - prev_v, digits) if prev_v is not None else None
                reg = (
                    ("STRESS" if obs_val > 450.0 else ("ELEVATED" if obs_val > 380.0 else "BENIGN"))
                    if is_hy
                    else "BENIGN"
                )
                meta = (
                    {"threshold_stress": 450.0, "source": "FRED_Backfill"}
                    if is_hy
                    else {"desc": "Secured Overnight Financing Rate", "source": "FRED_Backfill"}
                )
                await safe_upsert(
                    session=self.session,
                    model=MacroLiquidityCreditMetric,
                    values={
                        "metric_type": m_type,
                        "country": "US",
                        "record_date": obs_dt,
                        "value": obs_val,
                        "previous_value": prev_v,
                        "change_value": chg_v,
                        "unit": unit,
                        "regime": reg,
                        "metadata_json": json.dumps(meta),
                        "fetched_at": clock.now(),
                    },
                    index_elements=["metric_type", "country", "record_date"],
                    update_cols=["value", "previous_value", "change_value", "regime", "metadata_json", "fetched_at"],
                )
                prev_v = obs_val

        items: list[tuple[str, datetime, float, Optional[float], Optional[float], str, str, dict[str, Any]]] = []
        if hy_oas is not None:
            hy_dt = (
                hy_series[0][0] if (record_date is None and hy_series and hy_series[0][0] is not None) else fallback_day
            )
            stmt_prev_hy = (
                select(MacroLiquidityCreditMetric)
                .where(
                    MacroLiquidityCreditMetric.metric_type == "ICE_BOFA_HY_OAS",
                    MacroLiquidityCreditMetric.country == "US",
                    MacroLiquidityCreditMetric.record_date < hy_dt,
                )
                .order_by(MacroLiquidityCreditMetric.record_date.desc())
                .limit(1)
            )
            prev_hy_rec = (await self.session.execute(stmt_prev_hy)).scalars().first()
            prev_hy_val = prev_hy_rec.value if prev_hy_rec else None
            chg_hy = round(hy_oas - prev_hy_val, 1) if prev_hy_val is not None else None
            credit_regime = "STRESS" if hy_oas > 450.0 else ("ELEVATED" if hy_oas > 380.0 else "BENIGN")
            items.append(
                (
                    "ICE_BOFA_HY_OAS",
                    hy_dt,
                    hy_oas,
                    prev_hy_val,
                    chg_hy,
                    "BPS",
                    credit_regime,
                    {"threshold_stress": 450.0, "source": "FRED_Live"},
                )
            )

        if sofr is not None:
            sofr_dt = (
                sofr_series[0][0]
                if (record_date is None and sofr_series and sofr_series[0][0] is not None)
                else fallback_day
            )
            stmt_prev_sofr = (
                select(MacroLiquidityCreditMetric)
                .where(
                    MacroLiquidityCreditMetric.metric_type == "SOFR_RATE",
                    MacroLiquidityCreditMetric.country == "US",
                    MacroLiquidityCreditMetric.record_date < sofr_dt,
                )
                .order_by(MacroLiquidityCreditMetric.record_date.desc())
                .limit(1)
            )
            prev_sofr_rec = (await self.session.execute(stmt_prev_sofr)).scalars().first()
            prev_sofr_val = prev_sofr_rec.value if prev_sofr_rec else None
            chg_sofr = round(sofr - prev_sofr_val, 2) if prev_sofr_val is not None else None
            items.append(
                (
                    "SOFR_RATE",
                    sofr_dt,
                    sofr,
                    prev_sofr_val,
                    chg_sofr,
                    "PERCENT",
                    "BENIGN",
                    {"desc": "Secured Overnight Financing Rate", "source": "FRED_Live"},
                )
            )

        if not items:
            logger.info("No credit and money market metrics available. Failing closed.")
            return []

        inserted = []
        for m_type, dt_obs, val, prev, chg, unit, reg, meta in items:
            rec = {
                "metric_type": m_type,
                "country": "US",
                "record_date": dt_obs,
                "value": val,
                "previous_value": prev,
                "change_value": chg,
                "unit": unit,
                "regime": reg,
                "metadata_json": json.dumps(meta),
                "fetched_at": clock.now(),
            }
            await safe_upsert(
                session=self.session,
                model=MacroLiquidityCreditMetric,
                values=rec,
                index_elements=["metric_type", "country", "record_date"],
                update_cols=["value", "previous_value", "change_value", "regime", "metadata_json", "fetched_at"],
            )
            inserted.append(rec)

        await safe_commit(self.session)
        logger.info(f"Ingested {len(inserted)} Market Credit & Funding Metrics")
        return inserted
