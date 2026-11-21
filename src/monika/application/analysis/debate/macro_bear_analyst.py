import json
import logging

from monika.domain.ports.runtime_ports import get_llm_client_for_task as get_client_for_task

logger = logging.getLogger("TradingAgent.MacroBear")

MACRO_BEAR_SCHEMA = {
    "type": "object",
    "properties": {
        "bear_thesis": {
            "type": "string",
            "description": "Concise, evidence-based thesis (max 2 focused paragraphs) advocating Risk-Off / Bullish USD macro conditions.",
        },
        "strength_score": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "description": "Conviction score for Risk-Off / Bullish USD thesis based strictly on empirical data.",
        },
        "evidence_cited": {
            "type": "array",
            "minItems": 2,
            "items": {"type": "string"},
            "description": "MANDATORY: Minimum 2 exact numerical/macro data points from context (e.g. '10Y Yield=4.45%', 'Sticky Core CPI', 'VIX=24.5', 'DXY=strengthening').",
        },
        "primary_risks": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of 2-3 key risk-off triggers or dollar strength catalysts.",
        },
    },
    "required": ["bear_thesis", "strength_score", "evidence_cited", "primary_risks"],
}


async def run_bear_analyst(context: str, settings: dict) -> dict:
    """
    Executes Macro Bear Analyst advocating Risk-Off / Bullish USD thesis.
    """
    try:
        client = get_client_for_task("debate_bear", settings)
    except Exception:
        client = get_client_for_task("stage1_fundamental", settings)

    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    role_directive = (
        "You are the Macro Risk-Off / Dollar-Bull Analyst.\n"
        "Your role is to build the strongest evidence-based macro thesis advocating for either RISK-OFF conditions (safe-haven USD strength, risk-asset contraction) OR Stagflation (persistent cost-push inflation hurting corporate profits while keeping central banks restricted).\n"
        "Core thesis pillars: Sticky/re-accelerating inflation, hawkish central bank posture, liquidity contraction, geopolitical/growth headwinds, stagflation risks, and safe-haven flows pressuring risk-assets (equities, crypto, pro-cyclical currencies, commodities).\n\n"
        "MANDATORY CENTRAL BANK DIVERGENCE & 2Y YIELD ANALYSIS:\n"
        "- Evaluate relative policy divergence: Is the Fed remaining higher-for-longer while foreign central banks (ECB, BoE, RBA) cut or face growth slowdowns? Widening US-DE, US-UK, US-AU 2Y short-end spreads directly support the Dollar-Bull thesis.\n"
        "- Check carry trade dynamics: Does wide US-JP yield differential sustain institutional capital inflows into USD assets?\n\n"
        "STRENGTH SCORE ANCHORS (mandatory reference):\n"
        "- 9-10: Dominant risk-off alignment (rising/elevated yields, hawkish repricing, high VIX > 22, strengthening DXY, safe-haven dollar demand).\n"
        "- 6-8: Solid risk-off / dollar-bull bias with 1-2 minor caveats (e.g. softening labor data but sticky services inflation).\n"
        "- 3-5: Weak risk-off case; data indicates robust liquidity and disinflation trend.\n"
        "- 1-2: Risk-off thesis invalid; clear monetary easing, collapsing dollar, risk-on euphoria across markets.\n\n"
        "CRITICAL EMPIRICAL GROUNDING DISCIPLINE:\n"
        "- The Chief Macro Judge has active live market verification tools.\n"
        "- All numbers, yield rates, spread values, and FedWatch probabilities you cite MUST strictly derive from the provided DATA CONTEXT.\n"
        "- Any fabricated, assumed, or exaggerated figures will be actively checked by the Judge, resulting in an immediate penalty and loss of the debate."
    )
    system_prompt = PromptCompiler.compile_role_system_prompt(
        role_directive,
        task_role="debate_bear",
        client=client,
        settings=settings,
        domain_profile="trading",
    )

    prompt = f"""DATA CONTEXT:
{context}

=== TIER 2 CYCLE CACHE BREAKPOINT ===

Rigorously evaluate the provided macro data to build the strongest Risk-Off / Dollar-Bull thesis.
Directly cite concrete numerical data points rather than making generic claims.

Provide your structured evaluation in JSON matching the schema."""

    try:
        raw_tok = getattr(client, "max_tokens", None)
        call_max_tokens = max(int(raw_tok), 8192) if isinstance(raw_tok, (int, float)) else 8192
        res = await client.classify_json(
            prompt=prompt,
            schema=MACRO_BEAR_SCHEMA,
            system_prompt=system_prompt,
            max_tokens=call_max_tokens,
        )
        if res and isinstance(res, dict) and "bear_thesis" in res:
            return res
    except Exception as e:
        logger.warning(f"Macro Bear classify_json failed, attempting fallback generation: {e}")

    try:
        raw = await client.generate(prompt=prompt, system=system_prompt)
        return {
            "bear_thesis": raw or "No bearish thesis generated.",
            "strength_score": 5,
            "evidence_cited": ["Context data analyzed via fallback"],
            "primary_risks": ["Fallback macro evaluation"],
            "is_fallback": True,
            "degraded_fallback": True,
        }
    except Exception as e:
        logger.error(f"Macro Bear analyst failed completely: {e}")
        return {
            "bear_thesis": f"Error generating bear thesis: {e}",
            "strength_score": 1,
            "evidence_cited": [],
            "primary_risks": [],
            "is_fallback": True,
            "degraded_fallback": True,
        }
