import json
import logging
from typing import Any

from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.validators._decision_validator_helpers import (
    eval_noul_flag,
    has_indeterminate_field,
    invoke_validator_with_optional_ensemble,
    prepare_decision_questions_for_client,
)
from monika.domain.ports.runtime_ports import get_llm_client_for_task as get_client_for_task

logger = logging.getLogger("TradingAgent.FundamentalVerifier")

VERIFIER_SCHEMA = {
    "type": "object",
    "properties": {
        "evidence_trace": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Populate step-by-step factual checks comparing narrative vs currency_bias, risk_sentiment, "
                "confidence, and counter-thesis specificity BEFORE deciding boolean/verdict fields."
            ),
        },
        "internally_consistent": {"type": "boolean"},
        "contradictions_found": {"type": "array", "items": {"type": "string"}},
        "unjustified_confidence": {
            "type": "boolean",
            "description": "True if confidence seems too high given data quality/contradictions in the narrative",
        },
        "recommended_confidence_cap": {"type": "number"},
        "counter_thesis_is_substantive": {
            "type": "boolean",
            "description": "True if the strongest_counter_thesis is substantive, specific, and falsifiable (not generic).",
        },
        "verdict": {"type": "string", "enum": ["pass", "flag_for_review", "reject"]},
    },
    "required": [
        "internally_consistent",
        "contradictions_found",
        "unjustified_confidence",
        "recommended_confidence_cap",
        "counter_thesis_is_substantive",
        "verdict",
    ],
}

FUNDAMENTAL_VERIFIER_SYSTEM_PROMPT = """Review the provided macro trading brief for INTERNAL LOGICAL CONSISTENCY ONLY.

Reasoning Order: Populate `evidence_trace` with cited facts from the brief FIRST before judging booleans or `verdict`.

Evaluation Checkpoints:
1. Does the narrative tone match currency_bias (e.g. narrative describes hawkish Fed/USD strength but USD bias is listed 'bearish' = contradiction)?
2. Is risk_sentiment consistent with the biases (e.g. risk-on but XAU bullish without idiosyncratic reason)?
3. Is overall confidence justified, or does the narrative describe significant uncertainty/contradiction while confidence is high (>0.7)?
4. Is the 'Strongest Counter Thesis' substantive, specific, and falsifiable? (e.g. 'If NFP > 250k...' is good. 'Markets can be unpredictable' is bad).

Do NOT judge whether the macro CALL is correct — check only internal logical consistency.
Respond in strictly valid JSON conforming to the schema."""


