import json
import logging
import math
from typing import Any, Dict, Optional

from monika.application.analysis.debate.judge_harness import execute_two_phase_judge
from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.validators.debate_evidence_auditor import audit_debate_evidence
from typing import Any

from monika.domain.ports.runtime_ports import (
    get_cache_breakpoint_manager,
    resolve_effective_max_tokens,
)

BaseLLMClient = Any

logger = logging.getLogger("TradingAgent.InvestmentJudge")

REGIME_WEIGHT_MATRIX = {
    "trending": {
        "trend_thesis_weight": 0.65,
        "counter_thesis_weight": 0.35,
        "volatility_penalty": 0.0,
        "description": "Trending market: higher weight on trend momentum, require verified structural failure to veto.",
    },
    "ranging": {
        "trend_thesis_weight": 0.50,
        "counter_thesis_weight": 0.50,
        "volatility_penalty": 0.10,
        "description": "Ranging market: balanced weight, mean-reversion favored, tight SL required.",
    },
    "volatile": {
        "trend_thesis_weight": 0.30,
        "counter_thesis_weight": 0.70,
        "volatility_penalty": 0.20,
        "description": "High volatility/shock: heavy weight to risk dissent, aggressive size reduction or veto.",
    },
    "unknown": {
        "trend_thesis_weight": 0.50,
        "counter_thesis_weight": 0.50,
        "volatility_penalty": 0.0,
        "description": "Neutral baseline regime.",
    },
}


def resolve_regime_weights(original_context: dict, fact_sheet: Optional[Any] = None) -> dict:
    """Determine dynamic calibration weights based on market regime, FactSheet classification, and VIX."""
    raw_fs = fact_sheet if isinstance(fact_sheet, dict) else original_context.get("fact_sheet")
    fs: Dict[str, Any] = raw_fs if isinstance(raw_fs, dict) else {}
    inner_fs = fs.get("fact_sheet")
    if isinstance(inner_fs, dict):
        fs = inner_fs
    raw_regime = str(
        original_context.get("market_regime")
        or original_context.get("regime")
        or original_context.get("volatility_regime")
        or fs.get("regime_classification")
        or fs.get("market_regime")
        or ""
    ).lower()

    raw_vix = original_context.get("vix")
    if raw_vix is None:
        raw_vix = fs.get("vix")
    try:
        vix = float(raw_vix or 0.0)
    except ValueError, TypeError:
        vix = 0.0

    if "volatil" in raw_regime or "shock" in raw_regime or vix >= 25.0:
        regime_key = "volatile"
    elif any(k in raw_regime for k in ("dead_zone", "chop", "range", "sideway", "equilibrium")):
        regime_key = "ranging"
    elif any(k in raw_regime for k in ("trend", "bull", "bear", "impulse", "breakout", "accumulation", "distribution")):
        regime_key = "trending"
    else:
        regime_key = "unknown"

    weights = dict(REGIME_WEIGHT_MATRIX[regime_key])
    weights["detected_regime"] = regime_key
    return weights


def _snap_boundary(text: str, max_chars: int = 1000) -> str:
    """Snaps text to the nearest sentence/paragraph boundary within max_chars to save tokens cleanly."""
    truncated = text[:max_chars]
    for punct in ["\n\n", "\n", ". ", "; ", ", "]:
        last_idx = truncated.rfind(punct)
        if last_idx > max_chars // 2:
            return truncated[: last_idx + len(punct)].strip() + " [compacted]"
    return truncated.rstrip() + "... [compacted]"


def compress_debate_trajectory(data: Any, max_text_len: int = 800) -> Any:
    """Recursively compresses long narrative fields in debate payload while preserving numeric and key thesis fields."""
    if isinstance(data, dict):
        compressed = {}
        for k, v in data.items():
            if isinstance(v, str) and len(v) > max_text_len:
                compressed[k] = _snap_boundary(v, max_chars=max_text_len)
            elif isinstance(v, (dict, list)):
                compressed[k] = compress_debate_trajectory(v, max_text_len=max_text_len)
            else:
                compressed[k] = v
        return compressed
    elif isinstance(data, list):
        return [compress_debate_trajectory(item, max_text_len=max_text_len) for item in data]
    return data


def has_degraded_or_parse_error(payload: Any) -> bool:
    """Return True if a debate participant payload represents a fallback or parse failure."""
    return isinstance(payload, dict) and bool(
        payload.get("parse_error")
        or payload.get("degraded_fallback")
        or payload.get("is_fallback")
        or payload.get("_is_fallback")
    )


