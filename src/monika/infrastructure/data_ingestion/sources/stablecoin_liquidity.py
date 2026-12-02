# ==============================================================================
# File: data_sources/stablecoin_liquidity.py
# ==============================================================================

"""
Fetcher Likuiditas Stablecoin Global dari DefiLlama Public API (gratis, tanpa API key).
Memantau ekspansi/kontraksi supply USDT, USDC, DAI, FDUSD sebagai leading indicator likuiditas kripto.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.serialization import fast_json
from monika.infrastructure.database.models import SystemConfig
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.DefiLlamaStablecoin")

DEFILLAMA_STABLECOINS_URL = "https://stablecoins.llama.fi/stablecoins?includePrices=false"
STABLECOIN_CONFIG_KEY = "stablecoin_liquidity_latest"
_MAX_STABLECOIN_BYTES = 4 * 1024 * 1024
_HEADERS: dict[str, str] = {
    "User-Agent": "MonikaTradingAgent/1.0",
    "Accept": "application/json",
}


def _extract_pegged_usd(bucket: Any) -> float:
    if not isinstance(bucket, dict):
        return 0.0
    raw = bucket.get("peggedUSD")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0.0
    val = float(raw)
    return val if math.isfinite(val) and val >= 0.0 else 0.0


def _classify_liquidity_regime(change_7d_pct: Optional[float]) -> str:
    if change_7d_pct is None:
        return "neutral"
    if change_7d_pct > 1.0:
        return "expanding"
    if change_7d_pct >= 0.25:
        return "mild_expansion"
    if change_7d_pct < -1.0:
        return "contracting"
    if change_7d_pct <= -0.25:
        return "mild_contraction"
    return "neutral"


def parse_defillama_stablecoins_payload(payload: Any) -> dict[str, Any]:
    """Parse DefiLlama /stablecoins payload into structured fail-closed liquidity metrics."""
    if not isinstance(payload, dict):
        return {"error": "DefiLlama stablecoins payload must be a JSON object"}
    assets = payload.get("peggedAssets")
    if not isinstance(assets, list) or not assets:
        return {"error": "DefiLlama stablecoins returned no peggedAssets"}

    total_supply = 0.0
    prev_day_supply = 0.0
    prev_week_supply = 0.0
    asset_rows: list[dict[str, Any]] = []

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        cur_usd = _extract_pegged_usd(asset.get("circulating"))
        day_usd = _extract_pegged_usd(asset.get("circulatingPrevDay"))
        week_usd = _extract_pegged_usd(asset.get("circulatingPrevWeek"))
        if cur_usd <= 0.0:
            continue
        total_supply += cur_usd
        prev_day_supply += day_usd
        prev_week_supply += week_usd
        symbol = str(asset.get("symbol") or asset.get("name") or "UNKNOWN").upper()
        asset_rows.append(
            {
                "symbol": symbol,
                "supply_usd": round(cur_usd, 2),
                "change_7d_usd": round(cur_usd - week_usd, 2) if week_usd > 0.0 else None,
            }
        )

    if not math.isfinite(total_supply) or total_supply <= 0.0:
        return {"error": "Invalid or zero total stablecoin supply from DefiLlama"}

    asset_rows.sort(key=lambda row: float(row["supply_usd"]), reverse=True)
    top_stablecoins = asset_rows[:5]

    change_1d_usd = round(total_supply - prev_day_supply, 2) if prev_day_supply > 0.0 else None
    change_1d_pct = round((change_1d_usd / prev_day_supply) * 100.0, 3) if change_1d_usd is not None else None
    change_7d_usd = round(total_supply - prev_week_supply, 2) if prev_week_supply > 0.0 else None
    change_7d_pct = round((change_7d_usd / prev_week_supply) * 100.0, 3) if change_7d_usd is not None else None

    usdt_entry = next((r for r in asset_rows if r["symbol"] == "USDT"), None)
    usdt_dominance_pct = round((float(usdt_entry["supply_usd"]) / total_supply) * 100.0, 2) if usdt_entry else 0.0

    return {
        "total_supply_usd": round(total_supply, 2),
        "total_supply_billions": round(total_supply / 1e9, 2),
        "change_1d_usd": change_1d_usd,
        "change_1d_pct": change_1d_pct,
        "change_7d_usd": change_7d_usd,
        "change_7d_pct": change_7d_pct,
        "usdt_dominance_pct": usdt_dominance_pct,
        "liquidity_regime": _classify_liquidity_regime(change_7d_pct),
        "top_stablecoins": top_stablecoins,
        "source": "DefiLlama",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


class DefiLlamaStablecoinFetcher:
    """Fetches global stablecoin supply metrics from DefiLlama and persists snapshot in SystemConfig."""

    def __init__(self, session: Optional[AsyncSession]) -> None:
        self.session = session

    async def is_stale(self, *, max_age_hours: float = 6.0) -> bool:
        """Return True when cached stablecoin snapshot is missing or older than max_age_hours."""
        if self.session is None:
            return True
        existing = (
            await self.session.execute(
                select(SystemConfig.updated_at).where(SystemConfig.key == STABLECOIN_CONFIG_KEY).limit(1)
            )
        ).scalar_one_or_none()
        if not isinstance(existing, datetime):
            return True
        upd_utc = existing if existing.tzinfo is not None else existing.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - upd_utc).total_seconds() / 3600.0
        return age_hours > max_age_hours

    async def fetch(self) -> dict[str, Any]:
        """Fetch stablecoin circulating supply from DefiLlama and store snapshot in SystemConfig."""
        factory = HttpClientFactory.get_instance()
        try:
            status, _, body = await factory.fetch_public_url(
                DEFILLAMA_STABLECOINS_URL,
                headers=_HEADERS,
                max_bytes=_MAX_STABLECOIN_BYTES,
                timeout_seconds=15.0,
            )
        except Exception as err:
            logger.warning(f"DefiLlama stablecoin fetch failed: {err}")
            return {"error": f"DefiLlama request failed: {err}"}

        if status != 200 or not body:
            return {"error": f"DefiLlama API HTTP {status}"}

        try:
            payload = fast_json.loads(body)
        except Exception as err:
            return {"error": f"DefiLlama JSON decode error: {err}"}

        result = parse_defillama_stablecoins_payload(payload)
        if "error" in result:
            return result

        if self.session is not None:
            await SystemConfig.upsert(self.session, key=STABLECOIN_CONFIG_KEY, value=fast_json.dumps(result))
            await safe_commit(self.session, label="DefiLlamaStablecoin.upsert")

        logger.info(
            "Stablecoin Liquidity: $%.2fB (7d: %s%% — %s)",
            result["total_supply_billions"],
            result["change_7d_pct"] if result["change_7d_pct"] is not None else "N/A",
            result["liquidity_regime"],
        )
        return result
