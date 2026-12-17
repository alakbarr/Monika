# ==============================================================================
# File: analysis/stages/per_asset/context_builder.py
# ==============================================================================

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

logger = logging.getLogger("TradingAgent.PerAsset.ContextBuilder")

if TYPE_CHECKING:
    from monika.application.analysis.stages.per_asset.context_builder import ContextBuilderComponent


import monika.core.primitives.clock as clock
from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE, DEFAULT_MAX_CONFLUENCE_SCORE
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.notifier import get_notifier
from monika.domain.ports.runtime_ports import (
    build_tiered_prompt,
    get_cache_breakpoint_manager_cls,
    get_read_session_scope,
    get_universal_execution_discipline,
)


def _get_clock():
    return clock


_STAGE2_SYNERGY_AND_EXECUTION_RULES = (
    "\nINSTITUTIONAL SYNERGY, SPATIAL BOUNDS & ZERO-ARITHMETIC BRACKET PROTOCOL:\n"
    '- ZERO-ARITHMETIC BRACKET ADOPTION (`adopted_bracket`): When proposing `BUY` or `SELL`, pass `adopted_bracket="LONG_OPTION_A"` (for `BUY`) or `adopted_bracket="SHORT_OPTION_B"` (for `SELL`) from the pre-computed `DETERMINISTIC INVARIANT ENGINE` block so verified `entry_condition`, `stop_loss`, and `take_profit` are populated automatically without mental floating-point arithmetic errors (or call `calculate_position_size` with exact entry, stop_loss, and take_profit FIRST).\n'
    "- DETERMINISTIC REGIME & SYNERGY EXECUTION RULES:\n"
    "  * `EQUILIBRIUM_DEAD_ZONE_CHOP` (`0.40 <= pos <= 0.60` with 3-bar H4 displacement `< 0.25x ATR`) -> `WAIT`.\n"
    "  * `PREMIUM_DISTRIBUTION_ZONE` (`pos >= 0.62` without `>= 1.25x ATR` runaway impulse) -> institutional Premium value zone favoring `SELL` (`[SHORT_OPTION_B]`); DO NOT market-chase BUY at the range ceiling.\n"
    "  * `BULLISH_IMPULSE_BREAKOUT` / `BEARISH_IMPULSE_BREAKOUT` (`|3-bar H4 impulse| >= 1.25x ATR` at range extreme) -> Engine 1 Trend Continuation (never fade an active `>= 1.25x ATR` H4 breakout).\n"
    "  * `CROWDED_TECH_SENT_TRAP_VS_MACRO` (`technical == sentiment != macro`) -> 71.4% empirical reversal trap; favor the `macro` specialist direction.\n"
    "  * `DISCOUNT_ACCUMULATION_ZONE` (`pos <= 0.38`) -> institutional Discount value zone favoring `BUY` (`[LONG_OPTION_A]`).\n"
    "- SPECIALIST SYNERGY & CROWDING STATE:\n"
    "  1. Uncrowded Institutional Synergy (`Tech == Macro` and `Sentiment != Tech`): Prioritize execution when `Technical` and `Macro` specialists agree while `Sentiment` is uncrowded (neutral or contrarian) within valid spatial bounds (`pos <= 0.85` for `BUY`, `pos >= 0.15` for `SELL`).\n"
    "  2. Equilibrium Continuation (`0.35 < pos < 0.65`): Allow `BUY` or `SELL` when `Technical == Macro` (or strong structural confluence `>= 10`) and H4/H1 momentum aligns; output `WAIT` if `Technical != Macro` or if structure is directionless chop (`ADX < 20`).\n"
    "  3. Crowded 3-of-3 Exhaustion (`CROWDED_UNANIMOUS_EXHAUSTION`) & Spatial Anti-Chasing: Empirical data proves 3/3 unanimous bearish (`all 3 == bearish`) at `pos <= 0.45` reverses upward `72.7%` of the time, and 3/3 unanimous bullish (`all 3 == bullish`) at `pos >= 0.55` reverses downward `80.0%` of the time. When `CROWDED_UNANIMOUS_EXHAUSTION` is active (`pos <= 0.45` for unanimous bearish or `pos >= 0.55` for unanimous bullish), PROHIBIT trend-chasing market entries in the unanimous direction (output `WAIT` in mid-range `0.30 < pos < 0.70`, or contrarian fade ONLY at deep extremes `pos <= 0.30` for `BUY` / `pos >= 0.70` for `SELL`). NEVER chase `BUY` at `pos > 0.85` or `SELL` at `pos < 0.15` unless price broke out of the 20-day range.\n"
    "\nCRITICAL MANDATORY REQUIREMENT:\n"
    '- If proposing BUY or SELL: adopt `adopted_bracket="LONG_OPTION_A"` or `"SHORT_OPTION_B"` (or call `calculate_position_size` FIRST before submitting). Direct unverified BUY/SELL is blocked by TradeStopGate.\n'
    "- For BUY or SELL decisions, you MUST supply ALL 9 execution fields in `submit_asset_analysis` (or let `adopted_bracket` populate the price levels):\n"
    "  1. `stop_loss` (float)\n"
    "  2. `take_profit` (float)\n"
    "  3. `invalidation` (detailed string >= 40 chars with specific price level)\n"
    "  4. `invalidation_price` (float level)\n"
    "  5. `invalidation_direction` ('above' or 'below')\n"
    "  6. `entry_condition` (dict e.g. {'type': 'market', 'detail': '...'})\n"
    "  7. `reevaluation_trigger` (dict e.g. {'type': 'price_level', 'symbol': '{SYMBOL}', 'price': ..., 'detail': '...'})\n"
    f"  8. `confluence_score` (integer 0-{DEFAULT_MAX_CONFLUENCE_SCORE})\n"
    "  9. `priced_in_score` (integer 1-10)\n"
    "- If concluding WAIT on Turn 1: cite the pre-loaded SMC zones, Dealing Range position, and H4 displacement impulse directly from the bundle (only call `get_smc_zones` or `get_structure_breaks` if the pre-fetched bundle is absent).\n"
    "- You MUST conclude your analysis by invoking the `submit_asset_analysis` tool with your decision (buy/sell/wait/avoid) "
    'and full structured parameters for {SYMBOL} (ensure argument "symbol": "{SYMBOL}" is included).\n'
    "DO NOT output conversational text or a markdown-only response before calling the tool. Call 'submit_asset_analysis' directly as your final action."
)