def _resolve_brier_score(ctx: dict[str, Any], primary_key: str, fallback_key: str, default: float = 0.25) -> float:
    """Resolve a non-negative finite Brier score while preserving exact 0.0 values."""
    raw = ctx.get(primary_key)
    if raw is None:
        raw = ctx.get(fallback_key)
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = float(raw)
    except TypeError, ValueError:
        return default
    return val if math.isfinite(val) and val >= 0.0 else default


def _extract_active_rebuttal(rebuttal_payload: Any, is_sell: bool) -> dict[str, Any] | None:
    """Unwrap nested round-2 bull/bear rebuttal dicts while staying compatible with flat dicts."""
    if not isinstance(rebuttal_payload, dict) or not rebuttal_payload:
        return None
    nested_key = "bear_rebuttal" if is_sell else "bull_rebuttal"
    nested = rebuttal_payload.get(nested_key)
    if isinstance(nested, dict):
        return nested
    return rebuttal_payload


async def evaluate_debate(
    client: BaseLLMClient,
    symbol: str,
    original_context: Optional[dict],
    bull_claim: Optional[dict],
    bear_dissent: Optional[dict],
    bull_rebuttal: Optional[dict] = None,
    fact_sheet: Optional[Any] = None,
    tool_executor: Optional[Any] = None,
) -> dict:
    if not bull_claim or not bear_dissent or not original_context:
        missing_name = "bull_claim" if not bull_claim else ("bear_dissent" if not bear_dissent else "original_context")
        logger.warning(
            f"[{symbol}] Incomplete debate inputs ({missing_name} missing). Enforcing fail-closed capital protection."
        )
        return {
            "final_decision": "avoid",
            "decision": "wait",
            "risk_multiplier": 0.0,
            "reason": f"CRITICAL: Missing debate input ({missing_name}). Trade avoided.",
            "fail_closed_triggered": True,
            "regime_weights_used": resolve_regime_weights(original_context or {}, fact_sheet=fact_sheet),
        }

    if has_degraded_or_parse_error(bull_claim) or has_degraded_or_parse_error(bear_dissent):
        logger.warning(
            f"[{symbol}] Corrupted or degraded debate inputs detected pre-judge. Enforcing fail-closed capital protection."
        )
        return {
            "final_decision": "avoid",
            "decision": "wait",
            "risk_multiplier": 0.0,
            "reason": "CRITICAL: Debate inputs contained parse errors or degraded fallback arguments. Trade avoided.",
            "fail_closed_triggered": True,
            "parse_error": bool(
                (isinstance(bull_claim, dict) and bull_claim.get("parse_error"))
                or (isinstance(bear_dissent, dict) and bear_dissent.get("parse_error"))
            ),
            "regime_weights_used": resolve_regime_weights(original_context or {}),
        }

    CacheBreakpointManager = get_cache_breakpoint_manager()

    canonical_sys = CacheBreakpointManager.get_canonical_debate_system_prompt()
    raw_client_settings = getattr(client, "settings", None)
    safe_client_settings = (
        raw_client_settings
        if isinstance(raw_client_settings, dict)
        else (original_context.get("settings") if isinstance(original_context.get("settings"), dict) else None)
    )
    system_prompt = PromptCompiler.compile_role_system_prompt(
        canonical_sys,
        task_role="debate_judge",
        client=client,
        settings=safe_client_settings,
        domain_profile="trading",
        force_anchor_for_capable=True,
        fallback_padded_prompt=canonical_sys,
    )
    decision = str(original_context.get("decision", "buy")).upper()
    effective_fact_sheet = fact_sheet if fact_sheet is not None else original_context.get("fact_sheet", {})
    regime_weights = resolve_regime_weights(original_context, fact_sheet=effective_fact_sheet)
    detected_regime = regime_weights["detected_regime"]

    debate_audit = await audit_debate_evidence(
        {
            "symbol": symbol,
            **original_context,
            "fact_sheet": effective_fact_sheet,
            "bull_claim": bull_claim,
            "bear_dissent": bear_dissent,
            "bull_rebuttal": bull_rebuttal,
        },
        settings=safe_client_settings,
    )
    if debate_audit.get("cascade_tier") == "FAST_REJECT":
        veto_reasons = ", ".join(debate_audit.get("veto_reasons") or ["semantic_defect"])
        logger.warning(f"[{symbol}] DebateEvidenceAuditor FAST_REJECT triggered ({veto_reasons}).")
        return {
            "final_decision": "avoid",
            "decision": "wait",
            "risk_multiplier": 0.0,
            "reason": f"[DebateEvidenceAuditor FAST_REJECT] {veto_reasons}",
            "fail_closed_triggered": True,
            "rebuttal_verified_by_facts": False,
            "adjusted_entry": None,
            "adjusted_sl": None,
            "adjusted_tp": None,
            "cascade_tier": "FAST_REJECT",
            "debate_audit": debate_audit,
            "regime_weights_used": regime_weights,
        }

    bull_brier = _resolve_brier_score(original_context, "bull_brier_score", "bull_brier")
    bear_brier = _resolve_brier_score(original_context, "bear_brier_score", "bear_brier")
    # Laplace-floored inverse weighting prevents 1/0.01=100x explosion on small low-Brier samples
    shrunk_bull_brier = max(0.05, (bull_brier + 0.125) / 1.5) if bull_brier < 0.05 else max(0.05, bull_brier)
    shrunk_bear_brier = max(0.05, (bear_brier + 0.125) / 1.5) if bear_brier < 0.05 else max(0.05, bear_brier)
    bw_bull = 1.0 / shrunk_bull_brier
    bw_bear = 1.0 / shrunk_bear_brier
    tot_bw = bw_bull + bw_bear
    norm_bull_bw = bw_bull / tot_bw
    norm_bear_bw = bw_bear / tot_bw

    task_directive = f"""[EVALUATE DEBATE FOR {symbol} ({decision})]:
You are the Chief Investment Officer (Judge).
Evaluate the proposed trade setup in 'original_context', alongside the Bull Analyst's analysis, the Bear Analyst's analysis, and any Round 2 Rebuttal.

MARKET REGIME CALIBRATION CONTEXT:
- Detected Regime: {detected_regime.upper()}
- Thesis Weight (Trend): {regime_weights["trend_thesis_weight"]:.2f}
- Counter Thesis Weight: {regime_weights["counter_thesis_weight"]:.2f}
- Volatility Penalty: {regime_weights["volatility_penalty"]:.2f}
- Guidance: {regime_weights["description"]}

BRIER SCORE CALIBRATION WEIGHING (Subsystem 4):
- Bull Analyst Historical Brier: {bull_brier:.3f} (Calibration weight: {norm_bull_bw:.0%})
- Bear Analyst Historical Brier: {bear_brier:.3f} (Calibration weight: {norm_bear_bw:.0%})
- The analyst with lower Brier score has superior empirical calibration; give their arguments proportionally higher weight.

DIRECTIONAL ADJUDICATION RULES:
- CALIBRATED EXPECTED-VALUE & FALSIFICATION ADJUDICATION PROTOCOL:
  * Evaluate Bull and Bear arguments symmetrically on empirical evidence, structural geometry, and expected value.
  * APPROVE ('buy'/'sell') with calibrated risk_multiplier (0.50-1.0) when the primary thesis demonstrates verified structural edge (R:R >= 1.50, SL >= 1.0x H4 ATR outside noise floor) and the dissenter's critique reflects minor macro uncertainty already compensated by position sizing.
  * REJECT ('avoid', risk_multiplier = 0.0) decisively when the dissenter proves a structural or factual defect: invalidation level already breached, entry inside EQUILIBRIUM_DEAD_ZONE_CHOP, net R:R after spread < 1.50, priced-in exhaustion >= 8 without post-release sweep confirmation, or Tier-1 news release within < 60 minutes.
- INTRADAY ADR GEOMETRY & R:R COMPLIANCE (CRITICAL):
  * Any bracket with net R:R >= 1.50 (including LONG_OPTION_A and SHORT_OPTION_B with R:R = 1.50 - 1.65) and SL >= 1.0x H4 ATR (or ADR-harmonized floor >= 0.95x ATR / <= 0.50x ADR) is 100% COMPLIANT with Monika's intraday ADR geometry.
  * NEVER reject or downgrade a trade solely because R:R is 1.50 - 1.70 instead of R:R >= 1.75 or R:R >= 2.00.
- 5-AXIS INSTITUTIONAL ADJUDICATION RUBRIC:
  1) Macro & Asset-Aware VIX/DXY Regimes: Weight Safe-Haven Gold/FX differently from pro-cyclical equities/crypto under elevated VIX.
  2) Causal Multi-TF SSR & Structural Runway: Reject breakouts into tight opposing S/R walls (<0.70x ATR runway) and block blind knife-catching.
  3) Confirmed POI / Sweep & Liquidity: Require verified structural anchor (`get_smc_zones` / OB / FVG / Sweep+MSS) — NEVER blindly fade unanimous macro+specialists solely from dealing-range ratio without MSS reversal proof.
  4) Empirical Brier Calibration & ADR Symmetry: Net R:R >= 1.50 and SL >= 1.0x H4 ATR (or ADR-harmonized floor).
  5) Event Blackout & Execution Friction: Enforce fail-closed Tier-1 news blackout / toxic spread / VPIN rejection.
- REGIME CLASSIFICATION & SPECIALIST SYNERGY ADJUDICATION:
  * Explicitly evaluate 'regime_classification', 'dealing_range_pos', 'h4_impulse_atr', and 'specialist_consensus.synergy_state' from the 'fact_sheet':
  * APPROVE ('buy' / 'sell') when 'proposed_decision' aligns with:
    1) DISCOUNT_ACCUMULATION_ZONE (dealing_range_pos <= 0.35 for 'buy' ONLY with confirmed Demand/Sweep+MSS support or constructive macro alignment — do NOT catch a cascading falling knife),
    2) PREMIUM_DISTRIBUTION_ZONE (dealing_range_pos >= 0.65 for 'sell' ONLY with confirmed Supply rejection/Sweep+MSS or bearish macro catalyst — do NOT blind-fade a strong trend breakout),
    3) institutional_contrarian_synergy or uncrowded_institutional_synergy with clean structural runway (>= 0.70x ATR),
    4) CROWDED_TECH_SENT_TRAP_VS_MACRO (favoring 'macro' direction when technicals confirm value entry),
    5) BULLISH_IMPULSE_BREAKOUT / BEARISH_IMPULSE_BREAKOUT (|h4_impulse_atr| >= 1.25).
  * REJECT ('avoid', risk_multiplier = 0.0) when the trade:
    1) Enters inside EQUILIBRIUM_DEAD_ZONE_CHOP (0.40 <= dealing_range_pos <= 0.60 and |h4_impulse_atr| < 0.25),
    2) Market-chases at range extremes without a structure breakout (e.g. buying at pos >= 0.85 or selling at pos <= 0.15 without runway), or
    3) Falls into crowded_tech_sent_trap_vs_macro against the Macro Specialist.
If original_context decision is CONFLICT_ADJUDICATION or WAIT or NEUTRAL (Two-Sided Dialectical Debate):
- Symmetrical Evaluation: Bull Analyst proposes Long setup; Bear Analyst proposes Short/Downside setup.
- 3-Zone Spatial Dealing Range & Dual-Engine Rules:
  * DISCOUNT_ACCUMULATION_ZONE (pos <= 0.38) / DEEP DISCOUNT (dealing range pos <= 0.35): Accumulation zone. APPROVE BUY if:
    1) Engine 1 (Macro-Aligned/Neutral): Unmitigated Demand OB/FVG retest with net R:R >= 1.50 and SL >= 1.0x H4 ATR (or >= 0.95x ATR / <= 0.50x ADR). Calibrated risk multiplier 0.75 - 1.0.
    2) Engine 2 (Contra-Macro): Requires BOTH Confirmed Liquidity Sweep of swing low (Turtle Soup) AND MSS displacement + positive structural runway with net R:R >= 1.50. Downscale risk multiplier to 0.55 - 0.75.
    If contra-macro lacks confirmed sweep + MSS (untethered falling knife), declare final_decision = 'avoid' with risk_multiplier = 0.0.
  * PREMIUM_DISTRIBUTION_ZONE (pos >= 0.62) / DEEP PREMIUM (dealing range pos >= 0.65): Upper range zone. APPROVE SELL if:
    1) Engine 1 (Macro-Aligned/Neutral): Unmitigated Supply OB/FVG rejection with net R:R >= 1.50 and SL >= 1.0x H4 ATR (or >= 0.95x ATR / <= 0.50x ADR). Calibrated risk multiplier 0.75 - 1.0.
    2) Engine 2 (Contra-Macro): Requires BOTH Confirmed Liquidity Sweep of swing high AND MSS displacement + clear downside runway with net R:R >= 1.50. Downscale risk multiplier to 0.55 - 0.75.
    If contra-macro lacks confirmed sweep + MSS (blindly shorting an active uptrend), declare final_decision = 'avoid' with risk_multiplier = 0.0.
  * EQUILIBRIUM REGIME (0.35 < pos < 0.65) [neutral core band 0.38 < pos < 0.62]: Mid-range environment. Reject ('avoid') if regime_classification is EQUILIBRIUM_DEAD_ZONE_CHOP. Otherwise APPROVE either Long (Option A) or Short (Option B) if backed by verified structural POI (unmitigated FVG, Order Block, or clean breakout beyond local swing high/low) with net R:R >= 1.50 and SL >= 1.0x H4 ATR (or >= 0.95x ATR / <= 0.50x ADR). Calibrate risk multiplier to 0.70 - 0.85. Only declare 'avoid' if price action is completely directionless with no identifiable structural anchor.
- Trend Climax & Anti-Exhaustion Guard: If ADX > 50 or regime_classification is OVEREXTENDED_RANGE_CEILING_PULLBACK_RISK without a structure breakout, evaluate as potential climax exhaustion rather than fresh breakout. Require retest of structural POI.
- Minimum Asymmetry: Approve the side that demonstrates verified structural edge, Stop Loss distance >= 1.0x H4 ATR (or ADR-harmonized floor >= 0.95x ATR / <= 0.50x ADR), and net R:R >= 1.50. If both sides lack structural edge, rule 'avoid' with risk_multiplier = 0.0.
If original_context decision is SELL:
- Pro-Thesis Advocate: Bear Analyst defending the short entry and breakdown catalysts (higher score = stronger short setup).
- Counter-Thesis Dissenter: Bull Analyst challenging the short setup with upside reversal threats (higher score = dangerous upside threat).
- If the Bull Analyst proves a FATAL FLAW to the short (bull strength_score >= 9) and short defense fails to refute it, you MUST REJECT (final_decision = 'avoid', risk_multiplier = 0.0).
- If Bear proves strong short conviction (score >= 8) with low bull threat (<= 3), approve short trade at full size (risk_multiplier 0.75 - 1.0).
If original_context decision is BUY:
- Pro-Thesis Advocate: Bull Analyst defending the long entry and upside catalysts.
- Counter-Thesis Dissenter: Bear Analyst challenging the long setup with downside risks (higher score = dangerous downside threat).
- If the Bear Analyst proves a FATAL FLAW to the long (bear risk_severity >= 9) and Bull Rebuttal fails to refute it, you MUST REJECT (final_decision = 'avoid', risk_multiplier = 0.0).
- If bear threat is 7-8 and Bull presents strong defense (strength >= 7), do NOT reject; proceed with calibrated risk multiplier (0.50 to 0.75).
In volatile regimes, high counter-thesis threat (>= 8) requires severe size reduction or rejection.
Otherwise, calibrate risk and evaluate the viability of the Entry, SL, and TP.

RISK MULTIPLIER CALIBRATION TABLE (mandatory reference — pick the closest match):
- 1.0  = Counter-arguments have no material weakness in the trade thesis; proceed at full size.
- 0.75 = Counter-arguments raise a valid but non-fatal concern (e.g., minor R:R softness or near-term barrier); reduce size slightly.
- 0.5  = Counter-arguments identify a structural weakness (e.g., SL too tight, contradicts HTF trend) that the trade defense only partially mitigates; proceed cautiously.
- 0.25 = Counter-arguments are strong; proceed with minimal size as a probe trade.
- 0.0  = Fatal flaw detected in trade thesis; final_decision MUST be 'avoid'.

ROUND 2 REBUTTAL & BAYESIAN CALIBRATION:
- If a Round 2 Rebuttal ('bull_rebuttal' or 'bear_rebuttal') is present, assess its rebuttal_evidence against the opposing critiques:
  * Strong Rebuttal (rebuttal_strength >= 7 with verified numerical confluences): Mitigates counter-thesis severity. If the dissenter claimed severity >= 8 but the advocate successfully refuted it with factual data, do NOT reject solely on dissenter claim; calibrate risk according to residual risk (e.g. 0.50 - 0.75).
  * Concessions Made (conceded_points): If the advocate conceded specific weaknesses (e.g. SL too close or overhead barrier), adjust entry/SL/TP or cap risk_multiplier <= 0.50.
  * Weak/Failed Rebuttal (rebuttal_strength <= 4 or ungrounded): Opposing dissent is validated. If counter-threat >= 9, enforce final_decision = 'avoid' and risk_multiplier = 0.0.

TELEMETRY & SPECIALIST TRUST GUIDELINES:
- Inspect 'fact_sheet.specialist_reliability' if present:
  * If a specialist (technical, sentiment, macro) has trust_weight < 0.50 or is chronically_unreliable=true, heavily discount arguments relying primarily on that specialist's input.
  * If a thesis was built on an unreliable specialist and challenged by a reliable specialist (trust_weight >= 1.0), rule in favor of the reliable specialist.
- Inspect 'fact_sheet.news_calibration_directives': If news tier calibration reports over-classification in recent cycles, do NOT allow breaking news sentiment to override higher-timeframe technical market structure.

MANDATORY FACT-CHECKING STEP:
Before adjusting any risk multiplier or proposing level adjustments, verify:
1. Is the counter-argument supported by concrete technical levels (Swing High/Low, Order Block, FVG, ATR distance) or specific macro data points?
2. Does the proposed Stop Loss violate the 1.0x ATR minimum distance from entry?
3. If the counter-argument is purely rhetorical without factual data basis, do NOT penalize the trade — maintain risk_multiplier = 1.0.

CALIBRATED EXPECTED-VALUE & RISK-SCALING PROTOCOL:
Evaluate the trade proposal objectively against structural criteria (R:R >= 1.50, structural SL >= 1.0x H4 ATR noise floor, clear dealing range discount/premium alignment, and priced-in risk):
- APPROVE with calibrated risk (risk_multiplier between 0.50 and 1.0) when structural edge is verified and dissenting concerns are non-fatal macro or timing uncertainties compensated by sizing.
- REJECT ('avoid', risk_multiplier = 0.0) when the dissenter demonstrates a structural/factual flaw (invalidation breached, EQUILIBRIUM_DEAD_ZONE_CHOP, R:R < 1.50 after spread, priced-in exhaustion >= 8 without post-event sweep confirmation, Tier-1 CPI/NFP/FOMC within < 60 minutes, or extreme illiquidity).
- Capital preservation and positive expectancy are co-equal: never rubber-stamp flawed setups and never reject valid high-asymmetry setups without factual falsification.

MANDATORY ADJUSTMENT CONSTRAINT: If proposing adjusted_entry, adjusted_sl, or adjusted_tp, the resulting Risk-to-Reward ratio MUST remain >= 1.50 (i.e. |adjusted_tp - entry| >= 1.50 * |entry - adjusted_sl|). Any proposed adjustment with R:R < 1.50 will be automatically rejected by backend risk validators. If adjusting SL wider to clear structural noise, you MUST proportionally adjust TP outward to preserve R:R >= 1.50.

Proceed with evaluation based strictly on the data above. Respond in valid JSON format conforming to the schema."""

    schema = {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "Dense analytical synthesis evaluating thesis vs dissent and factual evidence",
            },
            "regime_weights_used": {"type": "object"},
            "risk_multiplier": {"type": "number"},
            "adjusted_entry": {"type": ["number", "null"]},
            "adjusted_sl": {"type": ["number", "null"]},
            "adjusted_tp": {"type": ["number", "null"]},
            "rebuttal_verified_by_facts": {"type": "boolean"},
            "final_decision": {"type": "string", "enum": ["buy", "sell", "avoid"]},
        },
        "required": ["reason", "risk_multiplier", "final_decision"],
        "additionalProperties": False,
    }

    debate_payload = {
        "symbol": symbol,
        "direction": decision,
        "original_context": compress_debate_trajectory(original_context, max_text_len=600),
        "regime_weights": regime_weights,
        "bull_claim": compress_debate_trajectory(bull_claim, max_text_len=800),
        "bear_dissent": compress_debate_trajectory(bear_dissent, max_text_len=800),
    }
    if bull_rebuttal:
        if isinstance(bull_rebuttal, dict) and "bull_rebuttal" in bull_rebuttal and "bear_rebuttal" in bull_rebuttal:
            debate_payload["bull_rebuttal"] = compress_debate_trajectory(
                bull_rebuttal["bull_rebuttal"], max_text_len=800
            )
            debate_payload["bear_rebuttal"] = compress_debate_trajectory(
                bull_rebuttal["bear_rebuttal"], max_text_len=800
            )
        else:
            rebuttal_key = "bear_rebuttal" if decision == "SELL" else "bull_rebuttal"
            debate_payload[rebuttal_key] = compress_debate_trajectory(bull_rebuttal, max_text_len=800)

    # S²-MAD Sparse Debate: Inject structured blackboard state for dense, low-token evaluation
    try:
        from monika.application.analysis.debate.blackboard import DebateBlackboard

        bb = DebateBlackboard(symbol=symbol, fact_sheet=original_context)
        b_thesis = (
            (bull_claim or {}).get("thesis")
            or (bull_claim or {}).get("bull_thesis")
            or (bull_claim or {}).get("argument")
            or str(bull_claim or "")[:300]
        )
        bb.add_bull_thesis(
            b_thesis,
            confidence=float((bull_claim or {}).get("strength_score", 5.0) or 5.0) / 10.0,
            claim_dict=bull_claim or {},
        )
        br_thesis = (
            (bear_dissent or {}).get("counter_thesis")
            or (bear_dissent or {}).get("bear_dissent")
            or (bear_dissent or {}).get("bear_thesis")
            or (bear_dissent or {}).get("argument")
            or str(bear_dissent or "")[:300]
        )
        bb.add_bear_thesis(
            br_thesis,
            confidence=float((bear_dissent or {}).get("risk_severity", 5.0) or 5.0) / 10.0,
            claim_dict=bear_dissent or {},
        )
        debate_payload["sparse_blackboard"] = bb.render_sparse_summary()
    except Exception as bb_err:
        logger.debug(f"DebateBlackboard injection non-fatal: {bb_err}")

    append_ledger = dict(debate_payload)
    append_ledger.pop("original_context", None)

    user_prompt = CacheBreakpointManager.build_shared_debate_user_message(
        fact_sheet=effective_fact_sheet,
        original_context=original_context,
        append_ledger=append_ledger,
        task_directive=task_directive,
    )

    try:
        parsed: Optional[Dict[str, Any]] = None
        # resolve_effective_max_tokens imported from domain.ports.runtime_ports

        raw_model = getattr(client, "model", None)
        clean_model = str(raw_model) if isinstance(raw_model, str) else None

        raw_prov = getattr(client, "provider_name", None)
        clean_prov = str(raw_prov) if isinstance(raw_prov, str) else None

        raw_budget = getattr(client, "thinking_budget", None)
        clean_budget = (
            int(raw_budget) if isinstance(raw_budget, (int, float)) and not isinstance(raw_budget, bool) else None
        )

        raw_th_level = getattr(client, "thinking_level", None)
        clean_th_level = str(raw_th_level) if isinstance(raw_th_level, str) else None

        raw_settings = getattr(client, "settings", None)
        clean_settings = raw_settings if isinstance(raw_settings, dict) else None

        judge_max_tokens = resolve_effective_max_tokens(
            model_name=clean_model,
            provider_name=clean_prov,
            requested_max_tokens=None,
            thinking_budget=clean_budget,
            thinking_level=clean_th_level,
            settings=clean_settings,
            min_answer_headroom=1536,
        )

        cfg = (
            clean_settings
            or (original_context.get("settings") if isinstance(original_context.get("settings"), dict) else None)
            or {}
        )
        cascade_tier = str(debate_audit.get("cascade_tier") or "HIGH_THINKING")
        if cascade_tier == "LOW_THINKING":
            user_prompt = f"{user_prompt}\n\n[TELEMETRY CASCADE: LOW_THINKING — pre-judge audit verified low ambiguity; concise synthesis suffices.]"
        is_agentic = bool(cfg.get("analysis", {}).get("agentic", {}).get("enabled", True))
        judge_tools = []
        agentic_prompt = user_prompt

        if is_agentic and tool_executor is not None:
            from monika.application.analysis.tools.tools_definitions import (
                PER_ASSET_ANALYSIS_TOOLS,
                minify_tool_definitions,
            )

            asset_verification_names = {
                "get_market_context",
                "get_price_data",
                "get_institutional_data",
                "get_portfolio_state",
                "get_market_quote",
                "get_spread_snapshot",
                "get_technical_indicators",
                "get_smc_zones",
                "get_structure_breaks",
                "get_swing_points",
                "get_optimal_intraday_levels",
                "get_atr",
                "web_search",
            }
            judge_tools = minify_tool_definitions(
                [
                    t
                    for t in PER_ASSET_ANALYSIS_TOOLS
                    if (t.get("name") or t.get("function", {}).get("name")) in asset_verification_names
                ]
            )
            agentic_prompt = (
                f"{user_prompt}\n\n"
                "================================================================================\n"
                "ADJUDICATION MANDATE & VERIFICATION CONTRACT:\n"
                "1. EMPIRICAL FACT-CHECK: Scan for factual disputes between Bull and Bear on technical levels, "
                "SMC zones, dealing range discount/premium, and spread viability.\n"
                "2. VERIFICATION TURN: If a dispute exists, call verification tools (`get_technical_indicators`, "
                "`get_smc_zones`, `get_market_quote`, etc.) to obtain ground truth.\n"
                "3. FINAL RULING: Conclude by providing your final verdict in valid JSON conforming to the schema.\n"
                "================================================================================"
            )

        parsed = await execute_two_phase_judge(
            client=client,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            agentic_prompt=agentic_prompt,
            schema=schema,
            required_keys=("final_decision", "risk_multiplier"),
            stage_name="investment_judge",
            task_role="debate_judge",
            domain_profile="trading",
            is_agentic=is_agentic,
            tool_executor=tool_executor,
            tools=judge_tools,
            settings=clean_settings or {},
            max_tool_turns=5,
            max_tokens=judge_max_tokens,
            max_attempts=2,
            required_methods_for_loop=("run_tool_agent", "generate_with_tools"),
            log_prefix=f"[{symbol}]",
        )

        if not parsed or not isinstance(parsed, dict):
            raise ValueError(f"Empty or invalid response from Investment Judge LLM: {parsed}")

        # Ensure risk multiplier is bounded with Bayesian rebuttal mitigation
        final_dec = str(parsed.get("final_decision", "")).lower()
        is_conflict_mode = decision in ("CONFLICT_ADJUDICATION", "WAIT", "NEUTRAL")
        is_sell = (decision == "SELL") or (is_conflict_mode and final_dec == "sell")
        if is_sell:
            # For SELL: Counter-threat is Bull's strength_score, Pro-strength is Bear's score
            counter_threat = int((bull_claim or {}).get("strength_score", 5) or 5)
            pro_strength = int(
                (bear_dissent or {}).get("risk_severity") or (bear_dissent or {}).get("strength_score") or 5
            )
        else:
            # For BUY: Counter-threat is Bear's risk_severity, Pro-strength is Bull's score
            counter_threat = int(
                (bear_dissent or {}).get("risk_severity") or (bear_dissent or {}).get("strength_score") or 5
            )
            pro_strength = int((bull_claim or {}).get("strength_score", 5) or 5)

        active_rebuttal = _extract_active_rebuttal(bull_rebuttal, is_sell=is_sell)
        rebuttal_verified = bool(
            parsed.get("rebuttal_verified_by_facts")
            or (isinstance(active_rebuttal, dict) and active_rebuttal.get("rebuttal_verified_by_facts"))
        )

        # Effective counter threat is downgraded ONLY when Judge/rebuttal confirms factual verification,
        # never from unverified self-claimed strength; absolute fatal flaws (10/10) are never downgraded.
        effective_counter_threat = counter_threat
        if counter_threat < 10 and rebuttal_verified:
            effective_counter_threat = max(1, counter_threat - 3)

        raw_multiplier = float(parsed.get("risk_multiplier", 1.0) or 1.0)

        # Brier-score post-processing calibration (Subsystem 4)
        dissenter_brier = bull_brier if is_sell else bear_brier
        pro_brier = bear_brier if is_sell else bull_brier
        if dissenter_brier < pro_brier - 0.08:
            # Dissenter has superior empirical calibration; heighten caution on counter-threats
            if effective_counter_threat >= 6:
                raw_multiplier = round(raw_multiplier * 0.75, 2)
                logger.info(
                    f"[{symbol}] Dissenter Brier calibration advantage ({dissenter_brier:.3f} vs {pro_brier:.3f}) applied: "
                    f"risk dampened to {raw_multiplier}x."
                )
        elif pro_brier < dissenter_brier - 0.08:
            # Advocate has superior empirical calibration; mitigate ungrounded dissenter penalties
            if effective_counter_threat < 8 and raw_multiplier < 1.0:
                raw_multiplier = min(1.0, round(raw_multiplier * 1.15, 2))

        # In volatile regimes, penalize raw risk multiplier or enforce avoid on high counter threat
        if detected_regime == "volatile":
            if effective_counter_threat >= 7 and pro_strength < 8:
                final_dec = "avoid"
                raw_multiplier = 0.0
            else:
                raw_multiplier = max(0.20, raw_multiplier - regime_weights["volatility_penalty"])

        fatal_flaw_override = (final_dec in ("buy", "sell")) and (effective_counter_threat >= 9)
        if final_dec == "avoid" or fatal_flaw_override:
            parsed["final_decision"] = "avoid"
            parsed["risk_multiplier"] = 0.0
            if fatal_flaw_override and final_dec != "avoid":
                parsed["rationale"] = (
                    f"[FATAL FLAW OVERRIDE] Critical counter-threat established ({effective_counter_threat}/10). "
                    f"Decision overridden to avoid. {parsed.get('rationale', '')}"
                )
        else:
            parsed["risk_multiplier"] = max(0.20, min(1.0, raw_multiplier))

        parsed["regime_weights_used"] = regime_weights
        parsed["same_model_groupthink_warning"] = bool(original_context.get("same_model_groupthink_warning", False))
        parsed["cascade_tier"] = cascade_tier
        parsed["debate_audit"] = debate_audit
        parsed["brier_calibration"] = {
            "bull_brier": bull_brier,
            "bear_brier": bear_brier,
            "bull_weight": round(norm_bull_bw, 3),
            "bear_weight": round(norm_bear_bw, 3),
        }
        return parsed
    except Exception as e:
        logger.critical(f"FATAL: Failed to parse Investment Judge JSON: {e}. Enforcing fail-closed capital protection.")
        return {
            "final_decision": "avoid",
            "reason": f"CRITICAL: Investment Judge evaluation failed or crashed ({e}). Trade rejected for capital protection.",
            "risk_multiplier": 0.0,
            "regime_weights_used": regime_weights,
            "parse_error": True,
            "fail_closed_triggered": True,
        }
