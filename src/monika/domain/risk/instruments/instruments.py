"""
Risk Domain Entities - Pure mathematical definitions and instrument specifications.
Independent from broker infrastructure and database models.
"""

from dataclasses import dataclass, replace
import math
from typing import Any

from monika.domain.market._global_council_specs import (
    GLOBAL_COUNCIL_INSTRUMENT_DEFS,
    GLOBAL_G10_USD_RATES_EXTRA,
    GLOBAL_GROUP_MAP,
)


@dataclass
class InstrumentSpec:
    """Spesifikasi instrumen trading."""

    symbol: str
    pip_size: float  # size of 1 pip (e.g. 0.0001 for EURUSD, 0.01 for XAUUSD)
    pip_value_usd: float  # USD value of 1 pip per 1 standard lot
    contract_size: float  # units per lot (100 for gold oz, 100_000 for FX)
    min_lot: float = 0.01
    max_lot: float = 100.0
    lot_step: float = 0.01
    digits: int = 5
    stops_level_pips: float = 0.0
    spread_pip_unit: float | None = None
    _source: str = "default"

    @property
    def pip_value_per_lot(self) -> float:
        """Alias: Nilai USD dari 1 pip per 1 lot."""
        return self.pip_value_usd


def make_equity_cfd_spec(symbol: str, *, contract_size: float = 100.0) -> InstrumentSpec:
    """Construct canonical USD Stock/Equity CFD InstrumentSpec matching MT5 CFD spec (cs=100, tick=0.01=$1/pip)."""
    return InstrumentSpec(
        symbol=(symbol or "").strip().upper(),
        pip_size=0.01,
        pip_value_usd=round(contract_size * 0.01, 4),
        contract_size=float(contract_size),
        min_lot=0.01,
        max_lot=500.0,
        lot_step=0.01,
        digits=2,
        _source="equity_cfd_default",
    )


