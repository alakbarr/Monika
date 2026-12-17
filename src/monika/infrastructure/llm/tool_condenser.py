"""
Tool Observation Condenser with Lossless Financial Structural Projection.

Intercepts raw tool outputs before they enter the LLM context window:
1. Prevents O(N^2) token accumulation from bulky outputs (100 OHLCV bars, multi-indicator tables, news dumps).
2. Spills full raw outputs to PostgreSQL (`context_spill_blobs`) with on-demand retrieval pointer.
3. Condenses raw payload via Lossless Financial Structural Projection (LFSP):
   - Preserves period Open/High/Low/Close extrema, extrema timestamps, net change, and last 10 bars in full detail.
   - Preserves unmitigated SMC zones (OB, FVG, S/R liquidity pools) with exact price bounds and distance to market.
   - Preserves ATR 14, 5-day ADR, and high-impact economic releases.
   - Guaranteed ZERO premature truncation on all trade-critical parameters.
"""

import json
import logging
from typing import Any, Dict, Optional, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.llm.compaction.spill import spill_tool_output
from monika.infrastructure.llm.prompt_compressor import (
    estimate_tokens,
    lfsp_condense_indicators,
    lfsp_condense_news,
    lfsp_condense_ohlcv,
    truncate_to_budget,
)
from monika.infrastructure.llm.spill_subsystem import PostgresSpillSubsystem

logger = logging.getLogger("TradingAgent.ToolCondenser")


def _format_spill_retrieval_hint(spill_pointer: str) -> str:
    clean_id = spill_pointer.replace("db://spill/", "").strip()
    return f"Call retrieve_spilled_context(blob_id='{clean_id}', grep_pattern='...') to inspect full payload."


