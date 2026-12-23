"""
OutcomeEvaluator: High-fidelity trade outcome evaluation against historical OHLCV data.
Includes realistic asset-specific dynamic spreads, slippage, and lot-sized swap costs.
"""

import logging
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Optional

from monika.application.backtest._d1_session_helpers import (
    d1_query_start,
    entry_ny_date,
    evaluate_backtest_proposal,
    filter_d1_entry_bars,
    filter_d1_prior_bars,
    resolve_bar_exit_time,
)
from monika.application.backtest._london_gold_outcome import (
    evaluate_d1_atr_trail_bars,
    evaluate_london_gold_bars,
    resolve_backtest_exit_config,
    step_equity_sma5_d1_bar,
)
from monika.core.risk.sleeve_policy import get_sleeve_policy
from monika.core.risk.ev_rr_policy import resolve_effective_min_rr_float
from monika.core.risk.quant_scorecard import (
    is_macro_council_source,
    resolve_effective_strategy_slot,
)
from monika.core.risk.trailing_math import (
    LONDON_GOLD_INTRADAY_MODE,
    R_TRAILING_MODES,
    compute_r_ratchet_stop,
    is_equity_intraday_eod_due,
)
from monika.domain.execution.market_friction import (
    ASSET_FRICTION_PROFILE,
    MarketFrictionModel,
    default_friction_for_symbol,
)
from monika.domain.market.instrument_identity import (
    is_equity_cfd_symbol,
    resolve_instrument_identity,
    symbol_query_aliases,
)
from monika.domain.ports.backtest_port import get_backtest_data_port
from monika.domain.ports.runtime_ports import get_db_session_scope as get_session
from monika.domain.risk.position_sizing import DEFAULT_INSTRUMENTS, get_instrument_spec

logger = logging.getLogger("TradingAgent.OutcomeEvaluator")

DEFAULT_FRICTION_PROFILE = ASSET_FRICTION_PROFILE
_default_friction_for_symbol = default_friction_for_symbol


_SSOT_EXIT_OVERRIDE_SIDS: frozenset[str] = frozenset(
    {"equity_gap_fade_bear_short", "fx_yield_carry_jpy", "crypto_asymmetric_trend"}
)


def _resolve_ssot_exit_mode(strat_id: str, exit_mode: Optional[str]) -> Optional[str]:
    if exit_mode is None and strat_id in _SSOT_EXIT_OVERRIDE_SIDS:
        pol = get_sleeve_policy(strat_id)
        return pol.exit_mode if pol is not None else None
    return exit_mode


