# ==============================================================================
# File: utils/market/currency_utils.py
# ==============================================================================

"""
Utilitas pemetaan simbol instrumen trading ke mata uang terkait.
Digunakan secara terpusat oleh RiskGate, ExecutionService, Schedulers, dan Analysis Stages.
"""

from typing import Tuple

from monika.domain.market._global_council_specs import GLOBAL_SYMBOL_CURRENCIES

SYMBOL_CURRENCIES: dict[str, Tuple[str, ...]] = {
    "XAUUSD": ("XAU", "USD"),
    "XAGUSD": ("XAG", "USD"),
    "EURUSD": ("EUR", "USD"),
    "GBPUSD": ("GBP", "USD"),
    "USDJPY": ("USD", "JPY"),
    "AUDUSD": ("AUD", "USD"),
    "NZDUSD": ("NZD", "USD"),
    "USDCAD": ("USD", "CAD"),
    "USDCHF": ("USD", "CHF"),
    "USDIDR": ("USD", "IDR"),
    "XTIUSD": ("OIL", "USD"),
    "XBRUSD": ("OIL", "USD"),
    "BTCUSD": ("BTC", "USD"),
    "ETHUSD": ("ETH", "USD"),
    "SOLUSD": ("SOL", "USD"),
    "US30": ("USD",),
    "USTEC": ("USD",),
    "US500": ("USD",),
}


def get_symbol_currencies(symbol: str) -> Tuple[str, ...]:
    """
    Mengembalikan tuple kode mata uang atau komoditas terkait untuk simbol yang diberikan.
    Untuk simbol FX 6-huruf atau simbol terdaftar, mengembalikan (base_currency, quote_currency).
    Untuk simbol tidak dikenal atau kosong, fallback ke ('USD',).

    Contoh:
        get_symbol_currencies("GBPUSD") -> ("GBP", "USD")
        get_symbol_currencies("XTIUSD") -> ("OIL", "USD")
        get_symbol_currencies("GOLD")   -> ("XAU", "USD")
        get_symbol_currencies("USDCAD") -> ("USD", "CAD")
        get_symbol_currencies("USTEC")  -> ("USD",)
        get_symbol_currencies("UNKNOWN")-> ("USD",)
    """
    from monika.domain.market.instrument_identity import (
        ALIAS_MAP,
        KNOWN_INSTRUMENTS,
        is_equity_cfd_symbol,
        strip_broker_affixes,
    )

    sym = (symbol or "").strip().upper()
    if not sym:
        return ("USD",)

    if is_equity_cfd_symbol(sym):
        return ("USD",)

    clean = strip_broker_affixes(sym)
    canonical = ALIAS_MAP.get(clean, clean)
    if canonical in SYMBOL_CURRENCIES:
        return SYMBOL_CURRENCIES[canonical]

    if canonical in GLOBAL_SYMBOL_CURRENCIES:
        return GLOBAL_SYMBOL_CURRENCIES[canonical]

    if canonical in KNOWN_INSTRUMENTS:
        ident = KNOWN_INSTRUMENTS[canonical]
        return (ident.base_currency, ident.quote_currency)

    if len(canonical) == 6 and canonical.isalpha():
        return (canonical[:3], canonical[3:])

    return ("USD",)


def _build_currency_to_symbols() -> dict[str, list[str]]:
    """Derive currency -> symbol map from canonical domain SYMBOL_CURRENCIES SSOT."""
    mapping: dict[str, list[str]] = {}
    for sym, currencies in SYMBOL_CURRENCIES.items():
        for curr in currencies:
            mapping.setdefault(curr, []).append(sym)
    for extra_curr, extra_syms in (
        ("XAU", ["XAUUSD"]),
        ("XTI", ["XTIUSD", "XBRUSD"]),
        ("XBR", ["XTIUSD", "XBRUSD"]),
        ("BTC", ["BTCUSD"]),
    ):
        for s in extra_syms:
            if s not in mapping.setdefault(extra_curr, []):
                mapping[extra_curr].append(s)
    return mapping


CURRENCY_TO_SYMBOLS: dict[str, list[str]] = _build_currency_to_symbols()
