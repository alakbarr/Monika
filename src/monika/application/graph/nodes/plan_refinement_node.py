import logging
import math
import re
from typing import Any, AsyncContextManager, Dict, List, Optional

from langchain_core.runnables.config import RunnableConfig

from monika.application.graph.state import TradingState
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.PlanRefinementNode")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def _is_reason_negotiable(reason: str) -> bool:
    """Determine if a rejection reason can be resolved via parameter refinement."""
    r_lower = str(reason).lower()
    non_negotiable = [
        "calendar proximity",
        "high-impact",
        "crisis",
        "vix >=",
        "drawdown",
        "stale market data",
        "symbol wr <",
        "permanent_error",
        "blacklisted",
        "slippage",
        "spread ceiling",
        "max spread",
        "cost exceeds",
        "liquidity",
        "market closed",
    ]
    if any(tok in r_lower for tok in non_negotiable):
        return False

    negotiable_patterns = [
        r"\bgeometry\b",
        r"\bsl\b",
        r"\bstop\s*loss\b",
        r"\btp\b",
        r"\btake\s*profit\b",
        r"\blot\b",
        r"\bheat\b",
        r"\bsizing\b",
        r"\brisk_multiplier\b",
        r"\bdrift\b",
        r"\bstaleness\b",
        r"\bcone\b",
        r"\brr\b",
        r"\bratio\b",
    ]
    return any(re.search(pat, r_lower) for pat in negotiable_patterns)


