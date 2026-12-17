# ==============================================================================
# File: application/services/pattern_similarity/context_verifier.py
# ==============================================================================

"""
Dual-Engine LLM Context Verifier (Application Layer).

Verifies macroeconomic context relevance concurrently via ``asyncio.TaskGroup``
and ``PatternSimilarityDataPort`` without fabricating VIX scores.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from monika.domain.indicators.pattern_similarity.models import (
    ContextVerdict,
    MarketContext,
    MultiTimeframeScreeningResult,
    PatternMatch,
)

logger = logging.getLogger("TradingAgent.PatternContextVerifier")

VERDICT_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "relevance": {"type": "string", "enum": ["high", "medium", "low"]},
        "historical_context_summary": {"type": "string"},
        "is_macro_driver_similar": {"type": "boolean"},
        "adjustment_factor": {"type": "number"},
        "verdict_reason": {"type": "string"},
    },
    "required": ["relevance", "is_macro_driver_similar", "adjustment_factor", "verdict_reason"],
}

PATTERN_VERIFIER_SYSTEM_PROMPT = """You are Monika's Principal Macroeconomic Historian.
Evaluate whether the macroeconomic drivers during a historical chart pattern match are truly comparable to the current market environment.

CORE PRINCIPLES & INSTRUCTIONS:
1. If Recorded Chronicle Context is 'None recorded', USE YOUR INTRINSIC KNOWLEDGE of financial market history for the specified historical date. What were the dominant macroeconomic forces at that time?
2. Did the price trajectory following this historical pattern happen under economic drivers that make sense in today's context, or were they driven by completely unique/opposite macro conditions?
3. Return a JSON object matching this schema:
{
    "relevance": "high" | "medium" | "low",
    "historical_context_summary": "1-2 sentences summarizing market drivers around the historical date",
    "is_macro_driver_similar": true | false,
    "adjustment_factor": 0.0 to 1.0 (multiplier for outcome weight),
    "verdict_reason": "concise explanation (max 2 sentences)"
}"""


class PatternContextVerifier:
    """Verifies macro context comparability for top historical chart pattern matches."""

    PROMPT_TEMPLATE = """Evaluate whether the following historical chart pattern match is comparable to current market conditions.

HISTORICAL MATCH ATTRIBUTES:
- Symbol: {symbol}
- Pattern Shape Similarity: {similarity:.1%}
- Historical Volatility Level: {hist_vix} ({hist_vix_cat})
- Historical USD Trend: {hist_dxy_trend}
- Historical Asset Position: {hist_asset_trend}
- Recorded Chronicle Context: {recorded_chronicle}

