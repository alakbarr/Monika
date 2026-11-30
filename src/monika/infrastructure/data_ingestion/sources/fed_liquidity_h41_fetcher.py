# ==============================================================================
# File: data_sources/fed_liquidity_h41_fetcher.py
# ==============================================================================

"""
Fed H.4.1 Balance Sheet & Real-Time Systemic Liquidity Engine (Async).
Ingests weekly Federal Reserve Factors Affecting Reserve Balances (H.4.1 release).
Calculates Fed Net Liquidity = WALCL - TGA - ON_RRP.
Persists records to `macro_liquidity_credit_metrics` table.
"""

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any, Dict, Optional

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.infrastructure.llm.rate_limiting.http_retry import _DEFAULT_SSL_CONTEXT
from monika.infrastructure.database.models import MacroLiquidityCreditMetric
from monika.infrastructure.database.safe_ops import safe_commit, safe_upsert

logger = logging.getLogger("TradingAgent.FedLiquidityH41Fetcher")

FRED_SERIES_WALCL = "WALCL"  # Total Assets of the Federal Reserve (in Millions)
FRED_SERIES_TGA = "WTREGEN"  # Treasury General Account at the Fed (in Millions)
FRED_SERIES_RRP = "RRPONTSYD"  # Overnight Reverse Repurchase Agreements (in Billions)


def _normalize_utc_day(dt: datetime) -> datetime:
    """Normalize datetime to midnight UTC so weekly/daily metrics upsert idempotently per release date."""
    aware = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return aware.replace(hour=0, minute=0, second=0, microsecond=0)