async def plan_refinement_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    LangGraph Plan Refinement Node (Phase 3: Bidirectional LangGraph Re-Planning Loop).

    When RiskGate rejects trade proposals for negotiable parameters (such as SL too tight,
    lot size exceeding portfolio heat, or entry price drift), this node acts as an
    Adjudicator to refine the proposal parameters and route back into RiskGate (up to 2 iterations).
    """
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    settings = scheduler.settings if scheduler else {}

    refinement_count = state.get("refinement_count", 0) + 1
    rejection_feedback = state.get("rejection_feedback") or {}
    rejected_items = rejection_feedback.get("rejected_items", [])
    summary = dict(state.get("summary", {}))

    logger.info(
        f"[PlanRefinementNode] Running plan refinement iteration {refinement_count}/2 for {len(rejected_items)} rejected items"
    )

    if refinement_count > 2 or not rejected_items:
        logger.warning(
            f"[PlanRefinementNode] Refinement limit reached ({refinement_count}) or empty items. Halting refinement."
        )
        return {
            "actionable_trades": [],
            "approved_trades": [],
            "refinement_count": refinement_count,
            "is_negotiable_rejection": False,
            "rejection_feedback": None,
            "summary": summary,
        }

    refined_trades: List[tuple] = []

    async with get_session() as session:
        for item in rejected_items:
            sym = item.get("symbol")
            trade = dict(item.get("trade") or {})
            reasons = item.get("reasons") or []
            analysis_id = trade.get("analysis_id")

            if not _is_reason_negotiable(" ".join(reasons)):
                logger.info(f"[PlanRefinementNode] Trade {sym} rejection reasons are non-negotiable: {reasons}")
                continue

            def _finite_float(val: Any, default: float = 0.0) -> Optional[float]:
                if val is None:
                    return default
                if isinstance(val, bool):
                    return None
                try:
                    fv = float(val)
                except ValueError, TypeError:
                    return None
                return fv if math.isfinite(fv) else None

            entry_opt = _finite_float(trade.get("entry_price") or trade.get("price"), 0.0)
            sl_opt = _finite_float(trade.get("stop_loss") or trade.get("sl"), 0.0)
            tp_opt = _finite_float(trade.get("take_profit") or trade.get("tp"), 0.0)
            rm_opt = _finite_float(trade.get("risk_multiplier"), 1.0)
            if entry_opt is None or sl_opt is None or tp_opt is None or rm_opt is None or rm_opt <= 0.0:
                logger.warning(
                    "[PlanRefinementNode] Non-finite or invalid trade fields for %s. Dropping (fail-closed).", sym
                )
                continue
            entry, sl, tp, risk_mult = entry_opt, sl_opt, tp_opt, rm_opt
            decision = str(trade.get("decision") or "").lower()

            adjusted = False
            adjustment_notes = []

            # 1. Adjust for portfolio heat / lot size / correlation reduction
            if any(
                tok in " ".join(reasons).lower() for tok in ["heat", "lot", "sizing", "risk_multiplier", "correlation"]
            ):
                new_mult = round(max(0.1, risk_mult * 0.5), 3)
                trade["risk_multiplier"] = new_mult
                adjusted = True
                adjustment_notes.append(
                    f"Risk multiplier scaled from {risk_mult} -> {new_mult} to satisfy portfolio heat."
                )

            # 2. Programmatic SMC Structure Re-Anchoring for SL too tight, geometry, or noise cone
            if any(tok in " ".join(reasons).lower() for tok in ["sl", "stop loss", "geometry", "cone"]):
                try:
                    from monika.application.graph.nodes.risk.level_synthesizer import resolve_and_repair_levels

                    state_asset_analyses = state.get("asset_analyses") if isinstance(state, dict) else None
                    # Mark existing SL/TP as invalid so level synthesizer re-derives noise-clearing structural/ATR levels
                    repair_trade = dict(trade)
                    repair_trade["stop_loss"] = 0.0
                    repair_trade["take_profit"] = 0.0
                    repaired_entry, repaired_sl, repaired_tp = await resolve_and_repair_levels(
                        session=session,
                        scheduler=scheduler,
                        symbol=sym,
                        r=repair_trade,
                        ana=None,
                        state_asset_analyses=state_asset_analyses,
                    )
                    if repaired_entry > 0 and repaired_sl > 0 and repaired_tp > 0:
                        trade["entry_price"] = repaired_entry
                        trade["stop_loss"] = repaired_sl
                        trade["take_profit"] = repaired_tp
                        adjusted = True
                        adjustment_notes.append(
                            f"Levels structurally re-anchored via SMC synthesis: Entry={repaired_entry}, SL={repaired_sl}, TP={repaired_tp}"
                        )
                    else:
                        logger.warning(
                            f"[PlanRefinementNode] Structural SMC re-anchoring failed for {sym}. Dropping trade."
                        )
                        continue
                except Exception as repair_err:
                    logger.warning(f"[PlanRefinementNode] Level repair error for {sym}: {repair_err}. Dropping trade.")
                    continue

            # 3. Adjust for entry price drift / staleness (use updated SL/TP if adjusted by step 2)
            if any(tok in " ".join(reasons).lower() for tok in ["drift", "staleness"]):
                live_price = item.get("current_price")
                live_flt = _finite_float(live_price, 0.0)
                if live_flt is not None and live_flt > 0:
                    current_entry = float(trade.get("entry_price") or entry)
                    current_sl = float(trade.get("stop_loss") or sl)
                    current_tp = float(trade.get("take_profit") or tp)

                    invalidated = (decision == "buy" and live_flt <= current_sl) or (
                        decision == "sell" and live_flt >= current_sl
                    )
                    if invalidated:
                        logger.warning(
                            f"[PlanRefinementNode] Price drifted past invalidation level ({live_flt} vs SL {current_sl}) for {sym}. Dropping trade."
                        )
                        continue

                    drift_offset = live_flt - current_entry
                    trade["entry_price"] = live_flt
                    trade["stop_loss"] = round(current_sl + drift_offset, 5)
                    trade["take_profit"] = round(current_tp + drift_offset, 5)
                    adjusted = True
                    adjustment_notes.append(
                        f"Entry recalibrated to live price {live_flt} (offset {drift_offset:+.5f})."
                    )

            if adjusted:
                # Enforce strict directional geometry invariant post-refinement (fail-closed)
                f_ent = _finite_float(trade.get("entry_price"), entry)
                f_sl = _finite_float(trade.get("stop_loss"), sl)
                f_tp = _finite_float(trade.get("take_profit"), tp)
                if f_ent is None or f_sl is None or f_tp is None or f_ent <= 0 or f_sl <= 0 or f_tp <= 0:
                    logger.warning("[PlanRefinementNode] Invalid refined levels for %s. Dropping (fail-closed).", sym)
                    continue
                if (decision == "buy" and not (f_sl < f_ent < f_tp)) or (
                    decision == "sell" and not (f_tp < f_ent < f_sl)
                ):
                    logger.warning(
                        "[PlanRefinementNode] Refined geometry inverted for %s (%s: entry=%s sl=%s tp=%s). Dropping.",
                        sym,
                        decision,
                        f_ent,
                        f_sl,
                        f_tp,
                    )
                    continue
                # Recalculate position sizing fail-closed
                try:
                    from monika.core.container import resolve_shared_position_sizer

                    sizer = (
                        configurable.get("position_sizer") if isinstance(configurable, dict) else None
                    ) or resolve_shared_position_sizer(settings=settings)
                    raw_eq = trade.get("account_equity")
                    if raw_eq is None:
                        raw_eq = state.get("account_equity")
                    equity = float(raw_eq) if raw_eq is not None else 0.0
                    if not math.isfinite(equity) or equity <= 0:
                        logger.warning(
                            f"[PlanRefinementNode] Equity unavailable or non-positive for {sym} ({raw_eq!r}). Dropping trade (fail-closed)."
                        )
                        continue
                    sizing_res = await sizer.calculate_with_session(
                        session=session,
                        symbol=sym,
                        direction=decision or "buy",
                        entry_price=float(trade.get("entry_price") or entry),
                        stop_loss=float(trade.get("stop_loss") or sl),
                        take_profit=float(trade.get("take_profit") or tp) if (trade.get("take_profit") or tp) else None,
                        account_equity=equity,
                        risk_percent_override=float(trade.get("risk_multiplier", 1.0)) * sizer.risk_percent,
                    )
                    if sizing_res.recommended_lots <= 0:
                        logger.warning(
                            f"[PlanRefinementNode] Recalculated size for {sym} is <= 0 ({sizing_res.recommended_lots}). Dropping trade."
                        )
                        continue
                    trade["lot_size"] = sizing_res.recommended_lots
                    trade["sizing"] = sizing_res
                    adjustment_notes.append(f"Position size recalculated to {sizing_res.recommended_lots} lots.")
                except Exception as sz_err:
                    logger.error(
                        f"[PlanRefinementNode] Sizing recalculation failed for {sym}: {sz_err}. Dropping trade."
                    )
                    continue

                # Update DB AssetAnalysis record
                if analysis_id:
                    try:
                        store = _graph_store()
                        ana: Any = await store.get_asset_analysis(int(analysis_id), tx=session)
                        if ana:
                            ana.stop_loss = trade.get("stop_loss")
                            ana.take_profit = trade.get("take_profit")
                            ana.risk_multiplier = trade.get("risk_multiplier")
                            ana.was_debate_modified = True
                            curr_notes = ana.execution_notes or ""
                            ana.execution_notes = (
                                curr_notes + f" | [Refined Iteration {refinement_count}]: {'; '.join(adjustment_notes)}"
                            ).strip()
                            await store.commit_tx(tx=session)
                    except Exception as db_err:
                        logger.warning(f"[PlanRefinementNode] Failed to update AssetAnalysis {analysis_id}: {db_err}")

                refined_trades.append((sym, trade))
                logger.info(f"[PlanRefinementNode] Successfully refined {sym}: {'; '.join(adjustment_notes)}")

    summary["plan_refinements"] = {
        "iteration": refinement_count,
        "refined_count": len(refined_trades),
        "refined_symbols": [s for s, _ in refined_trades],
    }

    return {
        "actionable_trades": refined_trades,
        "approved_trades": [],
        "refinement_count": refinement_count,
        "is_negotiable_rejection": False,
        "rejection_feedback": None,
        "summary": summary,
    }
