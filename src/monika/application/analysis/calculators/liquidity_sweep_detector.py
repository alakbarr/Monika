import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.validation.indicator_sanitizer import safe_float
from monika.domain.entities.payload_contracts import LiquiditySweepContext
from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.LiquiditySweep")


async def _confirm_with_volume(session: Any, symbol: str, sweep_bar: dict) -> bool:
    repo = get_analysis_data_port(session)
    recent_bars = (
        await repo.get_ohlcv_bars_window(symbol, "H1", end_time=sweep_bar["timestamp"], limit=20, ascending=False)
        if repo is not None
        else []
    )
    recent = [b.get("volume", 0.0) for b in recent_bars]
    sweep_vol = float(safe_float(sweep_bar.get("volume", 0.0), 0.0) or 0.0)
    if len(recent) < 10 or sweep_vol == 0.0:
        return True

    clean_recent: list[float] = [float(safe_float(v, 0.0) or 0.0) for v in recent]
    avg_vol = sum(clean_recent) / len(clean_recent)
    return sweep_vol >= avg_vol * 1.3


async def _get_asian_session_range(
    session: Any, symbol: str, settings: dict, as_of: Optional[datetime] = None
) -> dict | None:
    from monika.core.config.settings import get_edge_strategy_config

    cfg = get_edge_strategy_config(settings, "liquidity_sweep")
    start_h = int(cfg.get("asian_session_start_utc", 0))
    end_h = int(cfg.get("asian_session_end_utc", 8))
    now = as_of or clock.now()
    today_start = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
    today_end = now.replace(hour=end_h, minute=0, second=0, microsecond=0)
    if start_h > end_h:
        # Overnight session
        if now < today_end:
            session_start = today_start - timedelta(days=1)
            session_end = now
        elif now < today_start:
            session_end = today_end
            session_start = today_start - timedelta(days=1)
        else:
            session_start = today_start
            session_end = now
    else:
        if now < today_start:
            # Before Asian session today: use yesterday's completed session
            session_end = today_end - timedelta(days=1)
            session_start = today_start - timedelta(days=1)
        elif now < today_end:
            # Inside Asian session: use today's session range formed so far
            session_start = today_start
            session_end = now
        else:
            # After Asian session today: use today's completed session
            session_start = today_start
            session_end = today_end
    repo = get_analysis_data_port(session)
    bars = (
        await repo.get_ohlcv_bars_window(
            symbol, "H1", start_time=session_start, end_time=session_end, as_of=as_of, limit=None, ascending=True
        )
        if repo is not None
        else []
    )
    if len(bars) < 4:
        return None
    h_val = max(b["high"] for b in bars)
    l_val = min(b["low"] for b in bars)
    return {
        "session_start": session_start,
        "session_end": session_end,
        "high": h_val,
        "low": l_val,
        "asian_high": h_val,
        "asian_low": l_val,
    }


