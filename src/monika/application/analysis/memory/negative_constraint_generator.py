"""
File: analysis/memory/negative_constraint_generator.py
PR-13: Negative Constraint Generator for Monika.
Synthesizes actionable "DO NOT" rules from recent losing trades (both live and paper),
reflections, autopsy factor failure stats, and active market regimes to prevent
recurring decision traps in Stage 2.
"""

from collections.abc import Mapping
import json
import logging
from types import SimpleNamespace
from typing import Any, List, Optional

from monika.application.analysis.memory.failure_taxonomy import (
    PREVENTATIVE_RULES,
    FailureCategory,
    FailureClassifier,
    get_negative_constraints_for_regime,
)
from monika.application.analysis.memory.visual_graduation_evaluator import (
    SHADOW_MODE,
    evaluate_visual_graduation,
)
from monika.core.config.trading_mode import resolve_trading_mode
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port

logger = logging.getLogger("TradingAgent.Memory.NegativeConstraintGenerator")

_FACTOR_MIN_SAMPLES = 3
_FACTOR_MIN_FAILURE_RATE = 0.60


def _is_losing_row(row: dict[str, Any]) -> bool:
    raw = row.get("pnl_pct")
    if raw is None:
        raw = row.get("pnl")
    return isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) < 0.0


def _classify_trade_row(trade: Any, detected: List[FailureCategory]) -> None:
    raw_pnl = getattr(trade, "pnl_pct", None)
    if raw_pnl is None:
        raw_pnl = getattr(trade, "pnl", None)
    holding = getattr(trade, "holding_hours", None)
    exit_reason = str(getattr(trade, "exit_reason", "") or "")
    telemetry = {
        "pnl": raw_pnl if raw_pnl is not None else -0.01,
        "duration_seconds": (holding or 1.0) * 3600.0,
        "exit_reason": exit_reason,
    }
    if "sl" in exit_reason.lower() or (holding is not None and holding < 0.5):
        cat = FailureCategory.SL_TOO_TIGHT
    elif "timeout" in exit_reason.lower():
        cat = FailureCategory.TIMING_LATE
    else:
        cat = FailureClassifier.classify_from_metrics(telemetry)
    if cat != FailureCategory.UNKNOWN_FAILURE and cat not in detected:
        detected.append(cat)


def _extract_factor_constraints(raw_stats: Optional[str], symbol_clean: str, limit: int) -> List[str]:
    if not raw_stats or limit <= 0:
        return []
    try:
        stats = json.loads(raw_stats)
    except Exception:
        return []
    if not isinstance(stats, dict):
        return []
    prefix = f"{symbol_clean}_"
    flagged: list[tuple[float, int, str, int]] = []
    for key, bucket in stats.items():
        if not isinstance(key, str) or not key.startswith(prefix) or not isinstance(bucket, dict):
            continue
        total = int(bucket.get("total", 0) or 0)
        failures = int(bucket.get("failures", 0) or 0)
        if total < _FACTOR_MIN_SAMPLES or failures <= 0:
            continue
        rate = failures / total
        if rate >= _FACTOR_MIN_FAILURE_RATE:
            factor_name = key[len(prefix) :]
            flagged.append((rate, total, factor_name, failures))
    flagged.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [
        f"- [DO NOT][FACTOR_FAILURE] For {symbol_clean}: Avoid relying on '{factor}' "
        f"({failures}/{total} losing, {rate:.0%} failure rate)."
        for rate, total, factor, failures in flagged[:limit]
    ]


