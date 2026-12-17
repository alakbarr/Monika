# ==============================================================================
# File: application/services/dashboard_analysis_service.py
# ==============================================================================

"""Application facade for Analysis History, Decision Dossier, Debate Outcomes, MT5 Signals & Triggers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Callable, Dict, List, Optional

from monika.application.bootstrap import resolve_port
from monika.core.serialization import normalize_brief_structured_dict, safe_json_loads
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardIntelStorePort


def _intel_store() -> ServiceDashboardIntelStorePort:
    return resolve_port("service_dashboard_intel_store", ServiceDashboardIntelStorePort)


def _safe_json(val: Optional[str]) -> Any:
    if not val:
        return None
    return safe_json_loads(val, None, fallback_raw_on_error=True)


logger = logging.getLogger("TradingAgent.Application.DashboardAnalysisService")


class DashboardAnalysisService:
    """Consolidates queries for Analysis, Dossier, Distribution, Debate, Signals, and Triggers."""

    @staticmethod
    async def get_analysis(
        *,
        limit: int = 20,
        symbol: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _intel_store().list_analyses(limit=limit, symbol=symbol, tx_opener=session_factory)
        return [dict(r) for r in rows]

    @staticmethod
    async def get_decision_dossier(
        *,
        analysis_id: str,
        ticket: Optional[int] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        from monika.core.telemetry.trading_cycle_event_log import get_cycle_event_log

        bundle = await _intel_store().fetch_decision_dossier_bundle(
            analysis_id=analysis_id,
            ticket=ticket,
            tx_opener=session_factory,
        )
        if not bundle:
            return None

        analysis: Any = bundle["analysis"]
        brief: Any = bundle.get("brief")
        raw_triggers = bundle.get("triggers")
        raw_signals = bundle.get("signals")
        triggers_res: list[Any] = list(raw_triggers) if isinstance(raw_triggers, list) else []
        signals_res: list[Any] = list(raw_signals) if isinstance(raw_signals, list) else []
        position_res: Any = bundle.get("position")
        paper_res: Any = bundle.get("paper")

        from monika.core.risk.quant_scorecard import (
            extract_confluence_factors,
            extract_macro_council_scorecard,
        )

        entry_cond = _safe_json(analysis.entry_zone)
        reeval_trig = _safe_json(analysis.reevaluation_trigger)
        factors = extract_confluence_factors(analysis.confluence_factors_json)
        macro_council_scorecard = extract_macro_council_scorecard(analysis)
        specialist_biases = safe_json_loads(analysis.specialist_biases_json, {}, expected_type=dict)
        brief_data = normalize_brief_structured_dict(brief.structured_json) if brief else {}
        brief_dict = brief_data if isinstance(brief_data, dict) else {}
        currency_bias = brief_dict.get("currency_bias")
        dxy_bias = (
            brief_dict.get("dxy_bias")
            or (currency_bias.get("USD") if isinstance(currency_bias, dict) else None)
            or "neutral"
        )

        cycle_id = (
            analysis.context_snapshot_id
            or f"cycle-{analysis.generated_at.strftime('%Y%m%d-%H%M') if analysis.generated_at else 'default'}"
        )
        event_log = get_cycle_event_log()
        cycle_events = event_log.get_events_for_cycle(cycle_id)
        is_valid_chain, chain_err = event_log.verify_cycle_integrity(cycle_id)
        latest_hash = cycle_events[-1].chain_hash if cycle_events else None

        deb_verdict_obj = analysis.debate_verdict
        if isinstance(deb_verdict_obj, str):
            try:
                deb_verdict_obj = json.loads(deb_verdict_obj)
            except Exception as exc:
                logger.debug("Invalid debate verdict JSON string kept raw: %s", exc)
        deb_dict = deb_verdict_obj if isinstance(deb_verdict_obj, dict) else {}
        judge_v_str = (
            deb_dict.get("verdict")
            if deb_dict
            else (analysis.debate_verdict if isinstance(analysis.debate_verdict, str) else analysis.decision)
        )

        return {
            "status": "success",
            "analysis_id": analysis.id,
            "symbol": analysis.symbol,
            "decision": analysis.decision,
            "confidence": round(analysis.confidence * 100, 1) if analysis.confidence else 0.0,
            "generated_at": analysis.generated_at.isoformat() if analysis.generated_at else None,
            "market_regime": analysis.market_regime_at_analysis or "normal",
            "price_at_analysis": analysis.price_at_analysis,
            "stop_loss": analysis.stop_loss,
            "take_profit": analysis.take_profit,
            "invalidation_price": analysis.invalidation_price,
            "invalidation": analysis.invalidation,
            "rationale": analysis.rationale,
            "stage1_macro": {
                "brief_id": brief.id if brief else analysis.brief_id,
                "risk_sentiment": (brief.risk_sentiment if brief else None) or "neutral",
                "volatility_regime": getattr(brief, "volatility_regime", None)
                or analysis.market_regime_at_analysis
                or "normal",
                "dxy_bias": dxy_bias,
                "brief_age_hours": round(analysis.brief_age_at_analysis_hours, 1)
                if analysis.brief_age_at_analysis_hours is not None
                else None,
                "summary": brief.content_markdown if brief else None,
                "generated_at": brief.generated_at.isoformat() if brief and brief.generated_at else None,
            },
            "stage2_tactical": {
                "confluence_score": analysis.confluence_score,
                "priced_in_score": analysis.priced_in_score,
                "priced_in_override": analysis.priced_in_override_justification,
                "entry_condition": entry_cond,
                "reevaluation_trigger": reeval_trig,
                "factors": factors if isinstance(factors, list) else [str(factors)],
                "specialist_biases": specialist_biases if isinstance(specialist_biases, dict) else {},
                "macro_council_scorecard": macro_council_scorecard,
                "adr_at_analysis": analysis.adr_at_analysis,
                "ssvp_cds_score": round(analysis.ssvp_cds_score_at_analysis, 3)
                if analysis.ssvp_cds_score_at_analysis is not None
                else None,
            },
            "stage3_debate": {
                "bull_thesis": _safe_json(analysis.debate_bull_thesis)
                or deb_dict.get("bull_thesis")
                or analysis.debate_bull_thesis,
                "bear_dissent": _safe_json(analysis.debate_bear_dissent)
                or deb_dict.get("bear_thesis")
                or deb_dict.get("bear_dissent")
                or analysis.debate_bear_dissent,
                "judge_verdict": judge_v_str or analysis.decision,
                "judge_reason": analysis.debate_reason or deb_dict.get("judge_reason"),
                "was_modified": bool(analysis.was_debate_modified or deb_dict.get("modified")),
                "arbitration_reason": analysis.arbitration_reason,
            },
            "stage4_riskgate": {
                "execution_status": analysis.execution_status
                or ("approved" if analysis.decision in ("buy", "sell") else "skipped"),
                "execution_notes": analysis.execution_notes,
                "risk_multiplier": analysis.risk_multiplier or 1.0,
                "was_ssvp_suppressed": bool(analysis.was_ssvp_suppressed),
                "decision_source": analysis.decision_source or "langgraph_pipeline",
            },
            "stage5_execution": {
                "position": {
                    "id": position_res.id,
                    "ticket": position_res.mt5_ticket,
                    "direction": position_res.direction,
                    "volume": position_res.volume,
                    "entry_price": position_res.entry_price,
                    "sl": position_res.sl,
                    "tp": position_res.tp,
                    "slippage_pips": position_res.slippage_pips,
                    "pnl": position_res.pnl,
                    "status": position_res.status,
                    "opened_at": position_res.opened_at.isoformat() if position_res.opened_at else None,
                }
                if position_res
                else None,
                "paper_trade": {
                    "id": paper_res.id,
                    "direction": paper_res.direction,
                    "entry_price": paper_res.entry_price,
                    "pnl_pct": paper_res.pnl_pct,
                    "exit_reason": paper_res.exit_reason,
                    "opened_at": paper_res.opened_at.isoformat() if paper_res.opened_at else None,
                }
                if paper_res
                else None,
                "triggers": [
                    {
                        "id": t.id,
                        "type": t.trigger_type,
                        "status": t.status,
                        "condition": _safe_json(t.condition_json),
                        "created_at": t.created_at.isoformat() if t.created_at else None,
                        "fired_at": t.fired_at.isoformat() if t.fired_at else None,
                    }
                    for t in triggers_res
                ],
                "signals": [
                    {
                        "id": s.id,
                        "action": s.action,
                        "status": s.status,
                        "ticket": s.mt5_ticket,
                        "error": s.error_message,
                        "created_at": s.created_at.isoformat() if s.created_at else None,
                        "executed_at": s.executed_at.isoformat() if s.executed_at else None,
                    }
                    for s in signals_res
                ],
                "cycle_id": cycle_id,
                "integrity_valid": is_valid_chain,
                "integrity_error": chain_err,
                "sha256_chain_hash": latest_hash,
                "event_count": len(cycle_events),
                "events_sample": [
                    {
                        "seq": ev.seq,
                        "event_type": ev.event_type,
                        "timestamp": ev.timestamp,
                        "chain_hash": (ev.chain_hash or "")[:12] + "...",
                    }
                    for ev in cycle_events[-5:]
                ]
                if cycle_events
                else [],
            },
        }

    @staticmethod
    async def get_decision_distribution(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(days=30)
        rows = await _intel_store().get_decision_distribution_rows(since=since, tx_opener=session_factory)
        distribution: Dict[str, Dict[str, Any]] = {}
        for sym, decision, cnt in rows:
            if sym not in distribution:
                distribution[sym] = {"buy": 0, "sell": 0, "wait": 0, "avoid": 0, "skip": 0}
            distribution[sym][decision] = distribution[sym].get(decision, 0) + cnt
        for sym, counts in distribution.items():
            total = sum(counts.values())
            trade_decisions = counts.get("buy", 0) + counts.get("sell", 0)
            distribution[sym]["total"] = total
            distribution[sym]["trade_rate_pct"] = round(trade_decisions / total * 100, 1) if total > 0 else 0
        return distribution

    @staticmethod
    async def get_debate_outcomes(
        *,
        limit: int = 20,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        results = [dict(r) for r in await _intel_store().list_debate_outcomes(limit=limit, tx_opener=session_factory)]
        return {"total": len(results), "items": results}

    @staticmethod
    async def get_mt5_signals(
        *,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        items = [dict(r) for r in await _intel_store().list_broker_signals(limit=limit, tx_opener=session_factory)]
        executed_count = sum(1 for item in items if str(item.get("status") or "").lower() == "executed")
        return {"total": len(items), "executed_count": executed_count, "items": items}

    @staticmethod
    async def get_trade_triggers(
        *,
        status: Optional[str] = None,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        results = [
            dict(r)
            for r in await _intel_store().list_trade_triggers(status=status, limit=limit, tx_opener=session_factory)
        ]
        return {"total": len(results), "items": results}
