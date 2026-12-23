"""Strictly causal Macro-Regime & Archetype Grounding Calculator for Macro-Regime Council.

Computes 5 deterministic macro pillars, detects the 6 frozen archetypes on closed bars only,
attaches exact frozen ATR brackets (H4_W85 / H4_W82 / H1_W85), derives server calibrated
win probability ``p_cal``, and validates EV-positive R:R and spread-to-TP fail-closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
import math
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from monika.core.risk.ev_rr_policy import (
    DEFAULT_MAX_SPREAD_TO_TP_RATIO,
    MACRO_COUNCIL_STRATEGY_ID,
    lookup_server_win_prob,
    validate_ev_positive_rr,
    validate_spread_to_tp_ratio,
)
from monika.core.risk.trailing_math import build_macro_council_exit_override
from monika.domain.execution.market_friction import default_friction_for_symbol
from monika.domain.indicators.classic import compute_adx, compute_atr, compute_moving_averages, compute_rsi
from monika.domain.market._global_council_specs import GLOBAL_SUB_CLUSTER_MAP
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_symbol, is_equity_cfd_symbol
from monika.domain.ports.analysis_repository import AnalysisDataPort
from monika.domain.ports.macro_data_port import MacroDataPort
from monika.domain.ports.memory_store_port import MemoryStorePort
from monika.domain.risk.position_sizing import get_instrument_spec

_NY_TZ = ZoneInfo("America/New_York")
US3_INDEX_SYMBOLS: frozenset[str] = frozenset({"US100", "US500", "US30", "USTEC"})

# Champion Track A orthogonal archetype universe (4 empirically proven archetypes)
TRACK_A_METALS_SYMBOLS: tuple[str, ...] = ("XAUUSD", "XAGUSD")
TRACK_A_FX_MAJORS_SYMBOLS: tuple[str, ...] = ("EURUSD", "GBPUSD", "AUDUSD", "USDCHF", "USDCAD", "NZDUSD")
TRACK_A_CRYPTO_SYMBOLS: tuple[str, ...] = ("BTCUSD", "ETHUSD", "SOLUSD")
TRACK_A_CHAMPION_ARCHETYPES: dict[str, tuple[str, ...]] = {
    "A1_METALS_PB": TRACK_A_METALS_SYMBOLS,
    "A2_METALS_BRK": TRACK_A_METALS_SYMBOLS,
    "A4_FX_MAJORS_MACRO_TREND": TRACK_A_FX_MAJORS_SYMBOLS,
    "A5_CRYPTO_PANIC_DIP": TRACK_A_CRYPTO_SYMBOLS,
}
TRACK_A_EXCLUDED_ARCHETYPES: frozenset[str] = frozenset({"A3_FX_FADE", "A6_INDEX_BRK"})
_TRACK_A_ARCHETYPE_ALIASES: dict[str, str] = {
    "A1_METALS_PB": "A1_METALS_PB",
    "A1 METALS PB": "A1_METALS_PB",
    "A2_METALS_BRK": "A2_METALS_BRK",
    "A2 METALS BRK": "A2_METALS_BRK",
    "A3_FX_FADE": "A3_FX_FADE",
    "A3 FX FADE": "A3_FX_FADE",
    "A4_FX_MAJORS_MACRO_TREND": "A4_FX_MAJORS_MACRO_TREND",
    "A4 FX MAJORS MACRO TREND": "A4_FX_MAJORS_MACRO_TREND",
    "A5_CRYPTO_PANIC_DIP": "A5_CRYPTO_PANIC_DIP",
    "A5 CRYPTO PANIC-DIP": "A5_CRYPTO_PANIC_DIP",
    "A5 CRYPTO PANIC DIP": "A5_CRYPTO_PANIC_DIP",
    "A6_INDEX_BRK": "A6_INDEX_BRK",
    "A6 INDEX BRK": "A6_INDEX_BRK",
}


def normalize_track_a_archetype(archetype_id: str) -> str:
    """Normalize Champion Track A archetype identifiers and display aliases."""
    raw = " ".join(str(archetype_id or "").strip().upper().split())
    return _TRACK_A_ARCHETYPE_ALIASES.get(raw, raw.replace(" ", "_").replace("-", "_"))


def evaluate_track_a_archetype_gate(
    *,
    symbol: str,
    archetype_id: str,
    london_gold_active: bool = False,
    active_quant_strategies: tuple[str, ...] | set[str] | frozenset[str] = (),
    holding_days: float = 0.0,
) -> tuple[bool, str]:
    """Enforce Champion Track A archetype whitelist, exclusions, and XAUUSD overlap guard."""
    norm_sym = canonical_symbol(symbol)
    canon_arch = normalize_track_a_archetype(archetype_id)
    if canon_arch in TRACK_A_EXCLUDED_ARCHETYPES:
        return False, f"excluded_archetype:{canon_arch}"
    allowed_symbols = TRACK_A_CHAMPION_ARCHETYPES.get(canon_arch)
    if allowed_symbols is None:
        return False, f"unknown_track_a_archetype:{canon_arch}"
    if norm_sym not in allowed_symbols:
        return False, f"symbol_not_allowed_for_{canon_arch}:{norm_sym}"
    active_norm = {str(s).strip().lower() for s in active_quant_strategies if s}
    if norm_sym == "XAUUSD":
        if london_gold_active or "london_gold_breakout" in active_norm:
            return False, "xauusd_london_gold_breakout_overlap"
        if canon_arch in ("A1_METALS_PB", "A2_METALS_BRK") and float(holding_days) > 1.0:
            return False, "xauusd_multiday_overlap_with_london_gold_breakout"
    return True, f"ok:{canon_arch}"


# Canonical bracket geometry by asset class (all R:R >= 1.50; zero-exception policy)
COUNCIL_BRACKET_SPECS: dict[str, tuple[str, float, float, int]] = {
    "Indices": ("H4", 3.00, 4.50, 120),
    "Metals": ("H4", 1.50, 7.50, 120),
    "Energy": ("H4", 1.50, 2.50, 120),
    "Crypto": ("H1", 1.50, 7.50, 72),
    "FX_Crosses": ("H4", 1.50, 2.50, 120),
}

# Frozen archetypes permitted per asset class (Indices/Metals/Energy/Crypto strictly LONG-only)
ASSET_CLASS_ARCHETYPES: dict[str, tuple[str, ...]] = {
    "Indices": ("A1_TREND_PB_BUY", "A3_ASIA_SWEEP_BUY", "A5_SESS_DRIFT_BUY", "A6_MOM_CONT_BUY"),
    "Metals": ("A1_TREND_PB_BUY", "A4_24H_SWEEP_BUY", "A6_MOM_CONT_BUY"),
    "Energy": ("A1_TREND_PB_BUY", "A4_24H_SWEEP_BUY", "A5_SESS_DRIFT_BUY"),
    "Crypto": ("A2_RSI2_EXT_BUY", "A4_24H_SWEEP_BUY", "A6_MOM_CONT_BUY"),
    "FX_Crosses": ("A4_24H_SWEEP_BUY", "A4_24H_SWEEP_SELL"),
}

_SUBCLUSTER_TO_ASSET_CLASS: dict[str, str] = {
    "US_EQ": "Indices",
    "EU_EQ": "Indices",
    "APAC_EQ": "Indices",
    "METALS": "Metals",
    "ENERGY": "Energy",
    "CRYPTO": "Crypto",
    "JPY_X": "FX_Crosses",
    "EUR_X": "FX_Crosses",
    "GBP_X": "FX_Crosses",
    "COMM_X": "FX_Crosses",
}

_COT_CODES_BY_ASSET_CLASS: dict[str, str] = {
    "Indices": "13874A",
    "Metals": "088691",
    "Energy": "067651",
}


def classify_council_asset_class(symbol: str) -> Optional[str]:
    """Map canonical symbol to one of the 5 Macro-Regime Council asset classes, or None."""
    norm = canonical_symbol(symbol)
    if norm == "USTEC":
        norm = "US100"
    cluster = GLOBAL_SUB_CLUSTER_MAP.get(norm)
    return _SUBCLUSTER_TO_ASSET_CLASS.get(cluster) if cluster else None


def is_us3_quiet_window_et(ts_utc: datetime) -> bool:
    """Return True during the [08:55, 09:45] ET US cash open quiet window for US100/US500/US30."""
    aware = ts_utc if ts_utc.tzinfo is not None else ts_utc.replace(tzinfo=UTC)
    et = aware.astimezone(_NY_TZ)
    mins = et.hour * 60 + et.minute
    return (8 * 60 + 55) <= mins <= (9 * 60 + 45)


def _bars_to_df(bars: list[dict[str, Any]]) -> Optional[pd.DataFrame]:
    if not bars:
        return None
    df = pd.DataFrame(bars)
    for col in ("open", "high", "low", "close"):
        if col not in df.columns:
            return None
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if df.empty or bool((df["close"] <= 0.0).any()):
        return None
    return df


def _col_series(df: pd.DataFrame, col: str) -> pd.Series:
    return pd.Series(df[col].to_numpy(dtype=float))


def _last_finite(series: pd.Series) -> Optional[float]:
    if series.empty:
        return None
    val = float(series.iloc[-1])
    return val if math.isfinite(val) else None


def _series_delta(rows: list[dict[str, Any]], key: str = "value", lookback: int = 1) -> Optional[float]:
    if len(rows) <= lookback:
        return None
    v0, v1 = rows[0].get(key), rows[lookback].get(key)
    if v0 is None or v1 is None:
        return None
    f0, f1 = float(v0), float(v1)
    if not (math.isfinite(f0) and math.isfinite(f1)):
        return None
    return f0 - f1


def _dedupe_rows_by_day(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep newest observation per UTC calendar day so intra-day scrapes never distort lookback deltas."""
    out: list[dict[str, Any]] = []
    seen_days: set[object] = set()
    for row in rows:
        raw_dt = row.get("record_date")
        if isinstance(raw_dt, datetime):
            day_key = raw_dt.astimezone(UTC).date() if raw_dt.tzinfo is not None else raw_dt.date()
            if day_key in seen_days:
                continue
            seen_days.add(day_key)
        out.append(row)
    return out


