import json
import logging
from typing import Any, Optional

from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.validators._decision_validator_helpers import (
    eval_noul_flag,
    has_indeterminate_field,
    invoke_validator_with_optional_ensemble,
    prepare_decision_questions_for_client,
)
from monika.domain.ports.runtime_ports import get_llm_client_for_task as get_client_for_task

logger = logging.getLogger("TradingAgent.AdjudicationVerifier")

ADJUDICATION_VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "evidence_trace": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Verify specialist biases, confluence vs threshold, dealing-range extreme, and rationale "
                "consistency step-by-step BEFORE setting booleans or verdict."
            ),
        },
        "adjudication_rule_correctly_applied": {"type": "boolean"},
        "expected_outcome_per_rules": {"type": "string", "enum": ["buy", "sell", "wait", "avoid", "ambiguous"]},
        "is_conditional_wait": {"type": "boolean"},
        "mismatch_explanation": {"type": "string"},
        "verdict": {"type": "string", "enum": ["CONFIRM", "FLAG_FOR_REVIEW", "CONTRADICTS_OWN_FRAMEWORK"]},
    },
    "required": ["adjudication_rule_correctly_applied", "expected_outcome_per_rules", "verdict"],
}

ADJUDICATION_SYSTEM_PROMPT = """Synthesis Adjudication Framework Rules & Execution Principles:

Reasoning Order: Populate `evidence_trace` with cited specialist alignments, confluence, and dealing-range facts BEFORE choosing `adjudication_rule_correctly_applied` or `verdict`.

1. DIRECTIONAL SYNTHESIS, INSTITUTIONAL SYNERGY & CROWDING RULES:
   - Uncrowded Institutional Synergy (UNCROWDED_INSTITUTIONAL_SYNERGY, Technical == Macro != Sentiment):
     * Overruling the Sentiment Specialist when Technical and Macro agree is COMPLETELY VALID and EXPECTED ('CONFIRM'). Sentiment is a contrarian/crowding gauge (0.7x weight); opposing or neutral Sentiment acts as contrarian fuel for the institutional Technical + Macro thesis.
   - Crowded Retail Trap vs Macro (CROWDED_TECH_SENT_TRAP_VS_MACRO, Technical == Sentiment != Macro):
     * Overruling Technical + Sentiment when they chase retail momentum against Macro (or choosing WAIT) is COMPLETELY VALID ('CONFIRM') and must NOT be flagged as 'CONTRADICTS_OWN_FRAMEWORK'.
   - H4 Dealing Range Extreme Override (DISCOUNT <= 0.38 for BUY / PREMIUM >= 0.62 for SELL):
     * Overruling a stale macro bias or 3/3 unanimous crowd exhaustion (CROWDED_UNANIMOUS_EXHAUSTION) at a deep H4 Dealing Range extreme (DISCOUNT <= 0.38 for BUY, PREMIUM >= 0.62 for SELL) or choosing WAIT to avoid trend-chasing unanimous crowd exhaustion (pos <= 0.45 bearish / pos >= 0.55 bullish) is COMPLETELY VALID ('CONFIRM') and must NOT be flagged as 'CONTRADICTS_OWN_FRAMEWORK'.
   - When specialists are aligned (e.g. Technical and Macro BULLISH):
     * Directional Bias is BULLISH. An immediate BUY is expected IF price is in a valid entry zone AND confluence >= threshold.
     * A 'WAIT' decision is COMPLETELY VALID ('CONFIRM') if the rationale explains that price is overextended, in Crowded Unanimous Exhaustion, waiting for a pullback/retest to key support/OB, confluence < threshold, or a risk gate applies.
   - When specialists are aligned (e.g. Technical and Macro BEARISH):
     * Directional Bias is BEARISH. An immediate SELL is expected IF price is in a valid entry zone AND confluence >= threshold.
     * A 'WAIT' decision is COMPLETELY VALID ('CONFIRM') if the rationale explains that price is overextended, in Crowded Unanimous Exhaustion, waiting for a retracement/retest to key resistance/OB, confluence < threshold, or a risk gate applies.

2. CONFLICT RESOLUTION & GATES:
   - IF Technical == Macro != Sentiment -> Follow Technical & Macro (UNCROWDED_INSTITUTIONAL_SYNERGY = CONFIRM).
   - IF Technical=BULLISH AND Macro=BEARISH -> WAIT unless supported by CROWDED_TECH_SENT_TRAP_VS_MACRO (favoring Macro) or H4 Dealing Range extreme (DISCOUNT <= 0.38 / PREMIUM >= 0.62) or strong technical displacement (ADX>30, clear BOS).
   - IF Technical=BEARISH AND Macro=BULLISH -> WAIT unless supported by CROWDED_TECH_SENT_TRAP_VS_MACRO (favoring Macro) or H4 Dealing Range extreme (DISCOUNT <= 0.38 / PREMIUM >= 0.62) or strong technical displacement.
   - IF Confluence Score < Threshold or Risk Gate active -> 'WAIT' is mandatory and MUST be CONFIRMED.
   - IF all NEUTRAL/MIXED -> 'WAIT' is mandatory and MUST be CONFIRMED.
   - IF any non-WAIT bias is supported only by a specialist with trust_weight < 0.4 -> Downgrade decision or WAIT.

Evaluation Task:
- Check if the final decision respects the institutional synergy, anti-crowding, dealing-range extreme, and execution constraints above.
- If final decision is 'wait' because of entry timing, pullback, crowding exhaustion, threshold, or risk gate, set verdict='CONFIRM' and is_conditional_wait=true.
- Never return 'CONTRADICTS_OWN_FRAMEWORK' when overruling Sentiment under UNCROWDED_INSTITUTIONAL_SYNERGY, overruling Tech+Sent under CROWDED_TECH_SENT_TRAP_VS_MACRO, or executing/waiting at a deep H4 Dealing Range extreme (DISCOUNT <= 0.38 / PREMIUM >= 0.62).
- Respond in valid JSON adhering to the provided schema."""


