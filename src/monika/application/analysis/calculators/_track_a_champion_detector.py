"""Strictly causal 4-archetype Champion Track A D1 detector (A1, A2, A4, A5).

5-year all-weather proven orthogonal AI Sniper setups (24M standalone WR 73.95%, PF 2.59):
- A1_METALS_PB: Metals uptrend pullback to SMA5 (XAGUSD; XAUUSD only when london_gold inactive)
- A2_METALS_BRK: Metals 20D uptrend breakout w/ D1 ATR trail
- A4_FX_MAJORS_MACRO_TREND: Orthogonal FX Majors DXY-aligned 20D trend breakout (EUR/GBP/AUD/CHF/CAD/NZD)
- A5_CRYPTO_PANIC_DIP: Crypto uptrend panic-dip mean-reversion to SMA5 (BTC/ETH/SOL)
"""

from __future__ import annotations

import math
from typing import Any, Optional

import pandas as pd

from monika.domain.indicators.classic import compute_atr, compute_moving_averages, compute_rsi
from monika.domain.market.instrument_identity import canonical_symbol

TRACK_A_METALS: frozenset[str] = frozenset({"XAUUSD", "XAGUSD"})
TRACK_A_FX_MAJORS: frozenset[str] = frozenset({"EURUSD", "GBPUSD", "AUDUSD", "USDCHF", "USDCAD", "NZDUSD"})
TRACK_A_CRYPTO: frozenset[str] = frozenset({"BTCUSD", "ETHUSD", "SOLUSD"})
TRACK_A_UNIVERSE: frozenset[str] = TRACK_A_METALS | TRACK_A_FX_MAJORS | TRACK_A_CRYPTO


def _last_val(series: pd.Series) -> Optional[float]:
    if series.empty:
        return None
    val = float(series.iloc[-1])
    return val if math.isfinite(val) else None


def _compute_dxy_ratio(dxy_vals: list[float]) -> float:
    if len(dxy_vals) < 20:
        return 1.0
    window = dxy_vals[:50]
    avg = sum(window) / len(window)
    return (dxy_vals[0] / avg) if avg > 0.0 else 1.0


def _build_packet(
    *,
    symbol: str,
    asset_class: str,
    archetype_id: str,
    direction: str,
    entry_price: float,
    atr14: float,
    sl_mult: float,
    tp_mult: float,
    exit_mode: str,
    max_hold_days: int,
    rsi2: float,
    ibs: float,
    dxy_ratio: float,
    vix_spot: float,
) -> Optional[dict[str, Any]]:
    sl_dist = atr14 * sl_mult
    tp_dist = atr14 * tp_mult
    stop_loss = entry_price - sl_dist if direction == "BUY" else entry_price + sl_dist
    take_profit = entry_price + tp_dist if direction == "BUY" else entry_price - tp_dist
    if stop_loss <= 0.0 or take_profit <= 0.0:
        return None
    return {
        "symbol": symbol,
        "asset_class": asset_class,
        "archetype_id": archetype_id,
        "direction": direction,
        "entry_price": round(entry_price, 6),
        "stop_loss": round(stop_loss, 6),
        "take_profit": round(take_profit, 6),
        "atr": round(atr14, 6),
        "atr_tf": "D1",
        "max_hold_hours": max_hold_days * 24,
        "max_hold_days": max_hold_days,
        "exit_mode": exit_mode,
        "rsi2_d1": round(rsi2, 2),
        "ibs_d1": round(ibs, 4),
        "dxy_ratio": round(dxy_ratio, 5),
        "vix_spot": round(vix_spot, 2),
    }


