import asyncio
import json
import logging
from typing import Any

_ADVERSARIAL_BG_TASKS: set[asyncio.Task[Any]] = set()

from monika.application.analysis.validators._decision_validator_helpers import (
    eval_noul_flag,
    invoke_validator_with_optional_ensemble,
    prepare_decision_questions_for_client,
)
from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.core.primitives import clock
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.notifier import get_notifier
from monika.domain.ports.runtime_ports import (
    get_llm_client_for_task as get_client_for_task,
    invoke_validated_json_with_repair,
)

logger = logging.getLogger("TradingAgent.AdversarialCheck")

ADVERSARIAL_BASE_SYSTEM_PROMPT = (
    "You are a skeptical risk-desk reviewer performing a final pre-trade challenge.\n"
    "Your mandate is objective risk discovery and finding fatal flaws or severe unhedged vulnerabilities in trade hypotheses.\n"
    "MANDATORY EVALUATION RULES:\n"
    "1. Prioritize addressing deterministic red flags before evaluating general market mechanics.\n"
    "2. hard_block=true ONLY for objective disqualifications (mathematical errors, direct self-contradiction, "
    "missing/unclear invalidation conditions, or priced_in_score >= 9 without override justification).\n"
    "3. recommend_block=true for significant, non-fatal risk factors.\n"
    "4. Formulate strongest_counter_argument, hard_block, and recommend_block FIRST before deciding overall_quality and final approve."
)

ADVERSARIAL_SYSTEM_PROMPT = CacheBreakpointManager.pad_system_prompt_to_threshold(
    ADVERSARIAL_BASE_SYSTEM_PROMPT,
    task_role="adversarial_check",
    force=True,
)

ADVERSARIAL_SCHEMA = {
    "type": "object",
    "properties": {
        "strongest_counter_argument": {"type": "string"},
        "hard_block": {
            "type": "boolean",
            "description": "true only for objective, verifiable flaws (e.g. rationale contradicts its own stated data, R:R math doesn't match stated levels, ignores an explicitly stated invalidation condition)",
        },
        "hard_block_reason": {"type": "string"},
        "recommend_block": {
            "type": "boolean",
            "description": "true if quality is low/risk is high but not objectively disqualifying",
        },
        "block_reason": {"type": "string"},
        "overall_quality": {"type": "string", "enum": ["high", "medium", "low"]},
        "quality": {"type": "string", "enum": ["high", "medium", "low"]},
        "approve": {"type": "boolean"},
    },
    "required": ["strongest_counter_argument", "hard_block", "recommend_block", "overall_quality", "approve"],
}


def _normalize_adversarial_result(result: dict, default_result: dict) -> dict:
    """Normalize Decision Model categories, quality aliases, and block reasons on parsed adversarial verdict."""
    normalized = dict(result)
    normalized["hard_block"] = eval_noul_flag(
        normalized,
        "hard_block",
        threshold=0.5,
        default=bool(default_result.get("hard_block", False)),
        indeterminate_default=False,
    )
    normalized["recommend_block"] = eval_noul_flag(
        normalized,
        "recommend_block",
        threshold=0.5,
        default=bool(default_result.get("recommend_block", False)),
        indeterminate_default=True,
    )
    normalized["approve"] = eval_noul_flag(
        normalized,
        "approve",
        threshold=0.5,
        default=bool(default_result.get("approve", True)),
        indeterminate_default=False,
    )
    ens_meta = normalized.get("_ensemble")
    if isinstance(ens_meta, dict) and ens_meta.get("escalate_to_system2"):
        normalized["recommend_block"] = True
        normalized["approve"] = False

    primary_risk = normalized.get("primary_risk_category")
    if primary_risk and primary_risk != "none":
        if not normalized.get("strongest_counter_argument") or normalized.get("strongest_counter_argument") in (
            "YES",
            "NO",
        ):
            normalized["strongest_counter_argument"] = f"Adversarial risk flagged: {primary_risk}"
        if normalized.get("hard_block") and (
            not normalized.get("hard_block_reason") or normalized.get("hard_block_reason") in ("YES", "NO")
        ):
            normalized["hard_block_reason"] = f"Fatal flaw: {primary_risk}"
        if normalized.get("recommend_block") and (
            not normalized.get("block_reason") or normalized.get("block_reason") in ("YES", "NO")
        ):
            normalized["block_reason"] = f"Recommended block: {primary_risk}"

    if "quality" in normalized and "overall_quality" not in normalized:
        normalized["overall_quality"] = normalized["quality"]
    elif "overall_quality" in normalized and "quality" not in normalized:
        normalized["quality"] = normalized["overall_quality"]

    if normalized.get("hard_block"):
        if not normalized.get("hard_block_reason"):
            normalized["hard_block_reason"] = normalized.get("block_reason") or "Fatal flaw detected"
        if not normalized.get("block_reason"):
            normalized["block_reason"] = normalized["hard_block_reason"]
    elif normalized.get("recommend_block"):
        if not normalized.get("block_reason"):
            normalized["block_reason"] = normalized.get("hard_block_reason") or "Recommended block"
        if not normalized.get("hard_block_reason"):
            normalized["hard_block_reason"] = normalized["block_reason"]

    return {**default_result, **normalized}


