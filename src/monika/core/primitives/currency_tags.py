"""Pure regex currency/asset tag extractor for headline and text classification."""

from __future__ import annotations

import re

CURRENCY_KEYWORDS: dict[str, list[str]] = {
    "USD": [
        "us dollar",
        "usd",
        "fed",
        "the fed",
        "fed rate",
        "fed chair",
        "fomc",
        "treasury",
        "us economy",
        "us gdp",
        "nonfarm",
        "nfp",
        "federal reserve",
        "powell",
        "warsh",
        "us cpi",
        "us ppi",
        "dxy",
        "greenback",
    ],
    "EUR": ["euro", "eur", "ecb", "eurozone", "lagarde", "european central bank"],
    "GBP": ["pound", "gbp", "boe", "bank of england", "sterling", "bailey"],
    "JPY": [
        "yen",
        "jpy",
        "boj",
        "bank of japan",
        "ueda",
        "kuroda",
        "japanese",
        "japan finance minister",
        "japan forex",
        "usdjpy",
    ],
    "AUD": ["aussie", "aud", "rba", "australia", "reserve bank of australia", "australian"],
    "XAU": ["gold", "xau", "precious metal", "bullion", "xauusd"],
    "XTI": [
        "crude oil",
        "oil price",
        "oil inventories",
        "crude stockpiles",
        "crude inventories",
        "oil infrastructure",
        "strait of hormuz",
        "api crude",
        "eia crude",
        "wti",
        "brent",
        "opec",
        "xtiusd",
        "xbrusd",
        "petroleum",
        "energy reserves",
    ],
    "BTC": [
        "bitcoin",
        "btc",
        "crypto market",
        "cryptocurrency",
        "btcusd",
        "halving",
        "etf btc",
        "satoshi",
        "digital asset",
    ],
}

CURRENCY_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    cur: [re.compile(r"\b" + re.escape(kw) + r"\b", re.IGNORECASE) for kw in kws]
    for cur, kws in CURRENCY_KEYWORDS.items()
}


def extract_currency_tags(text: str) -> str | None:
    """Extract comma-separated currency/asset tags from text using compiled word-boundary patterns."""
    if not text:
        return None
    from monika.core.native.rust_bridge import currency_tags_utf8

    rust_tags = currency_tags_utf8(text)
    if rust_tags is not None:
        return ",".join(rust_tags) if rust_tags else None
    tags = [currency for currency, patterns in CURRENCY_PATTERNS.items() if any(p.search(text) for p in patterns)]
    return ",".join(tags) if tags else None


__all__ = ["CURRENCY_KEYWORDS", "CURRENCY_PATTERNS", "extract_currency_tags"]