def _parse_fred_date_utc(raw_date: Any) -> Optional[datetime]:
    """Parse FRED YYYY-MM-DD observation date string into midnight UTC datetime."""
    text_val = str(raw_date or "").strip()
    if not text_val:
        return None
    try:
        return datetime.strptime(text_val, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


class FedLiquidityH41Fetcher:
    """Fetcher for Federal Reserve balance sheet metrics and Net Systemic Liquidity."""

    def __init__(self, session: AsyncSession, api_key: Optional[str] = None):
        self.session = session
        self.api_key = api_key

    async def fetch_and_store_liquidity(
        self,
        record_date: Optional[datetime] = None,
        walcl_override_b: Optional[float] = None,
        tga_override_b: Optional[float] = None,
        rrp_override_b: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Calculates Net Liquidity and persists individual components + Net Liquidity.
        Values are stored in USD Billions.
        Fetches live from official FRED API when overrides are not specified.
        """
        api_key = self.api_key or os.getenv("FRED_API_KEY", "")

        walcl = walcl_override_b
        tga = tga_override_b
        rrp = rrp_override_b
        fetched_series: dict[str, list[tuple[str, float]]] = {}

        # Live FRED Ingestion for H.4.1 Components
        if (walcl is None or tga is None or rrp is None) and api_key:
            try:
                from monika.infrastructure.network.http_client_factory import HttpClientFactory

                headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
                http_client = await HttpClientFactory.get_instance().get_public_session()
                series_map = {
                    "WALCL": FRED_SERIES_WALCL,
                    "TGA": FRED_SERIES_TGA,
                    "RRP": FRED_SERIES_RRP,
                }
                fetched_vals: dict[str, float] = {}
                fetched_series: dict[str, list[tuple[str, float]]] = {}
                for key, s_id in series_map.items():
                    url = f"https://api.stlouisfed.org/fred/series/observations?series_id={s_id}&api_key={api_key}&file_type=json&sort_order=desc&limit=12"
                    async with http_client.get(
                        url, headers=headers, ssl=_DEFAULT_SSL_CONTEXT, timeout=aiohttp.ClientTimeout(total=10)
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            obs = data.get("observations", [])
                            parsed_pts: list[tuple[str, float]] = []
                            for row in obs:
                                raw_v = row.get("value")
                                raw_d = str(row.get("date") or "").strip()
                                if raw_v:
                                    try:
                                        parsed_pts.append((raw_d, float(raw_v)))
                                    except ValueError, TypeError:
                                        logging.getLogger("monika.suppressed").debug("suppressed")
                            if parsed_pts:
                                fetched_vals[key] = parsed_pts[0][1]
                                fetched_series[key] = parsed_pts

                if walcl is None and "WALCL" in fetched_vals:
                    walcl = round(fetched_vals["WALCL"] / 1000.0, 2)  # Millions to Billions
                if tga is None and "TGA" in fetched_vals:
                    tga = round(fetched_vals["TGA"] / 1000.0, 2)  # Millions to Billions
                if rrp is None and "RRP" in fetched_vals:
                    rrp = round(fetched_vals["RRP"], 2)  # already Billions
                logger.info(f"Live FRED H.4.1 Balance Sheet fetched: WALCL=${walcl}B, TGA=${tga}B, RRP=${rrp}B")
            except Exception as e:
                logger.warning(f"FRED H.4.1 live fetch failed: {e}")

        if walcl is None or tga is None or rrp is None:
            logger.warning(
                f"Fed H.4.1 balance sheet components incomplete (WALCL={walcl}, TGA={tga}, RRP={rrp}). Failing closed."
            )
            return {
                "status": "unavailable",
                "message": "Incomplete Federal Reserve H.4.1 balance sheet data",
            }

        net_liquidity = round(walcl - tga - rrp, 2)

        # Resolve canonical UTC-midnight observation date (FRED release date when live, else normalized caller/now date)
        obs_dates = [
            parsed
            for pts in fetched_series.values()
            if pts
            for parsed in (_parse_fred_date_utc(pts[0][0]),)
            if parsed is not None
        ]
        dt_record = (
            _normalize_utc_day(record_date)
            if record_date is not None
            else (max(obs_dates) if obs_dates else _normalize_utc_day(clock.now()))
        )

        # Backfill up to 12 weekly historical FED_NET_LIQUIDITY points FIRST so prior-week deltas are grounded
        walcl_pts = fetched_series.get("WALCL", [])
        tga_pts = fetched_series.get("TGA", [])
        rrp_pts = fetched_series.get("RRP", [])
        if len(walcl_pts) > 1 and tga_pts and rrp_pts:
            hist_entries: list[tuple[datetime, float]] = []
            for d_str, w_val in walcl_pts[1:]:
                hist_dt = _parse_fred_date_utc(d_str)
                if hist_dt is None or hist_dt >= dt_record:
                    continue
                tga_match = next((v for td, v in tga_pts if td <= d_str), tga_pts[-1][1])
                rrp_match = next((v for rd, v in rrp_pts if rd <= d_str), rrp_pts[-1][1])
                hist_entries.append((hist_dt, round((w_val / 1000.0) - (tga_match / 1000.0) - rrp_match, 2)))
            hist_entries.sort(key=lambda item: item[0])
            prev_hist: Optional[float] = None
            for hist_dt, hist_net in hist_entries:
                h_diff = round(hist_net - prev_hist, 2) if prev_hist is not None else None
                h_reg = "BACKFILL" if h_diff is None else ("EXPANSIONARY" if h_diff >= 0 else "CONTRACTIONARY")
                await safe_upsert(
                    session=self.session,
                    model=MacroLiquidityCreditMetric,
                    values={
                        "metric_type": "FED_NET_LIQUIDITY",
                        "country": "US",
                        "record_date": hist_dt,
                        "value": hist_net,
                        "previous_value": prev_hist,
                        "change_value": h_diff,
                        "unit": "USD_BILLIONS",
                        "regime": h_reg,
                        "metadata_json": json.dumps({"formula": "WALCL - TGA - RRP", "source": "FRED_H41_Backfill"}),
                        "fetched_at": clock.now(),
                    },
                    index_elements=["metric_type", "country", "record_date"],
                    update_cols=["value", "previous_value", "change_value", "regime", "fetched_at"],
                )
                prev_hist = hist_net

        # Query strictly earlier prior record for FED_NET_LIQUIDITY so same-day re-runs never zero out delta
        stmt_prev_net = (
            select(MacroLiquidityCreditMetric)
            .where(
                MacroLiquidityCreditMetric.metric_type == "FED_NET_LIQUIDITY",
                MacroLiquidityCreditMetric.country == "US",
                MacroLiquidityCreditMetric.record_date < dt_record,
            )
            .order_by(MacroLiquidityCreditMetric.record_date.desc())
            .limit(1)
        )
        prev_net_rec = (await self.session.execute(stmt_prev_net)).scalars().first()
        prev_net = prev_net_rec.value if prev_net_rec else None
        diff_net = round(net_liquidity - prev_net, 2) if prev_net is not None else None
        regime = "EXPANSIONARY" if (diff_net is not None and diff_net >= 0) else "CONTRACTIONARY"

        # Query prior records for individual components
        components_to_process = [
            (
                "FED_WALCL",
                walcl,
                {"desc": "Fed Total Assets", "source": "FRED_Live"},
            ),
            (
                "FED_TGA",
                tga,
                {"desc": "Treasury General Account", "source": "FRED_Live"},
            ),
            (
                "FED_ON_RRP",
                rrp,
                {"desc": "Reverse Repo Facility", "source": "FRED_Live"},
            ),
        ]

        metrics = [
            (
                "FED_NET_LIQUIDITY",
                net_liquidity,
                prev_net,
                diff_net,
                regime,
                {"formula": "WALCL - TGA - RRP", "source": "FRED_H41_Live"},
            ),
        ]

        for comp_key, comp_val, meta_dict in components_to_process:
            stmt_comp_prev = (
                select(MacroLiquidityCreditMetric)
                .where(
                    MacroLiquidityCreditMetric.metric_type == comp_key,
                    MacroLiquidityCreditMetric.country == "US",
                    MacroLiquidityCreditMetric.record_date < dt_record,
                )
                .order_by(MacroLiquidityCreditMetric.record_date.desc())
                .limit(1)
            )
            prev_comp_rec = (await self.session.execute(stmt_comp_prev)).scalars().first()
            p_val = prev_comp_rec.value if prev_comp_rec else None
            c_val = round(comp_val - p_val, 2) if p_val is not None else None

            if comp_key == "FED_WALCL":
                c_regime = "EXPANSIONARY" if (c_val is not None and c_val >= 0) else "CONTRACTIONARY"
            elif comp_key == "FED_TGA":
                c_regime = "CONTRACTIONARY" if comp_val > 800 else "EXPANSIONARY"
            else:  # FED_ON_RRP
                c_regime = "EXPANSIONARY" if comp_val < 250 else "CONTRACTIONARY"

            metrics.append((comp_key, comp_val, p_val, c_val, c_regime, meta_dict))

        inserted_records = []
        for m_type, val, prev, chg, reg, meta in metrics:
            rec = {
                "metric_type": m_type,
                "country": "US",
                "record_date": dt_record,
                "value": val,
                "previous_value": prev,
                "change_value": chg,
                "unit": "USD_BILLIONS",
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
            inserted_records.append(rec)

        await safe_commit(self.session)
        delta_str = f"{diff_net:+.1f}B" if diff_net is not None else "N/A"
        logger.info(f"Ingested Fed Net Liquidity: ${net_liquidity:,.1f}B (Regime: {regime}, Delta: {delta_str})")
        return {
            "status": "available",
            "net_liquidity_billions": net_liquidity,
            "regime": regime,
            "walcl_billions": walcl,
            "tga_billions": tga,
            "rrp_billions": rrp,
            "delta_billions": diff_net,
            "record_date": dt_record.isoformat(),
        }