# Spesifikasi default saat MT5 offline
DEFAULT_INSTRUMENTS: dict[str, InstrumentSpec] = {
    "XAUUSD": InstrumentSpec(
        symbol="XAUUSD",
        pip_size=0.01,
        pip_value_usd=1.0,  # $1 per 0.01 pip per lot (100 oz * $0.01)
        contract_size=100,
        digits=2,
        spread_pip_unit=0.10,
    ),
    "EURUSD": InstrumentSpec(
        symbol="EURUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100_000,
        digits=5,
    ),
    "GBPUSD": InstrumentSpec(
        symbol="GBPUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100_000,
        digits=5,
    ),
    "USDJPY": InstrumentSpec(
        symbol="USDJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # fallback only - akan di-override dynamically
        contract_size=100_000,
        digits=3,
    ),
    "AUDUSD": InstrumentSpec(
        symbol="AUDUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100_000,
        digits=5,
    ),
    "XTIUSD": InstrumentSpec(
        symbol="XTIUSD",
        pip_size=0.01,
        pip_value_usd=10.0,  # Verified live MT5: 1000 bbl/contract * $0.01 = $10.0/pip
        contract_size=1000,
        digits=2,
    ),
    "BTCUSD": InstrumentSpec(
        symbol="BTCUSD",
        pip_size=1.0,  # 1 USD = 1 pip
        pip_value_usd=1.0,  # 1 BTC * $1 = $1/pip
        contract_size=1,
        min_lot=0.01,
        max_lot=10.0,  # cap at 10 BTC
        lot_step=0.01,
        digits=2,
        spread_pip_unit=1.0,
    ),
    "XBRUSD": InstrumentSpec(
        symbol="XBRUSD",
        pip_size=0.01,
        pip_value_usd=10.0,  # Verified live MT5: 1000 bbl/contract * $0.01 = $10.0/pip
        contract_size=1000,
        digits=2,
    ),
    "USDCAD": InstrumentSpec(
        symbol="USDCAD",
        pip_size=0.0001,
        pip_value_usd=7.41,  # Based on ~1.35 CAD/USD exchange rate (dynamic update prioritized)
        contract_size=100_000,
        digits=5,
    ),
    "USDCHF": InstrumentSpec(
        symbol="USDCHF",
        pip_size=0.0001,
        pip_value_usd=11.36,  # Based on ~0.88 CHF/USD exchange rate (dynamic update prioritized)
        contract_size=100_000,
        digits=5,
    ),
    "ETHUSD": InstrumentSpec(
        symbol="ETHUSD",
        pip_size=0.1,
        pip_value_usd=1.0,  # Verified live MT5: 10 ETH/contract * $0.10 = $1.0/pip
        contract_size=10,  # Verified live MT5: 1 lot = 10 ETH
        min_lot=0.01,
        max_lot=50.0,
        lot_step=0.01,
        digits=2,
    ),
    "US30": InstrumentSpec(
        symbol="US30",
        pip_size=1.0,
        pip_value_usd=1.0,
        contract_size=1,
        min_lot=0.01,
        max_lot=50.0,
        lot_step=0.01,
        digits=2,
    ),
    "USTEC": InstrumentSpec(
        symbol="USTEC",
        pip_size=1.0,
        pip_value_usd=1.0,
        contract_size=1,
        min_lot=0.01,
        max_lot=50.0,
        lot_step=0.01,
        digits=2,
    ),
    "US500": InstrumentSpec(
        symbol="US500",
        pip_size=0.1,
        pip_value_usd=1.0,
        contract_size=10,
        min_lot=0.01,
        max_lot=50.0,
        lot_step=0.01,
        digits=2,
    ),
    "XAGUSD": InstrumentSpec(
        symbol="XAGUSD",
        pip_size=0.01,
        pip_value_usd=50.0,
        contract_size=5000,
        min_lot=0.01,
        max_lot=50.0,
        lot_step=0.01,
        digits=3,
    ),
    "NZDUSD": InstrumentSpec(
        symbol="NZDUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100_000,
        digits=5,
    ),
    "USDIDR": InstrumentSpec(
        symbol="USDIDR",
        pip_size=1.0,
        pip_value_usd=0.063,
        contract_size=100_000,
        digits=2,
    ),
    # Major G10 Cross-Currency Pairs (Pip values calibrated to baseline parity)
    "EURGBP": InstrumentSpec(
        symbol="EURGBP",
        pip_size=0.0001,
        pip_value_usd=13.0,  # 10 GBP * 1.30 GBP/USD = $13.00/pip
        contract_size=100_000,
        digits=5,
    ),
    "GBPJPY": InstrumentSpec(
        symbol="GBPJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # 1000 JPY / 150.0 USD/JPY = $6.67/pip
        contract_size=100_000,
        digits=3,
    ),
    "EURJPY": InstrumentSpec(
        symbol="EURJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # 1000 JPY / 150.0 USD/JPY = $6.67/pip
        contract_size=100_000,
        digits=3,
    ),
    "AUDNZD": InstrumentSpec(
        symbol="AUDNZD",
        pip_size=0.0001,
        pip_value_usd=5.80,  # 10 NZD * 0.58 NZD/USD = $5.80/pip
        contract_size=100_000,
        digits=5,
    ),
    "EURAUD": InstrumentSpec(
        symbol="EURAUD",
        pip_size=0.0001,
        pip_value_usd=6.50,  # 10 AUD * 0.65 AUD/USD = $6.50/pip
        contract_size=100_000,
        digits=5,
    ),
    "GBPCHF": InstrumentSpec(
        symbol="GBPCHF",
        pip_size=0.0001,
        pip_value_usd=11.36,  # 10 CHF / 0.88 USD/CHF = $11.36/pip
        contract_size=100_000,
        digits=5,
    ),
    "EURCHF": InstrumentSpec(
        symbol="EURCHF",
        pip_size=0.0001,
        pip_value_usd=11.36,  # 10 CHF / 0.88 USD/CHF = $11.36/pip
        contract_size=100_000,
        digits=5,
    ),
    "AUDCAD": InstrumentSpec(
        symbol="AUDCAD",
        pip_size=0.0001,
        pip_value_usd=7.41,  # 10 CAD / 1.35 USD/CAD = $7.41/pip
        contract_size=100_000,
        digits=5,
    ),
    "CADJPY": InstrumentSpec(
        symbol="CADJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # 1000 JPY / 150.0 USD/JPY = $6.67/pip
        contract_size=100_000,
        digits=3,
    ),
    "CHFJPY": InstrumentSpec(
        symbol="CHFJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # 1000 JPY / 150.0 USD/JPY = $6.67/pip
        contract_size=100_000,
        digits=3,
    ),
    "NZDJPY": InstrumentSpec(
        symbol="NZDJPY",
        pip_size=0.01,
        pip_value_usd=6.67,  # 1000 JPY / 150.0 USD/JPY = $6.67/pip
        contract_size=100_000,
        digits=3,
    ),
}