[EXECUTION_METADATA & TIMING]:
- Historical Match Date: {match_date_str}
- Current Assessment Date: {current_date}
- Current Market Conditions:
{current_context_summary}"""

    def __init__(self, settings: Optional[dict] = None, data_port: Optional[Any] = None):
        self.settings = settings or {}
        self._data_port = data_port

    def _get_data_port(self, session: Any = None) -> Any:
        if self._data_port is not None:
            return self._data_port
        from monika.domain.ports import get_default_pattern_similarity_repository

        return get_default_pattern_similarity_repository(settings=self.settings, session=session)

    async def verify_top_matches(
        self,
        symbol: str,
        result: MultiTimeframeScreeningResult,
        current_context: MarketContext,
        session: Any,
        llm_client: Any,
        web_search_enabled: bool = True,
        limit: int = 3,
    ) -> List[ContextVerdict]:
        """Run bounded concurrent LLM verification on top historical matches via asyncio.TaskGroup."""
        top_candidates = result.get_top_matches_across_timeframes(limit=limit)
        if not top_candidates or not llm_client:
            return []

        sem = asyncio.Semaphore(3)
        ordered_verdicts: List[Optional[ContextVerdict]] = [None] * len(top_candidates)

        async def _run_item(idx: int, match: PatternMatch, tf: str) -> None:
            async with sem:
                try:
                    ordered_verdicts[idx] = await self._verify_single_match(
                        match=match,
                        timeframe=tf,
                        symbol=symbol,
                        current_context=current_context,
                        session=session,
                        llm_client=llm_client,
                        web_search_enabled=web_search_enabled,
                    )
                except Exception as v_err:
                    logger.debug("LLM context verification item %s failed: %s", idx, v_err)

        async with asyncio.TaskGroup() as tg:
            for idx, (match, tf) in enumerate(top_candidates):
                tg.create_task(_run_item(idx, match, tf))

        return [v for v in ordered_verdicts if isinstance(v, ContextVerdict)]

    async def _verify_single_match(
        self,
        match: PatternMatch,
        timeframe: str,
        symbol: str,
        current_context: MarketContext,
        session: Any,
        llm_client: Any,
        web_search_enabled: bool,
    ) -> ContextVerdict:
        """Verifies a single historical match via grounded telemetry + LLM macro judgement."""
        match_dt = datetime.fromtimestamp(match.end_time, tz=timezone.utc)
        match_date_str = match_dt.strftime("%B %Y (%Y-%m-%d)")

        chronicle_text = await self._get_chronicle_text(session, match_dt)
        if not chronicle_text and web_search_enabled:
            chronicle_text = await self._search_and_cache_chronicle(session, symbol, match_dt)

        hist_vix_str = (
            f"{match.vix_level:.1f}" if match.vix_level is not None and math.isfinite(match.vix_level) else "Unrecorded"
        )
        hist_vix_cat = match.vix_category if match.vix_category != "unknown" else match.context_label

        safe_chronicle = chronicle_text or "None recorded"
        if chronicle_text:
            try:
                from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

                scan_res = PromptInjectionScanner.scan(chronicle_text)
                if getattr(scan_res, "is_threat", False) or getattr(scan_res, "score", 0.0) >= 0.70:
                    logger.warning("Blocked prompt injection in historical chronicle for %s", match_date_str)
                    safe_chronicle = "None recorded (filtered)"
                else:
                    safe_chronicle = (
                        "<historical_chronicle_data>"
                        + chronicle_text.replace("<", "&lt;").replace(">", "&gt;")
                        + "</historical_chronicle_data>"
                    )
            except Exception:
                safe_chronicle = chronicle_text.replace("<", "&lt;").replace(">", "&gt;")

        prompt = self.PROMPT_TEMPLATE.format(
            current_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            current_context_summary=current_context.to_summary(),
            match_date_str=match_date_str,
            symbol=symbol,
            similarity=match.similarity,
            hist_vix=hist_vix_str,
            hist_vix_cat=hist_vix_cat,
            hist_dxy_trend=match.dxy_trend if match.dxy_trend != "unknown" else "Unrecorded (See Chronicle)",
            hist_asset_trend=match.asset_trend if match.asset_trend != "unknown" else "Unrecorded",
            recorded_chronicle=safe_chronicle,
        )

        try:
            from monika.core.primitives.decision_primitives import build_pattern_context_questions

            decision_q = build_pattern_context_questions(symbol=symbol, match_date_str=match_date_str)

            async with asyncio.timeout(12.0):
                resp = await llm_client.classify_json(
                    prompt=prompt,
                    system_prompt=PATTERN_VERIFIER_SYSTEM_PROMPT,
                    schema=VERDICT_JSON_SCHEMA,
                    decision_questions=decision_q,
                )

            if not resp or not isinstance(resp, dict):
                raise ValueError("Empty or invalid response from context verifier")

            relevance = str(resp.get("relevance", "medium"))
            if "adjustment_level" in resp or "_decision_model" in resp:
                lvl = str(resp.get("adjustment_level", "standard_weight")).lower()
                weight_map = {"full_weight": 1.0, "standard_weight": 0.8, "reduced_weight": 0.5, "minimal_weight": 0.2}
                adj = weight_map.get(lvl, 0.8)
                is_sim = resp.get("is_macro_driver_similar", True)
                reason = (
                    f"Decision Model macro comparability: relevance={relevance}, macro_similar={is_sim}, weight={adj}"
                )
            else:
                adj = float(resp.get("adjustment_factor", 0.8))
                reason = str(resp.get("verdict_reason", "Verified against historical macro memory."))
                if resp.get("historical_context_summary"):
                    reason = f"{resp['historical_context_summary']} — {reason}"

            return ContextVerdict(
                match=match,
                relevance=relevance,
                reason=reason,
                adjustment_factor=max(0.0, min(1.0, adj)),
            )
        except Exception as exc:
            logger.debug("LLM classify_json failed for match %s: %s", match_date_str, exc)
            return ContextVerdict(
                match=match,
                relevance="unverified",
                reason=f"Historical match {match_date_str} LLM verification unavailable (fail-closed).",
                adjustment_factor=0.0,
            )

    async def _get_chronicle_text(self, session: Any, match_dt: datetime) -> str:
        """Pull recorded chronicle headlines near match date via PatternSimilarityDataPort."""
        try:
            port = self._get_data_port(session=session)
            if port is None:
                return ""
            rows = await port.get_market_chronicles(
                start_date=match_dt - timedelta(days=10),
                end_date=match_dt + timedelta(days=10),
                limit=2,
                session=session,
            )
            if rows:
                return " | ".join(f"[{r['category']}] {r['headline']}" for r in rows)
        except Exception as exc:
            logger.debug("Pattern context news verification skipped: %s", exc)
        return ""

    async def _search_and_cache_chronicle(self, session: Any, symbol: str, match_dt: datetime) -> str:
        """On-demand web search fallback with self-caching via PatternSimilarityDataPort."""
        try:
            port = self._get_data_port(session=session)
            if port is None:
                return ""

            query = f"{symbol} major financial news market drivers {match_dt.strftime('%B %Y')}"
            items = await port.search_web_finance(query=query, max_results=2, settings=self.settings)
            if not items:
                return ""

            titles = [str(r.get("title", "")) for r in items if isinstance(r, dict) and r.get("title")]
            joined = " | ".join(titles)
            if joined:
                await port.cache_market_chronicle(
                    event_date=match_dt,
                    category="policy_change",
                    headline=f"Historical Archive ({match_dt.strftime('%Y-%m')}): {joined[:250]}",
                    narrative=f"Auto-curated for pattern similarity context on {symbol}: {joined}",
                    currencies_affected=symbol[:3],
                    severity="medium",
                    session=session,
                )
                return joined
        except Exception as exc:
            logger.debug("Web search chronicle fallback skipped: %s", exc)
        return ""
