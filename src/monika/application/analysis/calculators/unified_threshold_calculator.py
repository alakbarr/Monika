import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_CONFLUENCE_SCORE,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.UnifiedThreshold")

BASE_THRESHOLD = DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
MAX_TOTAL_ADJUSTMENT = 1  # hard cap, cegah threshold jadi tidak achievable


async def compute_unified_confluence_threshold(
    session: Any,
    symbol: str,
    settings: dict,
    stage1_confidence: float | None = None,
    as_of: Optional[datetime] = None,
    is_backtest: bool = False,
    is_paper: Optional[bool] = None,
    source_strategy_id: Optional[str] = None,
) -> tuple[int, str]:
    """
    Satu-satunya sumber kebenaran untuk effective confluence threshold.
    Mengumpulkan SEMUA sinyal adjustment dan mengembalikan SATU angka final.
    """
    from monika.application.analysis.calculators.adaptive_policy import AdaptiveRiskPolicy

    reasons = []
    penalties = []

    # 1. Edge-based base (AdaptiveRiskPolicy)
    policy = AdaptiveRiskPolicy(settings)
    raw_base, adaptive_reason = await policy.get_effective_threshold(session, symbol, as_of=as_of)
    adaptive_base = int(round(float(raw_base)))
    reasons.append(f"adaptive_base={adaptive_base}({adaptive_reason})")

    # 2. Stage1 confidence
    stage1_conf: float | None = None
    if isinstance(stage1_confidence, (int, float)) and not isinstance(stage1_confidence, bool):
        stage1_conf = float(stage1_confidence)
    if stage1_conf is not None:
        if stage1_conf < 0.25:
            penalties.append((1, f"very_low_macro(brief_confidence={stage1_conf:.0%})"))

    # 3. VIX
    try:
        macro = get_macro_data_port(session)
        vix_row = await macro.get_latest_vix(as_of=as_of) if macro is not None else None
        if vix_row and float(vix_row["close"]) > 30:
            penalties.append((1, f"elevated_vix({float(vix_row['close']):.1f})"))
    except Exception as exc:
        logger.debug("UnifiedThreshold VIX penalty check skipped: %s", exc)

    # 4. Consecutive SL: check if the last 3 closed trades strictly hit stop-loss (scoped to paper/live & slot)
    try:
        from monika.core.config.trading_mode import resolve_trading_mode
        from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT, resolve_effective_strategy_slot

        eff_is_paper = is_paper if is_paper is not None else resolve_trading_mode(settings).is_paper
        slot = resolve_effective_strategy_slot(source_strategy_id, None) if source_strategy_id else None
        port = get_analysis_data_port(session)

        def _matches_slot(rec: dict) -> bool:
            sid = rec.get("source_strategy_id")
            if slot == AI_DISCRETIONARY_SLOT:
                return sid in (AI_DISCRETIONARY_SLOT, None)
            if slot:
                return sid == slot
            return True

        if eff_is_paper:
            rows = (
                await port.get_paper_trades(symbol=symbol, status="closed", limit=30, as_of=as_of)
                if port is not None
                else []
            )
            recent_trades = [t for t in rows if _matches_slot(t)][:3]
            if len(recent_trades) == 3 and all(t.get("exit_reason") == "sl_hit" for t in recent_trades):
                penalties.append((1, f"3_consecutive_sl_hits({symbol})"))
        else:
            rows = await port.get_trade_outcomes(symbol=symbol, limit=30, as_of=as_of) if port is not None else []
            recent_outcomes = [o for o in rows if _matches_slot(o)][:3]
            if len(recent_outcomes) == 3 and all(o.get("exit_reason") == "sl_hit" for o in recent_outcomes):
                penalties.append((1, f"3_consecutive_sl_hits({symbol})"))
    except Exception as exc:
        logger.debug("UnifiedThreshold recent SL streak check skipped for %s: %s", symbol, exc)

    # 5. Deterministic ADX/Regime penalty
    regime_modifier = 0
    try:
        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

        regime = await classify_market_regime(session, symbol, settings, as_of=as_of)
        regime_modifier = max(-1, min(2, regime["threshold_modifier"]))
        reasons.append(
            f"regime={regime['regime']}(quality={regime['composite_quality']:.2f}, "
            f"adx={regime.get('adx')}, vol_ratio={regime.get('vol_ratio')}, "
            f"vix={regime.get('vix')}) -> modifier={regime_modifier:+d}"
        )
    except Exception as e:
        logger.debug(f"Regime classification failed for threshold adjustment: {e}")

    # Total positive penalties (including positive regime modifier) capped at MAX_TOTAL_ADJUSTMENT
    positive_penalties = sum(d for d, r in penalties) + max(0, regime_modifier)
    capped_penalty = min(positive_penalties, MAX_TOTAL_ADJUSTMENT)
    for d, r in penalties:
        reasons.append(f"{r}(+{d})")
    if positive_penalties > MAX_TOTAL_ADJUSTMENT:
        reasons.append(f"penalty_capped(max=+{MAX_TOTAL_ADJUSTMENT})")

    final_threshold = adaptive_base + capped_penalty
    if regime_modifier < 0:
        final_threshold += regime_modifier

    # 5. Inflation floor
    try:
        port = get_analysis_data_port(session)
        cfg_val = await port.get_system_config("score_inflation_correction_threshold") if port is not None else None
        if cfg_val:
            data = json.loads(cfg_val)
            set_at = datetime.fromisoformat(data["set_at"])
            if set_at.tzinfo is None:
                set_at = set_at.replace(tzinfo=timezone.utc)
            now = as_of or datetime.now(timezone.utc)
            if (now - set_at).days < data.get("expires_days", 7):
                inflation_floor = data.get("threshold", BASE_THRESHOLD)
                if final_threshold < inflation_floor:
                    final_threshold = inflation_floor
                    reasons.append(f"inflation_floor={inflation_floor}")
    except Exception as exc:
        logger.debug("UnifiedThreshold calibration floor check skipped: %s", exc)

    floor_limit = max(5, policy.base_min_confluence - 1)
    final_threshold = max(floor_limit, min(final_threshold, DEFAULT_MAX_CONFLUENCE_SCORE))

    reasoning = f"Base={adaptive_base}, adjustments=[{', '.join(reasons)}], FINAL THRESHOLD={final_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}"
    if is_backtest or as_of is not None:
        logger.debug(f"[{symbol}] Unified threshold: {reasoning}")
    else:
        logger.info(f"[{symbol}] Unified threshold: {reasoning}")
    return (final_threshold, reasoning)
