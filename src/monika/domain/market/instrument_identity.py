# ==============================================================================
# File: utils/market/instrument_identity.py
# ==============================================================================

import functools
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, Optional, Tuple

from monika.domain.market._global_council_specs import (
    GLOBAL_ALIAS_MAP,
    GLOBAL_BROKER_ALIASES,
    GLOBAL_KNOWN_IDENTITY_DEFS,
)

logger = logging.getLogger(__name__)

_KNOWN_BROKER_SUFFIXES: tuple[str, ...] = (
    ".CASH",
    ".RMSE",
    ".NYSE",
    ".NAS",
    ".PRO",
    ".RAW",
    ".ECN",
    ".CENT",
    "_CENT",
    ".US",
    ".M",
    "_I",
    ".S",
    ".A",
    ".C",
    "_C",
    "+",
)

_EQUITY_UNIVERSE_OVERRIDE: tuple[frozenset[str], frozenset[str]] | None = None


def set_equity_universe(exact: set[str] | frozenset[str], canonical: set[str] | frozenset[str]) -> None:
    """Explicitly inject curated US equity CFD universe (test/DI hook)."""
    global _EQUITY_UNIVERSE_OVERRIDE
    _EQUITY_UNIVERSE_OVERRIDE = (frozenset(exact), frozenset(canonical))
    resolve_instrument_identity.cache_clear()


@functools.lru_cache(maxsize=1)
def _load_curated_equity_universe() -> tuple[frozenset[str], frozenset[str]]:
    """Load exact & canonical US equity CFD symbols via core config loader (zero direct I/O in domain)."""
    if _EQUITY_UNIVERSE_OVERRIDE is not None:
        return _EQUITY_UNIVERSE_OVERRIDE
    try:
        from monika.core.paths import load_curated_equity_universe_file

        return load_curated_equity_universe_file()
    except Exception as exc:
        logger.debug(f"Unable to load us_equities_303.json: {exc}")
    return frozenset(), frozenset()


def strip_broker_affixes(raw_symbol: str) -> str:
    """Strip leading '#'/'_' prefixes and trailing broker contract suffixes without distorting FX pairs."""
    sym = (raw_symbol or "").strip().upper()
    if not sym:
        return ""
    if sym.startswith(("#", "_")):
        sym = sym[1:]
    for sfx in _KNOWN_BROKER_SUFFIXES:
        if len(sym) > len(sfx) and sym.endswith(sfx):
            sym = sym[: -len(sfx)]
            break
    else:
        # Handle unseparated 'CENT' micro-account suffix only when stripping leaves a valid 6-char instrument
        if len(sym) == 10 and sym.endswith("CENT") and sym[:-4].isalpha():
            sym = sym[:-4]
    return sym.replace("/", "").replace("_", "").replace("-", "").replace(".", "")


def canonical_symbol(raw_symbol: str) -> str:
    """Return canonical uppercase symbol with broker affixes stripped (alias-resolved where known)."""
    stripped = strip_broker_affixes(raw_symbol)
    return ALIAS_MAP.get(stripped, stripped)


EQUITY_YAHOO_TICKER_MAP: Dict[str, str] = {
    "ALIBABA": "BABA",
    "AMAZON": "AMZN",
    "APPLE": "AAPL",
    "ATT": "T",
    "BGNE": "ONC",
    "BK": "BNY",
    "BRKB": "BRK-B",
    "CISCO": "CSCO",
    "COCACOLA": "KO",
    "DISNEY": "DIS",
    "GOOGLE": "GOOGL",
    "HP": "HPQ",
    "IAC": "PPLI",
    "INTEL": "INTC",
    "MASTERCARD": "MA",
    "MCDONALDS": "MCD",
    "MICROSOFT": "MSFT",
    "MMC": "MRSH",
    "NETFLIX": "NFLX",
    "NVIDIA": "NVDA",
    "PEPSICO": "PEP",
    "SQ": "XYZ",
    "TESLA": "TSLA",
    "VISA": "V",
    "YY": "JOYY",
}