def compute_macro_regime_pillars(
    macro_snapshot: Mapping[str, Any],
    *,
    asset_class: str,
) -> dict[str, Any]:
    """Compute 5 deterministic macro pillars + exact TW/RK grounding tags from causal data."""
    metrics = macro_snapshot.get("metrics") or {}
    vix_rows = macro_snapshot.get("vix") or []
    dxy_rows = macro_snapshot.get("dxy") or []
    fg_rows = macro_snapshot.get("fear_greed") or []
    cot_rows = macro_snapshot.get("cot") or []

    tw_tags: list[str] = []
    rk_tags: list[str] = []

    # 1. Liquidity pillar (deduplicated per release day)
    liq_rows = _dedupe_rows_by_day(metrics.get("FED_NET_LIQUIDITY") or [])
    liq_delta = _series_delta(liq_rows, lookback=1)
    if liq_delta is not None and liq_delta > 0.0:
        tw_tags.append("TW_LIQUIDITY_EXPANDING")
    elif liq_delta is not None and liq_delta < -25.0:
        rk_tags.append("RK_LIQUIDITY_CONTRACTING")

    # 2. Credit pillar (canonical ICE_BOFA_HY_OAS in BPS or legacy HY_OAS in pct points)
    hy_rows = _dedupe_rows_by_day(metrics.get("ICE_BOFA_HY_OAS") or metrics.get("HY_OAS") or [])
    hy_delta = _series_delta(hy_rows, lookback=min(5, max(1, len(hy_rows) - 1)))
    hy_is_bps = bool(
        hy_rows and (str(hy_rows[0].get("unit") or "").upper() == "BPS" or float(hy_rows[0].get("value") or 0.0) > 50.0)
    )
    credit_stress_threshold = 35.0 if hy_is_bps else 0.35
    if hy_delta is not None and hy_delta <= 0.0:
        tw_tags.append("TW_CREDIT_STABLE")
    elif hy_delta is not None and hy_delta >= credit_stress_threshold:
        rk_tags.append("RK_CREDIT_STRESS")

    # 3. Volatility term-structure pillar (VIX / VIX3M + VVIX)
    vix_spot = float(vix_rows[0]["close"]) if vix_rows and vix_rows[0].get("close") else None
    vix3m_rows = metrics.get("YAHOO_VIX3M") or []
    vix3m = float(vix3m_rows[0]["value"]) if vix3m_rows and vix3m_rows[0].get("value") else None
    if vix_spot is not None and vix3m is not None and vix3m > 0.0:
        if vix_spot < vix3m and vix_spot < 22.0:
            tw_tags.append("TW_VOL_CONTANGO")
        elif vix_spot >= vix3m or vix_spot >= 28.0:
            rk_tags.append("RK_VOL_BACKWARDATION")

    # 4. Cross-asset / DXY / SPY trend pillar
    dxy_delta = _series_delta(dxy_rows, key="close", lookback=min(10, max(1, len(dxy_rows) - 1)))
    if dxy_delta is not None and dxy_delta < 0.0:
        tw_tags.append("TW_USD_SOFTENING")
    elif dxy_delta is not None and dxy_delta > 1.2:
        rk_tags.append("RK_USD_SURGE")

    spy_rows = metrics.get("YAHOO_SPY") or []
    spy_delta = _series_delta(spy_rows, lookback=min(10, max(1, len(spy_rows) - 1)))
    if spy_delta is not None and spy_delta > 0.0:
        tw_tags.append("TW_EQUITY_RISK_ON")
    elif spy_delta is not None and spy_delta < -5.0:
        rk_tags.append("RK_EQUITY_DRAWDOWN")

    # 5. Asset-specific sentiment / COT pillar
    if asset_class == "Crypto" and fg_rows:
        fg_val = float(fg_rows[0]["value"])
        if fg_val <= 35.0:
            tw_tags.append("TW_CRYPTO_FEAR_EXTREME")
        elif fg_val >= 80.0:
            rk_tags.append("RK_CRYPTO_EUPHORIA")
    elif cot_rows:
        am_l = float(cot_rows[0].get("asset_mgr_long") or 0.0)
        am_s = float(cot_rows[0].get("asset_mgr_short") or 0.0)
        if am_l > am_s:
            tw_tags.append("TW_COT_NET_LONG")
        elif am_s > am_l * 1.5 and am_s > 0.0:
            rk_tags.append("RK_COT_CROWDED_SHORT")

    tw_score = len(tw_tags)
    rk_score = len(rk_tags)
    net = tw_score - rk_score
    regime = "RISK_ON" if net >= 2 else ("RISK_OFF" if net <= -2 else "NEUTRAL")
    return {
        "macro_regime": regime,
        "macro_tailwind_score": tw_score,
        "macro_risk_score": rk_score,
        "allowed_tw_tags": tw_tags,
        "allowed_rk_tags": rk_tags,
        "vix_spot": vix_spot,
    }