from monika.application.analysis.stages.per_asset.context_helpers import (
    SPECIALIST_PROMPTS,
    SYMBOL_TO_COT,
    SYSTEM_PROMPT_STATIC,
    _compose_skill,
    _format_stage2_synergy_and_execution_rules,
    _render_specialist_prompt,
    get_cot_code_for_symbol,
    get_dynamic_micro_skills,
    logger,
)


async def _context_data_fetch__fetch_dynamic_micro_lessons(
    self: "ContextBuilderComponent", session: Any, symbol: str
) -> str:
    """
    Retrieves top 2-3 vetted dynamic micro-lessons from CandidateLesson table.
    Avoids static prompt prefix mutation, keeping Tier 0 KV-cache 100% warm.
    """
    mem_port = get_memory_store_port(session)
    all_lessons = (
        await mem_port.get_candidate_lessons(statuses=["promoted", "active"], limit=20) if mem_port is not None else []
    )
    lessons = [l for l in all_lessons if l.get("symbol") in (symbol, None)]
    lessons.sort(key=lambda l: (float(l.get("win_rate_delta") or 0.0), str(l.get("promoted_at") or "")), reverse=True)
    lessons = lessons[:3]
    if not lessons:
        return ""

    lines = [f"Empirical rules dynamically retrieved for {symbol}:"]
    for idx, l in enumerate(lessons, 1):
        text = (l.get("lesson_text") or "").strip()
        wr_d = l.get("win_rate_delta")
        delta_str = f" [WR delta: +{wr_d:.1%}]" if wr_d else ""
        lines.append(f"{idx}. {text}{delta_str}")

    return "\n".join(lines)


