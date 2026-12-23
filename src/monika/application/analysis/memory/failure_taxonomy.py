from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
import logging
from typing import Any, Dict, List, Optional

from monika.core.primitives.decision_primitives import Choice, normalize_decisions_questions, safe_finite_float
from monika.domain.ports.runtime_ports import resolve_native_decision_client

logger = logging.getLogger("TradingAgent.FailureTaxonomy")


class FailureCategory(str, Enum):
    """Systematic reasoning failure taxonomy categories."""

    REGIME_MISCLASSIFICATION = "regime_misclassification"
    FALSE_BREAKOUT = "false_breakout"
    TIMING_EARLY = "timing_early"
    TIMING_LATE = "timing_late"
    SL_TOO_TIGHT = "sl_too_tight"
    SL_TOO_WIDE = "sl_too_wide"
    CORRELATION_SHOCK = "correlation_shock"
    NEWS_SPIKE = "news_spike"
    EXECUTION_SLIPPAGE = "execution_slippage"
    RISK_MISSIZING = "risk_missizing"
    COUNTER_TREND_BLINDNESS = "counter_trend_blindness"
    VOLATILITY_UNDERESTIMATION = "volatility_underestimation"
    UNGROUNDED_CONFLUENCE = "ungrounded_confluence"
    UNKNOWN_FAILURE = "unknown_failure"


PREVENTATIVE_RULES: Dict[FailureCategory, str] = {
    FailureCategory.REGIME_MISCLASSIFICATION: (
        "Verify higher-timeframe structure (H4/D1) and ADX before declaring trend continuation. "
        "Do not apply breakout strategies in ranging or choppy markets."
    ),
    FailureCategory.FALSE_BREAKOUT: (
        "Require candle close confirmation outside the range boundary on at least M15/H1. "
        "Beware of liquidity sweeps beyond swing highs/lows without volume expansion."
    ),
    FailureCategory.TIMING_EARLY: (
        "Wait for pullback exhaustion / retest of key levels rather than entering on first impulse. "
        "Confirm lower-timeframe momentum shift (e.g. RSI divergence or rejection wick)."
    ),
    FailureCategory.TIMING_LATE: (
        "Do not chase extended moves when price is > 1.5x ATR away from the dynamic EMA20/50 mean. "
        "Wait for the next structural swing or abort setup."
    ),
    FailureCategory.SL_TOO_TIGHT: (
        "Enforce minimum Stop Loss distance >= 1.2x ATR from entry. "
        "Place SL beyond structural invalidation levels, never arbitrary tight pip distances."
    ),
    FailureCategory.SL_TOO_WIDE: (
        "Recalculate Risk-to-Reward ratio. If required SL distance exceeds 2.5x ATR, reduce position size "
        "or pass on the trade to maintain R:R >= 1.5."
    ),
    FailureCategory.CORRELATION_SHOCK: (
        "Check cross-currency basket exposure and DXY/US Dollar index momentum before committing capital. "
        "Avoid stacking correlated long/short positions across multiple pairs."
    ),
    FailureCategory.NEWS_SPIKE: (
        "Do not enter within 15 minutes before or after high-impact macroeconomic releases (CPI, NFP, FOMC). "
        "Widen SL or cancel pending orders during scheduled release windows."
    ),
    FailureCategory.EXECUTION_SLIPPAGE: (
        "Verify current spread against normal baseline. If spread exceeds 2.0x standard spread, "
        "refrain from market execution and use limit orders."
    ),
    FailureCategory.RISK_MISSIZING: (
        "Enforce strict portfolio heat constraints. In volatile or low-confidence regimes, "
        "cap risk multiplier at <= 0.50."
    ),
    FailureCategory.COUNTER_TREND_BLINDNESS: (
        "Trading against the primary H4/D1 trend requires at least 3 distinct confluence factors "
        "and a confirmed structural market break. Otherwise, enforce trend alignment."
    ),
    FailureCategory.VOLATILITY_UNDERESTIMATION: (
        "When ATR or VIX indicates expanding volatility, widen invalidation zones and reduce lot size "
        "proportionally to maintain invariant dollar risk."
    ),
    FailureCategory.UNGROUNDED_CONFLUENCE: (
        "Require concrete numerical indicators (ATR, EMA, Support/Resistance levels) rather than "
        "qualitative assertions in trade proposals."
    ),
    FailureCategory.UNKNOWN_FAILURE: (
        "Maintain disciplined risk management and strictly adhere to pre-defined invalidation points."
    ),
}