# Static G10 Reference Parity to USD for offline/fallback pip calculations
G10_USD_RATES: dict[str, float] = {
    "EUR": 1.08,
    "GBP": 1.30,
    "AUD": 0.65,
    "NZD": 0.58,
    "CAD": 1.35,  # USD/CAD
    "CHF": 0.88,  # USD/CHF
    "JPY": 150.0,  # USD/JPY
    **GLOBAL_G10_USD_RATES_EXTRA,
}

KNOWN_FX_CURRENCIES: frozenset[str] = frozenset(G10_USD_RATES.keys()) | {"USD"}

DEFAULT_INSTRUMENTS["SOLUSD"] = InstrumentSpec(
    symbol="SOLUSD",
    pip_size=0.01,
    pip_value_usd=0.01,
    contract_size=1,
    min_lot=0.01,
    max_lot=50.0,
    lot_step=0.01,
    digits=2,
)

for _csym, _cdef in GLOBAL_COUNCIL_INSTRUMENT_DEFS.items():
    DEFAULT_INSTRUMENTS.setdefault(_csym, InstrumentSpec(symbol=_csym, **_cdef))

DEFAULT_GROUP_MAP: dict[str, str] = {
    "EURUSD": "USD_MAJORS",
    "GBPUSD": "USD_MAJORS",
    "USDJPY": "USD_MAJORS",
    "AUDUSD": "USD_MAJORS",
    "USDCAD": "USD_MAJORS",
    "USDCHF": "USD_MAJORS",
    "NZDUSD": "USD_MAJORS",
    "XAUUSD": "METALS",
    "XAGUSD": "METALS",
    "GOLD": "METALS",
    "SILVER": "METALS",
    "US500": "INDICES",
    "SPX500": "INDICES",
    "US30": "INDICES",
    "US100": "INDICES",
    "USTEC": "INDICES",
    "NAS100": "INDICES",
    "NDX": "INDICES",
    "DJ30": "INDICES",
    "XTIUSD": "ENERGY",
    "XBRUSD": "ENERGY",
    "USOIL": "ENERGY",
    "UKOIL": "ENERGY",
    "WTI": "ENERGY",
    "WTIUSD": "ENERGY",
    "BRENT": "ENERGY",
    "BTCUSD": "CRYPTO",
    "ETHUSD": "CRYPTO",
    "SOLUSD": "CRYPTO",
    "BTC": "CRYPTO",
    "ETH": "CRYPTO",
    "SOL": "CRYPTO",
    **GLOBAL_GROUP_MAP,
}

DEFAULT_GROUP_CAPS: dict[str, float] = {
    "USD_MAJORS": 0.40,
    "METALS": 0.25,
    "US_EQUITIES": 0.50,
    "INDICES": 0.15,
    "ENERGY": 0.15,
    "CRYPTO": 0.20,
    "FX_CROSSES": 0.25,
}


def get_asset_group(symbol: str) -> str:
    """Resolve portfolio sector group for any FX, Metal, Index, Energy, Crypto, or US Equity CFD symbol."""
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

    if is_equity_cfd_symbol(symbol):
        return "US_EQUITIES"
    sym_u = (symbol or "").strip().upper()
    canon = strip_broker_affixes(sym_u)
    return DEFAULT_GROUP_MAP.get(canon, DEFAULT_GROUP_MAP.get(sym_u, "OTHER"))


def _resolve_broker_pip_size(symbol: str, digits: int, point: float) -> float:
    """Resolve canonical pip size for broker specs (index points for INDEX, 10x point for 3/5-digit FX)."""
    from monika.domain.market.instrument_identity import resolve_instrument_identity

    ident = resolve_instrument_identity(symbol)
    if ident.asset_class == "INDEX":
        return max(float(ident.pip_size), point)
    return point * (10 if digits in (5, 3) else 1)