async def _context_data_fetch__fetch_previous_analysis(
    self: "ContextBuilderComponent", session: Any, symbol: str
) -> str:
    from datetime import datetime, timedelta, timezone

    data_port = get_analysis_data_port(session)
    if data_port is None:
        return ""
    recent = await data_port.get_recent_analyses(symbol=symbol, limit=3)

    if not recent:
        return ""

    lines = ["\n--- PREVIOUS ANALYSIS & OUTCOME CONTEXT ---"]

    for i, prev in enumerate(recent):
        raw_gen = prev["generated_at"]
        prev_dt = raw_gen.replace(tzinfo=timezone.utc) if raw_gen.tzinfo is None else raw_gen
        age_hours = (_get_clock().now() - prev_dt).total_seconds() / 3600
        label = ["Last cycle", "2 cycles ago", "3 cycles ago"][i]

        line = f"{label} ({age_hours:.1f}h ago): {str(prev['decision']).upper()} (confidence={prev['confidence']:.0%})"

        if prev.get("stop_loss") and prev.get("take_profit"):
            line += f" | SL={prev['stop_loss']} TP={prev['take_profit']}"

        # Check if this analysis led to an executed paper trade and its outcome
        prev_id = prev.get("id")
        if prev_id:
            paper_trade = await data_port.get_paper_trade_by_analysis_id(prev_id)

            if paper_trade:
                if paper_trade.get("status") == "closed":
                    outcome_icon = "[OK]" if paper_trade.get("exit_reason") == "tp_hit" else "[GAGAL]"
                    pnl = paper_trade.get("pnl_pct") or 0
                    hold = paper_trade.get("holding_hours") or 0
                    line += f" → {outcome_icon} {paper_trade.get('exit_reason')} ({pnl:+.2f}% in {hold:.1f}h)"
                elif paper_trade.get("status") == "open":
                    line += f" → [SYNC] Trade still open @ {paper_trade.get('entry_price')}"
            elif prev.get("decision") in ("buy", "sell"):
                line += f" →  Not executed (blocked by risk gate or analysis not actionable)"

        # Add direction accuracy if we have it
        if prev.get("direction_correct_4h") is not None:
            accuracy_icon = "[OK]" if prev["direction_correct_4h"] else "[GAGAL]"
            line += f" | 4H direction {accuracy_icon}"

        lines.append(line)

    # Add actionable insight if pattern detected on LLM Stage 2 trades
    closed_trades = []
    for prev in recent:
        if prev.get("id") and prev.get("decision_source") in ("llm_stage2", None):
            t = await data_port.get_paper_trade_by_analysis_id(prev["id"])
            if t and t.get("status") == "closed":
                closed_trades.append(t)

    if len(closed_trades) >= 2:
        all_sl = all(t.get("exit_reason") == "sl_hit" for t in closed_trades)
        if all_sl:
            lines.append(
                f"\n[PERINGATAN] SYSTEMATIC ALERT: Last {len(closed_trades)} executed trades on {symbol} all hit SL."
            )
            lines.append(
                "MANDATORY: Identify root cause before entering again. Check: (1) Was D1 trend wrong? (2) Was SL too tight? (3) Was entry chasing instead of waiting for pullback?"
            )

    lines.append("Consider whether the market context has materially changed since these analyses.")
    return "\n".join(lines)


