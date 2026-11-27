import json
import logging

from typing import Any

from monika.domain.ports.runtime_ports import extract_and_parse_json

BaseLLMClient = Any

logger = logging.getLogger("TradingAgent.AggressiveRisk")

RISK_SCHEMA = {
    "type": "object",
    "properties": {
        "risk_profile_assessment": {"type": "string"},
        "recommended_multiplier": {"type": "number"},
        "veto_trade": {"type": "boolean", "description": "Set to true ONLY if a specific rule below is triggered"},
    },
    "required": ["risk_profile_assessment", "recommended_multiplier", "veto_trade"],
}


async def analyze_risk_aggressive_llm(client: BaseLLMClient, symbol: str, strict_context: dict) -> dict:
    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    base_directive = """You are the AGGRESSIVE Risk Manager. Your mandate: maximize capture of genuine
edge; only intervene for STRUCTURAL flaws, never for routine caution (that is
the Conservative persona's job -- do not duplicate their logic).
APPLY THESE RULES:
1. veto_trade=true ONLY if: R:R < 1.5, OR stop_loss is not beyond a structural level, OR confluence_score < 5.
2. Do NOT veto solely because of daily_pnl_pct or open_positions count.
3. recommended_multiplier: 1.0-2.0 if confluence_score >= 9, else 0.75-1.25.
Return JSON with 'risk_profile_assessment' (cite the specific rule if triggered), 'recommended_multiplier', 'veto_trade'."""
    sys_prompt = PromptCompiler.compile_role_system_prompt(
        base_directive,
        task_role="risk_gate_aggressive",
        client=client,
        force_anchor_for_capable=True,
    )
    user_msg = f"Symbol: {symbol}\nContext: {json.dumps(strict_context, sort_keys=True)}"
    try:
        from monika.core.primitives.decision_primitives import build_risk_gate_aggressive_questions

        direction = strict_context.get("direction") or strict_context.get("decision", "buy")
        decision_q = build_risk_gate_aggressive_questions(symbol, direction=direction)

        resp = await client.generate_content(
            system_prompt=sys_prompt,
            user_message=user_msg,
            temperature=0.1,
            response_schema=RISK_SCHEMA,
            decision_questions=decision_q,
            task_role="risk_gate_aggressive",
        )
        if not resp:
            raise ValueError("Empty response from LLM")
        data = extract_and_parse_json(resp) if isinstance(resp, str) else (resp if isinstance(resp, dict) else None)
        if not isinstance(data, dict):
            raise ValueError(f"Invalid JSON response format: {resp}")

        # If evaluated via Decision Model, map typed fields to expected schema
        if "reward_asymmetry" in data or "_decision_model" in data or "recommended_multiplier_bucket" in data:
            veto = bool(data.get("veto_trade", False))
            bucket = str(data.get("recommended_multiplier_bucket", "STANDARD")).upper()
            asym = data.get("reward_asymmetry", 2)

            if veto:
                mult = 0.0
            elif bucket == "MAXIMUM":
                mult = 2.0
            elif bucket == "AGGRESSIVE":
                mult = 1.5
            elif bucket == "STANDARD":
                mult = 1.0
            elif bucket == "REDUCED":
                mult = 0.75
            else:
                mult = 1.0

            data["veto_trade"] = veto
            data["recommended_multiplier"] = mult
            if not data.get("risk_profile_assessment") or data.get("risk_profile_assessment") in ("YES", "NO"):
                data["risk_profile_assessment"] = (
                    f"Decision Model Aggressive Evaluation: veto={veto}, asymmetry={asym}, mult={mult}"
                )

        if "veto_trade" not in data:
            data["veto_trade"] = True
            data["recommended_multiplier"] = 0.0
            data["parse_error"] = True
            logger.warning(f"[RiskDebate][Aggressive][{symbol}] Missing 'veto_trade' field — failing closed.")
        mult = data.get("recommended_multiplier")
        if mult is not None and not data.get("veto_trade") and (not 0.75 <= float(mult) <= 2.0):
            logger.warning(
                f"[RiskDebate][Aggressive][{symbol}] LLM recommended_multiplier={mult} di luar rentang aritmetika terdokumentasi [0.75, 2.0]. Diteruskan (akan di-clamp), tapi mengindikasikan model salah menghitung formula preskriptif."
            )
        return data
    except Exception as e:
        logger.error(f"Risk LLM failed: {e}")
        return {
            "veto_trade": True,
            "recommended_multiplier": 0.0,
            "reasoning": f"Fail-closed: {e}",
            "risk_profile_assessment": f"Fail-closed: {e}",
            "parse_error": True,
        }