_YAHOO_TO_EQUITY_CANONICALS: Dict[str, tuple[str, ...]] = {}
for _broker_canon, _yf_sym in EQUITY_YAHOO_TICKER_MAP.items():
    _YAHOO_TO_EQUITY_CANONICALS[_yf_sym] = (*_YAHOO_TO_EQUITY_CANONICALS.get(_yf_sym, ()), _broker_canon)


def to_yfinance_equity_ticker(raw_symbol: str) -> str:
    """Translate a broker US equity CFD symbol to its Yahoo Finance ticker."""
    canon = strip_broker_affixes(raw_symbol).upper()
    if not canon:
        return ""
    return EQUITY_YAHOO_TICKER_MAP.get(canon, canon)


def equity_lookup_aliases(raw_symbol: str) -> frozenset[str]:
    """Return equivalent broker/Yahoo equity identifiers for DB earnings blackout lookups."""
    canon = strip_broker_affixes(raw_symbol).upper()
    if not canon:
        return frozenset()
    yf_sym = EQUITY_YAHOO_TICKER_MAP.get(canon, canon)
    aliases: set[str] = {canon, yf_sym, strip_broker_affixes(yf_sym).upper()}
    aliases.update(_YAHOO_TO_EQUITY_CANONICALS.get(yf_sym, ()))
    return frozenset(a for a in aliases if a)


def is_equity_cfd_symbol(raw_symbol: str) -> bool:
    """Return True if raw_symbol resolves to a Stock/Equity CFD rather than FX/Metal/Crypto/Index."""
    sym = (raw_symbol or "").strip().upper()
    if not sym:
        return False
    exact, canonical = _load_curated_equity_universe()
    if sym in exact:
        return True
    has_hash = sym.startswith("#")
    stripped = strip_broker_affixes(sym)
    if stripped in canonical or f"#{stripped}" in exact:
        return True
    # Explicit dot-country equity suffixes (.US, .NYSE, .NAS) not in KNOWN_INSTRUMENTS
    if sym.endswith((".US", ".NYSE", ".NAS")):
        return True
    # Any broker #-prefixed ticker outside known commodities/indices/FX aliases
    if has_hash and stripped not in KNOWN_INSTRUMENTS and stripped not in ALIAS_MAP:
        return True
    return False


@dataclass(frozen=True)
class InstrumentIdentity:
    """Canonical, deterministic identity of a traded instrument (H-4)."""

    symbol: str
    canonical_symbol: str
    official_name: str
    asset_class: str  # "FOREX", "COMMODITY", "CRYPTO", "INDEX"
    base_currency: str
    quote_currency: str
    pip_size: float
    point_size: float
    cot_code: Optional[str] = None
    trading_sessions: Tuple[str, ...] = ("London", "New York")
    is_24_7: bool = False

    @property
    def digits(self) -> int:
        """Decimal price digits derived from point_size (e.g. 0.00001 -> 5, 0.001 -> 3, 0.01 -> 2)."""
        if self.point_size <= 0:
            return 5
        exp = Decimal(str(self.point_size)).normalize().as_tuple().exponent
        return max(0, -exp) if isinstance(exp, int) else 5

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "canonical_symbol": self.canonical_symbol,
            "official_name": self.official_name,
            "asset_class": self.asset_class,
            "base_currency": self.base_currency,
            "quote_currency": self.quote_currency,
            "pip_size": self.pip_size,
            "point_size": self.point_size,
            "cot_code": self.cot_code,
            "trading_sessions": list(self.trading_sessions),
            "is_24_7": self.is_24_7,
        }


