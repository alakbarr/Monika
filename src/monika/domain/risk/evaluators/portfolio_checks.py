# ==============================================================================
# File: domain/risk/evaluators/portfolio_checks.py
# ==============================================================================

"""
Drawdown, portfolio heat, correlation exposure, and copula tail risk checks for RiskGate.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot
from monika.domain.risk.defaults import DEFAULT_CORRELATION_LIMIT, DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT
from monika.domain.risk.evaluators.base import (
    RiskEvaluatorBase,
    get_trading_day_start,
)
from monika.domain.risk.evaluators.portfolio_sizing_helpers import (
    compute_open_position_heat_usd,
    compute_risk_unit_for_position,
    compute_risk_unit_from_open_position,
    evaluate_verified_paper_drawdown_pnls,
    resolve_effective_equity,
)
from monika.domain.risk.position_math import validated_stop_distance
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)


@runtime_checkable
class _DynamicCorrHost(Protocol):
    async def _get_dynamic_correlation(
        self, session: Any, symbol1: str, symbol2: str, as_of: datetime | None = None
    ) -> tuple[float, float]: ...


class RiskPortfolioChecks(RiskEvaluatorBase):
    """Drawdown limits, portfolio correlation, and portfolio heat validation evaluator."""

    async def check_strategy_factor_exposure(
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

        from monika.domain.ports import get_strategy_factor_family

        if not factor_family:
            factor_family = get_strategy_factor_family(strat_id)

        risk_cfg = self._host_settings().get("trading", {}).get("risk", {})

        def _cfg_int(key: str, default: int) -> int:
            raw_v = risk_cfg.get(key)
            return int(default if raw_v is None else raw_v)

        family_defaults = {
            "mean_reversion_equity": _cfg_int("us_equity_max_concurrent", 14),
            "mean_reversion_index": _cfg_int("index_ibs_max_concurrent", 3),
            "breakout_metals": _cfg_int("metals_breakout_max_concurrent", 1),
            "trend_metals": _cfg_int("metals_trend_max_concurrent", _cfg_int("metals_max_concurrent", 3)),
            "trend_crypto": _cfg_int("crypto_max_concurrent", 2),
            "ai_discretionary": _cfg_int("max_concurrent_positions", 10),
            "ai_macro_council": _cfg_int("ai_council_max_concurrent", 8),
        }
        limit_val = risk_cfg.get("max_positions_per_factor_family")
        if isinstance(limit_val, dict):
            default_cap = family_defaults.get(factor_family, limit_val.get("default", 3))
            max_family_limit = int(limit_val.get(factor_family, default_cap))
        elif limit_val is not None:
            scalar_cap = int(limit_val)
            if factor_family in family_defaults:
                max_family_limit = min(int(family_defaults[factor_family]), scalar_cap)
            else:
                max_family_limit = scalar_cap
        else:
            max_family_limit = int(family_defaults.get(factor_family, 3))

        repo = self._resolve_risk_provider(session)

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
            if ana_id and repo is not None:
                ana_strat, ana_dec = await repo.get_analysis_factor_slot(int(ana_id), session=session)
                ana_slot = resolve_effective_strategy_slot(ana_strat, ana_dec)
                if ana_slot:
                    return get_strategy_factor_family(ana_slot)
            return None

        current_count = 0
        if simulated_positions is not None:
            for p in simulated_positions:
                if await _resolve_entry_family(p) == factor_family:
                    current_count += 1
        else:
            if repo is None:
                return False, "strategy_factor_exposure unverifiable: RiskDataProvider unavailable (fail-closed)"
            open_positions = await repo.get_open_positions_detailed(is_paper=is_paper, session=session)
            for pos in open_positions:
                if await _resolve_entry_family(pos) == factor_family:
                    current_count += 1

        if current_count >= max_family_limit:
            return (
                False,
                f"strategy_factor_exposure_limit: {factor_family} capacity reached ({current_count}/{max_family_limit})",
            )

        return True, f"factor_exposure_ok ({factor_family}: {current_count}/{max_family_limit})"

    async def check_weekly_drawdown(
        self,
        session: Any,
        equity: float | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        if is_backtest:
            return True, "weekly_drawdown_backtest_ok"
        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Weekly drawdown unverifiable: RiskDataProvider unavailable (fail-closed)"

        host = self._host()
        now = clock.now()
        week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        max_weekly = float(
            self._host_settings().get("trading", {}).get("risk", {}).get("max_weekly_drawdown_percent", 15.0)
        )
        is_paper_mode = is_paper if is_paper is not None else bool(getattr(host, "dry_run", False))
        eff_equity = resolve_effective_equity(
            equity, is_paper_mode, self._resolve_paper_initial_balance() if is_paper_mode else 0.0
        )
        if eff_equity <= 0:
            return False, "Weekly drawdown unverifiable: equity is missing or non-positive"

        if is_paper_mode:
            paper_snap = await repo.get_paper_drawdown_snapshot(
                week_start=week_start, today_start=week_start, now=now, session=session
            )
            paper_trades = paper_snap.get("weekly_closed") or []
            ok_v, total_paper_profit, err_msg = evaluate_verified_paper_drawdown_pnls(
                paper_trades, eff_equity, "Weekly"
            )
            if not ok_v:
                return False, err_msg
            weekly_pnl = (total_paper_profit / eff_equity) * 100.0
        else:
            live_snap = await repo.get_live_drawdown_snapshot(
                week_start=week_start, today_start=week_start, now=now, session=session
            )
            live_pnls = live_snap.get("weekly_live_pnl_usd") or []
            total_live_profit = sum(float(v or 0.0) for v in live_pnls)
            weekly_pnl = (total_live_profit / eff_equity) * 100.0

        if not math.isfinite(weekly_pnl):
            return False, "Weekly drawdown unverifiable: non-finite PnL (fail-closed)"
        if weekly_pnl <= -max_weekly:
            return False, f"Weekly loss {weekly_pnl:.2f}% >= limit {max_weekly}%"
        return True, f"weekly_pnl={weekly_pnl:.2f}%/{-max_weekly}%"

    async def check_daily_drawdown(
        self,
        session: Any,
        equity: float | None = None,
        simulated_daily_pnl: float | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """Periksa apakah drawdown hari ini (realized + unrealized loss) belum melampaui batas."""
        host = self._host()
        max_daily_dd = float(getattr(host, "max_daily_drawdown_pct", DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT))
        if is_backtest:
            if simulated_daily_pnl is not None and equity and equity > 0:
                drawdown_pct = (abs(simulated_daily_pnl) / equity * 100) if simulated_daily_pnl < 0 else 0.0
                if simulated_daily_pnl < 0 and drawdown_pct >= max_daily_dd:
                    return False, f"Simulated daily drawdown {drawdown_pct:.2f}% >= limit {max_daily_dd}%"
                return True, f"simulated_drawdown={drawdown_pct:.2f}%"
            return True, "backtest_mode_dd_ok"

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "Daily drawdown unverifiable: RiskDataProvider unavailable (fail-closed)"

        settings = self._host_settings()
        today_start = get_trading_day_start(settings)
        now = clock.now()
        week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        is_paper_mode = is_paper if is_paper is not None else bool(getattr(host, "dry_run", False))
        eff_equity = resolve_effective_equity(
            equity, is_paper_mode, self._resolve_paper_initial_balance() if is_paper_mode else 0.0
        )
        if eff_equity <= 0:
            return False, "Daily drawdown unverifiable: equity is missing or non-positive"

        mt5_client = getattr(host, "_mt5", None)
        if is_paper_mode:
            paper_snap = await repo.get_paper_drawdown_snapshot(
                week_start=week_start, today_start=today_start, now=now, session=session
            )
            closed_today = paper_snap.get("today_closed") or []
            ok_v, realized_pnl, err_msg = evaluate_verified_paper_drawdown_pnls(closed_today, eff_equity, "Daily")
            if not ok_v:
                return False, err_msg

            unrealized_pnl = 0.0
            for paper in paper_snap.get("open_papers") or []:
                last_bar = paper.get("last_db_price")
                if last_bar is None and mt5_client is not None and hasattr(mt5_client, "get_current_price"):
                    try:
                        async with asyncio.timeout(5.0):
                            q_px = await mt5_client.get_current_price(paper["symbol"])
                        if isinstance(q_px, dict):
                            px_val = float(q_px.get("bid") or q_px.get("last") or q_px.get("ask") or 0.0)
                            if px_val > 0:
                                last_bar = px_val
                    except Exception as exc:
                        logger.debug(
                            "Live quote lookup failed for paper mark-to-market (%s): %s",
                            paper.get("symbol"),
                            exc,
                        )
                if last_bar is None:
                    return False, (
                        f"Daily drawdown unverifiable: no price for open paper trade "
                        f"{paper.get('symbol')} id={paper.get('id')}"
                    )
                anchor = paper.get("initial_stop_loss")
                sl_dist = validated_stop_distance(paper.get("direction"), paper.get("entry_price"), anchor)
                if sl_dist is None:
                    return False, (
                        f"Daily drawdown unverifiable: invalid entry stop for open paper trade "
                        f"{paper.get('symbol')} id={paper.get('id')} (entry={paper.get('entry_price')}, anchor={anchor})"
                    )
                risk_pct = (
                    paper.get("initial_risk_pct")
                    if paper.get("initial_risk_pct") is not None
                    else paper.get("risk_pct")
                )
                if risk_pct is None or float(risk_pct) <= 0.0:
                    return False, (
                        f"Daily drawdown unverifiable: missing risk_pct for open paper trade "
                        f"{paper.get('symbol')} id={paper.get('id')}"
                    )
                entry_px = float(paper["entry_price"])
                diff = (
                    (float(last_bar) - entry_px)
                    if str(paper.get("direction")).lower() == "buy"
                    else (entry_px - float(last_bar))
                )
                trade_pnl_pct = float(risk_pct) * (diff / sl_dist)
                unrealized_pnl += eff_equity * (trade_pnl_pct / 100.0)
        else:
            live_snap = await repo.get_live_drawdown_snapshot(
                week_start=week_start, today_start=today_start, now=now, session=session
            )
            realized_pnl = float(live_snap.get("today_realized_pnl") or 0.0)

            if realized_pnl < 0:
                realized_dd = abs(realized_pnl) / eff_equity * 100
                if realized_dd >= max_daily_dd:
                    return False, (
                        f"Daily PnL loss {realized_dd:.2f}% >= limit {max_daily_dd}%. "
                        f"Total Daily PnL: ${realized_pnl:.2f}"
                    )

            unrealized_pnl = 0.0
            if mt5_client is not None:
                try:
                    async with asyncio.timeout(5.0):
                        positions = await mt5_client.get_open_positions()
                    if positions is None:
                        return False, "Daily drawdown unverifiable: MT5 returned None for open positions (fail-closed)"
                    unrealized_pnl = sum(float(p.get("profit", 0.0)) for p in positions)
                    if not math.isfinite(unrealized_pnl):
                        return (
                            False,
                            "Daily drawdown unverifiable: MT5 open position profit is non-finite (fail-closed)",
                        )
                except Exception as e:
                    logger.error(f"Failed to fetch MT5 positions for unrealized PnL: {e}")
                    return False, f"Daily drawdown unverifiable: MT5 open positions query failed: {e} (fail-closed)"
            elif is_paper is False:
                return False, "Daily drawdown unverifiable: MT5 client unavailable for live trading (fail-closed)"

        if not math.isfinite(realized_pnl) or not math.isfinite(unrealized_pnl):
            return False, "Daily drawdown unverifiable: non-finite realized or unrealized PnL (fail-closed)"
        total_daily_pnl = realized_pnl + unrealized_pnl
        drawdown_pct = (abs(total_daily_pnl) / eff_equity * 100) if total_daily_pnl < 0 else 0.0
        if not math.isfinite(drawdown_pct):
            return False, "Daily drawdown unverifiable: non-finite drawdown percentage (fail-closed)"

        if unrealized_pnl < 0:
            unrealized_dd_pct = abs(unrealized_pnl) / eff_equity * 100
            if unrealized_dd_pct >= max_daily_dd:
                return False, (
                    f"Unrealized drawdown {unrealized_dd_pct:.2f}% >= limit {max_daily_dd}%. "
                    f"Unrealized: ${unrealized_pnl:.2f}"
                )

        if total_daily_pnl < 0 and drawdown_pct >= max_daily_dd:
            return False, (
                f"Daily PnL loss {drawdown_pct:.2f}% >= limit {max_daily_dd}%. Total Daily PnL: ${total_daily_pnl:.2f}"
            )

        return True, f"drawdown={drawdown_pct:.2f}% (limit={max_daily_dd}%)"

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
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: Any | None = None,
    ) -> tuple[bool, str]:
        """Pastikan trade ini tidak melewati batas korelasi paparan mata uang / risk-dollar heat limit."""
        from monika.domain.market.instrument_identity import is_equity_cfd_symbol
        from monika.domain.risk.evaluators._council_risk_helpers import scope_entries_to_engine_leg
        from monika.domain.risk.portfolio_correlation_gate import (
            check_single_proposal_concentration,
            fetch_open_exposure_positions,
        )

        host = self._host()
        settings = self._host_settings()

        if open_positions is None:
            if simulated_positions is not None:
                open_positions = simulated_positions
            else:
                open_positions = await fetch_open_exposure_positions(
                    session, is_paper=is_paper, exclude_order_id=exclude_order_id
                )

        open_positions = scope_entries_to_engine_leg(
            list(open_positions),
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            symbol=symbol,
        )

        if not open_positions:
            ok_conc, conc_reason = check_single_proposal_concentration(
                symbol=symbol,
                direction=direction,
                open_positions=[],
                max_usd_exposure=int(
                    getattr(host, "correlation_limit", DEFAULT_CORRELATION_LIMIT) or DEFAULT_CORRELATION_LIMIT
                ),
                settings=settings or None,
                source_strategy_id=source_strategy_id,
                decision_source=decision_source,
            )
            if not ok_conc:
                return False, conc_reason
            return True, "no existing positions"

        risk_cfg = settings.get("trading", {}).get("risk", {})
        base_risk_pct = max(
            0.5,
            float(
                risk_cfg.get("risk_percent_per_trade")
                or risk_cfg.get("max_risk_per_trade_percent")
                or getattr(host, "max_risk_pct", 1.5)
                or 1.5
            ),
        )
        eff_eq = float(account_equity) if (account_equity is not None and account_equity > 0) else 0.0
        max_lot = float(risk_cfg.get("max_lot_per_symbol", 1.0) or 1.0)

        pos_list = []
        pos_units: list[tuple[str, float, str]] = []
        for pos in open_positions:
            p_sym = getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else None)
            if not p_sym:
                continue
            r_unit = compute_risk_unit_from_open_position(
                str(p_sym), pos, base_risk_pct=base_risk_pct, max_lot=max_lot, eff_eq=eff_eq
            )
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
            cand_risk_unit = compute_risk_unit_for_position(
                symbol, cand_v_f, base_risk_pct=base_risk_pct, max_lot=max_lot, eff_eq=eff_eq, sz=sizing
            )
        elif sizing is not None:
            cand_v_f = float(sizing.recommended_lots)
            if not math.isfinite(cand_v_f) or cand_v_f <= 0:
                return False, f"Correlation exposure unverifiable: invalid sizing lots {cand_v_f!r} (fail-closed)"
            cand_risk_unit = compute_risk_unit_for_position(
                symbol, cand_v_f, base_risk_pct=base_risk_pct, max_lot=max_lot, eff_eq=eff_eq, sz=sizing
            )
        else:
            cand_risk_unit = 1.0

        corr_limit_val = float(getattr(host, "correlation_limit", 3) or 3)
        eff_slot_c = resolve_effective_strategy_slot(source_strategy_id, decision_source)
        has_slot_decay_eq = (is_equity_cfd_symbol(symbol) and bool(risk_cfg.get("slot_decay_weights"))) or (
            eff_slot_c
            in (
                "connors_rsi2_equity",
                "index_ibs_pullback",
                "metals_donchian_trend",
                "crypto_donchian_h4",
                "equity_intraday_gap_fade",
            )
            and bool(risk_cfg.get("group_slot_decay_weights"))
        )
        eff_corr_limit = (
            max(corr_limit_val, float(risk_cfg.get("max_portfolio_heat_pct", corr_limit_val)))
            if has_slot_decay_eq
            else corr_limit_val
        )

        dyn_matrix = getattr(host, "dynamic_correlation_matrix", None)
        if pos_list and dyn_matrix is not None:
            try:
                candidate_pos = {"symbol": symbol, "direction": direction, "volume": cand_risk_unit}
                all_positions = pos_list + [candidate_pos]
                symbols = list(set(p["symbol"] for p in all_positions))
                corr_matrix = await dyn_matrix.get_matrix(session, symbols, as_of=as_of)
                if corr_matrix:
                    heat = dyn_matrix.calculate_portfolio_heat(all_positions, corr_matrix)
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

        correlated_exposure = max(cand_risk_unit, 0.1)
        corr_host = host if (host is not self and isinstance(host, _DynamicCorrHost)) else None

        for pos_sym_s, pos_unit, pos_dir in pos_units:
            if corr_host is not None:
                corr, std_dev = await corr_host._get_dynamic_correlation(session, symbol, pos_sym_s, as_of=as_of)
            else:
                corr, std_dev = await self.get_dynamic_correlation(session, symbol, pos_sym_s, as_of=as_of)

            if corr != 0.0 and abs(corr) > 0.7:
                volatility_multiplier = max(std_dev * 100, 0.1)
                normalized_exposure = pos_unit * volatility_multiplier
                same_dir = direction.strip().lower() == pos_dir.strip().lower()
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
            settings=settings,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )
        if not conc_ok:
            return False, conc_reason

        return True, f"correlation_ok (exposure={correlated_exposure:.2f}/{eff_corr_limit})"

    async def check_correlation(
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
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
        exclude_order_id: Any | None = None,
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
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
            exclude_order_id=exclude_order_id,
        )

    async def get_dynamic_correlation(
        self, session: Any, symbol1: str, symbol2: str, as_of: datetime | None = None
    ) -> tuple[float, float]:
        """Hitung korelasi harian secara dinamis berdasar PriceOHLCV, return (corr, std_dev2)."""
        import pandas as pd
        from monika.domain.market.dynamic_correlation import get_rolling_correlation

        sim_time = as_of or clock.now()
        corr, _source = await get_rolling_correlation(session, symbol1, symbol2, as_of=sim_time)
        fallback_std = 0.01

        try:
            repo = self._resolve_risk_provider(session)
            s2_rows = (
                await repo.get_series_points(
                    symbol=symbol2,
                    timeframe="D1",
                    end_time=sim_time,
                    limit=60,
                    descending=True,
                    series_kind="ohlcv",
                    session=session,
                )
                if repo is not None
                else []
            )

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

    async def check_total_portfolio_heat(
        self,
        session: Any,
        proposed_sizing: SizingResult,
        equity: float | None = None,
        simulated_positions: list | None = None,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        heat_cfg = self._host_settings().get("trading", {}).get("risk", {})
        max_heat_pct = float(heat_cfg.get("max_portfolio_heat_pct", 4.0))
        eff_equity = equity if (equity is not None and equity > 0) else self._resolve_paper_initial_balance()

        if simulated_positions is not None:
            open_positions = simulated_positions
        else:
            repo = self._resolve_risk_provider(session)
            if repo is None:
                return False, "Portfolio heat unverifiable: RiskDataProvider unavailable (fail-closed)"
            is_paper_mode = self._resolve_is_paper(is_paper)
            open_positions = await repo.get_open_positions_detailed(is_paper=is_paper_mode, session=session)
            excl_id = str((getattr(proposed_sizing, "metadata", None) or {}).get("exclude_order_id") or "")
            if hasattr(repo, "get_active_exposure_snapshot"):
                snap = await repo.get_active_exposure_snapshot("", is_paper=is_paper_mode, session=session)
                if isinstance(snap, dict) and isinstance(snap.get("pending_heat_orders"), list):
                    extra_pending = [
                        p
                        for p in snap["pending_heat_orders"]
                        if not excl_id or str(p.get("order_id") or p.get("id") or "") != excl_id
                    ]
                    if extra_pending:
                        open_positions = list(open_positions) + extra_pending

        sizer = self._get_sizer()

        async def _resolve_spec(sym: str) -> Any:
            try:
                return await sizer._get_instrument_spec_dynamic(session, sym)
            except Exception:
                return sizer._get_instrument_spec(sym)

        current_heat_usd = 0.0
        position_details: list[str] = []
        default_risk_pct = float(heat_cfg.get("risk_percent_per_trade", 1.5))

        for pos in open_positions:
            ok_pos, heat_usd, detail = await compute_open_position_heat_usd(
                pos,
                eff_equity=eff_equity,
                default_risk_pct=default_risk_pct,
                spec_resolver=_resolve_spec,
            )
            if not ok_pos:
                return False, detail
            current_heat_usd += heat_usd
            if detail:
                position_details.append(detail)

        proposed_heat_usd = proposed_sizing.risk_amount_usd
        if proposed_heat_usd is None or not math.isfinite(float(proposed_heat_usd)) or float(proposed_heat_usd) < 0:
            return (
                False,
                f"Portfolio heat unverifiable: invalid proposed risk_amount_usd={proposed_heat_usd!r} (fail-closed)",
            )
        total_heat_usd = current_heat_usd + float(proposed_heat_usd)
        total_heat_pct = (total_heat_usd / eff_equity * 100) if eff_equity > 0 else 0.0
        if not math.isfinite(total_heat_pct):
            return False, "Portfolio heat unverifiable: non-finite total portfolio heat percentage (fail-closed)"

        if total_heat_pct > max_heat_pct:
            return False, (
                f"Portfolio heat would reach {total_heat_pct:.1f}% "
                f"(limit={max_heat_pct}%). "
                f"Current positions actual risk: {', '.join(position_details)}. "
                f"Proposed: ${proposed_heat_usd:.2f} ({proposed_sizing.risk_percent:.1f}%)."
            )

        return True, f"portfolio_heat={total_heat_pct:.1f}%/{max_heat_pct}%"

    async def check_copula_tail_risk(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """Subsystem 5: Copula Tail Risk Haircut & Gate."""
        try:
            repo = self._resolve_risk_provider(session)
            if simulated_positions is not None:
                active_symbols = list(
                    {p.get("symbol") for p in simulated_positions if isinstance(p, dict) and p.get("symbol") != symbol}
                )
            else:
                if repo is None:
                    return False, "Copula tail risk unverifiable: RiskDataProvider unavailable (fail-closed)"
                active_symbols = await repo.get_active_other_symbols(
                    exclude_symbol=symbol, is_paper=is_paper, session=session
                )

            if not active_symbols:
                return True, "No concurrent portfolio positions for tail dependency"

            import numpy as np

            from monika.domain.ports import get_default_copula_tail_risk_fitter

            fit_clayton_copula = get_default_copula_tail_risk_fitter()
            if not callable(fit_clayton_copula):
                return True, "Copula fitter unavailable"

            if repo is None:
                return True, "Insufficient candle history for copula tail risk"

            now = as_of or clock.now()
            cutoff = now - timedelta(days=60)

            c_rows = await repo.get_series_points(
                symbol=symbol,
                timeframe="H1",
                start_time=cutoff,
                end_time=now,
                descending=False,
                series_kind="ohlcv",
                session=session,
            )
            if len(c_rows) < 30:
                return True, "Insufficient candle history for copula tail risk"

            c_dict = {row[0]: float(row[1]) for row in c_rows}

            for other_sym in active_symbols:
                o_rows = await repo.get_series_points(
                    symbol=other_sym,
                    timeframe="H1",
                    start_time=cutoff,
                    end_time=now,
                    descending=False,
                    series_kind="ohlcv",
                    session=session,
                )
                if len(o_rows) < 30:
                    continue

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

    # Backward-compatible aliases (until R5.4)
    _check_strategy_factor_exposure = check_strategy_factor_exposure
    _check_weekly_drawdown = check_weekly_drawdown
    _check_daily_drawdown = check_daily_drawdown
    _check_correlation = check_correlation
    _get_dynamic_correlation = get_dynamic_correlation
    _check_total_portfolio_heat = check_total_portfolio_heat
    _check_copula_tail_risk = check_copula_tail_risk


RiskPortfolioChecksMixin = RiskPortfolioChecks

__all__ = ["RiskPortfolioChecks", "RiskPortfolioChecksMixin"]