def detect_council_archetype(
    symbol: str,
    asset_class: str,
    *,
    h1_bars: list[dict[str, Any]],
    h4_bars: list[dict[str, Any]],
    d1_bars: list[dict[str, Any]],
    decision_time_utc: datetime,
) -> Optional[dict[str, Any]]:
    """Detect the highest-priority frozen archetype on strictly closed H1/H4/D1 bars."""
    allowed = ASSET_CLASS_ARCHETYPES.get(asset_class)
    if not allowed:
        return None
    df_h1, df_h4, df_d1 = _bars_to_df(h1_bars), _bars_to_df(h4_bars), _bars_to_df(d1_bars)
    if df_h1 is None or df_h4 is None or df_d1 is None:
        return None
    if len(df_h1) < 30 or len(df_h4) < 30 or len(df_d1) < 25:
        return None

    atr_tf, sl_mult, tp_mult, max_hold_hours = COUNCIL_BRACKET_SPECS[asset_class]
    atr_df = df_h1 if atr_tf == "H1" else df_h4
    atr_val = _last_finite(
        compute_atr(_col_series(atr_df, "high"), _col_series(atr_df, "low"), _col_series(atr_df, "close"), period=14)
    )
    if atr_val is None or atr_val <= 0.0:
        return None

    entry_price = float(df_h1["close"].iloc[-1])
    h4_close_s = _col_series(df_h4, "close")
    h4_rsi14 = _last_finite(compute_rsi(h4_close_s, period=14))
    h4_rsi2 = _last_finite(compute_rsi(h4_close_s, period=2))
    h4_adx_s, _, _ = compute_adx(_col_series(df_h4, "high"), _col_series(df_h4, "low"), h4_close_s, period=14)
    h4_adx = _last_finite(h4_adx_s)
    h4_mas = compute_moving_averages(h4_close_s, sma_periods=(20,), ema_periods=(21, 50))
    d1_mas = compute_moving_averages(_col_series(df_d1, "close"), sma_periods=(20,), ema_periods=(21,))
    h4_ema21 = _last_finite(h4_mas["EMA_21"])
    h4_ema50 = _last_finite(h4_mas["EMA_50"])
    d1_sma20 = _last_finite(d1_mas["SMA_20"])
    if (
        h4_rsi14 is None
        or h4_rsi2 is None
        or h4_adx is None
        or h4_ema21 is None
        or h4_ema50 is None
        or d1_sma20 is None
    ):
        return None

    d1_uptrend = float(df_d1["close"].iloc[-1]) > float(d1_sma20)
    prev_6h_low = float(df_h1["low"].iloc[-7:-1].min())
    prev_24h_low = float(df_h1["low"].iloc[-25:-1].min())
    prev_24h_high = float(df_h1["high"].iloc[-25:-1].max())
    last_h1_low = float(df_h1["low"].iloc[-1])
    last_h1_high = float(df_h1["high"].iloc[-1])
    ret_6h = entry_price - float(df_h1["close"].iloc[-7])

    matched: Optional[tuple[str, str]] = None
    for arch in allowed:
        if arch == "A1_TREND_PB_BUY" and d1_uptrend and float(h4_rsi14) <= 48.0 and float(h4_adx) >= 16.0:
            matched = (arch, "BUY")
            break
        if arch == "A2_RSI2_EXT_BUY" and float(h4_rsi2) <= 15.0 and entry_price >= float(h4_ema50) * 0.92:
            matched = (arch, "BUY")
            break
        if arch == "A3_ASIA_SWEEP_BUY" and last_h1_low < prev_6h_low and entry_price > prev_6h_low:
            matched = (arch, "BUY")
            break
        if arch == "A4_24H_SWEEP_BUY" and last_h1_low < prev_24h_low and entry_price > prev_24h_low:
            matched = (arch, "BUY")
            break
        if (
            arch == "A4_24H_SWEEP_SELL"
            and asset_class == "FX_Crosses"
            and last_h1_high > prev_24h_high
            and entry_price < prev_24h_high
        ):
            matched = (arch, "SELL")
            break
        if (
            arch == "A5_SESS_DRIFT_BUY"
            and 7 <= decision_time_utc.hour <= 20
            and entry_price > float(h4_ema21)
            and ret_6h > 0.0
        ):
            matched = (arch, "BUY")
            break
        if (
            arch == "A6_MOM_CONT_BUY"
            and entry_price > float(h4_ema21) > float(h4_ema50)
            and float(h4_adx) >= 22.0
            and 52.0 <= float(h4_rsi14) <= 74.0
        ):
            matched = (arch, "BUY")
            break

    if matched is None:
        return None
    archetype_id, direction = matched
    sl_dist = atr_val * sl_mult
    tp_dist = atr_val * tp_mult
    stop_loss = entry_price - sl_dist if direction == "BUY" else entry_price + sl_dist
    take_profit = entry_price + tp_dist if direction == "BUY" else entry_price - tp_dist
    if stop_loss <= 0.0 or take_profit <= 0.0:
        return None
    return {
        "symbol": canonical_symbol(symbol),
        "asset_class": asset_class,
        "archetype_id": archetype_id,
        "direction": direction,
        "entry_price": round(entry_price, 6),
        "stop_loss": round(stop_loss, 6),
        "take_profit": round(take_profit, 6),
        "atr": round(atr_val, 6),
        "atr_tf": atr_tf,
        "max_hold_hours": max_hold_hours,
        "rsi14_h4": round(float(h4_rsi14), 2),
        "rsi2_h4": round(float(h4_rsi2), 2),
        "adx14_h4": round(float(h4_adx), 2),
    }


