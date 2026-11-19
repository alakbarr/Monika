# ==============================================================================
# File: domain/risk/evaluators/portfolio_checks.py
# ==============================================================================

"""
Drawdown, portfolio heat, correlation exposure, and copula tail risk checks for RiskGate.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone, UTC
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.risk.evaluators.base import (
    _RiskGateMixinBase,
    bind_module_models,
    get_trading_day_start,
    resolve_model,
)
from monika.domain.risk.position_math import validated_stop_distance
from monika.domain.risk.position_sizing import PositionSizer, SizingResult

Position: Any = resolve_model("Position")
RiskState: Any = resolve_model("RiskState")
TradeOutcome: Any = resolve_model("TradeOutcome")
PaperTradeRecord: Any = resolve_model("PaperTradeRecord")
AssetAnalysis: Any = resolve_model("AssetAnalysis")
PriceOHLCV: Any = resolve_model("PriceOHLCV")

bind_module_models(
    globals(),
    (
        "Position",
        "RiskState",
        "TradeOutcome",
        "PaperTradeRecord",
        "AssetAnalysis",
        "PriceOHLCV",
    ),
)

logger = logging.getLogger("TradingAgent.RiskGate")


class RiskPortfolioChecksMixin(_RiskGateMixinBase):
    """Drawdown limits, portfolio correlation, and portfolio heat validation mixin."""

    async def _check_strategy_factor_exposure(
        self,
        session: Any,
        analysis: Any,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """Limits portfolio concentration across strategy factor families with profile-aware capacity."""
        raw_strat_id = getattr(analysis, "source_strategy_id", None)
        dec_source = getattr(analysis, "decision_source", None)
        factor_family = getattr(analysis, "strategy_factor_family", None)
        if isinstance(analysis, dict):
            raw_strat_id = raw_strat_id or analysis.get("source_strategy_id") or analysis.get("strategy_id")
            dec_source = dec_source or analysis.get("decision_source")
            factor_family = factor_family or analysis.get("strategy_factor_family") or analysis.get("factor_family")
        strat_id = resolve_effective_strategy_slot(raw_strat_id, dec_source) or raw_strat_id

        if not strat_id and not factor_family:
            return True, "factor_exposure_na"

        from monika.domain.risk.ports import get_strategy_factor_family

        if not factor_family:
            factor_family = get_strategy_factor_family(strat_id)

        risk_cfg = self.settings.get("trading", {}).get("risk", {})
        family_defaults = {
            "mean_reversion_equity": int(risk_cfg.get("us_equity_max_concurrent", 12)),
            "breakout_metals": int(risk_cfg.get("metals_breakout_max_concurrent", 1)),
            "trend_metals": int(risk_cfg.get("metals_trend_max_concurrent", 1)),
            "ai_discretionary": int(risk_cfg.get("max_concurrent_positions", 10)),
        }
        limit_val = risk_cfg.get("max_positions_per_factor_family")
        if isinstance(limit_val, dict):
            default_cap = family_defaults.get(factor_family, limit_val.get("default", 3))
            max_family_limit = int(limit_val.get(factor_family, default_cap))
        elif limit_val is not None:
            if factor_family in family_defaults:
                max_family_limit = int(family_defaults[factor_family])
            else:
                max_family_limit = int(limit_val)
        else:
            max_family_limit = int(family_defaults.get(factor_family, 3))

        async def _resolve_entry_family(entry: Any) -> str | None:
            e_strat = (
                entry.get("source_strategy_id") or entry.get("strategy_id")
                if isinstance(entry, dict)
                else getattr(entry, "source_strategy_id", None)
            )
            e_dec = entry.get("decision_source") if isinstance(entry, dict) else getattr(entry, "decision_source", None)
            slot = resolve_effective_strategy_slot(e_strat, e_dec)
            if slot:
                return get_strategy_factor_family(slot)
            ana_id = entry.get("analysis_id") if isinstance(entry, dict) else getattr(entry, "analysis_id", None)
            if ana_id:
                ana_row = await session.get(AssetAnalysis, ana_id)
                ana_slot = (
                    resolve_effective_strategy_slot(
                        getattr(ana_row, "source_strategy_id", None),
                        getattr(ana_row, "decision_source", None),
                    )
                    if ana_row
                    else None
                )
                if ana_slot:
                    return get_strategy_factor_family(ana_slot)
            return None

        current_count = 0
        if simulated_positions is not None:
            for p in simulated_positions:
                if await _resolve_entry_family(p) == factor_family:
                    current_count += 1
        else:
            from sqlalchemy import select

            pos_stmt = select(Position).where(Position.status == "open")
            if is_paper is not None:
                pos_stmt = pos_stmt.where(Position.is_paper == is_paper)
            open_positions = (await session.execute(pos_stmt)).scalars().all()
            for pos in open_positions:
                if await _resolve_entry_family(pos) == factor_family:
                    current_count += 1

        if current_count >= max_family_limit:
            return (
                False,
                f"strategy_factor_exposure_limit: {factor_family} capacity reached ({current_count}/{max_family_limit})",
            )

        return True, f"factor_exposure_ok ({factor_family}: {current_count}/{max_family_limit})"

    async def _check_weekly_drawdown(
        self,
        session: Any,
        equity: float | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        if is_backtest:
            return True, "weekly_drawdown_backtest_ok"
        from datetime import timedelta
        from sqlalchemy import select

        now = clock.now()
        week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        max_weekly = float(self.settings.get("trading", {}).get("risk", {}).get("max_weekly_drawdown_percent", 15.0))
        # Direct callers (unit tests, wellness) historically used ``dry_run`` as
        # the paper-mode signal. The main evaluate() path passes is_paper
        # explicitly, so this default only preserves that contract.
        is_paper_mode = is_paper if is_paper is not None else bool(getattr(self, "dry_run", False))
        eff_equity = 0.0
        if equity is not None:
            try:
                cand_eq = float(equity)
                if math.isfinite(cand_eq) and cand_eq > 0:
                    eff_equity = cand_eq
            except TypeError, ValueError:
                eff_equity = 0.0
        if eff_equity <= 0 and is_paper_mode:
            cand_pt = self._resolve_paper_initial_balance()
            if math.isfinite(cand_pt) and cand_pt > 0:
                eff_equity = cand_pt
        if eff_equity <= 0:
            return False, "Weekly drawdown unverifiable: equity is missing or non-positive"

        if is_paper_mode:
            paper_trades = (
                (
                    await session.execute(
                        select(PaperTradeRecord).where(
                            PaperTradeRecord.closed_at >= week_start,
                            PaperTradeRecord.closed_at <= now,
                            PaperTradeRecord.status == "closed",
                        )
                    )
                )
                .scalars()
                .all()
            )
            # Phase 0 fail-closed: a closed trade whose entry-time anchor cannot
            # be verified must block the limit, not be silently counted as zero.
            unverified = [t for t in paper_trades if t.accounting_status not in ("ok", "not_filled")]
            if unverified:
                sample = unverified[0]
                return False, (
                    f"Weekly drawdown unverifiable: {len(unverified)} closed paper trade(s) this week lack "
                    f"a verified entry-time risk anchor (e.g. {sample.symbol} id={sample.id}, "
                    f"status={sample.accounting_status}). Refusing to trust unverified PnL."
                )
            verified = [t for t in paper_trades if t.accounting_status == "ok"]
            total_paper_profit = sum(eff_equity * (float(t.pnl_pct or 0.0) / 100.0) for t in verified)
            weekly_pnl = (total_paper_profit / eff_equity) * 100.0
        else:
            live_outcomes = (
                (
                    await session.execute(
                        select(TradeOutcome).where(TradeOutcome.closed_at >= week_start, TradeOutcome.closed_at <= now)
                    )
                )
                .scalars()
                .all()
            )
            total_live_profit = sum(float(o.pnl_usd or 0.0) for o in live_outcomes)
            weekly_pnl = (total_live_profit / eff_equity) * 100.0

        if weekly_pnl <= -max_weekly:
            return False, f"Weekly loss {weekly_pnl:.2f}% >= limit {max_weekly}%"
        return True, f"weekly_pnl={weekly_pnl:.2f}%/{-max_weekly}%"

    async def _check_daily_drawdown(
        self,
        session: Any,
        equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """Periksa apakah drawdown hari ini (realized + unrealized loss) belum melampaui batas."""
        if is_backtest:
            if simulated_daily_pnl is not None and equity and equity > 0:
                drawdown_pct = (abs(simulated_daily_pnl) / equity * 100) if simulated_daily_pnl < 0 else 0.0
                if simulated_daily_pnl < 0 and drawdown_pct >= self.max_daily_drawdown_pct:
                    return (
                        False,
                        f"Simulated daily drawdown {drawdown_pct:.2f}% >= limit {self.max_daily_drawdown_pct}%",
                    )
                return True, f"simulated_drawdown={drawdown_pct:.2f}%"
            return True, "backtest_mode_dd_ok"

        from sqlalchemy import select

        today_start = get_trading_day_start(self.settings)
        now = clock.now()
        # See _check_weekly_drawdown: evaluate() passes is_paper explicitly;
        # direct callers keep the historical dry_run signal.
        is_paper_mode = is_paper if is_paper is not None else bool(getattr(self, "dry_run", False))
        eff_equity = 0.0
        if equity is not None:
            try:
                candidate_eq = float(equity)
                if math.isfinite(candidate_eq) and candidate_eq > 0:
                    eff_equity = candidate_eq
            except TypeError, ValueError:
                eff_equity = 0.0
        if eff_equity <= 0 and is_paper_mode:
            candidate_pt = self._resolve_paper_initial_balance()
            if math.isfinite(candidate_pt) and candidate_pt > 0:
                eff_equity = candidate_pt
        if eff_equity <= 0:
            return False, "Daily drawdown unverifiable: equity is missing or non-positive"

        if is_paper_mode:
            # Paper closes never reach RiskGate.update_risk_state (that path is
            # wired to broker closes), so RiskState.daily_pnl is structurally
            # zero in paper mode. Derive today's realized PnL from the verified
            # paper ledger itself.
            closed_today = (
                (
                    await session.execute(
                        select(PaperTradeRecord).where(
                            PaperTradeRecord.status == "closed",
                            PaperTradeRecord.closed_at >= today_start,
                            PaperTradeRecord.closed_at <= now,
                        )
                    )
                )
                .scalars()
                .all()
            )
            unverified = [t for t in closed_today if t.accounting_status not in ("ok", "not_filled")]
            if unverified:
                sample = unverified[0]
                return False, (
                    f"Daily drawdown unverifiable: {len(unverified)} closed paper trade(s) today lack "
                    f"a verified entry-time risk anchor (e.g. {sample.symbol} id={sample.id}, "
                    f"status={sample.accounting_status}). Refusing to trust unverified PnL."
                )
            realized_pnl = sum(
                eff_equity * (float(t.pnl_pct or 0.0) / 100.0) for t in closed_today if t.accounting_status == "ok"
            )

            unrealized_pnl = 0.0
            open_papers = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.status == "open")
                        .where(PaperTradeRecord.is_pending_fill == False)
                        .where(PaperTradeRecord.opened_at <= clock.now())
                    )
                )
                .scalars()
                .all()
            )
            for paper in open_papers:
                last_bar = None
                for tf_cand in ("M15", "H1", "H4", "D1"):
                    last_bar = (
                        await session.execute(
                            select(PriceOHLCV.close)
                            .where(PriceOHLCV.symbol == paper.symbol)
                            .where(PriceOHLCV.timeframe == tf_cand)
                            .where(PriceOHLCV.timestamp <= clock.now())
                            .order_by(PriceOHLCV.timestamp.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if last_bar is not None:
                        break
                if last_bar is None and self._mt5 is not None and hasattr(self._mt5, "get_current_price"):
                    try:
                        q_px = await self._mt5.get_current_price(paper.symbol)
                        if isinstance(q_px, dict):
                            px_val = float(q_px.get("bid") or q_px.get("last") or q_px.get("ask") or 0.0)
                            if px_val > 0:
                                last_bar = px_val
                    except Exception:
                        pass
                if last_bar is None:
                    return False, (
                        f"Daily drawdown unverifiable: no price for open paper trade {paper.symbol} id={paper.id}"
                    )
                anchor = paper.initial_stop_loss
                if anchor is None and paper.analysis_id:
                    anchor = (
                        await session.execute(
                            select(AssetAnalysis.stop_loss).where(AssetAnalysis.id == paper.analysis_id)
                        )
                    ).scalar_one_or_none()
                sl_dist = validated_stop_distance(paper.direction, paper.entry_price, anchor)
                if sl_dist is None:
                    return False, (
                        f"Daily drawdown unverifiable: invalid entry stop for open paper trade "
                        f"{paper.symbol} id={paper.id} (entry={paper.entry_price}, anchor={anchor})"
                    )
                risk_pct = paper.initial_risk_pct if paper.initial_risk_pct is not None else paper.risk_pct
                if risk_pct is None or float(risk_pct) <= 0.0:
                    return False, (
                        f"Daily drawdown unverifiable: missing risk_pct for open paper trade "
                        f"{paper.symbol} id={paper.id}"
                    )
                diff = (
                    (float(last_bar) - paper.entry_price)
                    if paper.direction == "buy"
                    else (paper.entry_price - float(last_bar))
                )
                trade_pnl_pct = float(risk_pct) * (diff / sl_dist)
                unrealized_pnl += eff_equity * (trade_pnl_pct / 100.0)
        else:
            state = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            realized_pnl = float(state.daily_pnl) if state is not None else 0.0

            if realized_pnl < 0:
                realized_dd = abs(realized_pnl) / eff_equity * 100
                if realized_dd >= self.max_daily_drawdown_pct:
                    return False, (
                        f"Daily PnL loss {realized_dd:.2f}% >= limit {self.max_daily_drawdown_pct}%. "
                        f"Total Daily PnL: ${realized_pnl:.2f}"
                    )

            unrealized_pnl = 0.0
            if self._mt5 is not None:
                try:
                    positions = await self._mt5.get_open_positions()
                    if positions is None:
                        return (
                            False,
                            "Daily drawdown unverifiable: MT5 returned None for open positions (fail-closed)",
                        )
                    unrealized_pnl = sum(float(p.get("profit", 0.0)) for p in positions)
                except Exception as e:
                    logger.error(f"Failed to fetch MT5 positions for unrealized PnL: {e}")
                    return (
                        False,
                        f"Daily drawdown unverifiable: MT5 open positions query failed: {e} (fail-closed)",
                    )
            elif is_paper is False:
                return (
                    False,
                    "Daily drawdown unverifiable: MT5 client unavailable for live trading (fail-closed)",
                )

        # We track Daily Drawdown as the net daily PnL (realized + unrealized).
        # A true daily loss limit is based on the starting equity of the day.
        total_daily_pnl = realized_pnl + unrealized_pnl
        drawdown_pct = (abs(total_daily_pnl) / eff_equity * 100) if total_daily_pnl < 0 else 0.0

        # We also enforce that unrealized loss on its own cannot exceed the limit.
        if unrealized_pnl < 0:
            unrealized_dd_pct = abs(unrealized_pnl) / eff_equity * 100
            if unrealized_dd_pct >= self.max_daily_drawdown_pct:
                return False, (
                    f"Unrealized drawdown {unrealized_dd_pct:.2f}% >= limit {self.max_daily_drawdown_pct}%. "
                    f"Unrealized: ${unrealized_pnl:.2f}"
                )

        # Also check if daily PnL is already at max loss
        if total_daily_pnl < 0:
            if drawdown_pct >= self.max_daily_drawdown_pct:
                return False, (
                    f"Daily PnL loss {drawdown_pct:.2f}% >= limit {self.max_daily_drawdown_pct}%. "
                    f"Total Daily PnL: ${total_daily_pnl:.2f}"
                )

        return True, f"drawdown={drawdown_pct:.2f}% (limit={self.max_daily_drawdown_pct}%)"

    async def check_correlation_exposure(
        self,
        session: Any,
        symbol: str,
        direction: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        open_positions: list | None = None,
        volume: float | None = None,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        account_equity: float | None = None,
    ) -> tuple[bool, str]:
        """Pastikan trade ini tidak melewati batas korelasi paparan mata uang / risk-dollar heat limit."""
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol
        from monika.domain.risk.portfolio_correlation_gate import (
            check_single_proposal_concentration,
            fetch_open_exposure_positions,
        )

        if open_positions is None:
            if simulated_positions is not None:
                open_positions = simulated_positions
            else:
                open_positions = await fetch_open_exposure_positions(session, is_paper=is_paper)

        if not open_positions:
            ok_conc, conc_reason = check_single_proposal_concentration(
                symbol=symbol,
                direction=direction,
                open_positions=[],
                max_usd_exposure=int(getattr(self, "correlation_limit", 3) or 3),
                settings=self.settings if isinstance(self.settings, dict) else None,
            )
            if not ok_conc:
                return False, conc_reason
            return True, "no existing positions"

        risk_cfg = self.settings.get("trading", {}).get("risk", {}) if isinstance(self.settings, dict) else {}
        base_risk_pct = max(
            0.5,
            float(
                risk_cfg.get("risk_percent_per_trade")
                or risk_cfg.get("max_risk_per_trade_percent")
                or getattr(self, "max_risk_pct", 1.5)
                or 1.5
            ),
        )
        eff_eq = float(account_equity) if (account_equity is not None and account_equity > 0) else 0.0
        max_lot = float(risk_cfg.get("max_lot_per_symbol", 1.0) or 1.0)

        def _finite_pos_float(val: Any) -> float | None:
            if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
                return None
            f_val = float(val)
            return f_val if (math.isfinite(f_val) and f_val > 0.0) else None

        def _risk_unit_for_pos(
            sym_s: str, vol_val: float, raw_pos: Any | None = None, sz: SizingResult | None = None
        ) -> float:
            if sz is not None:
                sz_rpct = _finite_pos_float(getattr(sz, "risk_percent", None))
                if sz_rpct is not None:
                    return max(0.05, sz_rpct / base_risk_pct)
                sz_rusd = _finite_pos_float(getattr(sz, "risk_amount_usd", None))
                if sz_rusd is not None and eff_eq > 0:
                    return max(0.05, (sz_rusd / eff_eq * 100.0) / base_risk_pct)
            if raw_pos is not None:
                p_rpct = _finite_pos_float(
                    getattr(raw_pos, "initial_risk_pct", None)
                    or getattr(raw_pos, "risk_pct", None)
                    or (raw_pos.get("risk_pct") if isinstance(raw_pos, dict) else None)
                )
                if p_rpct is not None:
                    return max(0.05, p_rpct / base_risk_pct)
                p_rusd = _finite_pos_float(
                    getattr(raw_pos, "risk_amount_usd", None)
                    or (raw_pos.get("risk_amount_usd") if isinstance(raw_pos, dict) else None)
                )
                if p_rusd is not None and eff_eq > 0:
                    return max(0.05, (p_rusd / eff_eq * 100.0) / base_risk_pct)
            if is_equity_cfd_symbol(sym_s):
                # Normalized equity CFD fallback so raw equity contract shares do not inflate as FX standard lots
                return max(0.05, min(1.0, vol_val / 25.0))
            return vol_val / max(max_lot, 0.01)

        def _extract_open_lot(p: Any) -> float | None:
            for attr in ("volume", "lot_size", "requested_lot", "executed_lots"):
                raw = p.get(attr) if isinstance(p, dict) else getattr(p, attr, None)
                v = _finite_pos_float(raw)
                if v is not None:
                    return v
            return None

        def _risk_unit_from_position(sym_s: str, raw_pos: Any) -> float | None:
            p_rpct = _finite_pos_float(
                getattr(raw_pos, "initial_risk_pct", None)
                or getattr(raw_pos, "risk_pct", None)
                or (raw_pos.get("risk_pct") if isinstance(raw_pos, dict) else None)
            )
            if p_rpct is not None:
                return max(0.05, p_rpct / base_risk_pct)
            p_rusd = _finite_pos_float(
                getattr(raw_pos, "risk_amount_usd", None)
                or (raw_pos.get("risk_amount_usd") if isinstance(raw_pos, dict) else None)
            )
            if p_rusd is not None and eff_eq > 0:
                return max(0.05, (p_rusd / eff_eq * 100.0) / base_risk_pct)
            p_vol = _extract_open_lot(raw_pos)
            if p_vol is None:
                return None
            return _risk_unit_for_pos(sym_s, p_vol, raw_pos=raw_pos)

        # Evaluate portfolio heat using DynamicCorrelationMatrix weighted by risk units
        pos_list = []
        pos_units: list[tuple[str, float, str]] = []
        for pos in open_positions:
            p_sym = getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else None)
            if not p_sym:
                continue
            r_unit = _risk_unit_from_position(str(p_sym), pos)
            if r_unit is None:
                return (
                    False,
                    f"Correlation exposure unverifiable: open position {p_sym} missing valid risk/volume (fail-closed)",
                )
            p_dir = getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "buy")
            pos_list.append({"symbol": str(p_sym), "volume": r_unit, "direction": str(p_dir)})
            pos_units.append((str(p_sym), r_unit, str(p_dir)))

        if volume is not None:
            cand_v_f = float(volume)
            if not math.isfinite(cand_v_f) or cand_v_f <= 0:
                return False, f"Correlation exposure unverifiable: invalid candidate volume {volume!r} (fail-closed)"
            cand_risk_unit = _risk_unit_for_pos(symbol, cand_v_f, sz=sizing)
        elif sizing is not None:
            cand_v_f = float(sizing.recommended_lots)
            if not math.isfinite(cand_v_f) or cand_v_f <= 0:
                return False, f"Correlation exposure unverifiable: invalid sizing lots {cand_v_f!r} (fail-closed)"
            cand_risk_unit = _risk_unit_for_pos(symbol, cand_v_f, sz=sizing)
        else:
            cand_risk_unit = 1.0  # Normalized 1R unit when correlation check invoked standalone without sizing
        corr_limit_val = float(getattr(self, "correlation_limit", 3) or 3)
        has_slot_decay_eq = is_equity_cfd_symbol(symbol) and bool(risk_cfg.get("slot_decay_weights"))
        eff_corr_limit = (
            max(corr_limit_val, float(risk_cfg.get("max_portfolio_heat_pct", corr_limit_val)))
            if has_slot_decay_eq
            else corr_limit_val
        )

        if pos_list and hasattr(self, "dynamic_correlation_matrix"):
            try:
                candidate_pos = {
                    "symbol": symbol,
                    "direction": direction,
                    "volume": cand_risk_unit,
                }
                all_positions = pos_list + [candidate_pos]
                symbols = list(set([p["symbol"] for p in all_positions]))
                corr_matrix = await self.dynamic_correlation_matrix.get_matrix(session, symbols, as_of=as_of)
                if corr_matrix:
                    heat = self.dynamic_correlation_matrix.calculate_portfolio_heat(all_positions, corr_matrix)
                    if heat.get("portfolio_heat", 0.0) > eff_corr_limit:
                        return False, (
                            f"Correlated exposure limit exceeded: calculated portfolio heat {heat['portfolio_heat']:.2f} "
                            f"> limit {eff_corr_limit}"
                        )
                    if heat.get("is_fused") and not has_slot_decay_eq:
                        return False, (
                            f"Correlation contagion fused: portfolio graph edge density {heat.get('edge_density', 0.0):.2f} "
                            f">= 0.32 critical contagion threshold"
                        )
            except Exception as exc:
                logger.debug(f"DynamicCorrelationMatrix evaluation fallback: {exc}")

        correlated_exposure = max(cand_risk_unit, 0.1)  # Normalized base exposure for the new trade

        for pos_sym_s, pos_unit, pos_dir in pos_units:
            # Dynamic correlation calculation and std_dev
            corr, std_dev = await self._get_dynamic_correlation(session, symbol, pos_sym_s, as_of=as_of)

            if corr != 0.0 and abs(corr) > 0.7:
                # Volatility-adjusted exposure: Aset dengan volatilitas rendah memiliki penalty lebih kecil
                volatility_multiplier = max(std_dev * 100, 0.1)

                normalized_exposure = pos_unit * volatility_multiplier

                same_dir = direction == pos_dir
                actual_direction_factor = 1 if (corr > 0 and same_dir) or (corr < 0 and not same_dir) else -0.5
                correlated_exposure += abs(corr) * normalized_exposure * max(0, actual_direction_factor)

        if correlated_exposure > eff_corr_limit:
            return False, (
                f"Correlated exposure limit exceeded: calculated exposure {correlated_exposure:.2f} "
                f"> limit {eff_corr_limit}"
            )

        conc_ok, conc_reason = check_single_proposal_concentration(
            symbol=symbol,
            direction=direction,
            open_positions=open_positions,
            max_usd_exposure=int(corr_limit_val),
            settings=self.settings,
        )
        if not conc_ok:
            return False, conc_reason

        return True, f"correlation_ok (exposure={correlated_exposure:.2f}/{eff_corr_limit})"

    async def _check_correlation(
        self,
        session: Any,
        symbol: str,
        direction: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        volume: float | None = None,
        is_paper: bool | None = None,
        sizing: SizingResult | None = None,
        account_equity: float | None = None,
    ) -> tuple[bool, str]:
        """Pastikan trade ini tidak melewati batas korelasi paparan mata uang."""
        return await self.check_correlation_exposure(
            session=session,
            symbol=symbol,
            direction=direction,
            simulated_positions=simulated_positions,
            as_of=as_of,
            volume=volume,
            is_paper=is_paper,
            sizing=sizing,
            account_equity=account_equity,
        )

    async def _get_dynamic_correlation(
        self, session: Any, symbol1: str, symbol2: str, as_of: datetime | None = None
    ) -> tuple[float, float]:
        """Hitung korelasi harian secara dinamis berdasar PriceOHLCV, return (corr, std_dev2)."""
        import pandas as pd
        from sqlalchemy import select

        from monika.domain.market.dynamic_correlation import get_rolling_correlation

        sim_time = as_of or clock.now()
        corr, source = await get_rolling_correlation(session, symbol1, symbol2, as_of=sim_time)
        fallback_std = 0.01

        try:
            s2_stmt = select(PriceOHLCV.timestamp, PriceOHLCV.close).where(
                PriceOHLCV.symbol == symbol2, PriceOHLCV.timeframe == "D1"
            )
            if sim_time is not None:
                s2_stmt = s2_stmt.where(PriceOHLCV.timestamp <= sim_time)

            s2_rows = (await session.execute(s2_stmt.order_by(PriceOHLCV.timestamp.desc()).limit(60))).all()

            if len(s2_rows) >= 30:
                df2 = pd.DataFrame(s2_rows, columns=["timestamp", "close2"]).set_index("timestamp").sort_index()
                try:
                    raw_val: Any = df2["close2"].pct_change().std()
                    std2_raw = float(raw_val)
                    std2 = fallback_std if math.isnan(std2_raw) else std2_raw
                except TypeError, ValueError:
                    std2 = fallback_std
            else:
                std2 = fallback_std
        except Exception:
            std2 = fallback_std

        return float(corr), float(std2)

    async def _check_total_portfolio_heat(
        self,
        session: Any,
        proposed_sizing: SizingResult,
        equity: float | None = None,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        from sqlalchemy import select

        heat_cfg = self.settings.get("trading", {}).get("risk", {})
        max_heat_pct = float(heat_cfg.get("max_portfolio_heat_pct", 4.0))
        eff_equity = equity if (equity is not None and equity > 0) else self._resolve_paper_initial_balance()

        if simulated_positions is not None:
            open_positions = simulated_positions
        else:
            is_paper_mode = self._resolve_is_paper(is_paper)
            if is_paper_mode:
                if PaperTradeRecord is not None:
                    open_positions = (
                        (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                        .scalars()
                        .all()
                    )
                else:
                    open_positions = (
                        (
                            await session.execute(
                                select(Position).where(Position.status == "open", Position.is_paper == True)
                            )
                        )
                        .scalars()
                        .all()
                    )
            else:
                open_positions = (
                    (
                        await session.execute(
                            select(Position).where(Position.status == "open", Position.is_paper == False)
                        )
                    )
                    .scalars()
                    .all()
                )

        current_heat_usd = 0.0
        position_details = []

        for pos in open_positions:
            pos_sym = getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else None)
            if not pos_sym:
                continue
            pos_entry = getattr(pos, "entry_price", None) or (pos.get("entry_price") if isinstance(pos, dict) else None)
            pos_sl = (
                getattr(pos, "sl", None)
                or getattr(pos, "stop_loss", None)
                or (pos.get("sl") or pos.get("stop_loss") if isinstance(pos, dict) else None)
            )
            pos_vol: Any = None
            for attr in ("volume", "lot_size", "requested_lot", "executed_lots"):
                cand = pos.get(attr) if isinstance(pos, dict) else getattr(pos, attr, None)
                if cand is not None and not isinstance(cand, bool):
                    pos_vol = cand
                    break
            pos_dir = getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "buy")

            if pos_entry is None or pos_vol is None:
                return False, (
                    f"Portfolio heat unverifiable: open position {pos_sym} missing entry_price or volume (fail-closed)"
                )
            try:
                pos_entry_f = float(pos_entry)
                pos_vol_f = float(pos_vol)
            except TypeError, ValueError:
                pos_entry_f, pos_vol_f = 0.0, 0.0
            if not math.isfinite(pos_entry_f) or pos_entry_f <= 0 or not math.isfinite(pos_vol_f) or pos_vol_f <= 0:
                return False, (
                    f"Portfolio heat unverifiable: open position {pos_sym} has non-finite/non-positive "
                    f"entry_price={pos_entry!r} or volume={pos_vol!r} (fail-closed)"
                )

            pos_sym_str = str(pos_sym)

            # Hitung risiko aktual posisi terbuka
            if pos_sl and float(pos_sl) > 0:
                d_entry = Decimal(str(pos_entry))
                d_sl = Decimal(str(pos_sl))
                d_sl_distance = abs(d_entry - d_sl)
                sl_distance = float(d_sl_distance)

                # Check breakeven (SL past/at entry)
                if pos_dir == "buy" and pos_sl >= pos_entry:
                    heat_this_position = 0.0
                    position_details.append(f"{pos_sym_str}: $0 (breakeven)")
                elif pos_dir == "sell" and pos_sl <= pos_entry:
                    heat_this_position = 0.0
                    position_details.append(f"{pos_sym_str}: $0 (breakeven)")
                else:
                    from monika.domain.risk.position_sizing import PositionSizer

                    sizer = PositionSizer(self.settings, mt5_client=self._mt5)
                    try:
                        spec = await sizer._get_instrument_spec_dynamic(session, pos_sym_str)
                    except Exception:
                        spec = sizer._get_instrument_spec(pos_sym_str)

                    if spec and spec.pip_size > 0 and spec.pip_value_per_lot > 0:
                        d_pip_size = Decimal(str(spec.pip_size))
                        d_pip_val = Decimal(str(spec.pip_value_per_lot))
                        d_pos_vol = Decimal(str(pos_vol))
                        d_sl_distance_pips = d_sl_distance / d_pip_size
                        # Actual risk = SL_pips * pip_value * lots using Decimal
                        d_heat = d_sl_distance_pips * d_pip_val * d_pos_vol
                        heat_this_position = float(d_heat)
                        # No artificial risk capping: true portfolio heat must reflect exact SL risk
                        position_details.append(f"{pos_sym}: ~${heat_this_position:.2f} (actual SL risk)")
                    else:
                        # Fallback to default estimate
                        heat_this_position = eff_equity * (float(heat_cfg.get("risk_percent_per_trade", 1.5)) / 100.0)
                        position_details.append(f"{pos_sym}: ~${heat_this_position:.2f} (estimated)")
            else:
                # Fail-Closed on Naked SL: an open position without SL represents unbounded ruin risk
                return False, (
                    f"Portfolio heat rejected: open position {pos_sym_str} has no stop loss "
                    f"(unbounded ruin risk, fail-closed)"
                )

            current_heat_usd += heat_this_position

        proposed_heat_usd = proposed_sizing.risk_amount_usd
        total_heat_usd = current_heat_usd + proposed_heat_usd
        total_heat_pct = (total_heat_usd / eff_equity * 100) if eff_equity > 0 else 0.0

        if total_heat_pct > max_heat_pct:
            return False, (
                f"Portfolio heat would reach {total_heat_pct:.1f}% "
                f"(limit={max_heat_pct}%). "
                f"Current positions actual risk: {', '.join(position_details)}. "
                f"Proposed: ${proposed_heat_usd:.2f} ({proposed_sizing.risk_percent:.1f}%)."
            )

        return True, f"portfolio_heat={total_heat_pct:.1f}%/{max_heat_pct}%"

    async def _check_copula_tail_risk(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """
        Subsystem 5: Copula Tail Risk Haircut & Gate.
        Inspects Clayton (lower tail) dependency against existing open positions.
        If tail risk lambda > 0.40, enforces caution or rejection to protect against market crash contagion.
        """
        try:
            from sqlalchemy import select

            if simulated_positions is not None:
                active_symbols = list(
                    {p.get("symbol") for p in simulated_positions if isinstance(p, dict) and p.get("symbol") != symbol}
                )
            else:
                stmt = select(Position.symbol).where(Position.symbol != symbol).where(Position.status == "open")
                if is_paper is not None:
                    stmt = stmt.where(Position.is_paper == is_paper)
                active_symbols = (await session.execute(stmt.distinct())).scalars().all()

            if not active_symbols:
                return True, "No concurrent portfolio positions for tail dependency"

            import numpy as np

            from monika.domain.risk.ports import get_default_copula_tail_risk_fitter

            fit_clayton_copula = get_default_copula_tail_risk_fitter()
            if not callable(fit_clayton_copula):
                return True, "Copula fitter unavailable"

            now = as_of or clock.now()
            cutoff = now - timedelta(days=60)

            c_stmt = (
                select(PriceOHLCV.timestamp, PriceOHLCV.close)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == "H1")
                .where(PriceOHLCV.timestamp >= cutoff)
                .where(PriceOHLCV.timestamp <= now)
                .order_by(PriceOHLCV.timestamp.asc())
            )
            c_rows = (await session.execute(c_stmt)).all()
            if len(c_rows) < 30:
                return True, "Insufficient candle history for copula tail risk"

            c_dict = {row[0]: float(row[1]) for row in c_rows}

            for other_sym in active_symbols[:3]:
                o_stmt = (
                    select(PriceOHLCV.timestamp, PriceOHLCV.close)
                    .where(PriceOHLCV.symbol == other_sym)
                    .where(PriceOHLCV.timeframe == "H1")
                    .where(PriceOHLCV.timestamp >= cutoff)
                    .where(PriceOHLCV.timestamp <= now)
                    .order_by(PriceOHLCV.timestamp.asc())
                )
                o_rows = (await session.execute(o_stmt)).all()
                if len(o_rows) < 30:
                    continue

                # Inner join on synchronized timestamps to eliminate weekend/holiday shifts
                common_ts = sorted(set(c_dict.keys()).intersection({r[0] for r in o_rows}))
                if len(common_ts) < 30:
                    continue

                o_dict = {row[0]: float(row[1]) for row in o_rows}
                c_synced = np.array([c_dict[t] for t in common_ts], dtype=float)
                o_synced = np.array([o_dict[t] for t in common_ts], dtype=float)

                c_returns = np.diff(c_synced) / c_synced[:-1]
                o_returns = np.diff(o_synced) / o_synced[:-1]

                fit_res = fit_clayton_copula(c_returns, o_returns)
                lower_tail = float(fit_res.get("lower_tail_dependence", 0.0)) if isinstance(fit_res, dict) else 0.0

                if lower_tail > 0.40:
                    return (
                        False,
                        f"Extreme crash contagion tail risk: Clayton lambda={lower_tail:.2f} > 0.40 with active position in {other_sym}",
                    )

        except Exception as e:
            logger.warning(f"[{symbol}] Copula tail risk check failed: {e}")
            return False, f"copula_tail_risk_check_failed: {e}"

        return True, "Copula tail risk within institutional limits"


__all__ = ["RiskPortfolioChecksMixin"]
