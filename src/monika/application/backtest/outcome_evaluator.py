"""
OutcomeEvaluator: High-fidelity trade outcome evaluation against historical OHLCV data.
Includes realistic asset-specific dynamic spreads, slippage, and lot-sized swap costs.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select

from monika.core.risk.quant_scorecard import is_ai_discretionary_source
from monika.core.risk.trailing_math import AI_R_RATCHET_MODE, R_TRAILING_MODES, compute_r_ratchet_stop
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases
from monika.domain.risk.position_sizing import DEFAULT_INSTRUMENTS, get_instrument_spec
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import BacktestTrade, PriceOHLCV

logger = logging.getLogger("TradingAgent.OutcomeEvaluator")

# Realistic broker market friction profile across asset classes (FX, Metals, Energy, Crypto, Indices)
ASSET_FRICTION_PROFILE = {
    # Major & Minor FX
    "EURUSD": {"spread_pips": 1.2, "slippage_pips": 0.4},
    "GBPUSD": {"spread_pips": 1.5, "slippage_pips": 0.5},
    "USDJPY": {"spread_pips": 1.3, "slippage_pips": 0.4},
    "AUDUSD": {"spread_pips": 1.4, "slippage_pips": 0.5},
    "NZDUSD": {"spread_pips": 1.8, "slippage_pips": 0.6},
    "USDCAD": {"spread_pips": 1.6, "slippage_pips": 0.5},
    "USDCHF": {"spread_pips": 1.5, "slippage_pips": 0.5},
    "EURJPY": {"spread_pips": 1.8, "slippage_pips": 0.6},
    "GBPJPY": {"spread_pips": 2.2, "slippage_pips": 0.8},
    # Commodities & Metals & Indices
    "XAUUSD": {"spread_pips": 30.0, "slippage_pips": 10.0},
    "XAGUSD": {"spread_pips": 3.0, "slippage_pips": 1.5},
    "XTIUSD": {"spread_pips": 4.0, "slippage_pips": 2.0},
    "XBRUSD": {"spread_pips": 4.0, "slippage_pips": 2.0},
    "US500": {"spread_pips": 0.5, "slippage_pips": 0.2},
    # Crypto (wider spreads + volatility slippage)
    "BTCUSD": {"spread_pips": 20.0, "slippage_pips": 10.0},
    "ETHUSD": {"spread_pips": 15.0, "slippage_pips": 8.0},
    "SOLUSD": {"spread_pips": 12.0, "slippage_pips": 6.0},
}
DEFAULT_FRICTION_PROFILE = ASSET_FRICTION_PROFILE


def _default_friction_for_symbol(symbol: str, friction_map: Dict[str, Dict[str, float]]) -> Dict[str, float]:
    sym_u = (symbol or "").upper()
    if sym_u in friction_map:
        return friction_map[sym_u]
    if is_equity_cfd_symbol(sym_u):
        return {"spread_pips": 2.0, "slippage_pips": 1.0}
    return {"spread_pips": 1.5, "slippage_pips": 0.5}


class OutcomeEvaluator:
    def __init__(
        self,
        max_holding_hours: int = 72,
        custom_friction_profile: Optional[Dict[str, Dict[str, float]]] = None,
        latency_ms: float = 0.0,
        commission_per_lot_usd: float = 0.0,
        settings: Optional[Dict[str, Any]] = None,
        apply_costs: bool = True,
    ):
        self.settings = dict(settings or {})
        bt_cfg = self.settings.get("backtest", {})
        self.max_holding_hours = bt_cfg.get("max_holding_hours", max_holding_hours)
        self.latency_ms = bt_cfg.get("latency_ms", latency_ms)
        self.commission_per_lot_usd = bt_cfg.get("commission_per_lot_usd", commission_per_lot_usd)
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
        if "US30" in sym or "USTEC" in sym or "NAS100" in sym:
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
        from sqlalchemy import select

        import monika.core.primitives.clock as clock
        from monika.infrastructure.database.models import PaperTradeRecord

        now = as_of if as_of is not None else clock.now()
        since = now - timedelta(days=lookback_days)
        stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.closed_at >= since)
            .where(PaperTradeRecord.closed_at <= now)
        )
        trades = (await session.execute(stmt)).scalars().all()

        calibrated = {}
        for t in trades:
            if t.symbol and t.slippage_applied is not None:
                calibrated.setdefault(t.symbol, []).append(float(t.slippage_applied))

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

    async def simulate_risk_gate(self, trade: BacktestTrade, risk_gate: Optional[Any] = None) -> tuple[bool, str]:
        """
        Simulate live RiskGate evaluation against backtest trade setup.
        Rejects invalid R:R ratio, extreme spreads, or explicit RiskGate rejection.
        """
        if risk_gate is None:
            return True, ""

        if hasattr(risk_gate, "evaluate"):
            try:
                from monika.domain.risk.position_sizing import SizingResult
                from monika.infrastructure.database.db import get_session

                lots = float(getattr(trade, "executed_lots", getattr(trade, "lots", 0.1)) or 0.1)
                risk_usd = float(getattr(trade, "risk_usd", 100.0) or 100.0)
                entry_p = float(trade.entry_price or 0.0)
                sl_p = float(trade.stop_loss or 0.0)
                tp_p = float(trade.take_profit) if trade.take_profit is not None else None
                eq = float(getattr(self, "equity", 10000.0) or 10000.0)
                sl_dist = abs(entry_p - sl_p)
                tp_dist = abs(tp_p - entry_p) if tp_p is not None else 0.0
                rr = (tp_dist / sl_dist) if sl_dist > 0 and tp_p is not None else None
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
                )
                async with get_session() as session:
                    res = await risk_gate.evaluate(
                        session=session,
                        symbol=trade.symbol,
                        direction=trade.direction,
                        sizing=sizing,
                        account_equity=getattr(self, "equity", 10000.0) or 10000.0,
                        is_backtest=True,
                    )
                if hasattr(res, "approved") and not res.approved:
                    reasons = getattr(res, "rejection_reasons", ["RiskGate rejected"])
                    return False, "; ".join(reasons)
            except Exception as e:
                logger.debug(f"Simulated RiskGate.evaluate fallback: {e}")

        r_dist = abs(trade.entry_price - trade.stop_loss)
        reward_dist = abs(trade.take_profit - trade.entry_price)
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
        trade: BacktestTrade,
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
        eff_exit_mode = exit_mode
        if eff_exit_mode is None:
            if strat_id == "connors_rsi2_equity":
                eff_exit_mode = "equity_sma5_d1"
            elif strat_id == "asia_brk_metals":
                eff_exit_mode = "metals_m15_be65"
            elif strat_id == "metals_donchian_trend":
                eff_exit_mode = "metals_h4_ema20_trail"
            elif (strat_id or dec_src) and decision_mode == "hybrid" and is_ai_discretionary_source(strat_id, dec_src):
                eff_exit_mode = AI_R_RATCHET_MODE

        if timeframe:
            req_tf = timeframe.upper()
        elif eff_exit_mode == "equity_sma5_d1":
            req_tf = "D1"
        elif eff_exit_mode in R_TRAILING_MODES:
            req_tf = "M15"
        elif eff_exit_mode == "metals_h4_ema20_trail":
            req_tf = "H4"
        else:
            req_tf = "H1"

        if max_holding_hours is not None:
            eff_hold_hours = int(max_holding_hours)
        elif eff_exit_mode == "metals_h4_ema20_trail":
            eff_hold_hours = 192
        elif eff_exit_mode == "metals_m15_be65":
            eff_hold_hours = 12
        elif eff_exit_mode == "equity_sma5_d1":
            eff_hold_hours = 24 * 14
        else:
            eff_hold_hours = int(self.max_holding_hours)

        end_time = trade_entry_time + timedelta(hours=eff_hold_hours)
        sym_aliases = symbol_query_aliases(trade.symbol)
        sym_filter = PriceOHLCV.symbol.in_(sym_aliases) if len(sym_aliases) > 1 else (PriceOHLCV.symbol == trade.symbol)

        async with get_session() as session:
            stmt = (
                select(PriceOHLCV)
                .where(sym_filter)
                .where(PriceOHLCV.timeframe == req_tf)
                .where(PriceOHLCV.timestamp >= trade_entry_time)
                .where(PriceOHLCV.timestamp <= end_time)
                .order_by(PriceOHLCV.timestamp.asc())
            )
            bars = (await session.execute(stmt)).scalars().all()
            if not bars and req_tf != "H1":
                req_tf = "H1"
                stmt_fb = (
                    select(PriceOHLCV)
                    .where(sym_filter)
                    .where(PriceOHLCV.timeframe == "H1")
                    .where(PriceOHLCV.timestamp >= trade_entry_time)
                    .where(PriceOHLCV.timestamp <= end_time)
                    .order_by(PriceOHLCV.timestamp.asc())
                )
                bars = (await session.execute(stmt_fb)).scalars().all()
            elif not bars and is_equity_cfd_symbol(trade.symbol) and req_tf == "H1":
                req_tf = "D1"
                stmt_d1 = (
                    select(PriceOHLCV)
                    .where(sym_filter)
                    .where(PriceOHLCV.timeframe == "D1")
                    .where(PriceOHLCV.timestamp >= trade_entry_time)
                    .where(PriceOHLCV.timestamp <= end_time)
                    .order_by(PriceOHLCV.timestamp.asc())
                )
                bars = (await session.execute(stmt_d1)).scalars().all()

            prior_bars: list[Any] = []
            if bars and eff_exit_mode in ("equity_sma5_d1", "metals_h4_ema20_trail"):
                stmt_prior = (
                    select(PriceOHLCV)
                    .where(sym_filter)
                    .where(PriceOHLCV.timeframe == req_tf)
                    .where(PriceOHLCV.timestamp < trade_entry_time)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(45)
                )
                raw_prior = list(reversed((await session.execute(stmt_prior)).scalars().all()))
                prior_bars = [
                    b
                    for b in raw_prior
                    if isinstance(getattr(b, "close", None), (int, float))
                    and not isinstance(getattr(b, "close", None), bool)
                ]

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
        open_ny_date = trade_entry_time.astimezone(ny_tz).date()
        max_hold_days = int(
            self.settings.get("trading", {})
            .get("edge_strategy", {})
            .get("strategies", {})
            .get("connors_rsi2_equity", {})
            .get("max_hold_trading_days", 8)
        )

        for bar in bars:
            bar_dt = bar.timestamp.replace(tzinfo=timezone.utc) if bar.timestamp.tzinfo is None else bar.timestamp
            # Simulated PositionGuardian Friday market close liquidation parity
            if simulate_guardian:
                if (
                    bar_dt.weekday() == 4
                    and bar_dt.hour >= 20
                    and "BTC" not in trade.symbol
                    and "ETH" not in trade.symbol
                ):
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
                sl_hit = bar.low <= cur_sl
                tp_hit = bar.high >= trade.take_profit
                if sl_hit and tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        cur_sl,
                        "be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
                elif sl_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        cur_sl,
                        "be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
                elif tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        trade.take_profit,
                        "tp_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
            else:
                # Posisi SELL ditutup pada harga ASK (Bid + Spread)
                ask_high = bar.high + spread_pip
                ask_low = bar.low + spread_pip
                sl_hit = ask_high >= cur_sl
                tp_hit = ask_low <= trade.take_profit
                if sl_hit and tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        cur_sl,
                        "be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
                elif sl_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        cur_sl,
                        "be_sl_hit" if cur_sl != float(trade.stop_loss) else "sl_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
                    )
                    break
                elif tp_hit:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        trade.take_profit,
                        "tp_hit",
                        bar=bar,
                        apply_costs=apply_costs,
                        atr_pips=atr_pips,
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
            elif eff_exit_mode == "equity_sma5_d1":
                b_close = float(bar.close)
                eq_closes.append(b_close)
                if bar_dt.astimezone(ny_tz).date() > open_ny_date or bar_dt > trade_entry_time:
                    eq_days_held += 1
                sma5 = (sum(eq_closes[-5:]) / 5.0) if len(eq_closes) >= 5 else None
                eq_reason: Optional[str] = None
                if sma5 is not None and ((is_buy and b_close > sma5) or (not is_buy and b_close < sma5)):
                    eq_reason = "equity_sma5_d1"
                elif eq_days_held >= max_hold_days:
                    eq_reason = "max_hold_d1"
                if eq_reason:
                    outcome = self._calculate_outcome(
                        trade,
                        bar.timestamp,
                        b_close,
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
                last_bar.timestamp,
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
                lots = getattr(trade, "executed_lots", None) or 0.1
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
                # Deduct swap from pnl_usd and update net pnl_pct
                outcome["pnl_usd"] = round(outcome["pnl_usd"] + swap, 2)
                notional = float(trade.entry_price or 0.0) * float(lots) * float(cs)
                if notional > 0:
                    outcome["pnl_pct"] = round((outcome["pnl_usd"] / notional) * 100.0, 4)
            except Exception as e:
                logger.debug(f"Swap estimation failed: {e}")
                outcome["swap_cost_usd"] = 0.0
        else:
            outcome["swap_cost_usd"] = 0.0

        return outcome

    def _get_session_spread_multiplier(self, dt: datetime) -> float:
        """
        Dynamic spread multiplier based on trading session and rollover hours.
        Rollover (20:55 - 21:30 UTC): 3.5x spread widening
        Asian session (21:30 - 06:00 UTC): 1.8x spread
        London/NY overlap (12:00 - 16:00 UTC): 1.0x baseline (maximum liquidity)
        Other hours: 1.2x
        """
        hour = dt.hour
        minute = dt.minute
        if (hour == 20 and minute >= 55) or (hour == 21 and minute <= 30):
            return 3.5
        if hour >= 21 or hour < 6:
            return 1.8
        if 12 <= hour <= 16:
            return 1.0
        return 1.2

    def _get_volatility_slippage(
        self, bar: PriceOHLCV, base_slippage: float, pip_size: float, atr_pips: Optional[float] = None
    ) -> float:
        """Dynamic slippage scaling with intraday bar range volatility and ATR."""
        if not bar or pip_size <= 0:
            return base_slippage
        bar_range_pips = (bar.high - bar.low) / pip_size
        typical_range_pips = atr_pips if (atr_pips is not None and atr_pips > 0) else 20.0
        ratio = max(1.0, min(4.0, bar_range_pips / typical_range_pips))
        return round(base_slippage * ratio, 2)

    def _get_volatility_spread_multiplier(self, bar: Optional[PriceOHLCV], pip_size: float) -> float:
        """
        Dynamic spread widening multiplier based on intraday bar volatility shock.
        During news events or volatility surges (bar range > 2x typical), market makers widen spreads significantly.
        """
        if not bar or pip_size <= 0:
            return 1.0
        bar_range_pips = (bar.high - bar.low) / pip_size
        typical_range_pips = 20.0
        if bar_range_pips > typical_range_pips * 2.0:
            # Spread widens up to 2.5x during extreme volatility shocks
            return min(2.5, 1.0 + ((bar_range_pips - (typical_range_pips * 2.0)) / (typical_range_pips * 3.0)))
        return 1.0

    def _calculate_outcome(
        self,
        trade: BacktestTrade,
        exit_time: datetime,
        exit_price: float,
        reason: str,
        bar: Optional[PriceOHLCV] = None,
        apply_costs: Optional[bool] = None,
        atr_pips: Optional[float] = None,
    ) -> Dict[str, Any]:
        if apply_costs is None:
            apply_costs = getattr(self, "apply_costs", True)

        spec = get_instrument_spec(trade.symbol)
        pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)
        contract_size = self.get_contract_size(trade.symbol)

        # Realistic Weekend Gap Slippage Check (Non-crypto)
        if bar and getattr(bar, "open", None) is not None and "BTC" not in trade.symbol and "ETH" not in trade.symbol:
            # Check if bar opened with gap past stop loss
            if trade.direction.lower() == "buy" and reason in ("sl_hit", "be_sl_hit"):
                if bar.open < trade.stop_loss:
                    exit_price = bar.open  # Gapped through SL -> filled at open price
            elif trade.direction.lower() == "sell" and reason in ("sl_hit", "be_sl_hit"):
                if bar.open > trade.stop_loss:
                    exit_price = bar.open  # Gapped through SL -> filled at open price

        if trade.direction.lower() == "buy":
            gross_pnl_pips = (exit_price - trade.entry_price) / pip_size
            price_delta = exit_price - trade.entry_price
        else:
            gross_pnl_pips = (trade.entry_price - exit_price) / pip_size
            price_delta = trade.entry_price - exit_price

        friction_pips = 0.0
        commission_usd = 0.0
        lots = getattr(trade, "executed_lots", None) or 0.1
        if apply_costs:
            friction_cfg = _default_friction_for_symbol(trade.symbol, self.friction_profile)
            base_spread = friction_cfg.get("spread_pips", getattr(spec, "stops_level_pips", 1.5) or 1.5)
            base_slippage = friction_cfg.get("slippage_pips", 0.5)

            # Session-aware and volatility-shock spread multiplier
            session_mult = self._get_session_spread_multiplier(exit_time)
            vol_spread_mult = self._get_volatility_spread_multiplier(bar, pip_size) if bar else 1.0
            effective_spread = base_spread * session_mult * vol_spread_mult

            # Volatility-adjusted slippage with ATR
            effective_slippage = (
                self._get_volatility_slippage(bar, base_slippage, pip_size, atr_pips=atr_pips) if bar else base_slippage
            )

            # Latency model: execution latency delay induces micro-slippage penalty
            latency_slippage_pips = (self.latency_ms / 1000.0) * (base_slippage * 0.2)

            if trade.direction.lower() == "sell" and reason in ("sl_hit", "be_sl_hit", "tp_hit"):
                # Spread is already factored into Ask-based SL/TP exit trigger
                friction_pips = effective_slippage + latency_slippage_pips
            else:
                friction_pips = effective_spread + effective_slippage + latency_slippage_pips
            commission_usd = round(self.commission_per_lot_usd * lots, 2)

        net_pnl_pips = gross_pnl_pips - friction_pips
        friction_price = friction_pips * pip_size
        net_price_delta = price_delta - friction_price

        # Calculate exact dollar PnL using instrument pip value per lot
        pip_val = getattr(spec, "pip_value_per_lot", None)
        if not pip_val or pip_val <= 0:
            if pip_size > 0 and exit_price > 0:
                if trade.symbol.endswith("USD"):
                    pip_val = pip_size * contract_size
                elif trade.symbol.startswith("USD"):
                    pip_val = (pip_size * contract_size) / exit_price
                elif trade.symbol.endswith("JPY"):
                    # Convert JPY pip value (e.g. 1000 JPY) to USD using approximate rate (~150)
                    pip_val = (pip_size * contract_size) / 150.0
                else:
                    pip_val = 10.0
            else:
                pip_val = 10.0

        net_usd = (lots * net_pnl_pips * pip_val) - commission_usd
        gross_usd = lots * gross_pnl_pips * pip_val
        friction_usd = (lots * friction_pips * pip_val) + commission_usd

        notional = float(trade.entry_price or 0.0) * float(lots) * float(contract_size)
        if notional > 0:
            net_pnl_pct = (net_usd / notional) * 100.0
        elif trade.entry_price > 0:
            net_pnl_pct = (net_price_delta / trade.entry_price) * 100.0
        else:
            net_pnl_pct = 0.0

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
            "pnl_pct": round(net_pnl_pct, 4),
            "pnl_usd": round(net_usd, 2),
            "friction_pips": round(friction_pips, 1),
            "friction_usd": round(friction_usd, 2),
            "commission_usd": round(commission_usd, 2),
            "latency_ms": self.latency_ms,
        }
