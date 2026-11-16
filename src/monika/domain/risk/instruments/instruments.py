"""
Risk Domain Entities - Pure mathematical definitions and instrument specifications.
Independent from broker infrastructure and database models.
"""

from dataclasses import dataclass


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
}