async def verify_fundamental_brief(session: Any, brief: Any, settings: dict) -> dict:
    """Independent, cheap re-read of a freshly submitted Stage 1 brief. Uses a DIFFERENT
    model family than the primary Stage 1 model to avoid self-consistency bias — checks
    ONLY internal logical consistency, never re-derives the macro call itself."""
    FAIL_CLOSED_CONFIDENCE_CAP = 0.6
    default = {
        "internally_consistent": False,
        "contradictions_found": ["Verifier call failed or unavailable (Fail-Closed)"],
        "unjustified_confidence": True,
        "recommended_confidence_cap": min(brief.confidence or 0.6, FAIL_CLOSED_CONFIDENCE_CAP),
        "counter_thesis_is_substantive": False,
        "verdict": "UNVERIFIED",
    }
    try:
        client = get_client_for_task("fundamental_verifier", settings)
        structured = json.loads(brief.structured_json) if brief.structured_json else {}
        user_prompt = f"""Narrative:
{structured.get("macro_narrative", "")[:2500]}

Currency Bias: {json.dumps(structured.get("currency_bias", {}))}
Currency Confidence: {json.dumps(structured.get("currency_confidence", {}))}
Risk Sentiment: {structured.get("risk_sentiment")}
Overall Confidence: {structured.get("confidence")}
Invalidation Conditions: {json.dumps(structured.get("invalidation_conditions", {}))}
Strongest Counter Thesis: {structured.get("strongest_counter_thesis")}"""

        from monika.core.primitives.decision_primitives import build_fundamental_verifier_questions

        decision_q = prepare_decision_questions_for_client(
            client,
            build_fundamental_verifier_questions(),
        )
        sys_prompt = PromptCompiler.compile_role_system_prompt(
            FUNDAMENTAL_VERIFIER_SYSTEM_PROMPT,
            task_role="fundamental_verifier",
            client=client,
            settings=settings,
            domain_profile="trading",
        )

        async def _primary_verify() -> dict | None:
            return await client.classify_json(
                prompt=user_prompt,
                system_prompt=sys_prompt,
                schema=VERIFIER_SCHEMA,
                decision_questions=decision_q,
                temperature=0.0,
            )

        result, ensemble_verdict = await invoke_validator_with_optional_ensemble(
            primary_client=client,
            primary_call=_primary_verify,
            settings=settings,
            task_role="fundamental_verifier",
            prompt=user_prompt,
            system_prompt=sys_prompt,
            schema=VERIFIER_SCHEMA,
            decision_questions=decision_q,
            prob_key="internally_consistent",
            temperature=0.0,
            positive_is_hazard=False,
        )
        if not result or not isinstance(result, dict):
            return default

        contradictions = list(result.get("contradictions_found", []))
        # Map typed contradiction checks from Decision Model via Noul-safe parsing + _noul_probs
        for ctype, cdesc in [
            ("contradiction_bias_vs_narrative", "Narrative tone contradicts currency bias"),
            ("contradiction_risk_vs_bias", "Risk sentiment contradicts currency bias"),
            ("contradiction_confidence_vs_uncertainty", "High confidence despite material uncertainty"),
            ("contradiction_data_vs_conclusion", "Cited data contradicts directional conclusion"),
        ]:
            if eval_noul_flag(
                result,
                ctype,
                threshold=0.60,
                strict=True,
                default=False,
                indeterminate_default=False,
            ):
                if cdesc not in contradictions:
                    contradictions.append(cdesc)

        internally_consistent = eval_noul_flag(
            result,
            "internally_consistent",
            threshold=0.5,
            default=True,
            indeterminate_default=False,
        )
        unjustified_confidence = eval_noul_flag(
            result,
            "unjustified_confidence",
            threshold=0.5,
            default=False,
            indeterminate_default=True,
        )
        counter_substantive = eval_noul_flag(
            result,
            "counter_thesis_is_substantive",
            threshold=0.5,
            default=True,
            indeterminate_default=False,
        )
        raw_verdict = str(result.get("verdict", "pass") or "pass")
        verdict_val = raw_verdict.lower()
        indeterminate_triggered = verdict_val == "indeterminate" or has_indeterminate_field(
            result,
            (
                "internally_consistent",
                "contradiction_bias_vs_narrative",
                "contradiction_risk_vs_bias",
                "contradiction_confidence_vs_uncertainty",
                "contradiction_data_vs_conclusion",
                "unjustified_confidence",
                "counter_thesis_is_substantive",
            ),
        )
        if verdict_val == "indeterminate" or (
            ensemble_verdict is not None and ensemble_verdict.escalate_to_system2 and verdict_val == "pass"
        ):
            raw_verdict = "flag_for_review"
            verdict_val = "flag_for_review"
        elif indeterminate_triggered and verdict_val == "pass":
            raw_verdict = "flag_for_review"
            verdict_val = "flag_for_review"

        rec_cap = result.get("recommended_confidence_cap")
        if rec_cap is None or isinstance(rec_cap, bool) or not isinstance(rec_cap, (int, float)):
            if verdict_val == "reject":
                rec_cap = 0.50
            elif verdict_val == "flag_for_review":
                rec_cap = 0.65
            else:
                rec_cap = float(brief.confidence or 0.70)

        out: dict[str, Any] = {
            "internally_consistent": internally_consistent,
            "contradictions_found": contradictions,
            "unjustified_confidence": unjustified_confidence,
            "recommended_confidence_cap": float(rec_cap),
            "counter_thesis_is_substantive": counter_substantive,
            "verdict": raw_verdict,
        }
        if "_ensemble" in result:
            out["ensemble"] = result["_ensemble"]
        return out
    except Exception as e:
        logger.warning(
            f"Fundamental verifier error (fail-closed: confidence capped at {FAIL_CLOSED_CONFIDENCE_CAP}): {e}"
        )
        return default
