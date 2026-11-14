import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.infrastructure.database.models import AssetAnalysis, SystemConfig
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.providers.llm_factory import get_client_for_task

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


def _safe_parse(val: Any) -> dict:
    if isinstance(val, dict):
        return val
    text = ""
    if hasattr(val, "text") and isinstance(val.text, str):
        text = val.text
    elif hasattr(val, "content") and isinstance(val.content, str):
        text = val.content
    elif isinstance(val, str):
        text = val
    if not text.strip():
        return {}
    from monika.infrastructure.providers.base_provider import extract_and_parse_json

    parsed = extract_and_parse_json(text)
    return parsed if isinstance(parsed, dict) else {}


async def run_adversarial_check(session: AsyncSession, analysis: AssetAnalysis, settings: dict) -> dict:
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
        min_rr = float(settings.get("trading", {}).get("risk", {}).get("min_rr_ratio", 1.5))
        effective_entry = getattr(analysis, "entry_price", None)
        if effective_entry is None and getattr(analysis, "entry_zone", None):
            try:
                ez = json.loads(analysis.entry_zone) if isinstance(analysis.entry_zone, str) else analysis.entry_zone
                if isinstance(ez, dict) and "price" in ez:
                    effective_entry = float(ez["price"])
            except Exception:
                pass
        if effective_entry is None:
            effective_entry = analysis.price_at_analysis

        if analysis.stop_loss and analysis.take_profit and effective_entry:
            sl_dist = abs(effective_entry - analysis.stop_loss)
            tp_dist = abs(effective_entry - analysis.take_profit)
            if sl_dist > 0 and (tp_dist / sl_dist) < (min_rr - 0.05):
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
            from monika.infrastructure.database.models import PaperTradeRecord

            recent = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.symbol == analysis.symbol)
                        .where(PaperTradeRecord.status == "closed")
                        .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                        .order_by(PaperTradeRecord.closed_at.desc())
                        .limit(3)
                    )
                )
                .scalars()
                .all()
            )
            if len(recent) == 3 and all(r.exit_reason == "sl_hit" for r in recent):
                deterministic_flags.append(f"{analysis.symbol}: 3 consecutive SL hits historically — re-entry risk")
        except Exception:
            pass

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
Confluence Score: {analysis.confluence_score}/14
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

        cache_key = f"adv_cache_{hashlib.md5(f'{analysis.symbol}_{analysis.decision}_{analysis.confluence_score}_{analysis.stop_loss}_{analysis.take_profit}_{analysis.rationale}'.encode()).hexdigest()}"

        cached_result = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == cache_key))
        ).scalar_one_or_none()

        if cached_result and cached_result.value:
            logger.info(f"[AdversarialCheck] {analysis.symbol}: Using cached result")
            return {**default_result, **json.loads(cached_result.value)}

        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
        from monika.core.primitives.jev_primitives import build_adversarial_check_questions

        adv_jev_q = build_adversarial_check_questions(analysis.symbol)

        padded_sys = PromptCompiler.compile_role_system_prompt(
            ADVERSARIAL_BASE_SYSTEM_PROMPT,
            task_role="adversarial_check",
            client=client,
            settings=settings,
            domain_profile="trading",
            force_anchor_for_capable=True,
        )

        if hasattr(client, "generate_content"):
            result_str = await client.generate_content(
                system_prompt=padded_sys,
                user_message=prompt,
                response_schema=ADVERSARIAL_SCHEMA,
                jev_questions=adv_jev_q,
                temperature=0.0,
                task_role="adversarial_check",
            )
        else:
            result_str = await client.classify_json(
                prompt=prompt,
                system_prompt=padded_sys,
                schema=ADVERSARIAL_SCHEMA,
                temperature=0.0,
                task_role="adversarial_check",
                jev_questions=adv_jev_q,
            )
        if not result_str:
            raise RuntimeError("Empty response received from adversarial check LLM")
        if isinstance(result_str, str) and not result_str.strip():
            raise RuntimeError("Empty response received from adversarial check LLM")

        if isinstance(result_str, dict):
            result = result_str
        else:
            result = _safe_parse(result_str)
        if not result:
            repair_prompt = (
                f"{prompt}\n\n[SELF-CORRECTION REQUIRED]: Your previous response could not be parsed as valid JSON. "
                f"Respond ONLY with a valid JSON object matching the ADVERSARIAL_SCHEMA (no markdown fences or commentary)."
            )
            if hasattr(client, "generate_content"):
                retry_str = await client.generate_content(
                    system_prompt=padded_sys,
                    user_message=repair_prompt,
                    response_schema=ADVERSARIAL_SCHEMA,
                    jev_questions=adv_jev_q,
                    temperature=0.0,
                    task_role="adversarial_check",
                )
            else:
                retry_str = await client.classify_json(
                    prompt=repair_prompt,
                    system_prompt=padded_sys,
                    schema=ADVERSARIAL_SCHEMA,
                    jev_questions=adv_jev_q,
                    temperature=0.0,
                    task_role="adversarial_check",
                )
            result = retry_str if isinstance(retry_str, dict) else _safe_parse(retry_str)
        if not result:
            raise RuntimeError("Unparseable response received from adversarial check LLM")
        # Synthesize meaningful explanations from Jev category if free-text is empty or YES/NO
        primary_risk = result.get("primary_risk_category")
        if primary_risk and primary_risk != "none":
            if not result.get("strongest_counter_argument") or result.get("strongest_counter_argument") in (
                "YES",
                "NO",
            ):
                result["strongest_counter_argument"] = f"Adversarial risk flagged: {primary_risk}"
            if result.get("hard_block") and (
                not result.get("hard_block_reason") or result.get("hard_block_reason") in ("YES", "NO")
            ):
                result["hard_block_reason"] = f"Fatal flaw: {primary_risk}"
            if result.get("recommend_block") and (
                not result.get("block_reason") or result.get("block_reason") in ("YES", "NO")
            ):
                result["block_reason"] = f"Recommended block: {primary_risk}"

        # Synchronize quality, overall_quality, block_reason, hard_block_reason
        if "quality" in result and "overall_quality" not in result:
            result["overall_quality"] = result["quality"]
        elif "overall_quality" in result and "quality" not in result:
            result["quality"] = result["overall_quality"]

        if result.get("hard_block"):
            if not result.get("hard_block_reason"):
                result["hard_block_reason"] = result.get("block_reason") or "Fatal flaw detected"
            if not result.get("block_reason"):
                result["block_reason"] = result["hard_block_reason"]
        elif result.get("recommend_block"):
            if not result.get("block_reason"):
                result["block_reason"] = result.get("hard_block_reason") or "Recommended block"
            if not result.get("hard_block_reason"):
                result["hard_block_reason"] = result["block_reason"]

        merged = {**default_result, **result}

        # Save to cache
        await SystemConfig.upsert(session, key=cache_key, value=json.dumps(merged))

        # persist for later calibration
        key = f"adversarial_outcome_{analysis.id}"
        await SystemConfig.upsert(
            session,
            key=key,
            value=json.dumps(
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
            import asyncio

            await asyncio.sleep(3)
            retry_prompt = (
                prompt
                or f"Symbol: {analysis.symbol}\nDirection: {analysis.decision}\nRationale: {analysis.rationale or ''}"
            )
            client = get_client_for_task("adversarial_check", settings)
            from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
            from monika.core.primitives.jev_primitives import build_adversarial_check_questions

            retry_jev_q = build_adversarial_check_questions(analysis.symbol)
            padded_sys = PromptCompiler.compile_role_system_prompt(
                ADVERSARIAL_BASE_SYSTEM_PROMPT,
                task_role="adversarial_check",
                client=client,
                settings=settings,
                domain_profile="trading",
                force_anchor_for_capable=True,
            )

            if hasattr(client, "generate_content"):
                result_str = await client.generate_content(
                    system_prompt=padded_sys,
                    user_message=retry_prompt,
                    response_schema=ADVERSARIAL_SCHEMA,
                    jev_questions=retry_jev_q,
                    temperature=0.0,
                    task_role="adversarial_check",
                )
            else:
                result_str = await client.classify_json(
                    prompt=retry_prompt,
                    system_prompt=padded_sys,
                    schema=ADVERSARIAL_SCHEMA,
                    temperature=0.0,
                    task_role="adversarial_check",
                    jev_questions=retry_jev_q,
                )
            if result_str:
                result = _safe_parse(result_str)
                primary_risk = result.get("primary_risk_category")
                if primary_risk and primary_risk != "none":
                    if not result.get("strongest_counter_argument") or result.get("strongest_counter_argument") in (
                        "YES",
                        "NO",
                    ):
                        result["strongest_counter_argument"] = f"Adversarial risk flagged: {primary_risk}"
                    if result.get("hard_block") and (
                        not result.get("hard_block_reason") or result.get("hard_block_reason") in ("YES", "NO")
                    ):
                        result["hard_block_reason"] = f"Fatal flaw: {primary_risk}"
                    if result.get("recommend_block") and (
                        not result.get("block_reason") or result.get("block_reason") in ("YES", "NO")
                    ):
                        result["block_reason"] = f"Recommended block: {primary_risk}"

                if "quality" in result and "overall_quality" not in result:
                    result["overall_quality"] = result["quality"]
                elif "overall_quality" in result and "quality" not in result:
                    result["quality"] = result["overall_quality"]

                if result.get("hard_block"):
                    if not result.get("hard_block_reason"):
                        result["hard_block_reason"] = result.get("block_reason") or "Fatal flaw detected"
                    if not result.get("block_reason"):
                        result["block_reason"] = result["hard_block_reason"]
                elif result.get("recommend_block"):
                    if not result.get("block_reason"):
                        result["block_reason"] = result.get("hard_block_reason") or "Recommended block"
                    if not result.get("hard_block_reason"):
                        result["hard_block_reason"] = result["block_reason"]

                return {**default_result, **result}
        except Exception as retry_err:
            logger.error(f"[AdversarialCheck] {analysis.symbol}: retry also failed: {retry_err}")

        # Alert admin that adversarial check had an error (fail-open)
        try:
            import asyncio

            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

            asyncio.create_task(
                AgentNotifier().send_warning(
                    f"[PERINGATAN] <b>Adversarial Check Unavailable (Fail-Open)</b>\n\n"
                    f"Symbol: {analysis.symbol}\n"
                    f"Decision: {analysis.decision}\n"
                    f"Error: {e}\n\n"
                    f"Trade status: {'REJECTED (Fail-Closed)' if bool(settings.get('adversarial_check', {}).get('fail_closed', False)) else 'ALLOWED (Damped 0.75x)'}."
                )
            )
        except Exception:
            pass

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