async def detect_liquidity_sweep(
    session: Any,
    symbol: str,
    settings: dict,
    as_of: Optional[datetime] = None,
    timeframe: str = "H1",
    mode: str = "auto",
) -> LiquiditySweepContext:
    result: LiquiditySweepContext = {
        "symbol": symbol,
        "timeframe": timeframe,
        "sweep_detected": False,
        "sweep_direction": None,
        "structure_confirmed": False,
        "valid_for_direction": None,
        "reasons": [],
    }
    from monika.core.config.settings import get_edge_strategy_config

    cfg = get_edge_strategy_config(settings, "liquidity_sweep")
    if not cfg.get("enabled", True):
        result["reasons"].append("disabled_in_settings")
        return result

    asian = None
    if timeframe == "H1" and mode != "swing_sweep":
        asian = await _get_asian_session_range(session, symbol, settings, as_of=as_of)

    repo = get_analysis_data_port(session)
    if not asian:
        # Swing High / Swing Low sweep fallback for arbitrary timeframes (e.g. H4, D1, M15)
        recent_desc = (
            await repo.get_ohlcv_bars_window(symbol, timeframe, as_of=(as_of or clock.now()), limit=30, ascending=False)
            if repo is not None
            else []
        )
        recent_bars = list(reversed(recent_desc))
        if len(recent_bars) < 10:
            result["reasons"].append(f"insufficient_{timeframe}_history")
            return result

        # Look at recent 15 bars swing vs latest 3 bars
        lookback_bars = recent_bars[:-3]
        test_bars = recent_bars[-3:]
        ref_high = max(b["high"] for b in lookback_bars)
        ref_low = min(b["low"] for b in lookback_bars)

        sweep_bar, sweep_direction = None, None
        for bar in test_bars:
            if bar["high"] > ref_high and bar["close"] < ref_high:
                sweep_bar, sweep_direction = bar, "sell_side"
                break
            if bar["low"] < ref_low and bar["close"] > ref_low:
                sweep_bar, sweep_direction = bar, "buy_side"
                break

        if sweep_bar is None:
            result["reasons"].append("no_swing_sweep_detected")
            result["reference_high"], result["reference_low"] = ref_high, ref_low
            return result

        sweep_price = sweep_bar["high"] if sweep_direction == "sell_side" else sweep_bar["low"]
        sweep_ts_raw = sweep_bar["timestamp"]
        result.update(
            sweep_detected=True,
            sweep_direction=sweep_direction,
            sweep_time=sweep_ts_raw.isoformat() if hasattr(sweep_ts_raw, "isoformat") else str(sweep_ts_raw),
            sweep_price=sweep_price,
            reference_high=ref_high,
            reference_low=ref_low,
            structure_confirmed=True,
            valid_for_direction="sell" if sweep_direction == "sell_side" else "buy",
        )
        return result

    post_bars = (
        await repo.get_ohlcv_bars_window(
            symbol, "H1", start_time=asian["session_end"], as_of=as_of, limit=None, ascending=True
        )
        if repo is not None
        else []
    )
    if not post_bars:
        result["reasons"].append("no_post_session_bars_yet")
        return result

    now_ref = as_of or clock.now()
    if now_ref.tzinfo is None:
        now_ref = now_ref.replace(tzinfo=timezone.utc)

    sweep_bar, sweep_direction = None, None
    expired_sweep_ts = None
    for bar in post_bars:
        # Ensure candle is confirmed closed (candle start + 1 hour <= now_ref)
        bar_ts = bar["timestamp"]
        b_ts = bar_ts.replace(tzinfo=timezone.utc) if bar_ts.tzinfo is None else bar_ts
        if b_ts + timedelta(hours=1) > now_ref:
            continue

        cand_dir = None
        if bar["high"] > asian["high"] and bar["close"] < asian["high"]:
            cand_dir = "sell_side"  # swept buy-stops -> bearish reversal expected
        elif bar["low"] < asian["low"] and bar["close"] > asian["low"]:
            cand_dir = "buy_side"  # swept sell-stops -> bullish reversal expected

        if cand_dir is not None:
            if (now_ref - b_ts) <= timedelta(hours=12):
                sweep_bar, sweep_direction = bar, cand_dir
            else:
                expired_sweep_ts = b_ts

    result["asian_high"], result["asian_low"] = asian["high"], asian["low"]
    if sweep_bar is None:
        if expired_sweep_ts is not None:
            result["reasons"].append(
                f"sweep_detected_but_expired ({((now_ref - expired_sweep_ts).total_seconds() / 3600):.1f}h old > 12.0h TTL)"
            )
        else:
            result["reasons"].append("no_confirmed_sweep_this_session")
        return result

    sweep_ts_raw = sweep_bar["timestamp"]
    sweep_price = sweep_bar["high"] if sweep_direction == "sell_side" else sweep_bar["low"]
    result.update(
        sweep_detected=True,
        sweep_direction=sweep_direction,
        sweep_time=sweep_ts_raw.isoformat(),
        sweep_price=sweep_price,
    )

    expected_bias = "sell" if sweep_direction == "sell_side" else "buy"
    ob_dir = "bearish" if sweep_direction == "sell_side" else "bullish"

    smc = (
        await repo.get_active_smc_zones(
            symbol, ["M15", "H1", "H4"], as_of=as_of, formed_after=sweep_ts_raw, direction=ob_dir, limit=1
        )
        if repo is not None
        else {}
    )
    confirming_break = bool(smc.get("structure_breaks"))
    confirming_ob = bool(smc.get("order_blocks"))
    confirming_fvg = bool(smc.get("fvg_zones"))

    confirming = confirming_break or confirming_ob or confirming_fvg
    basis = (
        "ChoCH/BOS" if confirming_break else ("Order Block" if confirming_ob else ("FVG" if confirming_fvg else None))
    )

    if not confirming:
        # Candle-based structural shift fallback on closed candles only (fail closed if unconfirmed)
        closed_post_sweep = [
            b
            for b in post_bars
            if b["timestamp"] >= sweep_ts_raw
            and (
                (b["timestamp"].replace(tzinfo=timezone.utc) if b["timestamp"].tzinfo is None else b["timestamp"])
                + timedelta(hours=1)
                <= now_ref
            )
        ]
        latest_bar = closed_post_sweep[-1]
        if sweep_direction == "sell_side" and latest_bar["close"] < sweep_bar["low"]:
            confirming = True
            basis = "Candle ChoCH (Close Below Sweep Low)"
        elif sweep_direction == "buy_side" and latest_bar["close"] > sweep_bar["high"]:
            confirming = True
            basis = "Candle ChoCH (Close Above Sweep High)"

    volume_confirmed = await _confirm_with_volume(session, symbol, sweep_bar)
    if not confirming:
        result.update(
            structure_confirmed=False,
            valid_for_direction=None,
            confirming_structure=None,
            volume_confirmed=volume_confirmed,
        )
        result["reasons"].append("sweep_unconfirmed_awaiting_choch")
        return result

    result.update(
        structure_confirmed=True,
        valid_for_direction=expected_bias,
        confirming_structure=basis,
        volume_confirmed=volume_confirmed,
    )
    result["reasons"].append(
        f"{sweep_direction} sweep @ {sweep_price:.5f} confirmed by {basis} -> {expected_bias.upper()}"
    )
    if not volume_confirmed:
        result["reasons"].append("Sweep not volume-confirmed (< 1.3x avg H1 volume) — reduced confidence")
    return result