class NegativeConstraintGenerator:
    """
    Auto-generates negative reasoning constraints ("do NOT" invariants)
    from empirical live/paper losses, factor failure stats, and reflections.
    """

    @classmethod
    async def generate_negative_constraints_from_losses(
        cls,
        session: Optional[Any],
        symbol: str,
        current_regime: Optional[str] = None,
        max_constraints: int = 3,
    ) -> List[str]:
        """
        Extracts recent losses (live & paper), reflections, and factor failure stats for `symbol`,
        classifies their failure modes, and synthesizes negative constraints.
        Falls back to regime-specific rules if empirical loss history is scarce.
        """
        symbol_clean = (symbol or "").strip().upper()
        detected_categories: List[FailureCategory] = []
        factor_constraints: List[str] = []

        if session is not None:
            try:
                mem_port = get_memory_store_port(session)
                ana_port = get_analysis_data_port(session)

                # 1. Query recent losing reflections for symbol
                all_refs = (
                    await mem_port.get_recent_reflections(symbol=symbol_clean, limit=20) if mem_port is not None else []
                )
                res_ref = [
                    SimpleNamespace(**r)
                    for r in all_refs
                    if r.get("was_profitable") is False or (r.get("outcome_pnl_usd") or 0) < 0
                ][:5]

                for r in res_ref:
                    raw_tags = getattr(r, "lesson_tags", None)
                    if raw_tags:
                        try:
                            parsed_tags = json.loads(raw_tags) if isinstance(raw_tags, str) else raw_tags
                            if isinstance(parsed_tags, list):
                                for t in parsed_tags:
                                    cat = FailureClassifier.classify_from_text(str(t))
                                    if cat != FailureCategory.UNKNOWN_FAILURE and cat not in detected_categories:
                                        detected_categories.append(cat)
                        except Exception:
                            cat = FailureClassifier.classify_from_text(str(raw_tags))
                            if cat != FailureCategory.UNKNOWN_FAILURE and cat not in detected_categories:
                                detected_categories.append(cat)

                    for text_field in (r.next_trade_adjustment, r.specific_lesson, r.reflection_text, r.exit_reason):
                        if text_field:
                            cat = FailureClassifier.classify_from_text(str(text_field))
                            if cat != FailureCategory.UNKNOWN_FAILURE and cat not in detected_categories:
                                detected_categories.append(cat)

                # 2. Query recent closed paper AND live trade losses for symbol
                if ana_port is not None:
                    paper_trades = await ana_port.get_paper_trades(symbol=symbol_clean, status="closed", limit=20)
                    paper_losses = [SimpleNamespace(**t) for t in paper_trades if (t.get("pnl_pct") or 0) < 0][:5]
                    for t in paper_losses:
                        _classify_trade_row(t, detected_categories)

                    if hasattr(ana_port, "get_closed_positions"):
                        try:
                            live_positions = await ana_port.get_closed_positions(symbol=symbol_clean, limit=20)
                            live_losses = [
                                SimpleNamespace(**p)
                                for p in (live_positions or [])
                                if isinstance(p, dict) and _is_losing_row(p)
                            ][:5]
                            for p in live_losses:
                                _classify_trade_row(p, detected_categories)
                        except Exception as live_err:
                            logger.debug(f"[{symbol_clean}] Live closed position lookup skipped: {live_err}")

                    if hasattr(ana_port, "get_system_config"):
                        try:
                            raw_stats = await ana_port.get_system_config("factor_failure_stats")
                            factor_constraints = _extract_factor_constraints(raw_stats, symbol_clean, max_constraints)
                        except Exception as stat_err:
                            logger.debug(f"[{symbol_clean}] factor_failure_stats lookup skipped: {stat_err}")

            except Exception as e:
                logger.debug(f"[{symbol_clean}] Error querying empirical losses: {e}")

        # 3. Format constraints from empirical failures, then high-failure factors
        constraints: List[str] = []
        for cat in detected_categories:
            rule = PREVENTATIVE_RULES[cat]
            tag = cat.value.upper()
            constraints.append(f"- [DO NOT][{tag}] For {symbol_clean}: {rule}")
            if len(constraints) >= max_constraints:
                break

        if len(constraints) < max_constraints:
            for fc in factor_constraints:
                if fc not in constraints:
                    constraints.append(fc)
                if len(constraints) >= max_constraints:
                    break

        # 4. If fewer than max_constraints, supplement with regime-specific cautionary rules
        if len(constraints) < max_constraints and current_regime:
            regime_rules = get_negative_constraints_for_regime(
                symbol=symbol_clean, regime=current_regime, max_rules=max_constraints - len(constraints)
            )
            for r in regime_rules:
                formatted = r if "[DO NOT]" in r else r.replace("- [", "- [DO NOT][")
                if formatted not in constraints:
                    constraints.append(formatted)
                if len(constraints) >= max_constraints:
                    break

        return constraints

    @classmethod
    def format_for_prompt(cls, constraints: List[str]) -> str:
        """Formats list of constraints into a structured prompt section."""
        if not constraints:
            return ""
        header = "NEGATIVE CONSTRAINTS (Learned Invariants from Past Failures):"
        return f"{header}\n" + "\n".join(constraints)