@dataclass
class ReasoningFailureRecord:
    symbol: str
    failure_category: FailureCategory
    severity: int = 5  # 1 to 10
    root_cause: str = ""
    preventative_rule: str = ""
    market_regime: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.preventative_rule and self.failure_category in PREVENTATIVE_RULES:
            self.preventative_rule = PREVENTATIVE_RULES[self.failure_category]


class FailureClassifier:
    """Classifies trade failure causes into systematic taxonomy."""

    KEYWORD_MAPPING: Dict[FailureCategory, List[str]] = {
        FailureCategory.REGIME_MISCLASSIFICATION: [
            "regime",
            "ranging",
            "chop",
            "sideways",
            "trending wrong",
            "misread regime",
        ],
        FailureCategory.FALSE_BREAKOUT: [
            "fakeout",
            "false breakout",
            "bull trap",
            "bear trap",
            "liquidity grab",
            "sweep",
        ],
        FailureCategory.TIMING_EARLY: ["premature", "early entry", "too early", "before pullback", "missed pullback"],
        FailureCategory.TIMING_LATE: ["chased", "late entry", "fomo", "extended", "overextended"],
        FailureCategory.SL_TOO_TIGHT: [
            "sl too tight",
            "tight stop",
            "stopped out prematurely",
            "spread stopped",
            "noise",
        ],
        FailureCategory.SL_TOO_WIDE: ["sl too wide", "wide stop", "risk too big"],
        FailureCategory.CORRELATION_SHOCK: ["correlation", "dxy", "basket", "cross pair", "currency shock"],
        FailureCategory.NEWS_SPIKE: ["news", "cpi", "nfp", "fomc", "rate hike", "high impact", "spike"],
        FailureCategory.EXECUTION_SLIPPAGE: ["slippage", "spread widening", "bad fill", "requote"],
        FailureCategory.RISK_MISSIZING: ["oversized", "too large", "missizing", "multiplier too high"],
        FailureCategory.COUNTER_TREND_BLINDNESS: ["counter trend", "against trend", "fought the trend", "htf trend"],
        FailureCategory.VOLATILITY_UNDERESTIMATION: ["volatility spike", "vix", "atr expansion", "wild swing"],
        FailureCategory.UNGROUNDED_CONFLUENCE: ["ungrounded", "hallucinated", "no real confluence", "weak confluence"],
    }

    @classmethod
    def classify_from_text(cls, text: str) -> FailureCategory:
        """Classify failure mode from post-trade reflection text or lesson tags."""
        if not text:
            return FailureCategory.UNKNOWN_FAILURE

        raw = text.strip().lower()
        try:
            return FailureCategory(raw)
        except ValueError as exc:
            logger.debug("Unknown FailureCategory %r; falling back to keyword taxonomy: %s", raw, exc)

        cleaned = raw.replace("_", " ")
        for category, keywords in cls.KEYWORD_MAPPING.items():
            for kw in keywords:
                if kw in cleaned or kw in raw:
                    return category

        return FailureCategory.UNKNOWN_FAILURE

    @classmethod
    def classify_from_metrics(cls, metrics: Dict[str, Any]) -> FailureCategory:
        """Heuristic rule-based classification from objective trade telemetry."""
        pnl = float(metrics.get("pnl", 0.0))
        if pnl >= 0:
            return FailureCategory.UNKNOWN_FAILURE

        duration_sec = float(metrics.get("duration_seconds", 3600.0))
        spread_at_entry = float(metrics.get("spread_at_entry", 0.0))
        normal_spread = float(metrics.get("normal_spread", 1.0))
        sl_pips = float(metrics.get("sl_pips", 0.0))
        atr_pips = float(metrics.get("atr_pips", 0.0))
        news_distance_min = float(metrics.get("minutes_to_news", 999.0))
        is_counter_trend = bool(metrics.get("is_counter_trend", False))
        mfe_after_exit = float(metrics.get("mfe_after_exit_pips", 0.0))

        # Check 1: News event spike (stopped out within 15m of high impact news)
        if abs(news_distance_min) <= 15.0:
            return FailureCategory.NEWS_SPIKE

        # Check 2: Spread widening / execution slippage
        if normal_spread > 0 and spread_at_entry >= (2.5 * normal_spread):
            return FailureCategory.EXECUTION_SLIPPAGE

        # Check 3: Stop loss too tight (SL was < 0.8x ATR and stopped quickly)
        if atr_pips > 0 and sl_pips > 0 and sl_pips < (0.8 * atr_pips):
            return FailureCategory.SL_TOO_TIGHT

        # Check 4: Timing early (stopped out, but price later went toward original TP)
        if mfe_after_exit > (1.5 * sl_pips) if sl_pips > 0 else False:
            return FailureCategory.TIMING_EARLY

        # Check 5: Counter trend blindness
        if is_counter_trend and duration_sec < 1800:
            return FailureCategory.COUNTER_TREND_BLINDNESS

        return FailureCategory.UNKNOWN_FAILURE