async def _context_data_fetch__compute_final_threshold_note(
    self: "ContextBuilderComponent", session: Any, symbol: str, stage1_confidence: float
) -> str:
    """
    Menghitung penyesuaian skor confluence (adaptive threshold).
    Berfungsi untuk memperketat standar open posisi jika performa/akurasi sedang memburuk.
    """
    from monika.application.analysis.calculators.unified_threshold_calculator import (
        compute_unified_confluence_threshold,
    )

    final_threshold, reasoning = await compute_unified_confluence_threshold(
        session, symbol, self.settings, stage1_confidence=stage1_confidence
    )

    note = ""
    try:
        from monika.application.analytics.analysis_tracker import get_per_asset_bias_report

        bias_report = await get_per_asset_bias_report(session)
        flagged = bias_report.get("flagged_combinations", {})
        for key, data in flagged.items():
            if key.startswith(symbol + "_"):
                note += f"\n\n[STOP] SYSTEMATIC BIAS DETECTED: {data['recommendation']} (Win rate: {data['win_rate']}% over {data['trades']} trades)."
    except Exception as exc:
        logger.debug("Failed to fetch per-asset bias report for %s: %s", symbol, exc)

    note += (
        f"\n\n[PERINGATAN] MANDATORY THRESHOLD: "
        f"Only submit BUY/SELL if confluence score ≥ {final_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}. "
        f"Otherwise submit WAIT. This is NOT optional. "
        f"Reasoning: {reasoning}"
    )
    return note


async def _context_data_fetch__fetch_precomputed_data(
    self: "ContextBuilderComponent", session: Any, symbol: str
) -> str:
    """Memuat kesimpulan pra-komputasi makro/COT untuk diinjeksi sebagai referensi konteks."""
    import json

    from monika.application.analysis.prefetch.macro_preprocessor import get_fresh_precomputed_macro

    lines = []
    try:
        data = await get_fresh_precomputed_macro(
            session,
            settings=getattr(self, "settings", None),
            allow_empty_cache_recompute=False,
        )
        if not data or "_parse_error" in data:
            return ""
        computed_at = data.get("computed_at", "unknown")

        # Extract COT narrative
        cot_narrative = data.get("cot_narrative", "")
        if cot_narrative:
            lines.append(f"Institutional Positioning Narrative: {cot_narrative}")

        # Extract COT signals for this symbol's market code
        cot_data = data.get("cot_signals", {})
        cot_code = get_cot_code_for_symbol(symbol) or SYMBOL_TO_COT.get(symbol)
        if cot_code and cot_code in cot_data:
            lines.append(f"COT Signal ({symbol}, code={cot_code}): {json.dumps(cot_data[cot_code])}")
        elif symbol in cot_data:
            lines.append(f"COT Signal ({symbol}): {json.dumps(cot_data[symbol])}")

        # Extract indicator signals for this symbol
        ind_data = data.get("indicator_signals", {})
        if symbol in ind_data:
            lines.append(f"Indicator Signals ({symbol}): {json.dumps(ind_data[symbol])}")

        # Extract surprise summary for relevant currencies
        surprise_data = data.get("surprise_summary", {})
        from monika.application.protocol.context_coherence import get_base_quote_tags

        currencies = get_base_quote_tags(symbol).split(",")
        for curr in currencies:
            curr = curr.strip()
            if curr in surprise_data:
                lines.append(f"Economic Surprise ({curr}): {json.dumps(surprise_data[curr])}")

        if lines:
            lines.insert(0, f"[Pre-computed Macro Signals at {computed_at}]")

    except Exception as e:
        logger.debug(f"Precomputed data fetch failed (non-fatal): {e}")

    return "\n".join(lines) if lines else ""


