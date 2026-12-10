# ==============================================================================
# File: application/analysis/tools/handlers/mt5_trader_toolkit.py
# ==============================================================================

"""Tool handlers for the 5-tool MT5-native Trader Completeness Toolkit."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

import numpy as np

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.application.bootstrap import resolve_port
from monika.domain.ports.backtest_port import get_backtest_data_port
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

_PROP_PRESETS: dict[str, dict[str, object]] = {
    "ftmo": {
        "max_daily_dd_pct": 5.0,
        "max_total_dd_pct": 10.0,
        "trailing_dd": False,
        "consistency_cap_pct": 30.0,
        "min_trading_days": 4,
        "phase1_target_pct": 10.0,
        "phase2_target_pct": 5.0,
    },
    "fundednext": {
        "max_daily_dd_pct": 5.0,
        "max_total_dd_pct": 10.0,
        "trailing_dd": False,
        "consistency_cap_pct": 30.0,
        "min_trading_days": 5,
        "phase1_target_pct": 8.0,
        "phase2_target_pct": 5.0,
    },
    "the5ers": {
        "max_daily_dd_pct": 5.0,
        "max_total_dd_pct": 10.0,
        "trailing_dd": True,
        "consistency_cap_pct": 30.0,
        "min_trading_days": 3,
        "phase1_target_pct": 8.0,
        "phase2_target_pct": 5.0,
    },
}


def _f(val: object, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).strip())
    except ValueError:
        return default


def _i(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    try:
        return int(str(val).strip())
    except ValueError:
        return default


def _parse_utc(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _session_for_utc(dt: datetime | None) -> str:
    if dt is None:
        return "Unknown"
    hr = dt.hour
    if 0 <= hr < 7:
        return "Asia"
    if 7 <= hr < 13:
        return "London"
    if 13 <= hr < 21:
        return "NY"
    return "OffHours"


async def _resolve_deals(args: dict[str, object], *, days: int) -> list[dict[str, object]]:
    raw = args.get("deals")
    if isinstance(raw, list):
        return [d for d in raw if isinstance(d, dict)]
    try:
        store = resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)
        since = datetime.now(timezone.utc) - timedelta(days=max(1, days))
        async with store.open_tx() as tx:
            rows = await store.list_closed_positions_since(tx=tx, cutoff=since)
        return [dict(r) for r in rows if isinstance(r, dict)]
    except Exception:
        return []


async def handle_audit_mt5_execution_quality(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    """Audit slippage by symbol/session, commission+swap %, Wednesday triple-swap, and ECN vs Standard."""
    _ = session, kwargs
    deals = await _resolve_deals(args, days=max(1, _i(args.get("days"), 30)))
    if not deals:
        return {
            "status": "empty",
            "deal_count": 0,
            "message": "Tidak ada data deal MT5 untuk diaudit.",
        }

    slip_by_symbol: dict[str, list[float]] = defaultdict(list)
    slip_by_session: dict[str, list[float]] = defaultdict(list)
    total_commission = 0.0
    total_swap = 0.0
    gross_profit = 0.0
    total_lots = 0.0
    wed_triple_count = 0
    wed_swap_usd = 0.0
    std_cost_usd = 0.0
    ecn_cost_usd = 0.0

    for deal in deals:
        sym = str(deal.get("symbol") or "UNKNOWN").upper()
        dt = _parse_utc(deal.get("time_utc") or deal.get("close_time") or deal.get("timestamp"))
        sess = _session_for_utc(dt)
        slip = _f(deal.get("slippage_pips"), 0.0)
        slip_by_symbol[sym].append(slip)
        slip_by_session[sess].append(slip)

        comm = _f(deal.get("commission"), 0.0)
        swap = _f(deal.get("swap"), 0.0)
        profit = _f(deal.get("profit"), 0.0)
        lots = max(0.0, _f(deal.get("lots") or deal.get("volume"), 0.0))

        total_commission += comm
        total_swap += swap
        if profit > 0.0:
            gross_profit += profit
        total_lots += lots

        if dt is not None and dt.weekday() == 2 and swap != 0.0:
            wed_triple_count += 1
            wed_swap_usd += swap

        std_spread = _f(deal.get("standard_spread_pips"), 1.2)
        ecn_spread = _f(deal.get("ecn_raw_spread_pips"), 0.2)
        pip_value_per_lot = _f(deal.get("pip_value_per_lot"), 10.0)
        std_cost_usd += lots * std_spread * pip_value_per_lot
        ecn_cost_usd += lots * (ecn_spread * pip_value_per_lot + 7.0)

    friction_pct = (
        round(((abs(total_commission) + abs(total_swap)) / gross_profit) * 100.0, 2) if gross_profit > 0 else 0.0
    )
    ecn_savings = round(std_cost_usd - ecn_cost_usd, 2)

    return {
        "status": "success",
        "deal_count": len(deals),
        "total_lots": round(total_lots, 2),
        "avg_slippage_by_symbol": {k: round(sum(v) / len(v), 3) for k, v in sorted(slip_by_symbol.items())},
        "avg_slippage_by_session": {k: round(sum(v) / len(v), 3) for k, v in sorted(slip_by_session.items())},
        "total_commission_usd": round(total_commission, 2),
        "total_swap_usd": round(total_swap, 2),
        "gross_profit_usd": round(gross_profit, 2),
        "commission_plus_swap_pct_of_gross_profit": friction_pct,
        "wednesday_triple_swap_deals": wed_triple_count,
        "wednesday_triple_swap_usd": round(wed_swap_usd, 2),
        "ecn_vs_standard": {
            "standard_estimated_cost_usd": round(std_cost_usd, 2),
            "ecn_estimated_cost_usd": round(ecn_cost_usd, 2),
            "ecn_savings_usd": ecn_savings,
            "recommended_account": "ECN" if ecn_savings > 0 else "STANDARD",
        },
    }


def _bucket_stats(rows: list[dict[str, object]]) -> dict[str, object]:
    wins = sum(1 for r in rows if _f(r.get("profit")) > 0.0)
    net = sum(_f(r.get("profit")) for r in rows)
    return {
        "trades": len(rows),
        "win_rate_pct": round((wins / len(rows)) * 100.0, 2) if rows else 0.0,
        "net_pnl_usd": round(net, 2),
    }


async def handle_run_behavioral_discipline_audit(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    """Audit merged bot + manual MT5 deals for discipline leaks, time edge, and MAE/MFE tuning."""
    _ = session, kwargs
    deals = await _resolve_deals(args, days=max(1, _i(args.get("days"), 30)))
    if not deals:
        return {"status": "empty", "deal_count": 0, "message": "Tidak ada deal MT5 untuk audit perilaku."}

    max_per_day = max(1, _i(args.get("max_trades_per_day"), 6))
    revenge_mins = max(1, _i(args.get("revenge_window_minutes"), 15))

    ordered = sorted(
        deals,
        key=lambda d: (
            _parse_utc(d.get("open_time") or d.get("time_utc") or d.get("timestamp"))
            or datetime.min.replace(tzinfo=timezone.utc)
        ),
    )

    revenge_trades: list[dict[str, object]] = []
    day_counts: dict[str, int] = defaultdict(int)
    by_weekday: dict[str, list[dict[str, object]]] = defaultdict(list)
    by_session: dict[str, list[dict[str, object]]] = defaultdict(list)
    by_wib_hour: dict[str, list[dict[str, object]]] = defaultdict(list)
    by_side: dict[str, list[dict[str, object]]] = defaultdict(list)
    win_maes: list[float] = []
    win_mfes: list[float] = []

    max_consec_losses = 0
    cur_losses = 0
    prev_loss_close: datetime | None = None
    prev_loss_lots = 0.0

    weekdays = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    for deal in ordered:
        open_dt = _parse_utc(deal.get("open_time") or deal.get("time_utc") or deal.get("timestamp"))
        close_dt = _parse_utc(deal.get("close_time") or deal.get("time_utc")) or open_dt
        pnl = _f(deal.get("profit"), 0.0)
        lots = _f(deal.get("lots") or deal.get("volume"), 0.0)
        side = str(deal.get("direction") or deal.get("side") or "BUY").upper()

        if open_dt is not None:
            day_counts[open_dt.date().isoformat()] += 1
            by_weekday[weekdays[open_dt.weekday()]].append(deal)
            by_session[_session_for_utc(open_dt)].append(deal)
            wib_hr = (open_dt.hour + 7) % 24
            by_wib_hour[f"{wib_hr:02d}:00 WIB"].append(deal)

            if prev_loss_close is not None:
                delta_min = (open_dt - prev_loss_close).total_seconds() / 60.0
                if 0.0 <= delta_min < revenge_mins and lots > prev_loss_lots:
                    revenge_trades.append(
                        {
                            "symbol": str(deal.get("symbol") or ""),
                            "minutes_after_sl": round(delta_min, 2),
                            "prev_lots": prev_loss_lots,
                            "new_lots": lots,
                        }
                    )

        by_side["LONG" if side in ("BUY", "LONG") else "SHORT"].append(deal)
        if pnl < 0.0:
            cur_losses += 1
            max_consec_losses = max(max_consec_losses, cur_losses)
            prev_loss_close = close_dt
            prev_loss_lots = lots
        else:
            cur_losses = 0
            prev_loss_close = None
            mae = _f(deal.get("mae_pips"), -1.0)
            mfe = _f(deal.get("mfe_pips"), -1.0)
            if mae >= 0.0:
                win_maes.append(mae)
            if mfe >= 0.0:
                win_mfes.append(mfe)

    overtrading_days = [{"date": d, "trades": c} for d, c in sorted(day_counts.items()) if c > max_per_day]
    mae_q75 = round(float(np.percentile(win_maes, 75)), 2) if win_maes else None
    mfe_q75 = round(float(np.percentile(win_mfes, 75)), 2) if win_mfes else None

    return {
        "status": "success",
        "deal_count": len(ordered),
        "revenge_trading_count": len(revenge_trades),
        "revenge_trades": revenge_trades,
        "overtrading_days": overtrading_days,
        "max_consecutive_losses": max_consec_losses,
        "breakdown_weekday": {k: _bucket_stats(v) for k, v in by_weekday.items()},
        "breakdown_session": {k: _bucket_stats(v) for k, v in by_session.items()},
        "breakdown_hour_wib": {k: _bucket_stats(v) for k, v in sorted(by_wib_hour.items())},
        "breakdown_long_vs_short": {k: _bucket_stats(v) for k, v in by_side.items()},
        "mae_mfe_tuning": {
            "suggested_sl_pips_q75_winner_mae": mae_q75,
            "suggested_tp_pips_q75_winner_mfe": mfe_q75,
        },
    }


def _mc_pass_probability(
    returns_pct: list[float],
    *,
    target_pct: float,
    max_total_dd_pct: float,
    n_sims: int = 1000,
    horizon_trades: int = 40,
) -> float:
    if not returns_pct:
        return 0.0
    rng = np.random.default_rng(42)
    arr = np.asarray(returns_pct, dtype=np.float64)
    passed = 0
    for _ in range(n_sims):
        sample = rng.choice(arr, size=horizon_trades, replace=True)
        equity = 100.0
        peak = 100.0
        hit_target = False
        busted = False
        for r in sample:
            equity *= 1.0 + (r / 100.0)
            peak = max(peak, equity)
            dd_pct = ((peak - equity) / peak) * 100.0 if peak > 0 else 100.0
            if dd_pct >= max_total_dd_pct:
                busted = True
                break
            if equity >= 100.0 + target_pct:
                hit_target = True
                break
        if hit_target and not busted:
            passed += 1
    return round(passed / n_sims, 4)


async def handle_evaluate_prop_firm_readiness(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    """Evaluate prop-firm DD headroom, 30% consistency rule, min days, news compliance, and MC pass odds."""
    _ = session, kwargs
    preset_name = str(args.get("preset") or "ftmo").strip().lower()
    rules = dict(_PROP_PRESETS.get(preset_name, _PROP_PRESETS["ftmo"]))
    raw_custom_rules = args.get("custom_rules")
    if preset_name == "custom" and isinstance(raw_custom_rules, dict):
        rules.update(raw_custom_rules)

    init_bal = max(1.0, _f(args.get("initial_balance"), 100000.0))
    cur_eq = _f(args.get("current_equity"), init_bal)
    hwm = max(init_bal, _f(args.get("high_water_mark"), init_bal))
    daily_start = max(1.0, _f(args.get("daily_start_equity"), cur_eq))

    max_daily_dd = _f(rules.get("max_daily_dd_pct"), 5.0)
    max_total_dd = _f(rules.get("max_total_dd_pct"), 10.0)
    trailing = bool(rules.get("trailing_dd", False))
    consistency_cap = _f(rules.get("consistency_cap_pct"), 30.0)
    min_days = max(1, _i(rules.get("min_trading_days"), 4))

    daily_dd_pct = round(max(0.0, (daily_start - cur_eq) / daily_start * 100.0), 2)
    ref_total = hwm if trailing else init_bal
    total_dd_pct = round(max(0.0, (ref_total - cur_eq) / ref_total * 100.0), 2)

    deals = await _resolve_deals(args, days=60)
    daily_pnl: dict[str, float] = defaultdict(float)
    returns_pct: list[float] = []
    raw_news = args.get("news_events")
    news_list = raw_news if isinstance(raw_news, list) else []
    news_times = [dt for ev in news_list if isinstance(ev, dict) and (dt := _parse_utc(ev.get("time_utc"))) is not None]
    news_violations = 0

    for deal in deals:
        pnl = _f(deal.get("profit"), 0.0)
        returns_pct.append((pnl / init_bal) * 100.0)
        dt = _parse_utc(deal.get("open_time") or deal.get("time_utc"))
        if dt is not None:
            daily_pnl[dt.date().isoformat()] += pnl
            if any(abs((dt - nt).total_seconds()) <= 120.0 for nt in news_times):
                news_violations += 1

    total_profit = sum(daily_pnl.values())
    best_day_profit = max(daily_pnl.values(), default=0.0)
    best_day_share_pct = round((best_day_profit / total_profit) * 100.0, 2) if total_profit > 0 else 0.0
    trading_days_done = len(daily_pnl)

    p1_prob = _mc_pass_probability(
        returns_pct, target_pct=_f(rules.get("phase1_target_pct"), 10.0), max_total_dd_pct=max_total_dd
    )
    p2_prob = _mc_pass_probability(
        returns_pct, target_pct=_f(rules.get("phase2_target_pct"), 5.0), max_total_dd_pct=max_total_dd
    )

    return {
        "status": "success",
        "preset": preset_name,
        "daily_dd_pct": daily_dd_pct,
        "daily_dd_headroom_pct": round(max(0.0, max_daily_dd - daily_dd_pct), 2),
        "total_dd_pct": total_dd_pct,
        "total_dd_headroom_pct": round(max(0.0, max_total_dd - total_dd_pct), 2),
        "consistency_best_day_pct": best_day_share_pct,
        "consistency_compliant": best_day_share_pct <= consistency_cap,
        "trading_days_done": trading_days_done,
        "min_trading_days": min_days,
        "min_days_met": trading_days_done >= min_days,
        "news_window_violations": news_violations,
        "news_compliant": news_violations == 0,
        "monte_carlo_pass_probability": {"phase_1": p1_prob, "phase_2": p2_prob, "sims": 1000, "seed": 42},
    }


async def handle_scan_watchlist_setups(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    """Scan watchlist or broker-wide liquid universe across H4/H1 multi-TF setups & legacy LTF triggers."""
    _ = kwargs
    raw_syms = args.get("symbols")
    if isinstance(raw_syms, list) and not raw_syms:
        return {"status": "error", "message": "Parameter 'symbols' wajib berupa list non-kosong."}

    universe_mode = str(args.get("universe_mode") or ("watchlist_only" if raw_syms is not None else "mt5_liquid"))
    profile = str(args.get("profile") or "dual_tf_core")
    min_rr = max(0.5, _f(args.get("min_rr"), 1.5))
    top_n = max(1, _i(args.get("top_n"), 8))
    raw_blackout = args.get("news_blackout_symbols")
    blackout = (
        {str(s).strip().upper() for s in raw_blackout if str(s).strip()} if isinstance(raw_blackout, list) else set()
    )
    raw_mdata = args.get("market_data")
    market_data: dict[str, object] = raw_mdata if isinstance(raw_mdata, dict) else {}

    if not market_data and (raw_syms is None or universe_mode == "mt5_liquid") and session is not None:
        from monika.application.analysis.scanner.multitf_opportunity_scanner import load_and_scan_from_store
        from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

        from collections.abc import Mapping, Sequence
        from typing import Any

        universe_input: Sequence[str | Mapping[str, Any]] = (
            [str(s) for s in raw_syms] if isinstance(raw_syms, list) else []
        )
        if not universe_input:
            from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
            from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort

            broker_cli = None
            try:
                broker_cli = resolve_port("tool_market_runtime_port", ToolMarketRuntimePort).get_broker_client()
            except Exception as cli_err:
                universe_input = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XAGUSD", "US500", "BTCUSD"]
                _ = cli_err
            if broker_cli is not None:
                try:
                    gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
                    universe_input = await gateway.discover_broker_universe(
                        broker_cli,
                        base_watchlist=[
                            "EURUSD",
                            "GBPUSD",
                            "USDJPY",
                            "AUDUSD",
                            "XAUUSD",
                            "XAGUSD",
                            "US500",
                            "BTCUSD",
                        ],
                    )
                except Exception as disc_err:
                    _ = disc_err
            if not universe_input:
                universe_input = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD", "XAGUSD", "US500", "BTCUSD"]
        store = resolve_port("tool_market_store", ToolMarketStorePort)
        scan_res = await load_and_scan_from_store(
            store,
            tx=session,
            universe=universe_input,
            profile=profile,
            blackout_symbols=blackout,
            max_triage_cards=top_n,
        )
        return {
            "status": "success",
            "universe_mode": universe_mode,
            "profile": profile,
            "scanned": scan_res["scanned_count"],
            "setups": scan_res["candidates"][:top_n],
            "skipped": scan_res["rejected"],
        }

    if not isinstance(raw_syms, list):
        return {"status": "error", "message": "Parameter 'symbols' wajib berupa list non-kosong."}

    port = get_backtest_data_port(session) if not market_data else None

    setups: list[dict[str, object]] = []
    skipped: list[dict[str, str]] = []

    for sym_raw in raw_syms:
        sym = str(sym_raw).strip().upper()
        if sym in blackout:
            skipped.append({"symbol": sym, "reason": "news_blackout"})
            continue

        raw_entry = market_data.get(sym)
        entry = raw_entry if isinstance(raw_entry, dict) else None
        htf_bars: list[dict[str, object]] = []
        ltf_bars: list[dict[str, object]] = []
        if entry is not None:
            htf_bars = [b for b in (entry.get("htf_bars") or []) if isinstance(b, dict)]
            ltf_bars = [b for b in (entry.get("ltf_bars") or []) if isinstance(b, dict)]
        elif port is not None:
            htf_bars = list(await port.get_ohlcv_bars({sym}, "H4", ascending=True))
            ltf_bars = list(await port.get_ohlcv_bars({sym}, "M15", ascending=True))

        if len(htf_bars) < 5 or len(ltf_bars) < 5:
            skipped.append({"symbol": sym, "reason": "insufficient_bars"})
            continue

        htf_closes = np.asarray([_f(b.get("close")) for b in htf_bars], dtype=np.float64)
        ema50 = float(np.mean(htf_closes[-min(50, len(htf_closes)) :]))
        ema200 = float(np.mean(htf_closes[-min(200, len(htf_closes)) :]))
        htf_bias = "BULLISH" if ema50 > ema200 else "BEARISH"

        last_ltf = ltf_bars[-1]
        prev_ltf = ltf_bars[-2]
        close = _f(last_ltf.get("close"))
        prev_high = _f(prev_ltf.get("high"))
        prev_low = _f(prev_ltf.get("low"))
        atr = float(np.mean([max(1e-9, _f(b.get("high")) - _f(b.get("low"))) for b in ltf_bars[-14:]]))

        trigger = (htf_bias == "BULLISH" and close > prev_high) or (htf_bias == "BEARISH" and close < prev_low)
        if not trigger:
            skipped.append({"symbol": sym, "reason": "no_ltf_trigger"})
            continue

        sl_dist = 1.5 * atr
        tp_dist = 2.5 * atr
        rr = round(tp_dist / max(1e-9, sl_dist), 2)
        if rr < min_rr:
            skipped.append({"symbol": sym, "reason": "below_min_rr"})
            continue

        pip_size = _f(entry.get("pip_size") if entry else None, 0.01 if "JPY" in sym or "XAU" in sym else 0.0001)
        spread_pips = _f(entry.get("spread_pips") if entry else None, 1.0)
        rt_cost_ratio = (spread_pips * pip_size) / max(1e-9, sl_dist)
        if rt_cost_ratio > 0.20:
            skipped.append({"symbol": sym, "reason": "spread_survival_failed"})
            continue

        setups.append(
            {
                "symbol": sym,
                "direction": "BUY" if htf_bias == "BULLISH" else "SELL",
                "htf_bias": htf_bias,
                "entry_price": round(close, 5),
                "sl_dist": round(sl_dist, 5),
                "tp_dist": round(tp_dist, 5),
                "rr": rr,
                "rt_cost_ratio": round(rt_cost_ratio, 4),
                "score": round(rr * (1.0 - rt_cost_ratio), 3),
            }
        )

    ranked = sorted(setups, key=lambda x: _f(x.get("score")), reverse=True)[:top_n]
    return {"status": "success", "scanned": len(raw_syms), "setups": ranked, "skipped": skipped}


async def handle_schedule_pre_news_shield(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    """Build a pre-news blackout and protective action schedule for upcoming macro events."""
    _ = session, kwargs
    raw_events = args.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        return {"status": "error", "message": "Parameter 'events' wajib berupa list non-kosong."}

    mins_before = max(1, _i(args.get("minutes_before"), 30))
    mins_after = max(1, _i(args.get("minutes_after"), 15))
    action_mode = str(args.get("action_mode") or "block_new_entries").strip().lower()
    raw_watched = args.get("symbols")
    watched = [str(s).strip().upper() for s in raw_watched if str(s).strip()] if isinstance(raw_watched, list) else []

    windows: list[dict[str, object]] = []
    for ev in raw_events:
        if not isinstance(ev, dict):
            continue
        dt = _parse_utc(ev.get("time_utc"))
        if dt is None:
            continue
        windows.append(
            {
                "title": str(ev.get("title") or "High Impact News"),
                "currency": str(ev.get("currency") or "USD").upper(),
                "event_utc": dt.isoformat(),
                "blackout_start_utc": (dt - timedelta(minutes=mins_before)).isoformat(),
                "blackout_end_utc": (dt + timedelta(minutes=mins_after)).isoformat(),
                "action_mode": action_mode,
                "affected_symbols": watched,
            }
        )
    return {"status": "success", "scheduled_count": len(windows), "windows": windows}


@register_tool("audit_mt5_execution_quality", category="MT5_TOOLKIT", parallel_safe=True)
class AuditMt5ExecutionQualityHandler(ToolHandler):
    name, category, parallel_safe = "audit_mt5_execution_quality", "MT5_TOOLKIT", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_audit_mt5_execution_quality(args, session=session, **kwargs)


@register_tool("run_behavioral_discipline_audit", category="MT5_TOOLKIT", parallel_safe=True)
class RunBehavioralDisciplineAuditHandler(ToolHandler):
    name, category, parallel_safe = "run_behavioral_discipline_audit", "MT5_TOOLKIT", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_run_behavioral_discipline_audit(args, session=session, **kwargs)


@register_tool("evaluate_prop_firm_readiness", category="MT5_TOOLKIT", parallel_safe=True)
class EvaluatePropFirmReadinessHandler(ToolHandler):
    name, category, parallel_safe = "evaluate_prop_firm_readiness", "MT5_TOOLKIT", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_evaluate_prop_firm_readiness(args, session=session, **kwargs)


@register_tool("scan_watchlist_setups", category="MT5_TOOLKIT", parallel_safe=True)
class ScanWatchlistSetupsHandler(ToolHandler):
    name, category, parallel_safe = "scan_watchlist_setups", "MT5_TOOLKIT", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_scan_watchlist_setups(args, session=session, **kwargs)


class SchedulePreNewsShieldHandler(ToolHandler):
    name, category, parallel_safe = "schedule_pre_news_shield", "MT5_TOOLKIT", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_schedule_pre_news_shield(args, session=session, **kwargs)