def _deterministic_adjudication_audit(
    specialist_biases: dict,
    final_decision: str,
    specialist_trust_weights: Optional[dict] = None,
    confluence_score: Optional[int] = None,
    effective_threshold: Optional[int] = None,
) -> dict:
    """
    Deterministic fallback audit when verifier LLM is unreachable or returns empty output.
    Checks objective framework invariants (confluence threshold gate and unanimous opposing bias).
    """
    decision_norm = str(final_decision or "").strip().lower()
    if (
        decision_norm in ("buy", "sell")
        and confluence_score is not None
        and effective_threshold is not None
        and confluence_score < effective_threshold
    ):
        return {
            "has_contradiction": True,
            "expected_outcome": "wait",
            "reason": (
                f"Deterministic check: decision '{decision_norm}' violates confluence gate "
                f"({confluence_score} < {effective_threshold})."
            ),
        }

    bull_count = 0
    bear_count = 0
    weighted_score = 0.0
    total_weight = 0.0
    for name, raw_bias in (specialist_biases or {}).items():
        bias = str(raw_bias or "").strip().lower()
        weight = 1.0
        if specialist_trust_weights and name in specialist_trust_weights:
            try:
                weight = max(0.0, float(specialist_trust_weights[name]))
            except ValueError, TypeError:
                weight = 1.0
        if bias == "bullish":
            bull_count += 1
            weighted_score += weight
            total_weight += weight
        elif bias == "bearish":
            bear_count += 1
            weighted_score -= weight
            total_weight += weight

    if decision_norm == "buy" and bear_count >= 1 and bull_count == 0:
        return {
            "has_contradiction": True,
            "expected_outcome": "wait",
            "reason": f"Deterministic check: 'buy' contradicts non-bullish specialists ({specialist_biases}).",
        }
    if decision_norm == "sell" and bull_count >= 1 and bear_count == 0:
        return {
            "has_contradiction": True,
            "expected_outcome": "wait",
            "reason": f"Deterministic check: 'sell' contradicts non-bearish specialists ({specialist_biases}).",
        }
    if total_weight > 0:
        norm_weighted = weighted_score / total_weight
        if decision_norm == "buy" and norm_weighted < -0.5:
            return {
                "has_contradiction": True,
                "expected_outcome": "wait",
                "reason": f"Deterministic check: 'buy' strongly opposed by trust-weighted score ({norm_weighted:.2f}).",
            }
        if decision_norm == "sell" and norm_weighted > 0.5:
            return {
                "has_contradiction": True,
                "expected_outcome": "wait",
                "reason": f"Deterministic check: 'sell' strongly opposed by trust-weighted score ({norm_weighted:.2f}).",
            }

    return {"has_contradiction": False, "expected_outcome": decision_norm or "wait", "reason": ""}