class OutcomeEvaluator:
    def __init__(
        self,
        max_holding_hours: int = 72,
        custom_friction_profile: Optional[Dict[str, Dict[str, float]]] = None,
        latency_ms: float = 0.0,
        commission_per_lot_usd: float = 0.0,
        settings: Optional[Dict[str, Any]] = None,
        apply_costs: bool = True,
        friction_multiplier: float = 1.0,
    ):
        self.settings = dict(settings or {})
        bt_cfg = self.settings.get("backtest", {})
        self.max_holding_hours = bt_cfg.get("max_holding_hours", max_holding_hours)
        self.latency_ms = bt_cfg.get("latency_ms", latency_ms)
        self.commission_per_lot_usd = bt_cfg.get("commission_per_lot_usd", commission_per_lot_usd)
        raw_fm = bt_cfg.get("friction_multiplier", friction_multiplier)
        if isinstance(raw_fm, bool):
            raise ValueError(f"Invalid friction_multiplier={raw_fm!r} (must be finite and >= 0.0)")
        try:
            fm = float(raw_fm)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid friction_multiplier={raw_fm!r} (must be finite and >= 0.0)") from exc
        if not math.isfinite(fm) or fm < 0.0:
            raise ValueError(f"Invalid friction_multiplier={raw_fm!r} (must be finite and >= 0.0)")
        self.friction_multiplier = fm
        self.friction_profile = dict(ASSET_FRICTION_PROFILE)
        cfg_frictions = bt_cfg.get("friction_profiles", {})
        if cfg_frictions:
            for sym, prof in cfg_frictions.items():
                self.friction_profile[sym] = dict(prof)
        self.apply_costs = bt_cfg.get("apply_costs", apply_costs)
        if custom_friction_profile:
            for sym, prof in custom_friction_profile.items():
                self.friction_profile[sym] = dict(prof)

    @staticmethod
    def get_contract_size(symbol: str) -> float:
        """Return standardized contract size for an asset."""
        sym = (symbol or "").upper().replace("/", "")
        if "XTI" in sym or "WTI" in sym:
            return 1000.0
        if "XBR" in sym or "BRENT" in sym:
            return 1000.0
        if "XAU" in sym:
            return 100.0
        if "XAG" in sym:
            return 5000.0
        if "BTC" in sym or "SOL" in sym:
            return 1.0
        if "ETH" in sym:
            return 10.0
        if "US30" in sym or "US100" in sym or "USTEC" in sym or "NAS100" in sym:
            return 1.0
        if "US500" in sym or "SPX500" in sym:
            return 10.0
        if is_equity_cfd_symbol(sym):
            return 100.0
        if sym in DEFAULT_INSTRUMENTS:
            return float(DEFAULT_INSTRUMENTS[sym].contract_size)
        spec = get_instrument_spec(symbol)
        if spec is None:
            raise ValueError(f"Unknown instrument spec for {symbol!r}")
        return float(spec.contract_size)

    _get_contract_size = get_contract_size

    async def calibrate_from_db(
        self, session, lookback_days: int = 30, as_of: Optional[datetime] = None
    ) -> Dict[str, Dict[str, float]]:
        """
        Calibrate dynamic asset friction profiles from historical paper/live execution logs.
        Calculates empirical average slippage and spread per symbol.
        Supports as_of parameter to prevent future slippage leakage in backtests.
        """
        import monika.core.primitives.clock as clock

        now = as_of if as_of is not None else clock.now()
        since = now - timedelta(days=lookback_days)
        port = get_backtest_data_port(session)
        trades = await port.get_closed_paper_trades(since, now) if port is not None else []

        calibrated = {}
        for t in trades:
            sym = t.get("symbol")
            slip = t.get("slippage_applied")
            if sym and slip is not None:
                calibrated.setdefault(sym, []).append(float(slip))

        for sym, slips in calibrated.items():
            if len(slips) >= 5:
                avg_slip = sum(slips) / len(slips)
                existing = self.friction_profile.get(sym, {"spread_pips": 1.5, "slippage_pips": 0.5})
                existing["slippage_pips"] = round(max(0.2, avg_slip), 2)
                self.friction_profile[sym] = existing
                logger.info(
                    f"Calibrated empirical friction for {sym}: slippage={existing['slippage_pips']} pips (N={len(slips)})"
                )

        return self.friction_profile

    async def simulate_risk_gate(self, trade: Any, risk_gate: Optional[Any] = None) -> tuple[bool, str]:
        """
        Simulate live RiskGate evaluation against backtest trade setup.
        Rejects invalid R:R ratio, extreme spreads, or explicit RiskGate rejection.
        """
        if risk_gate is None:
            return True, ""

        if hasattr(risk_gate, "evaluate_proposal") or hasattr(risk_gate, "check") or hasattr(risk_gate, "evaluate"):
            try:
                from monika.domain.ports.runtime_ports import get_db_session_scope as get_session
                from monika.domain.risk.position_sizing import SizingResult

                raw_lots = getattr(trade, "executed_lots", getattr(trade, "lots", None))
                lots = float(raw_lots) if raw_lots is not None else 0.0
                if not math.isfinite(lots) or lots <= 0.0:
                    return False, f"Invalid or non-positive lot size for RiskGate evaluation: {raw_lots!r}"
                risk_usd = float(getattr(trade, "risk_usd", 100.0) or 100.0)
                entry_p = float(trade.entry_price or 0.0)
                sl_p = float(trade.stop_loss or 0.0)
                tp_p = float(trade.take_profit) if trade.take_profit is not None else None
                eq = float(getattr(self, "equity", 10000.0) or 10000.0)
                sl_dist = abs(entry_p - sl_p)
                tp_dist = abs(tp_p - entry_p) if tp_p is not None else 0.0
                rr = (tp_dist / sl_dist) if sl_dist > 0 and tp_p is not None else None
                t_meta: dict[str, Any] = {}
                for mf in ("source_strategy_id", "decision_source"):
                    mv = getattr(trade, mf, None)
                    if mv:
                        t_meta[mf] = str(mv)
                sizing = SizingResult(
                    symbol=str(trade.symbol or ""),
                    direction=str(trade.direction or "buy"),
                    entry_price=entry_p,
                    stop_loss=sl_p,
                    take_profit=tp_p,
                    account_equity=eq,
                    risk_percent=round((risk_usd / eq) * 100.0, 2) if eq > 0 else 1.0,
                    risk_amount_usd=risk_usd,
                    sl_distance_price=sl_dist,
                    sl_distance_pips=sl_dist * 10000.0,
                    pip_value_per_lot=10.0,
                    raw_lots=lots,
                    recommended_lots=lots,
                    rr_ratio=rr,
                    is_valid=True,
                    metadata=t_meta,
                )
                async with get_session() as session:
                    res = await evaluate_backtest_proposal(
                        risk_gate,
                        session=session,
                        symbol=str(trade.symbol or ""),
                        direction=str(trade.direction or "buy"),
                        sizing=sizing,
                        account_equity=eq,
                        as_of=getattr(trade, "entry_time", None),
                        is_backtest=True,
                        is_paper=True,
                    )
                if hasattr(res, "approved") and not res.approved:
                    reasons = getattr(res, "rejection_reasons", ["RiskGate rejected"])
                    return False, "; ".join(reasons)
            except Exception as e:
                logger.debug(f"Simulated RiskGate.evaluate_proposal fallback: {e}")

        r_dist = abs(trade.entry_price - trade.stop_loss)
        reward_dist = abs(trade.take_profit - trade.entry_price)
        trade_slot = resolve_effective_strategy_slot(
            getattr(trade, "source_strategy_id", None),
            getattr(trade, "decision_source", None),
        ) or getattr(trade, "source_strategy_id", None)
        if is_macro_council_source(trade_slot, getattr(trade, "decision_source", None)):
            min_rr = resolve_effective_min_rr_float(self.settings, source_strategy_id=trade_slot)
        else:
            min_rr = getattr(risk_gate, "min_rr_ratio", 1.5) if risk_gate else 1.5
        if r_dist <= 0:
            return False, "Invalid trade setup: entry and stop loss coordinates are identical (zero risk distance)"
        if (reward_dist / r_dist) < (min_rr - 1e-4):
            return False, f"RR ratio {reward_dist / r_dist:.2f} < minimum {min_rr}"

        sym_profile = self.friction_profile.get(trade.symbol, {})
        spread_pips = sym_profile.get("spread_pips", 1.5)
        max_spread = getattr(risk_gate, "max_spread_pips", 60.0) if risk_gate else 60.0
        if spread_pips > max_spread:
            return False, f"Spread {spread_pips} pips exceeds maximum {max_spread}"

        return True, ""

    async def evaluate_trade(
        self,
        trade: Any,
        apply_costs: Optional[bool] = None,
        risk_gate: Optional[Any] = None,
        simulate_guardian: bool = False,
        atr_pips: Optional[float] = None,
        timeframe: Optional[str] = None,
        exit_mode: Optional[str] = None,
        max_holding_hours: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate a trade against historical OHLCV data (H1 default, or M15/H4/D1 per strategy exit mode).
        Returns outcome details including pips, percentage, dollar PnL, and cost friction.
        """
        if apply_costs is None:
            apply_costs = getattr(self, "apply_costs", True)

        if trade.entry_time.tzinfo is None:
            trade_entry_time = trade.entry_time.replace(tzinfo=timezone.utc)
        else:
            trade_entry_time = trade.entry_time

        # Simulated RiskGate entry rejection parity check
        if risk_gate is not None:
            approved, reason = await self.simulate_risk_gate(trade, risk_gate)
            if not approved:
                return {
                    "exit_time": trade_entry_time,
                    "exit_price": trade.entry_price,
                    "exit_reason": "risk_gate_rejected",
                    "rejection_reasons": [reason],
                    "pnl_pips": 0.0,
                    "pnl_pct": 0.0,
                    "pnl_usd": 0.0,
                    "swap_cost_usd": 0.0,
                    "friction_pips": 0.0,
                }

        strat_id = str(getattr(trade, "source_strategy_id", "") or "").lower()
        dec_src = str(getattr(trade, "decision_source", "") or "").lower()
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings.get("trading"), dict) else {}
        decision_mode = (
            str(trading_cfg.get("decision_mode") or self.settings.get("decision_mode") or "").strip().lower()
        )
        eff_exit_mode, req_tf, eff_hold_hours = resolve_backtest_exit_config(
            strat_id=strat_id,
            dec_src=dec_src,
            symbol=trade.symbol,
            decision_mode=decision_mode,
            trading_cfg=trading_cfg,
            exit_mode=_resolve_ssot_exit_mode(strat_id, exit_mode),
            timeframe=timeframe,
            max_holding_hours=max_holding_hours,
            default_max_holding_hours=int(self.max_holding_hours),
        )
        end_time = trade_entry_time + timedelta(hours=eff_hold_hours)
        sym_aliases = symbol_query_aliases(trade.symbol)
        async with get_session() as session:
            port = get_backtest_data_port(session)
            s_dt = d1_query_start(trade_entry_time, req_tf)
            raw_bars = (
                await port.get_ohlcv_bars(sym_aliases, req_tf, start_date=s_dt, end_date=end_time, ascending=True)
                if port is not None
                else []
            )
            if not raw_bars and req_tf != "H1":
                req_tf = "H1"
                raw_bars = (
                    await port.get_ohlcv_bars(
                        sym_aliases, "H1", start_date=trade_entry_time, end_date=end_time, ascending=True
                    )
                    if port is not None
                    else []
                )
            if not raw_bars and is_equity_cfd_symbol(trade.symbol) and req_tf == "H1":
                req_tf = "D1"
                d1_s = d1_query_start(trade_entry_time, "D1")
                raw_bars = (
                    await port.get_ohlcv_bars(sym_aliases, "D1", start_date=d1_s, end_date=end_time, ascending=True)
                    if port is not None
                    else []
                )
            bars = [SimpleNamespace(**b) for b in raw_bars]
            if req_tf == "D1" and bars:
                bars = filter_d1_entry_bars(bars, trade_entry_time)

            prior_bars: list[Any] = []
            if bars and eff_exit_mode in ("equity_sma5_d1", "d1_atr_trail", "metals_h4_ema20_trail"):
                raw_prior_dicts = (
                    await port.get_ohlcv_bars(
                        sym_aliases,
                        req_tf,
                        end_date=trade_entry_time - timedelta(microseconds=1),
                        limit=45,
                        ascending=False,
                    )
                    if port is not None
                    else []
                )
                raw_prior = [SimpleNamespace(**b) for b in reversed(raw_prior_dicts)]
                prior_bars = [
                    b
                    for b in raw_prior
                    if isinstance(getattr(b, "close", None), (int, float))
                    and not isinstance(getattr(b, "close", None), bool)
                ]
                if req_tf == "D1":
                    prior_bars = filter_d1_prior_bars(prior_bars, trade_entry_time)

        if not bars:
            return {
                "exit_time": end_time,
                "exit_price": trade.entry_price,
                "exit_reason": "no_data",
                "pnl_pips": 0.0,
                "pnl_pct": 0.0,
                "pnl_usd": 0.0,
                "swap_cost_usd": 0.0,
                "friction_pips": 0.0,
            }

        outcome = None
        sym_profile = _default_friction_for_symbol(trade.symbol, self.friction_profile)
        spread_pips = sym_profile.get("spread_pips", 1.5)
        spec = get_instrument_spec(trade.symbol)
        pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
        spread_pip = spread_pips * pip_size

        cur_sl = float(trade.stop_loss)
        init_sl_dist = abs(float(trade.entry_price) - cur_sl)
        is_buy = trade.direction.lower() == "buy"

        # Precompute warmup indicators when running custom H4 EMA20 trail or Equity SMA5 D1
        ema_period = 20
        alpha_ema = 2.0 / (ema_period + 1.0)
        ema_val: Optional[float] = None
        trs_window: list[float] = []
        if eff_exit_mode == "metals_h4_ema20_trail" and len(prior_bars) >= ema_period:
            ema_val = sum(float(b.close) for b in prior_bars[:ema_period]) / float(ema_period)
            for idx_p in range(1, len(prior_bars)):
                cp, pp = prior_bars[idx_p], prior_bars[idx_p - 1]
                trs_window.append(
                    max(
                        float(cp.high) - float(cp.low),
                        abs(float(cp.high) - float(pp.close)),
                        abs(float(cp.low) - float(pp.close)),
                    )
                )
                if idx_p >= ema_period:
                    ema_val = alpha_ema * float(cp.close) + (1.0 - alpha_ema) * ema_val

        eq_closes: list[float] = [float(b.close) for b in prior_bars] if eff_exit_mode == "equity_sma5_d1" else []
        prev_bar_close: Optional[float] = float(prior_bars[-1].close) if prior_bars else None
        eq_days_held = 0
        from zoneinfo import ZoneInfo

        ny_tz = ZoneInfo("America/New_York")
        open_ny_date = entry_ny_date(trade_entry_time)
        strats_cfg = self.settings.get("trading", {}).get("edge_strategy", {}).get("strategies", {})
        default_hold_days = 7 if strat_id == "index_ibs_pullback" else 8
        s1_cfg = strats_cfg.get(strat_id) or strats_cfg.get("connors_rsi2_equity") or {}
        max_hold_days = int(s1_cfg.get("max_hold_trading_days", default_hold_days))
        profit_lock_atr_mult = (
            float(s1_cfg.get("profit_lock_atr_mult", 2.0) or 0.0) if strat_id == "connors_rsi2_equity" else 0.0
        )
        entry_atr_s1 = (init_sl_dist / float(s1_cfg.get("atr_sl_mult", 3.0) or 3.0)) if init_sl_dist > 0 else 0.0
        is_24_7_asset = resolve_instrument_identity(trade.symbol).is_24_7
        exempt_friday_swing = strat_id in (
            "cta_d1_trend",
            "metals_donchian_trend",
            "crypto_donchian_h4",
            "crypto_asymmetric_trend",
            "fx_yield_carry_jpy",
            "index_ibs_pullback",
            "connors_rsi2_equity",
            "equity_intraday_gap_fade",
            "equity_gap_fade_bear_short",
        )

        if eff_exit_mode == LONDON_GOLD_INTRADAY_MODE:
            lg_cfg = strats_cfg.get("london_gold_breakout") or {}
            outcome = evaluate_london_gold_bars(
                self,
                trade=trade,
                bars=bars,
                trade_entry_time=trade_entry_time,
                spread_pip=spread_pip,
                apply_costs=bool(apply_costs),
                atr_pips=atr_pips,
                max_hold_hours=float(lg_cfg.get("max_hold_hours", 14.0)),
                friday_close_utc=str(lg_cfg.get("friday_close_utc", "20:30")),
            )
            bars_iter: list[Any] = []
        elif eff_exit_mode == "d1_atr_trail":
            outcome = evaluate_d1_atr_trail_bars(
                self,
                trade=trade,
                bars=bars,
                prior_bars=prior_bars,
                trade_entry_time=trade_entry_time,
                spread_pip=spread_pip,
                apply_costs=bool(apply_costs),
                atr_pips=atr_pips,
                strats_cfg=strats_cfg,
                strat_id=strat_id,
            )
            bars_iter = []
        else:
            bars_iter = bars
        for bar in bars_iter:
            bar_dt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
            # Simulated PositionGuardian Friday market close liquidation parity
            if simulate_guardian:
                if bar_dt.weekday() == 4 and bar_dt.hour >= 20 and not is_24_7_asset and not exempt_friday_swing:
                    # R-4 parity: Friday close protection skips losing positions (close_if_profitable)
                    unrealized_pnl = (bar.close - trade.entry_price) if is_buy else (trade.entry_price - bar.close)
                    if unrealized_pnl > 0:
                        outcome = self._calculate_outcome(
                            trade,
                            bar.timestamp,
                            bar.close,
                            "friday_close",
                            bar=bar,
                            apply_costs=apply_costs,
                            atr_pips=atr_pips,
                        )
                        break

            if is_buy:
                sl_hit, tp_hit = bar.low <= cur_sl, bar.high >= trade.take_profit
                if sl_hit or tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        resolve_bar_exit_time(bar.timestamp, trade_entry_time, req_tf),
                        cur_sl if sl_hit else trade.take_profit,
                        ("be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit") if sl_hit else "tp_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                        current_sl=cur_sl if sl_hit else None,
                    )
                    break
            else:
                # Posisi SELL ditutup pada harga ASK (Bid + Spread)
                ask_high, ask_low = bar.high + spread_pip, bar.low + spread_pip
                sl_hit, tp_hit = ask_high >= cur_sl, ask_low <= trade.take_profit
                if sl_hit or tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        resolve_bar_exit_time(bar.timestamp, trade_entry_time, req_tf),
                        cur_sl if sl_hit else trade.take_profit,
                        ("be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit") if sl_hit else "tp_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                        current_sl=cur_sl if sl_hit else None,
                    )
                    break

            # Post-SL/TP bar close mechanics for custom exit strategies (strictly zero-lookahead)
            if eff_exit_mode in R_TRAILING_MODES:
                fav_px = float(bar.high) if is_buy else float(bar.low)
                ratchet_sl, _ = compute_r_ratchet_stop(
                    direction="buy" if is_buy else "sell",
                    entry_price=float(trade.entry_price),
                    initial_sl=float(trade.stop_loss),
                    current_sl=cur_sl,
                    favorable_price=fav_px,
                    override_cfg={"mode": eff_exit_mode},
                )
                if ratchet_sl is not None:
                    cur_sl = ratchet_sl
                if eff_exit_mode == "metals_m15_be65":
                    age_h = (bar_dt - trade_entry_time).total_seconds() / 3600.0
                    if (bar_dt.weekday() == 4 and bar_dt.strftime("%H:%M") >= "20:30") or age_h >= eff_hold_hours:
                        reason = "friday_close" if bar_dt.weekday() == 4 else "max_hold_12h"
                        outcome = self._calculate_outcome(
                            trade,
                            bar.timestamp,
                            float(bar.close),
                            reason,
                            bar=bar,
                            apply_costs=apply_costs,
                            atr_pips=atr_pips,
                        )
                        break
            elif eff_exit_mode == "metals_h4_ema20_trail":
                b_close = float(bar.close)
                ref_prev = prev_bar_close if prev_bar_close is not None else b_close
                trs_window.append(
                    max(
                        float(bar.high) - float(bar.low),
                        abs(float(bar.high) - ref_prev),
                        abs(float(bar.low) - ref_prev),
                    )
                )
                prev_bar_close = b_close
                ema_val = b_close if ema_val is None else (alpha_ema * b_close + (1.0 - alpha_ema) * ema_val)
                if init_sl_dist > 0 and len(trs_window) >= 14:
                    h4_atr = sum(trs_window[-14:]) / 14.0
                    if is_buy and (float(bar.high) - float(trade.entry_price)) >= (1.2 * init_sl_dist):
                        cand = ema_val - 0.5 * h4_atr
                        if cand > cur_sl and cand < b_close:
                            cur_sl = cand
                    elif not is_buy and (float(trade.entry_price) - float(bar.low)) >= (1.2 * init_sl_dist):
                        cand = ema_val + 0.5 * h4_atr
                        if cand < cur_sl and cand > b_close:
                            cur_sl = cand
            elif eff_exit_mode == "equity_intraday_eod":
                if req_tf == "D1" or is_equity_intraday_eod_due(bar_dt, trade_entry_time):
                    eod_ts = trade_entry_time + timedelta(hours=6, minutes=20) if req_tf == "D1" else bar.timestamp
                    outcome = self._calculate_outcome(
                        trade,
                        eod_ts,
                        float(bar.close),
                        "equity_intraday_eod",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
            elif eff_exit_mode == "equity_sma5_d1":
                cur_sl, eq_days_held, eq_reason = step_equity_sma5_d1_bar(
                    bar=bar,
                    bar_dt=bar_dt,
                    trade=trade,
                    trade_entry_time=trade_entry_time,
                    is_buy=is_buy,
                    cur_sl=cur_sl,
                    eq_closes=eq_closes,
                    eq_days_held=eq_days_held,
                    open_ny_date=open_ny_date,
                    ny_tz=ny_tz,
                    profit_lock_atr_mult=profit_lock_atr_mult,
                    entry_atr_s1=entry_atr_s1,
                    max_hold_days=max_hold_days,
                )
                if eq_reason:
                    outcome = self._calculate_outcome(
                        trade,
                        resolve_bar_exit_time(bar.timestamp, trade_entry_time, req_tf),
                        float(bar.close),
                        eq_reason,
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break

        if outcome is None:
            last_bar = bars[-1]
            outcome = self._calculate_outcome(
                trade,
                resolve_bar_exit_time(last_bar.timestamp, trade_entry_time, req_tf),
                last_bar.close,
                "timeout",
                bar=last_bar,
                apply_costs=apply_costs,
                atr_pips=atr_pips,
            )

        # Apply holding swap costs based on calculated lot size
        if apply_costs:
            try:
                from monika.domain.market.swap_estimator import estimate_swap_cost

                holding_hours = max(1.0, (outcome["exit_time"] - trade_entry_time).total_seconds() / 3600.0)
                lots = float(trade.executed_lots)
                cs = self._get_contract_size(trade.symbol)
                swap = await estimate_swap_cost(
                    trade.symbol,
                    trade.direction,
                    lots,
                    holding_hours,
                    start_time=trade_entry_time,
                    entry_price=trade.entry_price,
                    contract_size=cs,
                )
                outcome["swap_cost_usd"] = round(swap, 2)
                outcome["pnl_usd"] = round(outcome["pnl_usd"] + swap, 2)
                entry_equity = getattr(trade, "entry_equity", None)
                breakdown = MarketFrictionModel.compute_pnl_breakdown(
                    net_usd=outcome["pnl_usd"],
                    entry_price=float(trade.entry_price or 0.0),
                    lots=lots,
                    contract_size=cs,
                    entry_equity=float(entry_equity) if entry_equity is not None else None,
                )
                outcome["pnl_notional_pct"] = breakdown["pnl_notional_pct"]
                if breakdown["pnl_equity_pct"] is not None:
                    outcome["pnl_equity_pct"] = breakdown["pnl_equity_pct"]
                    outcome["pnl_pct"] = breakdown["pnl_equity_pct"]
                else:
                    outcome["pnl_pct"] = breakdown["pnl_notional_pct"]
            except Exception as e:
                logger.debug(f"Swap estimation failed: {e}")
                outcome["swap_cost_usd"] = 0.0
        else:
            outcome["swap_cost_usd"] = 0.0

        return outcome

    def _get_session_spread_multiplier(self, dt: datetime) -> float:
        return MarketFrictionModel.session_spread_multiplier(dt)

    def _get_volatility_slippage(
        self, bar: Any, base_slippage: float, pip_size: float, atr_pips: Optional[float] = None
    ) -> float:
        if not bar or pip_size <= 0:
            return base_slippage
        return MarketFrictionModel.volatility_slippage_pips(
            float(bar.high), float(bar.low), base_slippage, pip_size, atr_pips=atr_pips
        )

    def _get_volatility_spread_multiplier(
        self, bar: Optional[Any], pip_size: float, atr_pips: Optional[float] = None
    ) -> float:
        if not bar or pip_size <= 0:
            return 1.0
        return MarketFrictionModel.volatility_spread_multiplier(
            float(bar.high), float(bar.low), pip_size, atr_pips=atr_pips
        )

    def _calculate_outcome(
        self,
        trade: Any,
        exit_time: datetime,
        exit_price: float,
        reason: str,
        bar: Optional[Any] = None,
        apply_costs: Optional[bool] = None,
        atr_pips: Optional[float] = None,
        current_sl: Optional[float] = None,
    ) -> Dict[str, Any]:
        if apply_costs is None:
            apply_costs = getattr(self, "apply_costs", True)

        spec = get_instrument_spec(trade.symbol)
        pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
        contract_size = self.get_contract_size(trade.symbol)

        raw_lots = getattr(trade, "executed_lots", None)
        if raw_lots is None or float(raw_lots) <= 0:
            raise ValueError(f"Invalid executed_lots={raw_lots!r} for {trade.symbol} (must be > 0, fail-closed)")
        lots = float(raw_lots)

        # Realistic Weekend Gap Slippage Check against active cur_sl (Non-24/7 assets)
        effective_sl = float(current_sl) if current_sl is not None else float(trade.stop_loss)
        if bar and getattr(bar, "open", None) is not None and not resolve_instrument_identity(trade.symbol).is_24_7:
            if trade.direction.lower() == "buy" and reason in ("sl_hit", "be_sl_hit"):
                if bar.open < effective_sl:
                    exit_price = bar.open
            elif trade.direction.lower() == "sell" and reason in ("sl_hit", "be_sl_hit"):
                if bar.open > effective_sl:
                    exit_price = bar.open

        if trade.direction.lower() == "buy":
            gross_pnl_pips = (exit_price - trade.entry_price) / pip_size
        else:
            gross_pnl_pips = (trade.entry_price - exit_price) / pip_size

        friction_pips = 0.0
        commission_usd = 0.0
        if apply_costs:
            friction_cfg = _default_friction_for_symbol(trade.symbol, self.friction_profile)
            base_spread = (
                friction_cfg.get("spread_pips", getattr(spec, "stops_level_pips", 1.5) or 1.5)
                * self.friction_multiplier
            )
            base_slippage = friction_cfg.get("slippage_pips", 0.5) * self.friction_multiplier

            session_mult = self._get_session_spread_multiplier(exit_time)
            vol_spread_mult = self._get_volatility_spread_multiplier(bar, pip_size, atr_pips=atr_pips) if bar else 1.0
            effective_spread = base_spread * session_mult * vol_spread_mult

            effective_slippage = (
                self._get_volatility_slippage(bar, base_slippage, pip_size, atr_pips=atr_pips) if bar else base_slippage
            )
            latency_slippage_pips = (self.latency_ms / 1000.0) * (base_slippage * 0.2)
            friction_pips = MarketFrictionModel.symmetric_exit_friction_pips(
                direction=trade.direction,
                reason=reason,
                effective_spread=effective_spread,
                effective_slippage=effective_slippage,
                latency_slippage_pips=latency_slippage_pips,
            )
            notional_per_lot = float(trade.entry_price or 0.0) * contract_size
            raw_comm = (self.commission_per_lot_usd * self.friction_multiplier) * lots
            if resolve_instrument_identity(trade.symbol).is_24_7 and 0.0 < notional_per_lot < 10_000.0:
                raw_comm = min(raw_comm, notional_per_lot * lots * 0.001)
            commission_usd = round(raw_comm, 2)

        net_pnl_pips = gross_pnl_pips - friction_pips
        pip_val = MarketFrictionModel.pip_value_per_lot(
            symbol=trade.symbol,
            pip_size=pip_size,
            contract_size=contract_size,
            exit_price=float(exit_price),
            spec_pip_value=getattr(spec, "pip_value_per_lot", None),
        )

        net_usd = (lots * net_pnl_pips * pip_val) - commission_usd
        friction_usd = (lots * friction_pips * pip_val) + commission_usd

        entry_equity = getattr(trade, "entry_equity", None)
        if entry_equity is not None and (not math.isfinite(float(entry_equity)) or float(entry_equity) <= 0.0):
            raise ValueError(f"OutcomeEvaluator fail-closed: invalid entry_equity={entry_equity!r}")
        breakdown = MarketFrictionModel.compute_pnl_breakdown(
            net_usd=net_usd,
            entry_price=float(trade.entry_price or 0.0),
            lots=lots,
            contract_size=contract_size,
            entry_equity=float(entry_equity) if entry_equity is not None else None,
        )
        net_pnl_pct = (
            breakdown["pnl_equity_pct"]
            if breakdown["pnl_equity_pct"] is not None
            else (breakdown["pnl_notional_pct"] or 0.0)
        )

        norm_exit_time = (
            exit_time.replace(tzinfo=timezone.utc)
            if isinstance(exit_time, datetime) and exit_time.tzinfo is None
            else (exit_time.astimezone(timezone.utc) if isinstance(exit_time, datetime) else exit_time)
        )
        return {
            "exit_time": norm_exit_time,
            "exit_price": exit_price,
            "exit_reason": reason,
            "pnl_pips": round(net_pnl_pips, 1),
            "pnl_pct": round(float(net_pnl_pct), 4),
            "pnl_equity_pct": breakdown["pnl_equity_pct"],
            "pnl_notional_pct": breakdown["pnl_notional_pct"],
            "pnl_usd": breakdown["pnl_usd"],
            "friction_pips": round(friction_pips, 1),
            "friction_usd": round(friction_usd, 2),
            "commission_usd": round(commission_usd, 2),
            "latency_ms": self.latency_ms,
        }
