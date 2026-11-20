"""
File: src/monika/infrastructure/providers/pricing_catalog.py

Centralized AI Model Pricing Catalog.
Re-exports pricing definitions and cost calculations from utils.analytics.pricing,
providing single source of truth for provider pricing lookups.
"""

import asyncio
from decimal import Decimal
import json
import logging
from pathlib import Path
import time
from typing import Any, Dict, Optional

from monika.core.analytics.pricing import (
    FREE_TIER_MODELS,
    OPENROUTER_PRICING_MAP,
    PRICING,
    Price,
    cost_decimal_from_canonical,
    cost_from_canonical,
    cost_usd,
    cost_usd_decimal,
    estimate_cost,
    get_price,
    infer_provider_from_model,
    is_free_tier,
)
from monika.core.paths import get_data_dir
from monika.infrastructure.network.http_client_factory import HttpClientFactory

logger = logging.getLogger("TradingAgent.PricingCatalog")

__all__ = [
    "Price",
    "PRICING",
    "FREE_TIER_MODELS",
    "OPENROUTER_PRICING_MAP",
    "infer_provider_from_model",
    "is_free_tier",
    "get_price",
    "cost_usd",
    "cost_usd_decimal",
    "cost_from_canonical",
    "cost_decimal_from_canonical",
    "estimate_cost",
    "fetch_openrouter_pricing_async",
    "get_model_pricing",
    "calculate_cost",
    "calculate_cost_decimal",
]


def get_model_pricing(model_name: str) -> Price:
    """Lookup Price dataclass for a given model identifier."""
    return get_price(model_name)


def calculate_cost(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    provider: Optional[str] = None,
) -> float:
    """Calculate USD turn cost using production pricing catalog."""
    return cost_usd(
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        provider=provider,
    )


def calculate_cost_decimal(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    provider: Optional[str] = None,
) -> Decimal:
    """Calculate USD turn cost with institutional Decimal precision."""
    return cost_usd_decimal(
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        provider=provider,
    )


async def fetch_openrouter_pricing_async(cache_path: str | None = None) -> dict[str, Price]:
    """
    Fetches live model pricing from OpenRouter API (/api/v1/models) with local disk caching.
    Falls back to static PRICING catalog on network failure or rate limit.
    """
    cache_file = Path(cache_path) if cache_path else (get_data_dir() / "openrouter_pricing.json")
    if cache_file.exists():
        try:
            if time.time() - cache_file.stat().st_mtime < 86400:
                with open(cache_file, encoding="utf-8") as f:
                    data = json.load(f)
                    res: dict[str, Price] = {}
                    for m_id, p in data.items():
                        res[m_id] = Price(
                            input=float(p.get("input", 0.0)),
                            cached_input=float(p.get("cached_input", 0.0)),
                            output=float(p.get("output", 0.0)),
                            cache_write=float(p.get("cache_write", 0.0)) if "cache_write" in p else None,
                        )
                    return res
        except Exception as exc:
            logger.debug(f"[PricingCatalog] Cache read failed: {exc}")

    url = "https://openrouter.ai/api/v1/models"
    try:
        async with asyncio.timeout(8.0):
            session = await HttpClientFactory.get_instance().get_public_session()
            async with session.get(url) as resp:
                if resp.status == 200:
                    body = await resp.json()
                    models_data = body.get("data", [])
                    extracted: dict[str, dict[str, float]] = {}
                    for item in models_data:
                        mid = item.get("id")
                        pricing = item.get("pricing", {})
                        if mid and pricing:
                            in_rate = float(pricing.get("prompt", 0.0)) * 1_000_000.0
                            out_rate = float(pricing.get("completion", 0.0)) * 1_000_000.0
                            extracted[mid] = {
                                "input": in_rate,
                                "cached_input": in_rate * 0.5,
                                "output": out_rate,
                            }
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    with open(cache_file, "w", encoding="utf-8") as f:
                        json.dump(extracted, f, indent=2)
                    return {
                        k: Price(input=v["input"], cached_input=v["cached_input"], output=v["output"])
                        for k, v in extracted.items()
                    }
    except Exception as exc:
        logger.debug(f"[PricingCatalog] OpenRouter live pricing fetch fallback to static: {exc}")

    return PRICING
