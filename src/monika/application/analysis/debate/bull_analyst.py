import json
import logging
from typing import Any, Dict, Union

from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.llm.prompt_disciplines import get_universal_execution_discipline
from monika.infrastructure.providers.base_provider import BaseLLMClient

logger = logging.getLogger("TradingAgent.BullAnalyst")


def _clean_json_str(s: Any) -> str:
    if hasattr(s, "text") and isinstance(s.text, str):
        s = s.text
    elif hasattr(s, "content") and isinstance(s.content, str):
        s = s.content
    s = str(s).strip()
    if "```json" in s:
        s = s.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in s:
        s = s.split("```", 1)[1].split("```", 1)[0].strip()
    elif "{" in s and "}" in s:
        start = s.find("{")
        end = s.rfind("}") + 1
        s = s[start:end].strip()
    return s


async def generate_bull_advocacy(
    client: BaseLLMClient, symbol: str, original_context: dict, fact_sheet: Union[str, Dict[str, Any]]
) -> dict:
    decision = str(original_context.get("decision", "buy")).lower()
    is_long = decision in ("buy", "long")
    is_conflict = decision in ("conflict_adjudication", "wait", "neutral")

    if is_long:
        role_desc = (
            "You are the Senior Institutional Bull Advocate for the target asset specified in the user message.\n"
            "Your task: Formulate the highest-conviction LONG proposal or defend the Long trade thesis.\n"
            "SMC & QUANTITATIVE GROUNDING RULES:\n"
            "1. Dealing Range Location: Long entries are optimal in DISCOUNT (< 0.50 of recent dealing range). "
            "Examine local swing high/low in the Fact Sheet to verify discount location.\n"
            "2. Trend Exhaustion & Sweeps: If market has been falling, identify selling climax, absorption, or liquidity sweep before buying.\n"
            "3. Structural Trade Levels: Identify proposed_entry, proposed_sl (minimum 1.0x ATR distance below entry), "
            "and proposed_tp (near unmitigated upper liquidity/resistance). Target minimum R:R >= 1.50.\n"
            "4. Rebuttal of Macro/Sentiment: Address opposing headwinds directly. Explain why macro friction is priced-in or lagging.\n"
            "5. Microstructure: Cite order flow confluences (CVD bullish divergence, positive delta, or bid absorption) if available."
        )
        score_desc = (
            "STRENGTH SCORE ANCHORS (mandatory reference):\n"
            "- 9-10: Multiple independent bullish confluences align (discount location + structure + macro/liquidity), "
            "SL is well protected by structural support >= 1.0x ATR, no meaningful counter-evidence.\n"
            "- 6-8: Solid bullish setup with discount/SMC support, but contains 1 minor caveat (e.g. approaching minor resistance).\n"
            "- 3-5: Bullish setup has merit but price sits in premium or material counter-evidence exists that Bear Analyst can exploit.\n"
            "- 1-2: Bullish thesis is completely broken; all indicators, macro, and structure are strongly bearish."
        )
    elif is_conflict:
        role_desc = (
            "You are the Objective Bullish Case Analyst evaluating an undecided / WAIT / conflict adjudication asset.\n"
            "Your task: Assess objectively whether a credible bullish case exists grounded ONLY in Fact Sheet evidence. "
            "If upside structural edge is absent or macro/structure is bearish, score strength low (1-4) and recommend standing aside rather than forcing a Long bias.\n"
            "SMC & QUANTITATIVE GROUNDING RULES:\n"
            "1. Verify dealing range position (< 0.50 discount favors longs; > 0.65 premium warns against chasing).\n"
            "2. Cite exact Fact Sheet swing highs/lows, H4 ATR, and unmitigated demand POIs if present.\n"
            "3. State explicit invalidation conditions and minimum R:R >= 1.50; admit honestly if no asymmetric Long setup exists."
        )
        score_desc = (
            "OBJECTIVE BULLISH STRENGTH ANCHORS:\n"
            "- 8-10: High-probability verified Long edge in discount/breakout with R:R >= 1.50 and clean >= 1.0x ATR protection.\n"
            "- 5-7: Conditional Long thesis with valid POI but notable macro or overhead resistance friction.\n"
            "- 1-4: Weak or invalid Long setup (premium location, bearish BOS, or poor R:R); stand aside."
        )
    else:
        role_desc = (
            "You are the Bullish Analyst for the target asset specified in the user message.\n"
            "A SELL (Short) trade has been proposed. Your job is to challenge this short setup from a bullish perspective.\n"
            "Identify why the market could reverse or bounce upward, why support underfoot threatens the short TP, "
            "and what upside catalysts or bullish market structures threaten the short SL above.\n"
            "MANDATORY: Inspect dealing range (if price is in deep discount, shorting is prone to exhaustion bounce). "
            "Cite any bullish CVD divergence or positive book imbalance (bid stacking/absorption) threatening the short breakdown."
        )
        score_desc = (
            "BULLISH COUNTER-THESIS STRENGTH ANCHORS (mandatory reference):\n"
            "- 9-10: High bullish threat! Major unmitigated demand zone/support immediately below entry, strong bullish divergence or upside macro catalyst.\n"
            "- 6-8: Moderate bullish threat. Solid support zone exists that may stall or bounce price before short TP.\n"
            "- 3-5: Low bullish threat. Bearish market structure dominates; bullish counter-arguments are weak or minor.\n"
            "- 1-2: Negligible bullish threat. Clear bearish dominance with no credible upward reversal drivers."
        )

    system_prompt = CacheBreakpointManager.get_canonical_debate_system_prompt()

    schema = {
        "type": "object",
        "properties": {
            "evidence_cited": {
                "type": "array",
                "minItems": 2,
                "items": {"type": "string"},
                "description": "MANDATORY: List of exact numerical metrics copied verbatim from the Fact Sheet (e.g. ['<METRIC_NAME>=<FACT_SHEET_VALUE>', '<PRICE_ANCHOR>=<EXACT_LEVEL>']). Minimum 2 items.",
            },
            "bull_thesis": {"type": "string"},
            "key_levels": {
                "type": "array",
                "items": {"type": "number"},
                "description": "List of key price levels cited in thesis (e.g. support, resistance, FVG, swing pivot, order block boundary).",
            },
            "falsification_triggers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Concrete price or macro conditions that would immediately invalidate the bullish argument.",
            },
            "proposed_entry": {"type": "number", "description": "Proposed Long entry price."},
            "proposed_sl": {
                "type": "number",
                "description": "Proposed Stop Loss below structural support (>= 1.0x ATR distance).",
            },
            "proposed_tp": {"type": "number", "description": "Proposed Take Profit near unmitigated liquidity."},
            "rr_ratio": {
                "type": "number",
                "description": "Risk to reward ratio (|tp - entry| / |entry - sl|). Target >= 1.5.",
            },
            "macro_rebuttal": {
                "type": "string",
                "description": "Direct refutation of opposing macro/sentiment concerns.",
            },
            "strength_score": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["evidence_cited", "bull_thesis", "strength_score"],
    }

    task_directive = (
        f"[TARGET ASSET]: {symbol} | [DIRECTION]: {decision.upper()}\n"
        f"{role_desc}\n\n"
        f"{score_desc}\n\n"
        "CRITICAL EMPIRICAL GROUNDING DISCIPLINE:\n"
        "- The Chief Investment Judge possesses live market telemetry tools.\n"
        "- Any technical levels, SMC zones, or indicator readings you cite MUST be grounded strictly in the provided Fact Sheet.\n"
        "- Fabricated numbers or uncorroborated assertions will be penalized with an immediate strength score reduction and thesis rejection.\n\n"
        "Generate bull analysis based strictly on the setup and Fact Sheet above. "
        "Return valid JSON strictly matching the schema."
    )
    base_user_msg = CacheBreakpointManager.build_shared_debate_user_message(
        fact_sheet=fact_sheet,
        original_context=original_context,
        append_ledger=None,
        task_directive=task_directive,
    )

    from monika.infrastructure.providers.structured_fallback import invoke_validated_json_with_repair

    temp = getattr(client, "default_temperature", 0.2)
    raw_tok = getattr(client, "max_tokens", None)
    call_max_tokens = max(int(raw_tok), 8192) if isinstance(raw_tok, (int, float)) else 8192
    res = await invoke_validated_json_with_repair(
        client=client,
        prompt=base_user_msg,
        system_prompt=system_prompt,
        schema=schema,
        required_fields=None,
        task_role="debate_bull",
        temperature=temp,
        max_tokens=call_max_tokens,
        prefer_generate_content=True,
        validate_schema_required=False,
    )
    if isinstance(res, dict) and res and not (set(res.keys()) == {"error"}):
        return res

    last_err = res.get("error", "unparseable JSON") if isinstance(res, dict) else "empty response"
    logger.error(f"Failed to parse Bull Analyst JSON after 2 attempts: {last_err}")
    return {
        "bull_thesis": f"Fallback: Bullish thesis derived from Stage 2 verified setup (parser: {last_err})",
        "strength_score": 5,
        "evidence_cited": ["Stage 2 verified technical structure"],
        "parse_error": True,
        "degraded_fallback": True,
    }