def parse_broker_symbol_info(symbol: str, info: Any) -> InstrumentSpec | None:
    """Safely convert broker symbol info dict/object into InstrumentSpec, returning None if malformed."""
    if info is None:
        return None
    if isinstance(info, InstrumentSpec):
        return info
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    is_eq = is_equity_cfd_symbol(symbol)
    try:
        if isinstance(info, dict):
            digits = int(info.get("digits", 5))
            point = float(info.get("point", 0.00001))
            stops_pts = float(info.get("stops_level", 0) or info.get("trade_stops_level", 0) or 0)
            tick_size = float(info.get("tick_size", 0.00001) or info.get("trade_tick_size", 0.00001) or 0.00001)
            raw_tv = info.get("tick_value") if info.get("tick_value") is not None else info.get("trade_tick_value")
            contract_size = float(
                info.get("contract_size", 100.0 if is_eq else 100_000)
                or info.get("trade_contract_size", 100.0 if is_eq else 100_000)
                or (100.0 if is_eq else 100_000)
            )
            min_lot = float(info.get("volume_min", 0.01) or 0.01)
            max_lot = float(info.get("volume_max", 100.0) or 100.0)
            lot_step = float(info.get("volume_step", 0.01) or 0.01)
        else:
            raw_digits = getattr(info, "digits", 5)
            raw_point = getattr(info, "point", 0.00001)
            if (
                isinstance(raw_digits, bool)
                or not isinstance(raw_digits, int)
                or isinstance(raw_point, bool)
                or not isinstance(raw_point, (int, float))
            ):
                return None
            digits = raw_digits
            point = float(raw_point)
            stops_pts = float(getattr(info, "trade_stops_level", 0) or getattr(info, "stops_level", 0) or 0)
            tick_size = float(
                getattr(info, "trade_tick_size", 0.00001) or getattr(info, "tick_size", 0.00001) or 0.00001
            )
            raw_tv_attr = getattr(info, "trade_tick_value", None)
            raw_tv = raw_tv_attr if raw_tv_attr is not None else getattr(info, "tick_value", None)
            contract_size = float(
                getattr(info, "trade_contract_size", 100.0 if is_eq else 100_000)
                or getattr(info, "contract_size", 100.0 if is_eq else 100_000)
                or (100.0 if is_eq else 100_000)
            )
            min_lot = float(getattr(info, "volume_min", 0.01) or 0.01)
            max_lot = float(getattr(info, "volume_max", 100.0) or 100.0)
            lot_step = float(getattr(info, "volume_step", 0.01) or 0.01)
        if raw_tv is None:
            tick_value = (contract_size * tick_size) if is_eq else 1.0
        else:
            tick_value = float(raw_tv)
            if tick_value <= 0.0 and is_eq:
                tick_value = contract_size * tick_size
    except TypeError, ValueError:
        return None

    if not all(
        math.isfinite(v) and v > 0 for v in (point, tick_size, tick_value, contract_size, min_lot, max_lot, lot_step)
    ):
        return None

    pip_size = _resolve_broker_pip_size(symbol, digits, point)
    stops_pips = (stops_pts * point) / pip_size if stops_pts > 0 and pip_size > 0 else 0.0
    return InstrumentSpec(
        symbol=symbol,
        pip_size=pip_size,
        pip_value_usd=tick_value * (1.0 / tick_size) * pip_size,
        contract_size=contract_size,
        min_lot=min_lot,
        max_lot=max_lot,
        lot_step=lot_step,
        digits=digits,
        stops_level_pips=stops_pips,
        _source="mt5_live",
    )