_FAILURE_CRITERIA: dict[str, str] = {
    FailureCategory.REGIME_MISCLASSIFICATION.value: "Misclassified trend/chop regime or applied breakout in sideways market",
    FailureCategory.FALSE_BREAKOUT.value: "Entered liquidity sweep / fakeout beyond swing boundary that reversed",
    FailureCategory.TIMING_EARLY.value: "Premature entry before pullback completed or confirmation",
    FailureCategory.TIMING_LATE.value: "Chased extended move far beyond EMA20/50 mean (>1.5-2.2 ATR)",
    FailureCategory.SL_TOO_TIGHT.value: "Stop loss set inside noise floor (<0.8-1.2x ATR) and stopped prematurely",
    FailureCategory.SL_TOO_WIDE.value: "Oversized SL distance degrading R:R asymmetry",
    FailureCategory.CORRELATION_SHOCK.value: "Cross-asset basket or DXY correlation shock hit stacked exposure",
    FailureCategory.NEWS_SPIKE.value: "Entered into or hit by tier-1 macro release / central bank shock",
    FailureCategory.EXECUTION_SLIPPAGE.value: "Spread widening, thin liquidity fill, or slippage toxicity",
    FailureCategory.RISK_MISSIZING.value: "Excessive lot sizing or over-leveraging despite headwinds/warnings",
    FailureCategory.COUNTER_TREND_BLINDNESS.value: "Fought higher-timeframe H4/D1 trend without confirmed reversal",
    FailureCategory.VOLATILITY_UNDERESTIMATION.value: "Ignored expanding ATR/VIX volatility regime shift",
    FailureCategory.UNGROUNDED_CONFLUENCE.value: "Weak/qualitative or unverified setup thesis lacking hard levels",
    FailureCategory.UNKNOWN_FAILURE.value: "None of the specific categories clearly fit",
}