async def _context_data_fetch__get_performance_context(
    self: "ContextBuilderComponent", session: Any, symbol: str
) -> str:
    """Menyusun metrik akurasi (win rate & PnL) untuk evaluasi bias (feedback loop)."""
    try:
        from monika.application.analytics.analysis_tracker import (
            get_adaptive_threshold_hints,
            get_per_asset_bias_report,
        )
        from monika.application.analytics.paper_tracker import PaperTracker

        # Dapatkan statistik paper trading untuk simbol ini
        tracker = PaperTracker()
        stats = await tracker.get_statistics(session)
        by_symbol = stats.get("by_symbol", {})

        lines = []

        if symbol in by_symbol:
            sym_stats = by_symbol[symbol]
            trades = sym_stats.get("trades", 0)
            wr = sym_stats.get("win_rate", 0)
            pnl = sym_stats.get("pnl_pct", 0)

            if trades >= 3:  # Hanya tampilkan jika data memadai
                lines.append(f"=== HISTORICAL PERFORMANCE DATA FOR {symbol} ===")
                lines.append(f"Paper trades (last 30d): {trades} trades | Win rate: {wr:.0f}% | Total P&L: {pnl:.2f}%")

                if wr < 35 and trades >= 5:
                    lines.append(
                        f"[PERINGATAN] PERFORMANCE ALERT: Win rate {wr:.0f}% is below breakeven threshold (33%)."
                    )
                    lines.append(
                        f"You MUST identify what has been systematically wrong. Consider WAIT unless exceptional setup (10+/{DEFAULT_MAX_CONFLUENCE_SCORE})."
                    )
                elif wr < 45 and trades >= 5:
                    lines.append(f"[WASPADA] Moderate performance. Apply standard threshold but be selective.")

        # NEW: Check consecutive losses for this symbol
        data_port = get_analysis_data_port(session)
        recent_sym_trades = (
            await data_port.get_paper_trades(symbol=symbol, status="closed", limit=4) if data_port is not None else []
        )

        if len(recent_sym_trades) >= 3:
            consecutive_losses = 0
            for t in recent_sym_trades:
                if (t.get("pnl_pct") is not None and t["pnl_pct"] < 0) or t.get("exit_reason") == "sl_hit":
                    consecutive_losses += 1
                else:
                    break  # streak broken

            if consecutive_losses >= 3:
                scale_pct = 50
                try:
                    from monika.core.config.trading_mode import resolve_trading_mode

                    cfg_scale = (
                        resolve_trading_mode(tracker.settings).streak_risk_scale_factor
                        if hasattr(tracker, "settings") and tracker.settings
                        else 0.5
                    )
                    scale_pct = int((1.0 - cfg_scale) * 100)
                except Exception as exc:
                    logger.debug("Failed to resolve streak_risk_scale_factor for %s: %s", symbol, exc)
                lines.append("")
                lines.append(f"[STOP] CONSECUTIVE LOSS ALERT: Last {consecutive_losses} {symbol} trades all hit SL.")
                lines.append(f"• Automatic Risk Mitigation: Position sizing scaled down by -{scale_pct}%.")
                lines.append(f"• Mandatory Requirement: Require confluence score >= 8/{DEFAULT_MAX_CONFLUENCE_SCORE}.")
                lines.append(
                    f"• Reflection Objective: Identify specifically what invalidation mechanism failed in recent trades before entering."
                )

        # Pengecekan bias arah trading (directional bias)
        bias_report = await get_per_asset_bias_report(session)
        flagged = bias_report.get("flagged_combinations", {})
        for key, data in flagged.items():
            if key.startswith(symbol + "_"):
                direction = key.split("_")[1]
                lines.append(
                    f"[STOP] SYSTEMATIC BIAS DETECTED: {direction.upper()} trades on {symbol} have only {data['win_rate']:.0f}% WR over {data['trades']} trades."
                )
                lines.append(
                    f"MANDATORY: Reduce confidence in any {direction.upper()} setup for {symbol} until bias is resolved."
                )

        if lines:
            lines.append("=" * 50)
            return "\n".join(lines)
        return ""
    except Exception as e:
        logger.debug(f"Performance context fetch failed (non-fatal): {e}")
        return ""