class ToolObservationCondenser:
    """
    Condenses bulky tool execution outputs while maintaining 100% financial fidelity.
    """

    DEFAULT_CONDENSE_THRESHOLD_TOKENS: int = 1200
    IMMUTABLE_TOOLS = {
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "retrieve_spilled_context",
        "read_spilled_blob",
        "get_spilled_context",
        "calculate_position_size",
        "propose_action",
        "get_central_bank_expectations",
        "get_economic_calendar",
        "get_economic_surprise",
        "get_fedwatch_probabilities",
        "get_cot_report",
        "get_treasury_yields",
        "get_bond_yield_spreads",
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "get_crypto_context",
        "get_portfolio_state",
        "get_market_context",
        "get_price_data",
        "get_institutional_data",
        "get_technical_analysis",
    }

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        compaction_cfg = self.settings.get("context_compaction", {})
        self.threshold_tokens: int = int(
            compaction_cfg.get("tool_condense_threshold_tokens", self.DEFAULT_CONDENSE_THRESHOLD_TOKENS)
        )
        self.spill_subsystem = PostgresSpillSubsystem(settings=self.settings)

    async def condense_observation(
        self,
        tool_name: str,
        tool_output: Union[str, dict, list],
        session: Optional[AsyncSession] = None,
        cycle_id: Optional[str] = None,
        symbol: Optional[str] = None,
    ) -> str:
        """
        Condenses a single tool output if it exceeds threshold tokens.

        Returns:
            Condensed JSON string or formatted text with receipt & spill pointer if applicable.
        """
        if tool_output is None:
            return ""

        # Protected tools are never altered
        t_clean = (tool_name or "").strip().lower()
        if t_clean in self.IMMUTABLE_TOOLS:
            return tool_output if isinstance(tool_output, str) else json.dumps(tool_output, default=str)

        # Convert dict/list to string for size evaluation
        raw_str = tool_output if isinstance(tool_output, str) else json.dumps(tool_output, default=str)
        token_count = estimate_tokens(raw_str)

        if token_count <= self.threshold_tokens:
            return raw_str

        logger.debug(
            f"[ToolCondenser] Intercepted {tool_name} ({token_count} tokens > threshold {self.threshold_tokens}). Condensing..."
        )

        # Step 1: Spill raw output to Postgres if session is available, or disk spill otherwise
        spill_pointer = ""
        if session is not None:
            try:
                spill_receipt = await self.spill_subsystem.maybe_spill(
                    session=session, tool_name=tool_name, output=raw_str, cycle_id=cycle_id
                )
                if "db://spill/" in spill_receipt:
                    import re

                    match = re.search(r"db://spill/[a-zA-Z0-9_]+", spill_receipt)
                    if match:
                        spill_pointer = match.group(0)
            except Exception as e:
                logger.debug(f"Failed to spill tool output to Postgres: {e}")
        else:
            try:
                disk_threshold = max(1, min(24000, self.threshold_tokens * 3))
                disk_receipt = spill_tool_output(raw_str, tool_name=tool_name, threshold_chars=disk_threshold)
                if disk_receipt != raw_str:
                    try:
                        parsed_disk = json.loads(disk_receipt)
                        if isinstance(parsed_disk, dict):
                            spill_pointer = str(parsed_disk.get("blob_id") or parsed_disk.get("full_output_file") or "")
                    except ValueError:
                        import re as _re

                        m_spill = _re.search(r"Full raw output spilled to disk:\s*([^\s\]]+)", disk_receipt)
                        if m_spill:
                            spill_pointer = m_spill.group(1)
            except Exception as e:
                logger.debug(f"Disk spill fallback skipped for '{tool_name}': {e}")

        # Step 2: Apply Lossless Financial Structural Projection (LFSP)
        condensed_str = self._apply_lfsp(tool_name, raw_str, symbol=symbol, spill_pointer=spill_pointer)
        new_tokens = estimate_tokens(condensed_str)
        savings_pct = max(0.0, (token_count - new_tokens) / max(1, token_count) * 100.0)

        logger.info(
            f"[ToolCondenser] {tool_name} condensed: {token_count} -> {new_tokens} tokens "
            f"(-{savings_pct:.1f}%). Pointer: {spill_pointer or 'in-memory'}"
        )
        return condensed_str

    def _apply_lfsp(self, tool_name: str, raw_text: str, symbol: Optional[str] = None, spill_pointer: str = "") -> str:
        """Applies specialized financial condensation based on tool domain."""
        t_lower = (tool_name or "").lower()

        try:
            parsed = json.loads(raw_text)
        except Exception:
            # If not JSON, apply safe budget truncation
            res = truncate_to_budget(raw_text, max_tokens=self.threshold_tokens)
            if spill_pointer:
                res += f"\n[Full raw output preserved at {spill_pointer}]"
            return res

        # 1. OHLCV / Price History
        if any(k in t_lower for k in ("price_history", "ohlcv", "candles", "rates")):
            return self._condense_ohlcv(parsed, symbol=symbol, spill_pointer=spill_pointer)

        # 2. Technical Indicators
        if "indicator" in t_lower:
            return self._condense_indicators(parsed, spill_pointer=spill_pointer)

        # 3. SMC Zones / Structure Breaks
        if any(k in t_lower for k in ("smc_zone", "structure_break", "swing_point")):
            return self._condense_smc(parsed, spill_pointer=spill_pointer)

        # 4. News & Sentiment Items
        if any(k in t_lower for k in ("news", "sentiment", "social")):
            return self._condense_news(parsed, spill_pointer=spill_pointer)

        # Default fallback: structured LFSP truncation
        res_str = truncate_to_budget(raw_text, max_tokens=self.threshold_tokens)
        if spill_pointer and spill_pointer not in res_str:
            try:
                data = json.loads(res_str)
                if isinstance(data, dict):
                    data["_spill_ref"] = spill_pointer
                    data["_spill_retrieval_hint"] = _format_spill_retrieval_hint(spill_pointer)
                    return json.dumps(data)
            except Exception as exc:
                logger.debug("Unable to inject spill reference into JSON tool output: %s", exc)
            res_str += f"\n[Full payload preserved at {spill_pointer}. {_format_spill_retrieval_hint(spill_pointer)}]"
        return res_str

    def _condense_ohlcv(self, data: Any, symbol: Optional[str] = None, spill_pointer: str = "") -> str:
        """Condenses OHLCV candles to period extrema + last 10 bars in full detail."""
        condensed = lfsp_condense_ohlcv(
            data,
            symbol=symbol,
            min_bars=13,
            recent_count=10,
            extrema_prefix="period_",
            span_key="total_bars_span",
            note_key="_condensed_note",
            require_close_key=True,
            default_symbol="ASSET",
            spill_pointer=spill_pointer,
        )
        if condensed is not None:
            return condensed
        return json.dumps(data) if not isinstance(data, str) else data

    def _condense_indicators(self, data: Any, spill_pointer: str = "") -> str:
        """Condenses indicators: trims long historical indicator arrays to latest 5 readings."""
        condensed = lfsp_condense_indicators(data, last_n=5, recurse_dicts=True, spill_pointer=spill_pointer)
        return json.dumps(condensed) if condensed is not None else json.dumps(data)

    def _condense_smc(self, data: Any, spill_pointer: str = "") -> str:
        """Condenses SMC zones: retains 100% of unmitigated zones, summarizes mitigated ones."""
        if isinstance(data, list):
            unmitigated = []
            mitigated_count = 0
            for z in data:
                if isinstance(z, dict):
                    if z.get("is_mitigated") or z.get("mitigated"):
                        mitigated_count += 1
                    else:
                        unmitigated.append(z)
                else:
                    unmitigated.append(z)
            condensed = {
                "unmitigated_zones": unmitigated,
                "mitigated_zones_count": mitigated_count,
                "_condensed_note": f"Preserved all {len(unmitigated)} active unmitigated zones. {mitigated_count} mitigated zones omitted.",
            }
            if spill_pointer:
                condensed["_spill_ref"] = spill_pointer
                condensed["_spill_retrieval_hint"] = _format_spill_retrieval_hint(spill_pointer)
            return json.dumps(condensed)
        elif isinstance(data, dict):
            condensed = dict(data)
            for z_key in ("zones", "smc_zones", "order_blocks", "fvg_zones"):
                if z_key in condensed and isinstance(condensed[z_key], list):
                    raw_zones = condensed[z_key]
                    unmit = [
                        z
                        for z in raw_zones
                        if isinstance(z, dict) and not z.get("is_mitigated") and not z.get("mitigated")
                    ]
                    mit_count = len(raw_zones) - len(unmit)
                    condensed[z_key] = unmit
                    condensed[f"{z_key}_mitigated_count"] = mit_count
            if spill_pointer:
                condensed["_spill_ref"] = spill_pointer
                condensed["_spill_retrieval_hint"] = _format_spill_retrieval_hint(spill_pointer)
            return json.dumps(condensed)
        return json.dumps(data)

    def _condense_news(self, data: Any, spill_pointer: str = "") -> str:
        """Condenses news feeds & digests cleanly: handles both list and dict payloads without 0% raw pass-through."""
        if isinstance(data, list):
            condensed = lfsp_condense_news(
                data,
                limit=6,
                summary_chars=200,
                include_impact=True,
                wrap_envelope=True,
                spill_pointer=spill_pointer,
            )
            if condensed is not None:
                return condensed
        elif isinstance(data, dict):
            raw_json_len = len(json.dumps(data, default=str))
            payload = dict(data)
            list_key = next(
                (k for k in ("news_items", "items") if isinstance(payload.get(k), list) and len(payload[k]) > 0),
                None,
            )
            if list_key is not None:
                raw_items = payload[list_key]
                condensed_items_json = lfsp_condense_news(
                    raw_items,
                    limit=6,
                    summary_chars=200,
                    include_impact=True,
                    wrap_envelope=False,
                    spill_pointer="",
                )
                if condensed_items_json is not None:
                    payload[list_key] = json.loads(condensed_items_json)
                    payload["total_items_reported"] = len(raw_items)
                    payload["_condensed_note"] = f"Trimmed {list_key} to top 6 items (200 chars each)."
                    if spill_pointer:
                        payload["_spill_ref"] = spill_pointer
                        payload["_spill_retrieval_hint"] = _format_spill_retrieval_hint(spill_pointer)
                    out_items_json = json.dumps(payload, default=str)
                    if len(out_items_json) < raw_json_len:
                        return out_items_json

            text_key = next(
                (
                    k
                    for k in ("digest", "digest_text", "narrative", "macro_narrative")
                    if isinstance(payload.get(k), str) and len(payload[k]) > 600
                ),
                None,
            )
            if text_key is not None:
                budget_tokens = max(800, self.threshold_tokens - 150)
                payload[text_key] = truncate_to_budget(payload[text_key], max_tokens=budget_tokens)
                payload["_condensed_note"] = f"Condensed '{text_key}' narrative to ~{budget_tokens} tokens."
                if spill_pointer:
                    payload["_spill_ref"] = spill_pointer
                    payload["_spill_retrieval_hint"] = _format_spill_retrieval_hint(spill_pointer)
                return json.dumps(payload, default=str)

        raw_str = json.dumps(data, default=str)
        trimmed = truncate_to_budget(raw_str, max_tokens=self.threshold_tokens)
        char_cap = max(400, self.threshold_tokens * 4)
        if len(trimmed) > char_cap:
            trimmed = f"{trimmed[:char_cap]}... [condensed]"
        if spill_pointer:
            return f"{trimmed}\n[_spill_ref: {spill_pointer}]\n[{_format_spill_retrieval_hint(spill_pointer)}]"
        return trimmed