async def classify_failure_with_decision_model(
    text: str,
    *,
    metrics: Optional[Mapping[str, Any]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    client: Any = None,
) -> tuple[FailureCategory, float, dict[str, Any]]:
    """Classify post-trade failure mode semantically via Decision Model with deterministic fallback."""
    det_cat = FailureCategory.UNKNOWN_FAILURE
    if isinstance(metrics, Mapping):
        det_cat = FailureClassifier.classify_from_metrics(dict(metrics))
    if det_cat == FailureCategory.UNKNOWN_FAILURE:
        det_cat = FailureClassifier.classify_from_text(text)

    analysis_cfg = settings.get("analysis") if isinstance(settings, Mapping) else None
    enabled = (
        bool(analysis_cfg.get("decision_failure_taxonomy_enabled", True)) if isinstance(analysis_cfg, Mapping) else True
    )
    if not enabled or not str(text or "").strip():
        return det_cat, 0.5, {"source": "deterministic_fallback"}

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="trade_reflection",
        task_role="trade_reflection",
        fallback_decision_role="decision_trigger_validator",
    )
    if dec_client is None:
        return det_cat, 0.5, {"source": "deterministic_fallback"}

    questions = normalize_decisions_questions(
        {
            "failure_category": Choice(
                instructions=(
                    "Classify the primary root-cause failure category for this losing/flawed trade reflection:"
                ),
                criteria=_FAILURE_CRITERIA,
            )
        },
        allow_indeterminate=True,
    )
    state: dict[str, Any] = {"reflection_text": str(text)[:4000]}
    if isinstance(metrics, Mapping) and metrics:
        state["metrics"] = dict(metrics)

    try:
        res = await dec_client.classify_json(
            prompt="",
            state=state,
            decision_questions=questions,
            task_role="trade_reflection",
        )
        if isinstance(res, dict) and res:
            raw_choice = str(res.get("failure_category") or "").strip().lower()
            if raw_choice and raw_choice != "indeterminate":
                try:
                    chosen_cat = FailureCategory(raw_choice)
                except ValueError:
                    chosen_cat = det_cat
                conf = safe_finite_float((res.get("_confidences") or {}).get("failure_category")) or 0.75
                return chosen_cat, round(conf, 4), {"source": "decision_model", "raw_choice": raw_choice}
    except Exception as exc:
        logger.debug(f"[FailureTaxonomy] Decision classifier bypassed: {exc}")

    return det_cat, 0.5, {"source": "deterministic_fallback"}


def generate_negative_constraints(
    failures: List[Any], symbol: Optional[str] = None, current_regime: Optional[str] = None, max_constraints: int = 4
) -> List[str]:
    """Generate bulleted negative constraints for LLM prompt context based on historical failures.

    Prevents repeated reasoning failure patterns for the target asset and regime.
    """
    if not failures:
        return []

    categories_seen = set()
    constraints = []

    for item in failures:
        cat = None
        if isinstance(item, FailureCategory):
            cat = item
        elif isinstance(item, ReasoningFailureRecord):
            cat = item.failure_category
        elif isinstance(item, str):
            cat = FailureClassifier.classify_from_text(item)

        if cat and cat != FailureCategory.UNKNOWN_FAILURE and cat not in categories_seen:
            rule = PREVENTATIVE_RULES[cat]
            categories_seen.add(cat)
            prefix = f"[{cat.value.upper()}]"
            if symbol:
                constraints.append(f"- {prefix} For {symbol}: {rule}")
            else:
                constraints.append(f"- {prefix}: {rule}")

        if len(constraints) >= max_constraints:
            break

    return constraints


def get_negative_constraints_for_regime(symbol: str, regime: str, max_rules: int = 3) -> List[str]:
    """Retrieves relevant preventative rules based on market regime and symbol."""
    rules = []
    reg_lower = (regime or "").lower()
    if any(k in reg_lower for k in ("trend", "bull", "bear")):
        rules.extend(
            [FailureCategory.TIMING_EARLY, FailureCategory.TIMING_LATE, FailureCategory.COUNTER_TREND_BLINDNESS]
        )
    elif any(k in reg_lower for k in ("range", "chop")):
        rules.extend([FailureCategory.FALSE_BREAKOUT, FailureCategory.REGIME_MISCLASSIFICATION])
    elif any(k in reg_lower for k in ("volatil", "news")):
        rules.extend(
            [FailureCategory.NEWS_SPIKE, FailureCategory.VOLATILITY_UNDERESTIMATION, FailureCategory.SL_TOO_TIGHT]
        )
    else:
        rules.extend([FailureCategory.SL_TOO_TIGHT, FailureCategory.UNGROUNDED_CONFLUENCE])

    return generate_negative_constraints(
        rules[:max_rules], symbol=symbol, current_regime=regime, max_constraints=max_rules
    )