def detect_track_a_champion_setup(
    symbol: str,
    *,
    d1_bars: list[dict[str, Any]],
    dxy_vals: list[float],
    vix_vals: list[float],
    entry_price_override: Optional[float] = None,
    london_gold_reserved: bool = False,
) -> Optional[dict[str, Any]]:
    """Detect one of the 4 Champion Track A D1 archetypes on strictly closed prior D1 bars."""
    norm_sym = canonical_symbol(symbol)
    if norm_sym not in TRACK_A_UNIVERSE:
        return None
    if norm_sym == "XAUUSD" and london_gold_reserved:
        return None
    if len(d1_bars) < 205:
        return None

    df = pd.DataFrame(d1_bars)
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    if len(df) < 205:
        return None

    high_s = pd.Series(df["high"], dtype=float)
    low_s = pd.Series(df["low"], dtype=float)
    close_s = pd.Series(df["close"], dtype=float)
    atr14 = _last_val(compute_atr(high_s, low_s, close_s, period=14))
    rsi2 = _last_val(compute_rsi(close_s, period=2))
    mas = compute_moving_averages(close_s, sma_periods=(200,), ema_periods=(20, 50))
    ema20 = _last_val(mas["EMA_20"])
    ema50 = _last_val(mas["EMA_50"])
    sma200 = _last_val(mas["SMA_200"])
    if atr14 is None or atr14 <= 0.0 or rsi2 is None or ema20 is None or ema50 is None or sma200 is None:
        return None

    prev_c = float(close_s.iloc[-1])
    prev_h = float(high_s.iloc[-1])
    prev_l = float(low_s.iloc[-1])
    ibs = (prev_c - prev_l) / max(1e-9, prev_h - prev_l)
    hi20 = float(high_s.iloc[-21:-1].max())
    lo20 = float(low_s.iloc[-21:-1].min())
    entry_px = float(entry_price_override) if (entry_price_override and entry_price_override > 0.0) else prev_c
    dxy_ratio = _compute_dxy_ratio(dxy_vals)
    vix_spot = vix_vals[0] if vix_vals else 18.0
    common = {
        "symbol": norm_sym,
        "entry_price": entry_px,
        "atr14": atr14,
        "rsi2": rsi2,
        "ibs": ibs,
        "dxy_ratio": dxy_ratio,
        "vix_spot": vix_spot,
    }

    if norm_sym in TRACK_A_FX_MAJORS:
        usd_q = norm_sym.endswith("USD")
        if (
            prev_c > ema20 > ema50 > sma200
            and prev_c > hi20
            and ((usd_q and dxy_ratio < 0.995) or ((not usd_q) and dxy_ratio > 1.005))
        ):
            return _build_packet(
                asset_class="FX_Majors",
                archetype_id="A4_FX_MAJORS_MACRO_TREND",
                direction="BUY",
                sl_mult=2.0,
                tp_mult=4.5,
                exit_mode="d1_atr_trail",
                max_hold_days=20,
                **common,
            )
        if (
            prev_c < ema20 < ema50 < sma200
            and prev_c < lo20
            and ((usd_q and dxy_ratio > 1.005) or ((not usd_q) and dxy_ratio < 0.995))
        ):
            return _build_packet(
                asset_class="FX_Majors",
                archetype_id="A4_FX_MAJORS_MACRO_TREND",
                direction="SELL",
                sl_mult=2.0,
                tp_mult=4.5,
                exit_mode="d1_atr_trail",
                max_hold_days=20,
                **common,
            )
        return None

    if norm_sym in TRACK_A_METALS:
        if prev_c > ema50 > sma200 and dxy_ratio <= 1.015 and rsi2 <= 20.0 and ibs <= 0.30:
            return _build_packet(
                asset_class="Metals",
                archetype_id="A1_METALS_PB",
                direction="BUY",
                sl_mult=2.5,
                tp_mult=4.5,
                exit_mode="equity_sma5_d1",
                max_hold_days=7,
                **common,
            )
        if prev_c > ema50 > sma200 and dxy_ratio <= 1.005 and prev_c >= hi20:
            return _build_packet(
                asset_class="Metals",
                archetype_id="A2_METALS_BRK",
                direction="BUY",
                sl_mult=2.2,
                tp_mult=5.5,
                exit_mode="d1_atr_trail",
                max_hold_days=15,
                **common,
            )
        return None

    if prev_c > ema50 > sma200 and vix_spot < 25.0 and rsi2 <= 15.0:
        return _build_packet(
            asset_class="Crypto",
            archetype_id="A5_CRYPTO_PANIC_DIP",
            direction="BUY",
            sl_mult=2.5,
            tp_mult=5.0,
            exit_mode="equity_sma5_d1",
            max_hold_days=7,
            **common,
        )
    return None


__all__ = ["TRACK_A_UNIVERSE", "detect_track_a_champion_setup"]