def _context_data_fetch__build_user_message(self: "ContextBuilderComponent", symbol: str) -> str:
    """Menyiapkan instruksi langkah demi langkah (playbook sequence) untuk dianalisis AI."""

    from monika.application.protocol.context_coherence import get_base_quote_tags

    currencies = get_base_quote_tags(symbol)
    cot_code = get_cot_code_for_symbol(symbol) or SYMBOL_TO_COT.get(symbol, "")

    # Special instructions untuk OIL dan BTC
    special_notes = ""
    if symbol == "XTIUSD":
        special_notes = (
            "\nSPECIAL NOTE FOR XTIUSD: When reading get_fundamental_brief(), "
            "check currency_bias['OIL'] or currency_bias['XTI'] for WTI-specific bias. "
            "If key not present, derive oil bias from: (1) USD direction (inverse), "
            "(2) risk_sentiment (risk-on = oil bullish), (3) news digest OIL section."
        )
    elif symbol == "BTCUSD":
        special_notes = (
            "\nSPECIAL NOTE FOR BTCUSD: When reading get_fundamental_brief(), "
            "check currency_bias['BTC'] for crypto-specific bias. "
            "If key not present, derive BTC bias from: (1) risk_sentiment (risk-on = BTC bullish), "
            "(2) USD direction (inverse correlation), (3) Fear & Greed Index, (4) ETF flow news."
        )
    elif symbol == "XAUUSD":
        special_notes = (
            "\nSPECIAL NOTE FOR XAUUSD: When reading get_fundamental_brief(), "
            "inspect real_yield_context and fedwatch_shift_summary / fedwatch_repricing_delta_pct. "
            "Post-news dovish repricing (-hike/lower real yield) provides bullish fuel for Gold, "
            "whereas hawkish repricing (+hike/higher real yield) creates severe bearish headwind."
        )

    msg = f"""Analyze {symbol} and provide a trading decision for the current cycle.{special_notes}

MANDATORY FIRST STEP:
Inspect the pre-loaded market regime, Dealing Range position, SMC zones, and H4 displacement impulse in the context (or call get_market_regime(symbols=["{symbol}"], timeframe="D1") if not pre-loaded).
Read STEP 0 in your SMC/ICT playbook. You MUST adjust your confluence threshold based on the ADX value returned.
"""
    msg += _format_stage2_synergy_and_execution_rules(symbol)
    return msg


def _context_data_fetch__build_trimmed_user_message(self: "ContextBuilderComponent", symbol: str) -> str:
    """Menyiapkan instruksi ringkas ketika data pre-fetch (bundle) sudah dimuat dengan Hybrid ReAct directive."""
    msg = f"""Analyze {symbol} and provide a structured trading decision.

HYPOTHESIS-DRIVEN REASONING DIRECTIVE (Max 2-3 Iterative Turns):
1. Review the baseline H4 trend, ATR, Dealing Range position, H4 displacement impulse, and macro context in the pre-loaded bundle above.
2. Do NOT re-call `get_smc_zones` or `get_structure_breaks` for H4/H1/D1 data already pre-loaded in `[PRE-FETCHED SYMBOL DATA]`. Only invoke M15 tools if granular sub-bar precision is needed:
   - `get_smc_zones(symbol="{symbol}", timeframe="M15")` to verify M15 order blocks.
   - `get_structure_breaks(symbol="{symbol}", timeframe="M15")` to confirm M15 CHoCH/BOS.
   - `get_price_history(symbol="{symbol}", timeframe="M15", limit=20)` to inspect M15 price action.
   - `get_news_items(currency_filter="...")` — if news context needed.
"""
    if symbol == "XTIUSD":
        msg += "   - `get_eia_oil_inventory()` — CRITICAL for oil analysis.\n"

    msg += _format_stage2_synergy_and_execution_rules(symbol)
    return msg