async def persist_post_reflection_telemetry(
    session: Any,
    reflection_id: int,
    reflection: Any,
    settings: Optional[Mapping[str, Any]] = None,
) -> None:
    """Index reflection and persist fail-safe read-only regime scorecard & visual graduation status."""
    try:
        from monika.application.analysis.memory.session_search import SessionSearchEngine

        await SessionSearchEngine().index_reflection(session, reflection_id)
    except Exception as idx_err:
        logger.debug(f"[TradeReflector] FTS indexing error for reflection #{reflection_id}: {idx_err}")

    ana_port = get_analysis_data_port(session)
    if ana_port is None or not hasattr(ana_port, "get_system_config") or not hasattr(ana_port, "set_system_config"):
        return

    # 1. Read-only regime_performance_scorecard (partitioned by live/paper)
    try:
        raw_card = await ana_port.get_system_config("regime_performance_scorecard")
        card: dict[str, Any] = json.loads(raw_card) if raw_card else {}
        if not isinstance(card, dict):
            card = {}
        regime_key = str(getattr(reflection, "market_regime", None) or "unknown").strip().lower() or "unknown"
        mode_key = "paper" if resolve_trading_mode(settings).is_paper else "live"
        raw_entry = card.get(regime_key)
        entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, dict) else {}
        raw_bucket = entry.get(mode_key)
        bucket: dict[str, Any] = dict(raw_bucket) if isinstance(raw_bucket, dict) else {}
        wins = int(bucket.get("wins", 0) or 0)
        losses = int(bucket.get("losses", 0) or 0)
        won = getattr(reflection, "was_profitable", None)
        if won is True:
            wins += 1
        elif won is False:
            losses += 1
        mode_total = wins + losses
        entry[mode_key] = {
            "wins": wins,
            "losses": losses,
            "total": mode_total,
            "win_rate": round(wins / mode_total, 4) if mode_total > 0 else 0.0,
        }
        live_raw = entry.get("live")
        paper_raw = entry.get("paper")
        live_bucket: dict[str, Any] = live_raw if isinstance(live_raw, dict) else {}
        paper_bucket: dict[str, Any] = paper_raw if isinstance(paper_raw, dict) else {}
        total_wins = int(live_bucket.get("wins", 0) or 0) + int(paper_bucket.get("wins", 0) or 0)
        total_losses = int(live_bucket.get("losses", 0) or 0) + int(paper_bucket.get("losses", 0) or 0)
        grand_total = total_wins + total_losses
        entry["total"] = grand_total
        entry["win_rate"] = round(total_wins / grand_total, 4) if grand_total > 0 else 0.0
        card[regime_key] = entry
        await ana_port.set_system_config("regime_performance_scorecard", json.dumps(card))
    except Exception as card_err:
        logger.debug(f"[TradeReflector] regime_performance_scorecard update skipped: {card_err}")

    # 2. Pure deterministic visual graduation status (locked to shadow_telemetry unless all OOS gates pass)
    try:
        analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
        zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, Mapping) else None
        approved = (
            bool(zoma_cfg.get("visual_conviction_auto_promote_approved", False))
            if isinstance(zoma_cfg, Mapping)
            else False
        )
        raw_metrics = await ana_port.get_system_config("visual_graduation_metrics")
        metrics = json.loads(raw_metrics) if raw_metrics else None
        raw_status = await ana_port.get_system_config("visual_graduation_status")
        prev_mode = SHADOW_MODE
        if raw_status:
            prev_obj = json.loads(raw_status)
            if isinstance(prev_obj, dict):
                prev_mode = str(prev_obj.get("mode", SHADOW_MODE) or SHADOW_MODE)
        grad = evaluate_visual_graduation(
            metrics if isinstance(metrics, Mapping) else None,
            current_mode=prev_mode,
            visual_conviction_auto_promote_approved=approved,
        )
        await ana_port.set_system_config(
            "visual_graduation_status",
            json.dumps(
                {
                    "mode": grad.mode,
                    "promoted": grad.promoted,
                    "reverted": grad.reverted,
                    "reasons": list(grad.reasons),
                }
            ),
        )
    except Exception as grad_err:
        logger.debug(f"[TradeReflector] visual_graduation_status update skipped: {grad_err}")