async def _invoke_adversarial_llm(
    client: Any,
    prompt: str,
    padded_sys: str,
    adv_decision_q: Any,
    settings: dict | None = None,
) -> dict:
    """Invoke adversarial reviewer LLM via unified repair harness and raise fail-closed on empty/unparseable output."""
    prefer_gc = callable(getattr(client, "generate_content", None))

    async def _primary_adv() -> dict | None:
        parsed = await invoke_validated_json_with_repair(
            client=client,
            prompt=prompt,
            system_prompt=padded_sys,
            schema=ADVERSARIAL_SCHEMA,
            task_role="adversarial_check",
            temperature=0.0,
            prefer_generate_content=prefer_gc,
            validate_schema_required=False,
            extra_kwargs={"decision_questions": adv_decision_q},
        )
        if not isinstance(parsed, dict) or not parsed or ("error" in parsed and "approve" not in parsed):
            raise RuntimeError(str(parsed.get("error") or "Unparseable response received from adversarial check LLM"))
        return parsed

    if getattr(client, "supports_native_decisions", False) is not True:
        res = await _primary_adv()
        assert res is not None
        return res

    res, verdict = await invoke_validator_with_optional_ensemble(
        primary_client=client,
        primary_call=_primary_adv,
        settings=settings,
        task_role="adversarial_check",
        prompt=prompt,
        system_prompt=padded_sys,
        schema=ADVERSARIAL_SCHEMA,
        decision_questions=adv_decision_q,
        prob_key="approve",
        temperature=0.0,
        positive_is_hazard=False,
    )
    if not isinstance(res, dict) or not res:
        raise RuntimeError("Unparseable response received from adversarial check Decision Ensemble")
    if verdict is not None and verdict.escalate_to_system2:
        out_res = dict(res)
        out_res["recommend_block"] = True
        out_res["approve"] = False
        out_res["block_reason"] = str(
            out_res.get("block_reason") or "Decision Ensemble JSD disagreement escalated to defensive block."
        )
        return out_res
    return res