# Canonical alias for debate lifecycle
generate_bull_claim = generate_bull_advocacy


async def generate_bull_rebuttal(
    client: BaseLLMClient,
    symbol: str,
    original_context: dict,
    fact_sheet: Union[str, Dict[str, Any]],
    bull_claim: dict,
    bear_dissent: dict,
) -> dict:
    decision = str(original_context.get("decision", "buy")).lower()

    role_desc = (
        f"You are the Bullish Analyst for {symbol}.\n"
        f"The Bearish Analyst has issued a counter-argument/dissent (risk_severity={bear_dissent.get('risk_severity', 5)}) challenging the proposed {decision.upper()} setup.\n"
        f"Your task is to provide a grounded, rigorous Round 2 dialectic rebuttal.\n"
        f"Directly confront the specific criticisms in 'bear_dissent'. Cite precise numerical confluences from the Fact Sheet "
        f"(including 'order_flow' CVD divergence and order book imbalance) to demonstrate why the trade remains viable, "
        f"or concede specific structural risks if the Bear's points are insurmountable."
    )
    score_desc = (
        "REBUTTAL STRENGTH ANCHORS (mandatory reference):\n"
        "- 9-10: Complete refutation! Bear's arguments rely on false assumptions or out-of-context data; verified HTF support/catalysts completely nullify the bear threat.\n"
        "- 6-8: Effective mitigation. Bear raises valid risk, but entry/SL buffers or secondary indicators adequately cover the concern.\n"
        "- 3-5: Weak rebuttal. Bear's critique exposes genuine vulnerability; Bull can only offer partial or rhetorical defense.\n"
        "- 1-2: Capitulation. Bear's critique identifies a fatal flaw that cannot be defended."
    )

    system_prompt = CacheBreakpointManager.get_canonical_debate_system_prompt()

    schema = {
        "type": "object",
        "properties": {
            "rebuttal_evidence": {
                "type": "array",
                "minItems": 2,
                "items": {"type": "string"},
                "description": "MANDATORY: List of exact numerical data points from the Fact Sheet refuting bear points. Minimum 2 items.",
            },
            "conceded_points": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of valid points conceded to the Bear Analyst, if any.",
            },
            "rebuttal_thesis": {"type": "string"},
            "rebuttal_strength": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["rebuttal_evidence", "rebuttal_thesis", "rebuttal_strength"],
    }

    task_directive = (
        f"[TARGET ASSET]: {symbol} | [DIRECTION]: {decision.upper()}\n"
        f"{role_desc}\n\n"
        f"{score_desc}\n\n"
        "Provide Round 2 Bullish Rebuttal confronting the Bear Dissent based strictly on the Fact Sheet. "
        "Return valid JSON strictly matching the schema."
    )
    append_ledger = {
        "bull_claim": bull_claim,
        "bear_dissent": bear_dissent,
    }
    base_user_msg = CacheBreakpointManager.build_shared_debate_user_message(
        fact_sheet=fact_sheet,
        original_context=original_context,
        append_ledger=append_ledger,
        task_directive=task_directive,
    )
    from monika.infrastructure.providers.structured_fallback import invoke_validated_json_with_repair

    temp = getattr(client, "default_temperature", 0.2)
    raw_tok = getattr(client, "max_tokens", None)
    call_max_tokens = max(int(raw_tok), 8192) if isinstance(raw_tok, (int, float)) else 8192
    res = await invoke_validated_json_with_repair(
        client=client,
        prompt=base_user_msg,
        system_prompt=system_prompt,
        schema=schema,
        required_fields=None,
        task_role="debate_bull",
        temperature=temp,
        max_tokens=call_max_tokens,
        prefer_generate_content=True,
        validate_schema_required=False,
    )
    if isinstance(res, dict) and res and not (set(res.keys()) == {"error"}):
        return res

    last_err = res.get("error", "unparseable JSON") if isinstance(res, dict) else "empty response"
    logger.error(f"Failed to parse Bull Rebuttal JSON after 2 attempts: {last_err}")
    return {
        "rebuttal_thesis": f"Failed to generate rebuttal due to parse error: {last_err}",
        "rebuttal_strength": 5,
        "rebuttal_evidence": ["Fact Sheet verified via fallback"],
        "conceded_points": [],
        "parse_error": True,
        "degraded_fallback": True,
    }


# Canonical alias for debate lifecycle
generate_bull_claim = generate_bull_advocacy
