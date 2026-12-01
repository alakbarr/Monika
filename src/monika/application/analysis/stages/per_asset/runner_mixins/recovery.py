# ==============================================================================
# File: analysis/stages/per_asset/runner_mixins/recovery.py
# Description: Multi-tier fallback recovery mixin for PerAssetRunner
# ==============================================================================

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Optional

from monika.application.analysis.stages.per_asset.runner_mixins.base import (
    _RunnerComponentBase,
    _get_clock,
)
from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE
from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.PerAssetStage")


class RecoveryComponent(_RunnerComponentBase):
    """Mixin providing multi-tier recovery when LLM fails to invoke submit_asset_analysis."""

    async def _recover_missing_analysis(
        self,
        session: Any,
        symbol: str,
        user_message: str,
        result: dict,
        active_client: Any,
        system_prompt: Any,
        dynamic_tools: list,
        start_time: datetime,
        prefetch_satisfied_tools: Optional[set] = None,
    ) -> Optional[Any]:
        """Multi-tier recovery jika LLM selesai tanpa memanggil submit_asset_analysis."""
        final_text = result.get("final_text", "")
        analysis = None

        # --- TIER 1: Targeted Recovery Nudge Turn ---
        try:
            recovery_nudge = (
                f"CRITICAL SYSTEM RECOVERY INSTRUCTION: You finished your turns without calling the required 'submit_asset_analysis' tool. "
                f"You MUST call 'submit_asset_analysis' NOW with 'symbol': '{symbol}', 'decision' (buy/sell/wait/avoid), "
                f"'confidence' (0.0 to 1.0), and 'rationale' based on your previous findings. "
                f"If decision is 'buy' or 'sell', you MUST also include: 'stop_loss', 'take_profit', 'invalidation' (detailed string), "
                f"'invalidation_price', 'invalidation_direction', 'entry_condition', 'reevaluation_trigger', 'confluence_score' (int 0-{DEFAULT_MAX_CONFLUENCE_SCORE}), "
                f"and 'priced_in_score' (int 1-10). Do not respond with plain text."
            )
            messages = [
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": final_text or "Analysis completed."},
                {"role": "user", "content": recovery_nudge},
            ]
            if hasattr(active_client, "run_agent_from_messages"):
                from monika.core.config.settings import get_analysis_config

                raw_settings = getattr(self, "settings", {}) or {}
                analysis_cfg = get_analysis_config(raw_settings)
                rec_turns = int(
                    analysis_cfg.get(
                        "stage2_recovery_max_tool_turns",
                        raw_settings.get("stage2_recovery_max_tool_turns", 8),
                    )
                )
                rec_role = getattr(active_client, "task_role", None) or "stage2_per_asset_primary"
                rec_result = await active_client.run_agent_from_messages(
                    session=session,
                    system_prompt=system_prompt,
                    messages=messages,
                    tools=dynamic_tools,
                    max_tool_turns=rec_turns,
                    stage_name=f"per_asset_{symbol}",
                    prefetch_satisfied_tools=prefetch_satisfied_tools,
                    task_role=rec_role,
                    domain_profile="trading",
                )
                if rec_result.get("success"):
                    data_port = get_analysis_data_port(session)
                    analysis = (
                        await data_port.get_latest_asset_analysis_entity(
                            symbol=symbol, since=start_time - timedelta(seconds=15)
                        )
                        if data_port is not None
                        else None
                    )
        except Exception as rec_err:
            logger.warning(f"[{symbol}] Tier 1 recovery nudge failed: {rec_err}")

        # --- TIER 2: Heuristic Text Extraction Fallback ---
        if not analysis and final_text:
            try:
                text_lower = final_text.lower()
                extracted_decision = None

                # Use strict pattern matching to avoid false positives on words like "wait for pullback"
                m_dec = re.search(
                    r'\b(?:decision|action)\s*[:=]\s*["\']?\*?\*?(buy|sell|avoid|wait)\*?\*?["\']?', text_lower
                )
                if m_dec:
                    extracted_decision = m_dec.group(1)
                elif (
                    '"decision": "buy"' in text_lower
                    or "'decision': 'buy'" in text_lower
                    or "**decision**: buy" in text_lower
                ):
                    extracted_decision = "buy"
                elif (
                    '"decision": "sell"' in text_lower
                    or "'decision': 'sell'" in text_lower
                    or "**decision**: sell" in text_lower
                ):
                    extracted_decision = "sell"
                elif (
                    '"decision": "avoid"' in text_lower
                    or "'decision': 'avoid'" in text_lower
                    or "**decision**: avoid" in text_lower
                ):
                    extracted_decision = "avoid"
                elif (
                    '"decision": "wait"' in text_lower
                    or "'decision': 'wait'" in text_lower
                    or "**decision**: wait" in text_lower
                ):
                    extracted_decision = "wait"

                if extracted_decision:
                    logger.info(
                        f"[{symbol}] Tier 2 heuristic extracted decision '{extracted_decision}' from final text."
                    )
                    fallback_payload = {
                        "symbol": symbol,
                        "decision": extracted_decision,
                        "confidence": 0.5,
                        "rationale": final_text[:1000]
                        if final_text
                        else f"Extracted from model final text ({extracted_decision})",
                        "invalidation": f"Extracted via heuristic text recovery for {symbol} - structural invalidation",
                    }
                    if extracted_decision in ("buy", "sell"):
                        extracted_decision = "wait"
                        fallback_payload["decision"] = "wait"
                        fallback_payload["confidence"] = 0.0
                        fallback_payload["rationale"] = (
                            f"[HEURISTIC DOWNGRADE]: Text indicated directional trade ({fallback_payload['decision']}) "
                            f"without verified tool submission. Downgraded to WAIT under fail-closed safety policy.\n\n"
                            + (final_text[:800] or "")
                        )

                    from monika.application.analysis.tools.tool_executor import ToolExecutor

                    executor = ToolExecutor(
                        session, settings=self.settings, model_name=active_client.model, symbol=symbol
                    )
                    submit_res = await executor._tool_submit_asset_analysis(fallback_payload)
                    if submit_res.get("status") in ("recorded", "success") or "id" in submit_res:
                        data_port = get_analysis_data_port(session)
                        analysis = (
                            await data_port.get_latest_asset_analysis_entity(
                                symbol=symbol, since=start_time - timedelta(seconds=15)
                            )
                            if data_port is not None
                            else None
                        )
            except Exception as ext_err:
                logger.warning(f"[{symbol}] Tier 2 text extraction fallback failed: {ext_err}")

        # --- TIER 3: Deterministic Fallback WAIT Record ---
        if not analysis:
            try:
                logger.warning(f"[{symbol}] Tier 3 inserting deterministic WAIT AssetAnalysis record.")
                data_port = get_analysis_data_port(session)
                if data_port is not None:
                    analysis = await data_port.create_asset_analysis_entity(
                        {
                            "symbol": symbol,
                            "decision": "wait",
                            "confidence": 0.0,
                            "rationale": f"Fallback record: LLM completed without invoking submit_asset_analysis. Raw text snippet: {final_text[:400]}",
                            "invalidation": "N/A",
                            "execution_status": "completed",
                            "generated_at": _get_clock().now(),
                        }
                    )
            except Exception as tier3_err:
                logger.error(f"[{symbol}] Tier 3 record insertion failed: {tier3_err}")

        return analysis


RecoveryMixin = RecoveryComponent