async def verify_adjudication(
    settings: dict,
    symbol: str,
    specialist_biases: dict,
    specialist_confidence: dict,
    final_decision: str,
    rationale: str,
    specialist_trust_weights: Optional[dict] = None,
    confluence_score: Optional[int] = None,
    effective_threshold: Optional[int] = None,
    reeval_trigger: Optional[dict] = None,
) -> dict:
    """
    Verifikasi independen: apakah keputusan akhir Stage 2 primary benar-benar
    konsisten dengan Synthesis Adjudication Framework yang seharusnya diterapkan,
    membedakan antara Directional Bias vs Execution Timing (misal: conditional WAIT for pullback).
    """
    client = get_client_for_task("adjudication_verifier", settings)

    trust_str = (
        f"Specialist Trust Weights: {json.dumps(specialist_trust_weights, sort_keys=True)}"
        if specialist_trust_weights
        else ""
    )
    context_extras = []
    if confluence_score is not None:
        context_extras.append(f"Confluence Score: {confluence_score}")
    if effective_threshold is not None:
        context_extras.append(f"Effective Confluence Threshold: {effective_threshold}")
    if reeval_trigger:
        context_extras.append(f"Re-evaluation Trigger: {json.dumps(reeval_trigger, sort_keys=True)}")
    extras_str = " | ".join(context_extras) if context_extras else ""

    user_prompt = f"""Specialist biases for {symbol}: {json.dumps(specialist_biases, sort_keys=True)}
Specialist confidence: {json.dumps(specialist_confidence, sort_keys=True)}
{trust_str}
{extras_str}

Final decision: {final_decision}
Rationale: {rationale[:1500]}"""

    try:
        from monika.core.primitives.decision_primitives import build_adjudication_questions

        adjudication_decision_q = prepare_decision_questions_for_client(
            client,
            build_adjudication_questions(),
        )
        padded_system_prompt = PromptCompiler.compile_role_system_prompt(
            ADJUDICATION_SYSTEM_PROMPT,
            task_role="adjudication_verifier",
            client=client,
            settings=settings,
            domain_profile="trading",
            force_anchor_for_capable=True,
        )

        async def _primary_adjudicate() -> dict | None:
            return await client.classify_json(
                prompt=user_prompt,
                system_prompt=padded_system_prompt,
                schema=ADJUDICATION_VERIFY_SCHEMA,
                decision_questions=adjudication_decision_q,
                temperature=0.0,
                task_role="adjudication_verifier",
                subsystem="stage2",
                symbol=symbol,
                task_name=f"verify_adjudication_{symbol}",
            )

        result, ensemble_verdict = await invoke_validator_with_optional_ensemble(
            primary_client=client,
            primary_call=_primary_adjudicate,
            settings=settings,
            task_role="adjudication_verifier",
            prompt=user_prompt,
            system_prompt=padded_system_prompt,
            schema=ADJUDICATION_VERIFY_SCHEMA,
            decision_questions=adjudication_decision_q,
            prob_key="adjudication_rule_correctly_applied",
            temperature=0.0,
            positive_is_hazard=False,
        )
        if not result or not isinstance(result, dict):
            det = _deterministic_adjudication_audit(
                specialist_biases,
                final_decision,
                specialist_trust_weights=specialist_trust_weights,
                confluence_score=confluence_score,
                effective_threshold=effective_threshold,
            )
            if det["has_contradiction"]:
                return {
                    "verdict": "CONTRADICTS_OWN_FRAMEWORK",
                    "adjudication_rule_correctly_applied": False,
                    "is_conditional_wait": False,
                    "expected_outcome_per_rules": det["expected_outcome"],
                    "mismatch_explanation": f"{det['reason']} (Verifier fallback after empty response)",
                    "deterministic_fallback": True,
                }
            return {
                "verdict": "UNVERIFIED",
                "adjudication_rule_correctly_applied": None,
                "expected_outcome_per_rules": final_decision,
                "mismatch_explanation": "Empty response from verifier model",
                "deterministic_fallback": True,
            }

        mismatch_expl = str(result.get("mismatch_explanation", "") or "")
        # Handle Decision Model categorical fallback if string was empty or YES/NO
        if mismatch_expl in ("", "YES", "NO", "None"):
            mismatch_cat = result.get("mismatch_category")
            if mismatch_cat and mismatch_cat != "none":
                mismatch_expl = f"Framework mismatch category: {mismatch_cat}"
            elif result.get("verdict") == "CONTRADICTS_OWN_FRAMEWORK":
                mismatch_expl = (
                    f"Contradicts framework: expected {result.get('expected_outcome_per_rules')} vs {final_decision}"
                )
            else:
                mismatch_expl = ""

        adj_applied = eval_noul_flag(
            result,
            "adjudication_rule_correctly_applied",
            threshold=0.5,
            default=True,
            indeterminate_default=False,
        )
        cond_wait = eval_noul_flag(
            result,
            "is_conditional_wait",
            threshold=0.5,
            default=False,
            indeterminate_default=False,
        )
        raw_verdict = str(result.get("verdict", "CONFIRM") or "CONFIRM")
        if raw_verdict.lower() == "indeterminate" or (
            raw_verdict == "CONFIRM"
            and (
                has_indeterminate_field(result, ("adjudication_rule_correctly_applied", "expected_outcome_per_rules"))
                or (ensemble_verdict is not None and ensemble_verdict.escalate_to_system2)
            )
        ):
            raw_verdict = "FLAG_FOR_REVIEW"

        expected_outcome = str(result.get("expected_outcome_per_rules", final_decision) or final_decision)
        if expected_outcome.lower() == "indeterminate":
            expected_outcome = "ambiguous"

        out: dict[str, Any] = {
            "verdict": raw_verdict,
            "adjudication_rule_correctly_applied": adj_applied,
            "is_conditional_wait": cond_wait,
            "expected_outcome_per_rules": expected_outcome,
            "mismatch_explanation": mismatch_expl,
        }
        if "_ensemble" in result:
            out["ensemble"] = result["_ensemble"]
        return out
    except Exception as e:
        logger.warning(f"[AdjudicationVerifier] failed (non-fatal, checking deterministic fallback): {e}")
        det = _deterministic_adjudication_audit(
            specialist_biases,
            final_decision,
            specialist_trust_weights=specialist_trust_weights,
            confluence_score=confluence_score,
            effective_threshold=effective_threshold,
        )
        if det["has_contradiction"]:
            return {
                "verdict": "CONTRADICTS_OWN_FRAMEWORK",
                "adjudication_rule_correctly_applied": False,
                "is_conditional_wait": False,
                "expected_outcome_per_rules": det["expected_outcome"],
                "mismatch_explanation": f"{det['reason']} (Verifier exception: {e})",
                "deterministic_fallback": True,
            }
        return {
            "verdict": "UNVERIFIED",
            "adjudication_rule_correctly_applied": None,
            "expected_outcome_per_rules": final_decision,
            "mismatch_explanation": str(e),
            "deterministic_fallback": True,
        }