async def run_adversarial_check(session: Any, analysis: Any, settings: dict) -> dict:
    default_result = {
        "strongest_counter_argument": "",
        "hard_block": False,
        "hard_block_reason": "",
        "recommend_block": False,
        "block_reason": "",
        "overall_quality": "medium",
        "quality": "medium",
        "approve": True,
    }
    prompt = ""
    try:
        client = get_client_for_task("adversarial_check", settings)
        deterministic_flags = []

        # Existing checks
        from monika.core.risk.ev_rr_policy import resolve_effective_min_rr_float
        from monika.core.risk.quant_scorecard import resolve_effective_strategy_slot

        eff_slot = resolve_effective_strategy_slot(
            getattr(analysis, "source_strategy_id", None),
            getattr(analysis, "decision_source", None),
        ) or getattr(analysis, "source_strategy_id", None)
        min_rr = resolve_effective_min_rr_float(settings, source_strategy_id=eff_slot)
        effective_entry = getattr(analysis, "entry_price", None)
        if effective_entry is None and getattr(analysis, "entry_zone", None):
            try:
                ez = json.loads(analysis.entry_zone) if isinstance(analysis.entry_zone, str) else analysis.entry_zone
                if isinstance(ez, dict) and "price" in ez:
                    effective_entry = float(ez["price"])
            except Exception as exc:
                logger.debug("AdversarialCheck entry_zone parse skipped: %s", exc)
        if effective_entry is None:
            effective_entry = analysis.price_at_analysis

        if analysis.stop_loss and analysis.take_profit and effective_entry:
            sl_dist = abs(effective_entry - analysis.stop_loss)
            tp_dist = abs(effective_entry - analysis.take_profit)
            if sl_dist > 0 and (tp_dist / sl_dist) < min_rr:
                deterministic_flags.append(
                    f"R:R only {tp_dist / sl_dist:.2f} based on entry zone (min {min_rr:.1f} expected)"
                )
        if analysis.confluence_score is not None and analysis.confluence_score < 6:
            deterministic_flags.append(f"confluence_score={analysis.confluence_score} is unusually low")

        # NEW checks — reuse data yang SUDAH terstruktur di DB, bukan re-derive dari teks
        if analysis.priced_in_score is not None and analysis.priced_in_score >= 9:
            deterministic_flags.append(
                f"priced_in_score={analysis.priced_in_score}/10 — event heavily priced in, sell-the-news risk extreme"
            )
        if not analysis.invalidation_price or not analysis.invalidation_direction:
            deterministic_flags.append(
                "invalidation_price/invalidation_direction NOT SET — thesis tidak bisa dimonitor otomatis"
            )

        # Consecutive loss check (reuse existing pattern dari risk_gate)
        try:
            port = get_analysis_data_port(session)
            all_closed = (
                await port.get_paper_trades(symbol=analysis.symbol, status="closed", limit=10)
                if port is not None
                else []
            )
            recent = [r for r in all_closed if r.get("exit_reason") in ("sl_hit", "tp_hit")][:3]
            if len(recent) == 3 and all(r.get("exit_reason") == "sl_hit" for r in recent):
                deterministic_flags.append(f"{analysis.symbol}: 3 consecutive SL hits historically — re-entry risk")
        except Exception as exc:
            logger.debug("AdversarialCheck recent SL streak check skipped for %s: %s", analysis.symbol, exc)

        # --- NEW: Fix truncation logic to preserve STRESS TEST block ---
        full_rationale = analysis.rationale or ""
        import re

        stress_match = re.search(r"\[STRESS TEST:.*?\]", full_rationale, re.DOTALL)
        stress_block = stress_match.group(0) if stress_match else ""
        remaining_budget = 4000 - len(stress_block)
        body = full_rationale[:remaining_budget]
        rationale_for_prompt = body + ("\n" + stress_block if stress_block and stress_block not in body else "")
        # --- END NEW ---

        # Inject fact sheet for ground truth verification
        fact_sheet_str = ""
        try:
            from monika.application.analysis.debate.fact_sheet import build_fact_sheet

            fact_sheet = await build_fact_sheet(
                session, analysis.id if hasattr(analysis, "id") and analysis.id else analysis
            )
            fact_sheet_str = json.dumps(fact_sheet, indent=2, default=str)
        except Exception as fs_err:
            logger.debug(f"[AdversarialCheck] Could not build fact sheet: {fs_err}")

        prompt = f"""QUALITY SEVERITY ANCHORS (mandatory reference for overall_quality):
- high: Zero unresolved deterministic red flags; rationale cites concrete price/structure levels; bull/bear stress tests are specific and verifiable.
- medium: Exactly 1 minor concern exists (e.g. marginal R:R just above minimum threshold, or 1 mild red flag sufficiently justified in rationale).
- low: 2+ deterministic red flags lack adequate justification, OR rationale is generic/non-specific to current market structure, OR contains unaddressed contradictions with priced-in score or macro brief.

EVALUATION CHECKLIST & INSTRUCTIONS:
- Find the STRONGEST argument against this specific trade. Prioritize addressing the deterministic red flags above before seeking other arguments.
- hard_block=true ONLY for objective disqualifications (mathematical errors, direct self-contradiction, missing/unclear invalidation conditions, or priced_in_score >= 9 without override justification).
- recommend_block=true for significant, non-fatal risk factors.
- Formulate strongest_counter_argument, hard_block, and recommend_block FIRST before deciding overall_quality and final approve.

Trade Setup & Invalidation Parameters:
Symbol: {analysis.symbol}
Direction: {analysis.decision.upper()}
Confluence Score: {analysis.confluence_score}/{DEFAULT_MAX_CONFLUENCE_SCORE}
Priced-In Score: {analysis.priced_in_score}/10
Invalidation (structured): {analysis.invalidation_price} / {analysis.invalidation_direction}
Invalidation (text): {analysis.invalidation}
Entry context: {analysis.entry_zone}
SL: {analysis.stop_loss}  TP: {analysis.take_profit}

Deterministic red flags already detected by the system:
{chr(10).join(deterministic_flags) if deterministic_flags else "none"}

Full Rationale (verbatim, do not paraphrase):
{rationale_for_prompt}

RAW FACT SHEET (ground truth from database — use to verify rationale claims):
{fact_sheet_str if fact_sheet_str else "unavailable"}
"""
        import hashlib

        fact_sheet_hash = hashlib.md5((fact_sheet_str or "").encode()).hexdigest()
        cache_key = (
            "adv_cache_"
            + hashlib.md5(
                (
                    f"{analysis.symbol}_{analysis.decision}_{analysis.confluence_score}_"
                    f"{analysis.priced_in_score}_{analysis.invalidation_price}_"
                    f"{analysis.invalidation_direction}_{analysis.entry_zone}_"
                    f"{analysis.stop_loss}_{analysis.take_profit}_{analysis.rationale}_{fact_sheet_hash}"
                ).encode()
            ).hexdigest()
        )

        port = get_analysis_data_port(session)
        cached_val = await port.get_system_config(cache_key) if port is not None else None

        if cached_val:
            logger.info(f"[AdversarialCheck] {analysis.symbol}: Using cached result")
            return {**default_result, **json.loads(cached_val)}

        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
        from monika.core.primitives.decision_primitives import build_adversarial_check_questions

        adv_decision_q = prepare_decision_questions_for_client(
            client,
            build_adversarial_check_questions(analysis.symbol),
        )

        padded_sys = PromptCompiler.compile_role_system_prompt(
            ADVERSARIAL_BASE_SYSTEM_PROMPT,
            task_role="adversarial_check",
            client=client,
            settings=settings,
            domain_profile="trading",
            force_anchor_for_capable=True,
        )

        result = await _invoke_adversarial_llm(
            client,
            prompt=prompt,
            padded_sys=padded_sys,
            adv_decision_q=adv_decision_q,
            settings=settings,
        )
        merged = _normalize_adversarial_result(result, default_result)

        # Save to cache & persist for later calibration
        if port is not None:
            await port.set_system_config(cache_key, json.dumps(merged))
            key = f"adversarial_outcome_{analysis.id}"
            await port.set_system_config(
                key,
                json.dumps(
                    {
                        "analysis_id": analysis.id,
                        "symbol": analysis.symbol,
                        "hard_block": merged.get("hard_block", False),
                        "recommend_block": merged.get("recommend_block", False),
                        "quality": merged.get("overall_quality", "medium"),
                        "checked_at": clock.now().isoformat(),
                    }
                ),
            )
        await session.flush()
        return merged
    except Exception as e:
        logger.error(f"[AdversarialCheck] {analysis.symbol}: check failed (attempt 1), retrying: {e}")
        # Retry once before failing closed
        try:
            await asyncio.sleep(3)
            retry_prompt = (
                prompt
                or f"Symbol: {analysis.symbol}\nDirection: {analysis.decision}\nRationale: {analysis.rationale or ''}"
            )
            client = get_client_for_task("adversarial_check", settings)
            from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
            from monika.core.primitives.decision_primitives import build_adversarial_check_questions

            retry_decision_q = prepare_decision_questions_for_client(
                client,
                build_adversarial_check_questions(analysis.symbol),
            )
            padded_sys = PromptCompiler.compile_role_system_prompt(
                ADVERSARIAL_BASE_SYSTEM_PROMPT,
                task_role="adversarial_check",
                client=client,
                settings=settings,
                domain_profile="trading",
                force_anchor_for_capable=True,
            )

            result = await _invoke_adversarial_llm(
                client,
                prompt=retry_prompt,
                padded_sys=padded_sys,
                adv_decision_q=retry_decision_q,
                settings=settings,
            )
            return _normalize_adversarial_result(result, default_result)
        except Exception as retry_err:
            logger.error(f"[AdversarialCheck] {analysis.symbol}: retry also failed: {retry_err}")

        # Alert admin that adversarial check had an error (fail-open)
        try:
            notifier = get_notifier()
            if notifier is not None:
                task = asyncio.create_task(
                    notifier.send_warning(
                        f"[PERINGATAN] <b>Adversarial Check Unavailable (Fail-Open)</b>\n\n"
                        f"Symbol: {analysis.symbol}\n"
                        f"Decision: {analysis.decision}\n"
                        f"Error: {e}\n\n"
                        f"Trade status: {'REJECTED (Fail-Closed)' if bool(settings.get('adversarial_check', {}).get('fail_closed', False)) else 'ALLOWED (Damped 0.75x)'}."
                    )
                )
                _ADVERSARIAL_BG_TASKS.add(task)
                task.add_done_callback(_ADVERSARIAL_BG_TASKS.discard)
        except Exception as exc:
            logger.debug("AdversarialCheck async persistence task schedule skipped: %s", exc)

        fail_closed = bool(settings.get("adversarial_check", {}).get("fail_closed", True))
        if fail_closed:
            return {
                "strongest_counter_argument": f"Adversarial check unavailable (failing closed per AGENTS.md §1): {e}",
                "hard_block": True,
                "hard_block_reason": f"Adversarial verification failed: {e}",
                "recommend_block": True,
                "block_reason": f"System error in adversarial verification: {e}",
                "overall_quality": "low",
                "approve": False,
                "safety_damping_required": True,
                "risk_damping_multiplier": 0.0,
            }

        return {
            "strongest_counter_argument": f"Adversarial check unavailable: {e}",
            "hard_block": False,
            "hard_block_reason": "",
            "recommend_block": False,
            "block_reason": "",
            "overall_quality": "medium",
            "approve": True,
            "safety_damping_required": True,
            "risk_damping_multiplier": 0.75,
        }