async def build_grounding_packet(
    *,
    symbol: str,
    decision_time_utc: datetime,
    analysis_data: AnalysisDataPort,
    macro_data: MacroDataPort,
    settings: Mapping[str, Any],
    spread_cost: Optional[float] = None,
    memory_store: Optional[MemoryStorePort] = None,
    track_a_archetype: Optional[str] = None,
    london_gold_active: bool = False,
    active_quant_strategies: tuple[str, ...] | set[str] | frozenset[str] = (),
    holding_days: float = 0.0,
    entry_price_override: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Assemble a strictly causal, fail-closed Macro-Regime Council grounding packet."""
    norm_sym = canonical_symbol(symbol)
    trading_cfg = settings.get("trading") if isinstance(settings, Mapping) else None
    is_hybrid = (
        str((trading_cfg.get("decision_mode") if isinstance(trading_cfg, Mapping) else None) or "").strip().lower()
        == "hybrid"
    )
    edge_strats = (
        (trading_cfg.get("edge_strategy") or {}).get("strategies")
        if isinstance(trading_cfg, Mapping) and isinstance(trading_cfg.get("edge_strategy"), Mapping)
        else None
    )
    lg_enabled = bool(
        isinstance(edge_strats, Mapping)
        and isinstance(edge_strats.get("london_gold_breakout"), Mapping)
        and edge_strats["london_gold_breakout"].get("enabled", False)
    )
    london_gold_reserved = bool(
        london_gold_active
        or "london_gold_breakout" in {str(s).strip().lower() for s in active_quant_strategies if s}
        or (is_hybrid and lg_enabled)
    )
    if track_a_archetype is not None:
        ta_ok, _ = evaluate_track_a_archetype_gate(
            symbol=norm_sym,
            archetype_id=track_a_archetype,
            london_gold_active=london_gold_reserved,
            active_quant_strategies=active_quant_strategies,
            holding_days=holding_days,
        )
        if not ta_ok:
            return None
    elif norm_sym == "XAUUSD" and london_gold_reserved:
        return None

    vix_rows: list[Any] = []
    dxy_rows: list[Any] = []
    if is_hybrid:
        from monika.application.analysis.calculators._track_a_champion_detector import (
            TRACK_A_UNIVERSE,
            detect_track_a_champion_setup,
        )

        if norm_sym not in TRACK_A_UNIVERSE:
            return None
        d1_bars = await analysis_data.get_ohlcv_bars(norm_sym, "D1", limit=230, closed_before=decision_time_utc)
        dxy_rows = await macro_data.get_latest_dxy(limit=55, as_of=decision_time_utc)
        vix_rows = await macro_data.get_vix_series(limit=20, as_of=decision_time_utc)
        setup = detect_track_a_champion_setup(
            norm_sym,
            d1_bars=d1_bars,
            dxy_vals=_extract_finite_series(dxy_rows),
            vix_vals=_extract_finite_series(vix_rows),
            entry_price_override=entry_price_override,
            london_gold_reserved=london_gold_reserved,
        )
        if setup is None:
            return None
        ta_ok, _ = evaluate_track_a_archetype_gate(
            symbol=norm_sym,
            archetype_id=str(setup["archetype_id"]),
            london_gold_active=london_gold_reserved,
            active_quant_strategies=active_quant_strategies,
            holding_days=holding_days,
        )
        if not ta_ok:
            return None
        asset_class = str(setup["asset_class"])
    else:
        asset_class = classify_council_asset_class(norm_sym)
        if asset_class is None:
            return None
        if norm_sym in US3_INDEX_SYMBOLS and is_us3_quiet_window_et(decision_time_utc):
            return None

        h1_bars = await analysis_data.get_ohlcv_bars(norm_sym, "H1", limit=60, closed_before=decision_time_utc)
        h4_bars = await analysis_data.get_ohlcv_bars(norm_sym, "H4", limit=80, closed_before=decision_time_utc)
        d1_bars = await analysis_data.get_ohlcv_bars(norm_sym, "D1", limit=40, closed_before=decision_time_utc)
        setup = detect_council_archetype(
            norm_sym,
            asset_class,
            h1_bars=h1_bars,
            h4_bars=h4_bars,
            d1_bars=d1_bars,
            decision_time_utc=decision_time_utc,
        )
        if setup is None:
            return None

    p_cal = lookup_server_win_prob(asset_class, setup["archetype_id"])
    if p_cal is None:
        return None

    if spread_cost is not None:
        eff_spread = float(spread_cost)
    else:
        fric = default_friction_for_symbol(norm_sym)
        spec = get_instrument_spec(norm_sym)
        pip_sz = float(spec.pip_size) if spec is not None and spec.pip_size > 0 else 0.0001
        eff_spread = float(fric.get("spread_pips", 1.5)) * pip_sz
    tp_dist = abs(setup["take_profit"] - setup["entry_price"])
    max_ratio_raw = settings.get("trading", {}).get("risk", {}).get("max_spread_to_tp_ratio")
    if max_ratio_raw is None:
        max_ratio_raw = DEFAULT_MAX_SPREAD_TO_TP_RATIO
    spread_ok, _ = validate_spread_to_tp_ratio(
        spread_cost=eff_spread,
        tp_distance=tp_dist,
        max_ratio=Decimal(str(max_ratio_raw)),
    )
    precedents: list[dict[str, Any]] = []
    if memory_store is not None:
        precedents = await memory_store.list_settled_council_precedents(
            asset_class=asset_class,
            archetype=setup["archetype_id"],
            closed_before_utc=decision_time_utc,
            limit=20,
        )
    prec_wins = sum(1 for p in precedents if p.get("was_profitable"))
    prec_losses = len(precedents) - prec_wins
    ev_ok, _ = validate_ev_positive_rr(
        entry_price=setup["entry_price"],
        stop_loss=setup["stop_loss"],
        take_profit=setup["take_profit"],
        direction=setup["direction"],
        spread_cost=eff_spread,
        asset_class=asset_class,
        archetype_id=setup["archetype_id"],
        settings=dict(settings),
        source_strategy_id=MACRO_COUNCIL_STRATEGY_ID,
        live_wins=prec_wins,
        live_losses=prec_losses,
    )
    if not spread_ok or not ev_ok:
        return None

    metrics = await macro_data.get_macro_metrics_by_type(
        [
            "FED_NET_LIQUIDITY",
            "ICE_BOFA_HY_OAS",
            "HY_OAS",
            "YAHOO_VIX3M",
            "YAHOO_VVIX",
            "YAHOO_SPY",
            "YAHOO_TLT",
            "YAHOO_SMH",
        ],
        per_type_limit=25,
        as_of=decision_time_utc,
    )
    vix_rows = vix_rows or await macro_data.get_vix_series(limit=20, as_of=decision_time_utc)
    dxy_rows = dxy_rows or await macro_data.get_latest_dxy(limit=20, as_of=decision_time_utc)
    fg_rows = (
        await macro_data.get_fear_greed_series(limit=10, as_of=decision_time_utc) if asset_class == "Crypto" else []
    )
    cot_code = _COT_CODES_BY_ASSET_CLASS.get(asset_class)
    cot_rows = (
        await macro_data.get_cot_reports(cot_code, limit=4, as_of=decision_time_utc, publication_lag_days=3)
        if cot_code
        else []
    )
    pillars = compute_macro_regime_pillars(
        {"metrics": metrics, "vix": vix_rows, "dxy": dxy_rows, "fear_greed": fg_rows, "cot": cot_rows},
        asset_class=asset_class,
    )
    news_4h = await macro_data.has_upcoming_high_impact_event(
        get_symbol_currencies(norm_sym),
        decision_time_utc,
        horizon_hours=4.0,
    )
    hard_veto = bool(news_4h and pillars["macro_regime"] == "RISK_OFF")
    trail_ov = (
        {
            "mode": str(setup["exit_mode"]),
            "trail_mult": 2.2,
            "trail_trigger_r": 1.5,
            "max_hold_days": int(setup.get("max_hold_days", 15)),
        }
        if setup.get("exit_mode")
        else build_macro_council_exit_override(asset_class)
    )
    return {
        **setup,
        **pillars,
        "p_cal": float(p_cal),
        "spread_cost": round(eff_spread, 6),
        "ev_positive": True,
        "news_blackout_4h": news_4h,
        "hard_veto": hard_veto,
        "precedents_count": len(precedents),
        "precedents_win_rate": round(prec_wins / len(precedents), 4) if precedents else None,
        "live_wins": prec_wins,
        "live_losses": prec_losses,
        "trailing_override": trail_ov,
        "decision_time_utc": decision_time_utc.isoformat(),
    }


def _extract_finite_series(rows: Any, keys: tuple[str, ...] = ("close", "value")) -> list[float]:
    """Extract finite positive scalar floats preserving repository newest-first ordering."""
    if not isinstance(rows, list):
        return []
    ordered = list(rows)
    if len(ordered) >= 2 and isinstance(ordered[0], Mapping) and isinstance(ordered[-1], Mapping):
        t0 = ordered[0].get("record_date") or ordered[0].get("date") or ordered[0].get("timestamp")
        t1 = ordered[-1].get("record_date") or ordered[-1].get("date") or ordered[-1].get("timestamp")
        if t0 is not None and t1 is not None and str(t0) < str(t1):
            ordered.reverse()
    out: list[float] = []
    for row in ordered:
        if not isinstance(row, Mapping):
            continue
        for key in keys:
            raw = row.get(key)
            if raw is None or isinstance(raw, bool):
                continue
            try:
                val = float(raw)
            except ValueError, TypeError:
                continue
            if math.isfinite(val) and val > 0.0:
                out.append(val)
                break
    return out


async def evaluate_macro_intermarket_gate(
    *,
    symbol: str,
    strategy_id: str,
    as_of: datetime,
    macro_data: Optional[MacroDataPort],
    vix_max: Optional[float] = None,
    vix_strict_lt: bool = False,
    spx_close: Optional[float] = None,
    spx_sma50: Optional[float] = None,
    spx_sma200: Optional[float] = None,
    require_spx_above_sma50: bool = False,
    require_spx_above_sma200: bool = False,
    require_dxy_soft: bool = False,
    dxy_sma50_ratio_max: float = 1.015,
    check_earnings_blackout: bool = False,
    earnings_window_hours: float = 24.0,
    check_tier1_macro_blackout: bool = True,
    macro_blackout_hours: float = 2.0,
    fail_closed_on_missing_port: bool = True,
) -> tuple[bool, str, dict[str, Any]]:
    """Fail-closed intermarket macro & blackout gate shared across S1-S5 live and backtest paths."""
    import asyncio

    utc_dt = as_of.replace(tzinfo=UTC) if as_of.tzinfo is None else as_of.astimezone(UTC)
    norm_sym = canonical_symbol(symbol)
    telemetry: dict[str, Any] = {"symbol": norm_sym, "strategy_id": strategy_id, "as_of_utc": utc_dt.isoformat()}

    if require_spx_above_sma50:
        if (
            spx_close is None
            or spx_sma50 is None
            or not (math.isfinite(spx_close) and math.isfinite(spx_sma50))
            or spx_close <= 0.0
            or spx_sma50 <= 0.0
        ):
            return False, "us500_sma50_unavailable_fail_closed", telemetry
        telemetry["us500_close"] = round(spx_close, 2)
        telemetry["us500_sma50"] = round(spx_sma50, 2)
        if spx_close <= spx_sma50:
            return False, f"us500_below_sma50:{spx_close:.2f}<={spx_sma50:.2f}", telemetry

    if require_spx_above_sma200:
        if (
            spx_close is None
            or spx_sma200 is None
            or not (math.isfinite(spx_close) and math.isfinite(spx_sma200))
            or spx_close <= 0.0
            or spx_sma200 <= 0.0
        ):
            return False, "us500_sma200_unavailable_fail_closed", telemetry
        telemetry["us500_close"] = round(spx_close, 2)
        telemetry["us500_sma200"] = round(spx_sma200, 2)
        if spx_close <= spx_sma200:
            return False, f"us500_below_sma200:{spx_close:.2f}<={spx_sma200:.2f}", telemetry

    if macro_data is None:
        if fail_closed_on_missing_port:
            return False, "macro_data_port_unavailable_fail_closed", telemetry
        telemetry["macro_port"] = "bypassed"
        return True, "ok:macro_port_bypassed", telemetry

    try:
        if check_earnings_blackout or is_equity_cfd_symbol(symbol) or is_equity_cfd_symbol(norm_sym):
            earn_blk = await macro_data.has_active_earnings_blackout(
                norm_sym, utc_dt, window_hours=earnings_window_hours
            )
            telemetry["eq_earn_blackout"] = bool(earn_blk)
            if earn_blk:
                return False, f"eq_earn_blackout:{norm_sym}", telemetry

        if check_tier1_macro_blackout:
            curs = list(dict.fromkeys([c for c in get_symbol_currencies(norm_sym) if c and c != "EQ_EARN"] or ["USD"]))
            macro_blk = await macro_data.has_upcoming_high_impact_event(
                curs, utc_dt, horizon_hours=macro_blackout_hours
            )
            telemetry["tier1_macro_blackout"] = bool(macro_blk)
            if macro_blk:
                return False, f"tier1_macro_blackout:{','.join(curs)}", telemetry

        if vix_max is not None:
            vix_rows = await macro_data.get_vix_series(limit=5, as_of=utc_dt)
            vix_vals = _extract_finite_series(vix_rows)
            if not vix_vals:
                return False, "vix_unavailable_fail_closed", telemetry
            vix_val = vix_vals[0]
            telemetry["vix"] = round(vix_val, 3)
            if (vix_val >= vix_max) if vix_strict_lt else (vix_val > vix_max):
                op_str = ">=" if vix_strict_lt else ">"
                return False, f"vix_blocked:{vix_val:.2f}{op_str}{vix_max:.2f}", telemetry

        if require_dxy_soft and norm_sym.endswith("USD"):
            dxy_rows = await macro_data.get_latest_dxy(limit=55, as_of=utc_dt)
            dxy_vals = _extract_finite_series(dxy_rows)
            if len(dxy_vals) < 50:
                return False, f"dxy_sma50_insufficient_fail_closed:{len(dxy_vals)}", telemetry
            dxy_last = dxy_vals[0]
            dxy_sma50 = sum(dxy_vals[:50]) / 50.0
            telemetry["dxy"] = round(dxy_last, 3)
            telemetry["dxy_sma50"] = round(dxy_sma50, 3)
            if dxy_last > dxy_sma50_ratio_max * dxy_sma50:
                return (
                    False,
                    f"dxy_headwind:{dxy_last:.2f}>{dxy_sma50_ratio_max:.3f}*SMA50({dxy_sma50:.2f})",
                    telemetry,
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return False, f"macro_intermarket_gate_error_fail_closed:{type(exc).__name__}", telemetry

    return True, "ok", telemetry
