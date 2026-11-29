"""
Unified Multi-Asset Market Friction & Exchange Rules Model (Domain SSoT).

Provides deterministic, zero-lookahead friction, spread, slippage, dynamic JPY pip value,
and exchange-specific execution rules for FX, Metals, Commodities, Crypto, Equities, and Futures.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.market._global_council_specs import GLOBAL_FRICTION_PROFILES

ASSET_FRICTION_PROFILE: Dict[str, Dict[str, float]] = {
    "EURUSD": {"spread_pips": 1.2, "slippage_pips": 0.4},
    "GBPUSD": {"spread_pips": 1.5, "slippage_pips": 0.5},
    "USDJPY": {"spread_pips": 1.3, "slippage_pips": 0.4},
    "AUDUSD": {"spread_pips": 1.4, "slippage_pips": 0.5},
    "NZDUSD": {"spread_pips": 1.8, "slippage_pips": 0.6},
    "USDCAD": {"spread_pips": 1.6, "slippage_pips": 0.5},
    "USDCHF": {"spread_pips": 1.5, "slippage_pips": 0.5},
    "EURJPY": {"spread_pips": 1.8, "slippage_pips": 0.6},
    "GBPJPY": {"spread_pips": 2.2, "slippage_pips": 0.8},
    "AUDJPY": {"spread_pips": 1.6, "slippage_pips": 0.5},
    "GBPAUD": {"spread_pips": 1.8, "slippage_pips": 0.6},
    "XAUUSD": {"spread_pips": 30.0, "slippage_pips": 10.0},
    "XAGUSD": {"spread_pips": 3.0, "slippage_pips": 1.5},
    "XTIUSD": {"spread_pips": 4.0, "slippage_pips": 2.0},
    "XBRUSD": {"spread_pips": 4.0, "slippage_pips": 2.0},
    "US500": {"spread_pips": 0.5, "slippage_pips": 0.2},
    "US100": {"spread_pips": 2.5, "slippage_pips": 1.0},
    "USTEC": {"spread_pips": 2.5, "slippage_pips": 1.0},
    "US30": {"spread_pips": 4.7, "slippage_pips": 1.5},
    "UK100": {"spread_pips": 3.6, "slippage_pips": 1.2},
    "JP225": {"spread_pips": 19.0, "slippage_pips": 6.0},
    "BTCUSD": {"spread_pips": 20.0, "slippage_pips": 10.0},
    "ETHUSD": {"spread_pips": 15.0, "slippage_pips": 8.0},
    "SOLUSD": {"spread_pips": 12.0, "slippage_pips": 6.0},
    **GLOBAL_FRICTION_PROFILES,
}


def default_friction_for_symbol(
    symbol: str,
    friction_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, float]:
    """Return baseline spread/slippage profile for symbol."""
    fmap = friction_map if friction_map is not None else ASSET_FRICTION_PROFILE
    sym_u = (symbol or "").upper()
    if sym_u in fmap:
        return fmap[sym_u]
    if is_equity_cfd_symbol(sym_u):
        return {"spread_pips": 2.0, "slippage_pips": 1.0}
    return {"spread_pips": 1.5, "slippage_pips": 0.5}


class MarketFrictionModel:
    """Canonical domain SSoT for spread, slippage, pip value, and PnL unit separation."""

    @staticmethod
    def session_spread_multiplier(dt: datetime) -> float:
        """Dynamic spread multiplier based on trading session and rollover hours."""
        hour = dt.hour
        minute = dt.minute
        if (hour == 20 and minute >= 55) or (hour == 21 and minute <= 30):
            return 3.5
        if hour >= 21 or hour < 6:
            return 1.8
        if 12 <= hour <= 16:
            return 1.0
        return 1.2

    @staticmethod
    def volatility_spread_multiplier(
        bar_high: float,
        bar_low: float,
        pip_size: float,
        atr_pips: Optional[float] = None,
    ) -> float:
        """Dynamic spread widening multiplier during intraday volatility surges."""
        if (
            not math.isfinite(bar_high)
            or not math.isfinite(bar_low)
            or not math.isfinite(pip_size)
            or pip_size <= 0
            or bar_high < bar_low
        ):
            return 1.0
        bar_range_pips = (bar_high - bar_low) / pip_size
        typical_range_pips = atr_pips if (atr_pips is not None and math.isfinite(atr_pips) and atr_pips > 0) else 20.0
        if bar_range_pips > typical_range_pips * 2.0:
            return min(2.5, 1.0 + ((bar_range_pips - (typical_range_pips * 2.0)) / (typical_range_pips * 3.0)))
        return 1.0

    @staticmethod
    def volatility_slippage_pips(
        bar_high: float,
        bar_low: float,
        base_slippage: float,
        pip_size: float,
        atr_pips: Optional[float] = None,
    ) -> float:
        """Dynamic slippage scaling with intraday bar range volatility and ATR."""
        if pip_size <= 0:
            return base_slippage
        bar_range_pips = (bar_high - bar_low) / pip_size
        typical_range_pips = atr_pips if (atr_pips is not None and atr_pips > 0) else 20.0
        ratio = max(1.0, min(4.0, bar_range_pips / typical_range_pips))
        return round(base_slippage * ratio, 2)

    @staticmethod
    def symmetric_exit_friction_pips(
        direction: str,
        reason: str,
        effective_spread: float,
        effective_slippage: float,
        latency_slippage_pips: float = 0.0,
    ) -> float:
        """Compute symmetric exit friction in pips (half-spread parity with PaperTracker).

        SELL SL/TP exits already trigger on Ask (Bid + spread), so only slippage + latency apply.
        BUY exits and SELL market/timeout exits incur symmetric spread/2 + slippage + latency.
        """
        if direction.lower() == "sell" and reason in ("sl_hit", "be_sl_hit", "tp_hit"):
            return float(effective_slippage + latency_slippage_pips)
        return float((effective_spread * 0.5) + effective_slippage + latency_slippage_pips)

    @staticmethod
    def pip_value_per_lot(
        symbol: str,
        pip_size: float,
        contract_size: float,
        exit_price: float,
        spec_pip_value: Optional[float] = None,
        quote_usd_rate: Optional[float] = None,
    ) -> float:
        """Compute exact USD pip value per standard lot supporting USD, JPY, and arbitrary G10/HKD quote currencies."""
        sym_u = (symbol or "").upper().replace("/", "")
        if (
            quote_usd_rate is not None
            and math.isfinite(quote_usd_rate)
            and quote_usd_rate > 0
            and pip_size > 0
            and contract_size > 0
        ):
            return float(pip_size * contract_size * quote_usd_rate)
        if pip_size > 0 and exit_price > 0 and math.isfinite(exit_price):
            if sym_u == "USDJPY":
                return float((pip_size * contract_size) / exit_price)
            if sym_u.endswith("JPY"):
                if spec_pip_value is not None and spec_pip_value > 0:
                    return float(spec_pip_value)
                return float((pip_size * contract_size) / 150.0)
            if sym_u.startswith("USD") and not sym_u.endswith("USD"):
                return float((pip_size * contract_size) / exit_price)
            if sym_u.endswith("USD"):
                return float(pip_size * contract_size)
        if spec_pip_value is not None and spec_pip_value > 0:
            return float(spec_pip_value)
        return 10.0

    @staticmethod
    def compute_pnl_breakdown(
        net_usd: float,
        entry_price: float,
        lots: float,
        contract_size: float,
        entry_equity: Optional[float] = None,
    ) -> Dict[str, Optional[float]]:
        """Return strictly separated pnl_usd, pnl_notional_pct, and pnl_equity_pct."""
        notional = float(entry_price) * float(lots) * float(contract_size)
        pnl_notional_pct = round((net_usd / notional) * 100.0, 4) if notional > 0 else 0.0
        pnl_equity_pct: Optional[float] = None
        if entry_equity is not None:
            if not math.isfinite(entry_equity) or entry_equity <= 0:
                raise ValueError(f"entry_equity must be finite and > 0 (got {entry_equity!r})")
            pnl_equity_pct = round((net_usd / float(entry_equity)) * 100.0, 4)
        return {
            "pnl_usd": round(net_usd, 2),
            "pnl_notional_pct": pnl_notional_pct,
            "pnl_equity_pct": pnl_equity_pct,
        }


@dataclass(frozen=True, slots=True)
class CryptoMarketRules:
    maker_fee_bps: float = 2.0
    taker_fee_bps: float = 5.0
    default_funding_rate_8h: float = 0.0001
    maintenance_margin_pct: float = 0.02


class CryptoFriction:
    """Crypto perpetual execution costs, funding fees, and liquidation checks."""

    DEFAULT_RULES = CryptoMarketRules()

    @classmethod
    def calculate_commission(
        cls, notional_usd: float, is_taker: bool = True, rules: Optional[CryptoMarketRules] = None
    ) -> float:
        r = rules or cls.DEFAULT_RULES
        fee_bps = r.taker_fee_bps if is_taker else r.maker_fee_bps
        return float(notional_usd * (fee_bps * 1e-4))

    @classmethod
    def calculate_funding_payment(
        cls,
        notional_usd: float,
        action: str,
        funding_rate: Optional[float] = None,
        rules: Optional[CryptoMarketRules] = None,
    ) -> float:
        r = rules or cls.DEFAULT_RULES
        rate = r.default_funding_rate_8h if funding_rate is None else funding_rate
        if action.lower() == "buy":
            return float(-notional_usd * rate)
        return float(notional_usd * rate)

    @classmethod
    def check_liquidation(
        cls,
        entry_price: float,
        current_price: float,
        action: str,
        leverage: float = 20.0,
        maintenance_margin_pct: Optional[float] = None,
        rules: Optional[CryptoMarketRules] = None,
    ) -> bool:
        if entry_price <= 0 or not math.isfinite(entry_price):
            raise ValueError(f"entry_price must be > 0 for liquidation check (got {entry_price!r})")
        r = rules or cls.DEFAULT_RULES
        maint = r.maintenance_margin_pct if maintenance_margin_pct is None else maintenance_margin_pct
        initial_margin = 1.0 / max(leverage, 1.0)
        max_loss_pct = initial_margin - maint
        if action.lower() == "buy":
            return ((entry_price - current_price) / entry_price) >= max_loss_pct
        return ((current_price - entry_price) / entry_price) >= max_loss_pct


@dataclass(frozen=True, slots=True)
class EquityMarketRules:
    round_lot_size: int = 100
    settlement_days: int = 1
    sec_fee_rate: float = 0.0000278
    finra_taf_per_share: float = 0.000166
    finra_taf_max: float = 8.30
    hard_to_borrow_rate_annual: float = 0.03


class EquityFriction:
    """Cash equity exchange execution constraints and settlement rules."""

    DEFAULT_RULES = EquityMarketRules()

    @classmethod
    def quantize_shares(
        cls, requested_shares: float, allow_odd_lots: bool = False, rules: Optional[EquityMarketRules] = None
    ) -> int:
        r = rules or cls.DEFAULT_RULES
        if requested_shares <= 0 or not math.isfinite(requested_shares):
            return 0
        if allow_odd_lots:
            return max(int(math.floor(requested_shares)), 0)
        lot = max(1, r.round_lot_size)
        return max(int(requested_shares // lot) * lot, 0)

    @classmethod
    def can_liquidate_under_t1(cls, purchase_date: Any, current_date: Any, allow_day_trading: bool = False) -> bool:
        if allow_day_trading:
            return current_date >= purchase_date
        return current_date > purchase_date

    @classmethod
    def calculate_regulatory_fees(
        cls, notional_usd: float, shares: int, is_sell: bool, rules: Optional[EquityMarketRules] = None
    ) -> float:
        if not is_sell:
            return 0.0
        r = rules or cls.DEFAULT_RULES
        sec_fee = notional_usd * r.sec_fee_rate
        finra_fee = min(shares * r.finra_taf_per_share, r.finra_taf_max)
        return float(sec_fee + finra_fee)

    @classmethod
    def calculate_short_borrow_cost(
        cls,
        notional_usd: float,
        days_held: float,
        annual_borrow_rate: Optional[float] = None,
        rules: Optional[EquityMarketRules] = None,
    ) -> float:
        r = rules or cls.DEFAULT_RULES
        rate = r.hard_to_borrow_rate_annual if annual_borrow_rate is None else annual_borrow_rate
        return float(notional_usd * (rate / 365.0) * days_held)


@dataclass(frozen=True, slots=True)
class FuturesContractSpec:
    symbol: str
    multiplier: float
    tick_size: float
    initial_margin: float
    maint_margin: float
    exchange_fee_per_side: float


class FuturesFriction:
    """Futures contract multipliers, margins, and roundtrip exchange fees (fail-closed)."""

    CONTRACT_SPECS: Dict[str, FuturesContractSpec] = {
        "ES": FuturesContractSpec("ES", 50.0, 0.25, 12500.0, 11500.0, 2.25),
        "MES": FuturesContractSpec("MES", 5.0, 0.25, 1250.0, 1150.0, 0.55),
        "GC": FuturesContractSpec("GC", 100.0, 0.10, 11000.0, 10000.0, 2.40),
        "CL": FuturesContractSpec("CL", 1000.0, 0.01, 7500.0, 6800.0, 2.15),
    }

    @classmethod
    def get_spec(cls, symbol: str) -> FuturesContractSpec:
        norm = (symbol or "").upper().replace("/", "")
        for k, spec in cls.CONTRACT_SPECS.items():
            if norm.startswith(k):
                return spec
        raise KeyError(f"Unknown futures contract spec for symbol={symbol!r} (fail-closed)")

    @classmethod
    def calculate_dollar_pnl(
        cls, symbol: str, entry_price: float, exit_price: float, contracts: float, action: str
    ) -> float:
        spec = cls.get_spec(symbol)
        price_diff = (exit_price - entry_price) if action.lower() == "buy" else (entry_price - exit_price)
        gross_pnl = price_diff * spec.multiplier * contracts
        fees = spec.exchange_fee_per_side * 2.0 * contracts
        return float(gross_pnl - fees)