def get_instrument_spec(
    symbol: str,
    mt5_client: Any = None,
    *,
    allow_unknown_fallback: bool = False,
) -> InstrumentSpec | None:
    """
    Canonical SSOT resolver for trading instrument specifications.
    Returns None for unrecognized symbols unless allow_unknown_fallback=True (fail-closed default).
    """
    from monika.domain.market.instrument_identity import (
        is_equity_cfd_symbol,
        resolve_instrument_identity,
        strip_broker_affixes,
    )

    raw_upper = (symbol or "").strip().upper()
    if not raw_upper:
        return None
    clean_sym = strip_broker_affixes(raw_upper)

    if mt5_client is not None:
        info: Any = None
        try:
            if hasattr(mt5_client, "symbol_info") and callable(mt5_client.symbol_info):
                info = mt5_client.symbol_info(raw_upper)
            elif hasattr(mt5_client, "get_symbol_info_sync") and callable(mt5_client.get_symbol_info_sync):
                info = mt5_client.get_symbol_info_sync(raw_upper)
            elif hasattr(mt5_client, "get_instrument_spec") and callable(mt5_client.get_instrument_spec):
                info = mt5_client.get_instrument_spec(raw_upper)
        except Exception:
            info = None
        parsed = parse_broker_symbol_info(raw_upper, info)
        if parsed is not None:
            return parsed

    if raw_upper in DEFAULT_INSTRUMENTS:
        return replace(DEFAULT_INSTRUMENTS[raw_upper])
    if clean_sym in DEFAULT_INSTRUMENTS:
        return replace(DEFAULT_INSTRUMENTS[clean_sym], symbol=raw_upper)

    if is_equity_cfd_symbol(raw_upper):
        return make_equity_cfd_spec(raw_upper)

    ident = resolve_instrument_identity(raw_upper)
    if ident.canonical_symbol in DEFAULT_INSTRUMENTS:
        return replace(DEFAULT_INSTRUMENTS[ident.canonical_symbol], symbol=raw_upper)

    if ident.asset_class == "COMMODITY":
        if "XAU" in ident.canonical_symbol or "GOLD" in ident.canonical_symbol:
            return InstrumentSpec(symbol=raw_upper, pip_size=0.01, pip_value_usd=1.0, contract_size=100, digits=2)
        if "XAG" in ident.canonical_symbol or "SILVER" in ident.canonical_symbol:
            return InstrumentSpec(symbol=raw_upper, pip_size=0.01, pip_value_usd=50.0, contract_size=5000, digits=3)
        return InstrumentSpec(symbol=raw_upper, pip_size=0.01, pip_value_usd=10.0, contract_size=1000, digits=2)

    if ident.asset_class == "CRYPTO":
        if "ETH" in ident.canonical_symbol:
            return replace(DEFAULT_INSTRUMENTS["ETHUSD"], symbol=raw_upper)
        if "BTC" in ident.canonical_symbol:
            return replace(DEFAULT_INSTRUMENTS["BTCUSD"], symbol=raw_upper)
        if "SOL" in ident.canonical_symbol:
            return replace(DEFAULT_INSTRUMENTS["SOLUSD"], symbol=raw_upper)
        return InstrumentSpec(
            symbol=raw_upper, pip_size=0.01, pip_value_usd=0.01, contract_size=1, min_lot=0.01, max_lot=50.0, digits=2
        )

    if ident.asset_class == "INDEX":
        if ident.canonical_symbol == "US500" or "SP500" in clean_sym or "US500" in clean_sym:
            return replace(DEFAULT_INSTRUMENTS["US500"], symbol=raw_upper)
        return InstrumentSpec(symbol=raw_upper, pip_size=1.0, pip_value_usd=1.0, contract_size=1, digits=2)

    if len(clean_sym) == 6 and clean_sym.isalpha():
        base_curr = clean_sym[:3]
        quote_curr = clean_sym[3:]
        if base_curr in KNOWN_FX_CURRENCIES and quote_curr in KNOWN_FX_CURRENCIES:
            pip_size = 0.01 if quote_curr == "JPY" else 0.0001
            digits = 3 if quote_curr == "JPY" else 5
            contract_size = 100_000
            pip_val_quote = contract_size * pip_size
            if quote_curr == "USD":
                pip_value_usd = pip_val_quote
            elif quote_curr in G10_USD_RATES:
                rate = G10_USD_RATES[quote_curr]
                if quote_curr in ("EUR", "GBP", "AUD", "NZD"):
                    pip_value_usd = pip_val_quote * rate
                else:
                    pip_value_usd = pip_val_quote / rate if rate > 0 else 10.0
            else:
                pip_value_usd = 10.0
            return InstrumentSpec(
                symbol=raw_upper,
                pip_size=pip_size,
                pip_value_usd=round(pip_value_usd, 4),
                contract_size=contract_size,
                digits=digits,
            )

    if allow_unknown_fallback:
        return InstrumentSpec(symbol=raw_upper, pip_size=0.0001, pip_value_usd=10.0, contract_size=100_000, digits=5)
    return None