KNOWN_INSTRUMENTS: Dict[str, InstrumentIdentity] = {
    "XAUUSD": InstrumentIdentity(
        symbol="XAUUSD",
        canonical_symbol="XAUUSD",
        official_name="Gold / US Dollar",
        asset_class="COMMODITY",
        base_currency="XAU",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.01,
        cot_code="088691",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "XTIUSD": InstrumentIdentity(
        symbol="XTIUSD",
        canonical_symbol="XTIUSD",
        official_name="WTI Crude Oil / US Dollar",
        asset_class="COMMODITY",
        base_currency="XTI",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.01,
        cot_code="067651",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "EURUSD": InstrumentIdentity(
        symbol="EURUSD",
        canonical_symbol="EURUSD",
        official_name="Euro / US Dollar",
        asset_class="FOREX",
        base_currency="EUR",
        quote_currency="USD",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="099741",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "GBPUSD": InstrumentIdentity(
        symbol="GBPUSD",
        canonical_symbol="GBPUSD",
        official_name="British Pound / US Dollar",
        asset_class="FOREX",
        base_currency="GBP",
        quote_currency="USD",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="096742",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "USDJPY": InstrumentIdentity(
        symbol="USDJPY",
        canonical_symbol="USDJPY",
        official_name="US Dollar / Japanese Yen",
        asset_class="FOREX",
        base_currency="USD",
        quote_currency="JPY",
        pip_size=0.01,
        point_size=0.001,
        cot_code="097741",
        trading_sessions=("Tokyo", "London", "New York"),
        is_24_7=False,
    ),
    "AUDUSD": InstrumentIdentity(
        symbol="AUDUSD",
        canonical_symbol="AUDUSD",
        official_name="Australian Dollar / US Dollar",
        asset_class="FOREX",
        base_currency="AUD",
        quote_currency="USD",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="232741",
        trading_sessions=("Sydney", "Tokyo", "London", "New York"),
        is_24_7=False,
    ),
    "USDCAD": InstrumentIdentity(
        symbol="USDCAD",
        canonical_symbol="USDCAD",
        official_name="US Dollar / Canadian Dollar",
        asset_class="FOREX",
        base_currency="USD",
        quote_currency="CAD",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="090741",
        trading_sessions=("New York",),
        is_24_7=False,
    ),
    "USDCHF": InstrumentIdentity(
        symbol="USDCHF",
        canonical_symbol="USDCHF",
        official_name="US Dollar / Swiss Franc",
        asset_class="FOREX",
        base_currency="USD",
        quote_currency="CHF",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="092741",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "BTCUSD": InstrumentIdentity(
        symbol="BTCUSD",
        canonical_symbol="BTCUSD",
        official_name="Bitcoin / US Dollar",
        asset_class="CRYPTO",
        base_currency="BTC",
        quote_currency="USD",
        pip_size=1.0,
        point_size=0.01,
        cot_code="133741",
        trading_sessions=("Global 24/7",),
        is_24_7=True,
    ),
    "XBRUSD": InstrumentIdentity(
        symbol="XBRUSD",
        canonical_symbol="XBRUSD",
        official_name="Brent Crude Oil / US Dollar",
        asset_class="COMMODITY",
        base_currency="XBR",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.01,
        cot_code="067651",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "ETHUSD": InstrumentIdentity(
        symbol="ETHUSD",
        canonical_symbol="ETHUSD",
        official_name="Ethereum / US Dollar",
        asset_class="CRYPTO",
        base_currency="ETH",
        quote_currency="USD",
        pip_size=0.1,
        point_size=0.01,
        cot_code=None,
        trading_sessions=("Global 24/7",),
        is_24_7=True,
    ),
    "USTEC": InstrumentIdentity(
        symbol="USTEC",
        canonical_symbol="USTEC",
        official_name="NASDAQ 100 Index / US Tech 100",
        asset_class="INDEX",
        base_currency="USD",
        quote_currency="USD",
        pip_size=1.0,
        point_size=0.1,
        cot_code=None,
        trading_sessions=("New York",),
        is_24_7=False,
    ),
    "US30": InstrumentIdentity(
        symbol="US30",
        canonical_symbol="US30",
        official_name="Dow Jones Industrial Average",
        asset_class="INDEX",
        base_currency="USD",
        quote_currency="USD",
        pip_size=1.0,
        point_size=1.0,
        cot_code=None,
        trading_sessions=("New York",),
        is_24_7=False,
    ),
    "US500": InstrumentIdentity(
        symbol="US500",
        canonical_symbol="US500",
        official_name="S&P 500 Index",
        asset_class="INDEX",
        base_currency="USD",
        quote_currency="USD",
        pip_size=0.1,
        point_size=0.01,
        cot_code=None,
        trading_sessions=("New York",),
        is_24_7=False,
    ),
    "USDIDR": InstrumentIdentity(
        symbol="USDIDR",
        canonical_symbol="USDIDR",
        official_name="US Dollar / Indonesian Rupiah",
        asset_class="FOREX",
        base_currency="USD",
        quote_currency="IDR",
        pip_size=1.0,
        point_size=1.0,
        cot_code=None,
        trading_sessions=("Tokyo", "London"),
        is_24_7=False,
    ),
    "XAGUSD": InstrumentIdentity(
        symbol="XAGUSD",
        canonical_symbol="XAGUSD",
        official_name="Silver / US Dollar",
        asset_class="COMMODITY",
        base_currency="XAG",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.001,
        cot_code="084691",
        trading_sessions=("London", "New York"),
        is_24_7=False,
    ),
    "NZDUSD": InstrumentIdentity(
        symbol="NZDUSD",
        canonical_symbol="NZDUSD",
        official_name="New Zealand Dollar / US Dollar",
        asset_class="FOREX",
        base_currency="NZD",
        quote_currency="USD",
        pip_size=0.0001,
        point_size=0.00001,
        cot_code="112741",
        trading_sessions=("Sydney", "Tokyo", "London", "New York"),
        is_24_7=False,
    ),
    "SOLUSD": InstrumentIdentity(
        symbol="SOLUSD",
        canonical_symbol="SOLUSD",
        official_name="Solana / US Dollar",
        asset_class="CRYPTO",
        base_currency="SOL",
        quote_currency="USD",
        pip_size=0.01,
        point_size=0.01,
        cot_code=None,
        trading_sessions=("Global 24/7",),
        is_24_7=True,
    ),
}

for _sym, _spec_def in GLOBAL_KNOWN_IDENTITY_DEFS.items():
    KNOWN_INSTRUMENTS.setdefault(
        _sym,
        InstrumentIdentity(
            symbol=_sym,
            canonical_symbol=_sym,
            official_name=str(_spec_def["official_name"]),
            asset_class=str(_spec_def["asset_class"]),
            base_currency=str(_spec_def["base_currency"]),
            quote_currency=str(_spec_def["quote_currency"]),
            pip_size=float(_spec_def["pip_size"]),
            point_size=float(_spec_def["point_size"]),
            cot_code=_spec_def["cot_code"],
            trading_sessions=tuple(_spec_def["trading_sessions"]),
            is_24_7=bool(_spec_def["is_24_7"]),
        ),
    )

_KNOWN_FX_CURRENCIES = frozenset(
    {
        "EUR",
        "GBP",
        "USD",
        "JPY",
        "AUD",
        "NZD",
        "CAD",
        "CHF",
        "SGD",
        "HKD",
        "NOK",
        "SEK",
        "IDR",
        "MXN",
        "ZAR",
        "TRY",
        "CNH",
        "PLN",
        "DKK",
    }
)
_CRYPTO_BASE_PREFIXES = ("BTC", "ETH", "SOL", "XRP", "ADA", "DOGE", "BNB", "AVAX", "DOT", "LINK", "LTC", "MATIC", "TON")

ALIAS_MAP: Dict[str, str] = {
    "GOLD": "XAUUSD",
    "XAU": "XAUUSD",
    "SPOTGOLD": "XAUUSD",
    "OIL": "XTIUSD",
    "CRUDE": "XTIUSD",
    "WTI": "XTIUSD",
    "USOIL": "XTIUSD",
    "USOUSD": "XTIUSD",
    "BRENT": "XBRUSD",
    "UKOIL": "XBRUSD",
    "BRENTCRUDE": "XBRUSD",
    "BRN": "XBRUSD",
    "BITCOIN": "BTCUSD",
    "BTC": "BTCUSD",
    "ETHEREUM": "ETHUSD",
    "ETH": "ETHUSD",
    "SOLANA": "SOLUSD",
    "SOL": "SOLUSD",
    "DOW": "US30",
    "DJI": "US30",
    "DJIA": "US30",
    "SPX": "US500",
    "SP500": "US500",
    "US100": "USTEC",
    "NAS100": "USTEC",
    "NASDAQ": "USTEC",
    "USTEC": "USTEC",
    "NDX": "USTEC",
    "NAS": "USTEC",
    "EU": "EURUSD",
    "GU": "GBPUSD",
    "UJ": "USDJPY",
    "GJ": "GBPJPY",
    "AU": "AUDUSD",
    "UC": "USDCAD",
    "NU": "NZDUSD",
    "EG": "EURGBP",
    "EJ": "EURJPY",
    "US30": "US30",
    "IDR": "USDIDR",
    "RUPIAH": "USDIDR",
    **GLOBAL_ALIAS_MAP,
}


@functools.lru_cache(maxsize=1024)
def resolve_instrument_identity(raw_symbol: str) -> InstrumentIdentity:
    """Deterministically resolves any ticker, symbol, or alias into an immutable InstrumentIdentity."""
    if not raw_symbol or not isinstance(raw_symbol, str):
        raw_symbol = "UNKNOWN"

    raw_upper = raw_symbol.strip().upper()
    stripped = strip_broker_affixes(raw_upper)

    # Known equity CFDs (including #-prefixed, .US suffix, and 6-char tickers like AMAZON/GOOGLE/NVIDIA)
    if is_equity_cfd_symbol(raw_upper):
        canon_eq = stripped or raw_upper.lstrip("#_")
        return InstrumentIdentity(
            symbol=raw_upper,
            canonical_symbol=canon_eq,
            official_name=f"{canon_eq} (US Equity CFD)",
            asset_class="EQUITY_CFD",
            base_currency=canon_eq,
            quote_currency="USD",
            pip_size=0.01,
            point_size=0.01,
            trading_sessions=("New York",),
            is_24_7=False,
        )

    # Alias and canonical checks for FX / Commodities / Crypto / Indices
    canonical = ALIAS_MAP.get(stripped, stripped)
    if canonical in KNOWN_INSTRUMENTS:
        return KNOWN_INSTRUMENTS[canonical]

    # Explicit crypto pairs before FX heuristic (e.g., SOLUSD, XRPUSD)
    if canonical.endswith(("USD", "USDT", "EUR")) and canonical.startswith(_CRYPTO_BASE_PREFIXES):
        base_c = [pref for pref in _CRYPTO_BASE_PREFIXES if canonical.startswith(pref)][0]
        quote_c = canonical[len(base_c) :] or "USD"
        return InstrumentIdentity(
            symbol=canonical,
            canonical_symbol=canonical,
            official_name=f"{base_c} / {quote_c}",
            asset_class="CRYPTO",
            base_currency=base_c,
            quote_currency=quote_c,
            pip_size=0.1 if base_c == "ETH" else 0.01,
            point_size=0.01,
            is_24_7=True,
        )

    # Heuristic fallback for unlisted FX pairs only (validated 3+3 ISO FX currencies)
    if len(canonical) == 6 and canonical.isalpha():
        base = canonical[:3]
        quote = canonical[3:]
        if base in _KNOWN_FX_CURRENCIES and quote in _KNOWN_FX_CURRENCIES:
            is_jpy = quote == "JPY"
            return InstrumentIdentity(
                symbol=canonical,
                canonical_symbol=canonical,
                official_name=f"{base} / {quote}",
                asset_class="FOREX",
                base_currency=base,
                quote_currency=quote,
                pip_size=0.01 if is_jpy else 0.0001,
                point_size=0.001 if is_jpy else 0.00001,
                is_24_7=False,
            )

    # Generic fallback
    return InstrumentIdentity(
        symbol=canonical,
        canonical_symbol=canonical,
        official_name=canonical,
        asset_class="UNKNOWN",
        base_currency=canonical[:3] if len(canonical) >= 3 else canonical,
        quote_currency="USD",
        pip_size=0.0001,
        point_size=0.00001,
        is_24_7=False,
    )


# Canonical mappings between instruments and CFTC COT market codes
SYMBOL_TO_COT_MAP: Dict[str, str] = {
    ident.canonical_symbol: ident.cot_code for ident in KNOWN_INSTRUMENTS.values() if ident.cot_code is not None
}

COT_CODE_TO_SYMBOL_MAP: Dict[str, str] = {
    ident.cot_code: ident.canonical_symbol for ident in KNOWN_INSTRUMENTS.values() if ident.cot_code is not None
}
# Precedence overrides for commodities with proxy contracts
COT_CODE_TO_SYMBOL_MAP["067651"] = "XTIUSD"
COT_CODE_TO_SYMBOL_MAP["088691"] = "XAUUSD"


def get_cot_code_for_symbol(symbol: str) -> Optional[str]:
    """Deterministically returns the CFTC COT code for any symbol or alias."""
    if not symbol or not isinstance(symbol, str):
        return None
    identity = resolve_instrument_identity(symbol)
    return identity.cot_code


def get_symbol_for_cot_code(cot_code: str) -> Optional[str]:
    """Deterministically returns the canonical symbol for a CFTC COT code."""
    if not cot_code:
        return None
    return COT_CODE_TO_SYMBOL_MAP.get(str(cot_code).strip())


def canonical_tick_symbol(symbol: str) -> str:
    """Normalize symbol for in-memory tick/cache matching while preserving unknown tickers."""
    clean = (symbol or "").strip().upper().replace("/", "")
    if not clean:
        return ""
    if clean.startswith("#") or clean.endswith(".US") or is_equity_cfd_symbol(clean):
        return resolve_instrument_identity(clean).canonical_symbol
    return clean


def symbol_query_aliases(symbol: str) -> set[str]:
    """Return all DB lookup aliases (raw, stripped, #-prefixed, .US, index aliases) for a symbol."""
    raw = (symbol or "").strip().upper()
    if not raw:
        return set()
    no_slash = raw.replace("/", "")
    canon = canonical_tick_symbol(no_slash)
    aliases = {raw, no_slash, canon}
    mapped = ALIAS_MAP.get(no_slash)
    if mapped:
        aliases.add(mapped)
    for primary, broker_alts in GLOBAL_BROKER_ALIASES.items():
        upper_alts = {alt.upper() for alt in broker_alts}
        if no_slash == primary or no_slash in upper_alts or (mapped and mapped in upper_alts):
            aliases.add(primary)
            if primary == "US100":
                aliases.add("USTEC")
            break
    if raw.startswith("#") or no_slash.endswith(".US") or is_equity_cfd_symbol(no_slash):
        aliases.update({f"#{canon}", f"{canon}.US", f"#{canon}.US"})
    return {a for a in aliases if a}


def is_symbol_restricted(symbol: str, restricted_assets: object) -> bool:
    """Return True when canonical `symbol` matches `restricted_assets` (fail-closed on blank symbol)."""
    if not symbol or not symbol.strip():
        return True
    if not isinstance(restricted_assets, (list, tuple, set)) or not restricted_assets:
        return False
    restricted_set = {
        canonical_symbol(str(item)) for item in restricted_assets if isinstance(item, str) and item.strip()
    }
    return canonical_symbol(symbol) in restricted_set


def filter_unrestricted_symbols(symbols: list[str], restricted_assets: object) -> list[str]:
    """Return ordered symbols excluding any canonically matching `restricted_assets`."""
    if not isinstance(restricted_assets, (list, tuple, set)) or not restricted_assets:
        return list(symbols)
    restricted_set = {
        canonical_symbol(str(item)) for item in restricted_assets if isinstance(item, str) and item.strip()
    }
    return [sym for sym in symbols if canonical_symbol(sym) not in restricted_set]
