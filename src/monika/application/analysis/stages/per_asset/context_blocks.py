# ==============================================================================
# File: analysis/stages/per_asset/context_builder.py
# ==============================================================================

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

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
    "  * `EQUILIBRIUM_VALUE_ZONE` (`0.40 <= pos <= 0.60` with 3-bar H4 displacement `< 0.25x ATR`) -> `WAIT` when choppy (`ER < 0.20`), or trade pullback/reclaim when trend & ADR room align.\n"
    "  * `UPPER_RANGE_ZONE` (`pos >= 0.62` without `>= 1.25x ATR` runaway impulse) -> Pullback-to-value BUY permitted when H4+H1 trend aligns & runway >= 1.0 ATR; SELL only with confirmed structure rejection (never blind-fade a strong trend).\n"
    "  * `BULLISH_IMPULSE_BREAKOUT` / `BEARISH_IMPULSE_BREAKOUT` (`|3-bar H4 impulse| >= 1.25x ATR` at range extreme) -> Engine 1 Trend Continuation (never fade an active `>= 1.25x ATR` H4 breakout).\n"
    "  * `CROWDED_TECH_SENT_TRAP_VS_MACRO` (`technical == sentiment != macro`) -> Reconcile structural catalyst & DXY polarity against retail positioning before committing size.\n"
    "  * `LOWER_RANGE_ZONE` (`pos <= 0.38`) -> Pullback-to-value SELL permitted when H4+H1 trend aligns & runway >= 1.0 ATR; BUY only with confirmed demand/structure hold (never blind-fade a strong trend).\n"
    "- SPECIALIST SYNERGY & CROWDING STATE:\n"
    "  1. Uncrowded Institutional Synergy (`Tech == Macro` and `Sentiment != Tech`): Prioritize execution when `Technical` and `Macro` specialists agree within clean structural runway (>= 0.70x ATR to blocking zone).\n"
    "  2. Equilibrium Continuation (`0.35 < pos < 0.65`): Allow `BUY` or `SELL` when `Technical == Macro` (or strong structural confluence `>= 10`) and H4/H1 momentum aligns; output `WAIT` if `Technical != Macro` or if structure is directionless chop (`ADX < 20`).\n"
    "  3. Trend Alignment & Exhaustion Guard: Aligned consensus across specialists is valid when entering at value (VWAP/EMA20/OB/Asia range breakout) with remaining ADR room (>= 30%); avoid market-chasing exhausted Z20 extremes without structural consolidation.\n"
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
    logger,
)


async def _context_blocks__build_stage2_context_blocks(
    self: "ContextBuilderComponent",
    session: Any,
    symbol: str,
    brief_check: Optional[Any],
    start_time: datetime,
    extra_context: Optional[str],
    stage1_confidence: Optional[float],
    coherence_injection: str,
) -> list[tuple[str, str]]:
    """Menyusun seluruh blok konteks tambahan untuk prompt Stage 2."""
    context_blocks: list[tuple[str, str]] = []
    data_port = get_analysis_data_port(session)
    macro_port = get_macro_data_port(session)

    effective_stage1_confidence = (
        stage1_confidence if stage1_confidence is not None else await self._fetch_stage1_confidence(session)
    )
    adaptive_note = await self._compute_final_threshold_note(session, symbol, effective_stage1_confidence)

    try:
        from monika.application.analytics.analysis_tracker import compute_dynamic_factor_weights

        dynamic_weights = await compute_dynamic_factor_weights(session)
        if dynamic_weights:
            adaptive_note += f"\n\n{dynamic_weights}"
    except Exception as e:
        logger.warning(f"Failed to fetch dynamic factor weights for {symbol}: {e}")

    try:
        import json as _j

        if session is not None and data_port is not None:
            infl_val = await data_port.get_system_config("score_inflation_correction_threshold")
        else:
            async with get_read_session_scope() as infl_session:
                infl_port = get_analysis_data_port(infl_session)
                infl_val = (
                    await infl_port.get_system_config("score_inflation_correction_threshold")
                    if infl_port is not None
                    else None
                )
        if infl_val:
            infl_data = _j.loads(infl_val)
            set_at = datetime.fromisoformat(infl_data["set_at"])
            if set_at.tzinfo is None:
                set_at = set_at.replace(tzinfo=timezone.utc)
            expires_days = infl_data.get("expires_days", 7)
            age_days = (_get_clock().now() - set_at).days
            if age_days < expires_days:
                infl_threshold = infl_data.get("threshold", 7)
                infl_note = (
                    f"\n[EMERGENCY] SCORE INFLATION CORRECTION ACTIVE (Valid for next {expires_days - age_days} days):\n"
                    f"System detected historical score inflation in recent cycles.\n"
                    f"MINIMUM CONFLUENCE SCORE REQUIRED FOR ENTRY: {infl_threshold}/{DEFAULT_MAX_CONFLUENCE_SCORE}\n"
                    f"Scores below {infl_threshold} will be AUTOMATICALLY REJECTED upon submission.\n"
                    f"Submit BUY/SELL only if your verified score is strictly >= {infl_threshold}. Otherwise, submit WAIT."
                )
                adaptive_note = (adaptive_note or "") + infl_note
    except Exception as e:
        logger.debug(f"Score inflation note injection failed (non-fatal): {e}")

    if adaptive_note:
        context_blocks.append(("ADAPTIVE THRESHOLD", adaptive_note))

    try:
        if brief_check:
            b_age_h = (
                start_time - brief_check.generated_at.replace(tzinfo=timezone.utc)
                if brief_check.generated_at.tzinfo is None
                else start_time - brief_check.generated_at
            ).total_seconds() / 3600
            if b_age_h > 2.0:
                recent_news = (
                    await macro_port.get_news_items_window(
                        start_time=brief_check.generated_at + timedelta(microseconds=1),
                        end_time=start_time,
                        limit=5,
                    )
                    if macro_port is not None
                    else []
                )

                if recent_news:
                    logger.warning(
                        f"[{symbol}] Post-Event Staleness: {len(recent_news)} news items arrived after brief generation. Injecting STALENESS WARNING."
                    )
                    staleness_warning = (
                        f"[EMERGENCY] POST-EVENT STALENESS WARNING:\n"
                        f"Fundamental Brief was generated {b_age_h:.1f}h ago.\n"
                        f"Since then, {len(recent_news)} new news items have arrived.\n"
                        f"The macro bias in the brief may NOT reflect these recent catalysts.\n"
                        f"MANDATORY: You must call get_news_items(hours_back=3) to verify whether "
                        f"recent news contradicts the brief's bias before submitting BUY/SELL."
                    )
                    context_blocks.append(("STALENESS WARNING", staleness_warning))

        # --- TARGET ASSET MACRO ANCHOR & ZERO-ARITHMETIC SPATIAL COORDINATES ---
        anchor_lines = [f"── TARGET ASSET MACRO ANCHOR ({symbol}) ──"]
        if brief_check and getattr(brief_check, "structured_json", None):
            try:
                import json as _j

                b_dict = _j.loads(brief_check.structured_json)
                matrix = b_dict.get("per_asset_macro_matrix", {})
                sym_ctx = matrix.get(symbol) or matrix.get(symbol.replace("/", ""))
                pi_map = b_dict.get("asset_priced_in_scores", {})
                sym_pi = pi_map.get(symbol)

                if sym_ctx:
                    anchor_lines.extend(
                        [
                            f"Directional Bias: {sym_ctx.get('directional_bias', 'neutral').upper()} (Confidence: {sym_ctx.get('confidence', 'N/A')})",
                            f"Time Horizon: {sym_ctx.get('time_horizon', 'swing_structural')}",
                            f"Structural Driver: {sym_ctx.get('structural_driver', 'N/A')}",
                            f"Tactical Catalyst: {sym_ctx.get('tactical_catalyst', 'N/A')}",
                            f"Invalidation Level: {sym_ctx.get('invalidation_level', 'N/A')}",
                        ]
                    )
                    if sym_pi is not None:
                        anchor_lines.append(f"Asset Priced-In Score: {sym_pi}/10")
            except Exception as _b_err:
                logger.debug(f"Target asset macro anchor injection failed (non-fatal): {_b_err}")

        # Spatial 3-zone dealing range & SMC structure pre-computation (strictly causal as_of=start_time)
        try:
            # 1. 20-day dealing range (query D1 first; fallback to H4 if fewer than 5 D1 bars exist)
            bars = (
                await data_port.get_ohlcv_bars(symbol, "D1", limit=20, as_of=start_time)
                if data_port is not None
                else []
            )
            if len(bars) < 5 and data_port is not None:
                h4_bars = await data_port.get_ohlcv_bars(symbol, "H4", limit=20, as_of=start_time)
                if h4_bars:
                    bars = h4_bars
            if bars:
                high_20 = max(float(b["high"]) for b in bars if b.get("high") is not None)
                low_20 = min(float(b["low"]) for b in bars if b.get("low") is not None)
                curr_close = float(bars[-1]["close"]) if bars[-1].get("close") is not None else 0.0
                range_span = high_20 - low_20
                range_pos = (curr_close - low_20) / range_span if range_span > 1e-6 else 0.50
                range_zone = (
                    "DEEP DISCOUNT"
                    if range_pos <= 0.35
                    else ("DEEP PREMIUM" if range_pos >= 0.65 else "EQUILIBRIUM REGIME")
                )

                # 2. Nearest unmitigated Order Blocks
                smc_zones = (
                    await data_port.get_active_smc_zones(symbol, ["H4", "H1"], as_of=start_time, limit=10)
                    if data_port is not None
                    else {}
                )
                obs = smc_zones.get("order_blocks", [])
                demand_obs = [
                    ob
                    for ob in obs
                    if str(ob.get("direction") or "").lower() in ("bullish", "demand")
                    and float(ob.get("price_low") or ob.get("low") or 0) <= curr_close
                ]
                supply_obs = [
                    ob
                    for ob in obs
                    if str(ob.get("direction") or "").lower() in ("bearish", "supply")
                    and float(ob.get("price_high") or ob.get("high") or 0) >= curr_close
                ]

                # 3. Liquidity sweep check
                from monika.application.analysis.calculators.liquidity_sweep_detector import detect_liquidity_sweep

                sweep_info = await detect_liquidity_sweep(session, symbol, self.settings, as_of=start_time)
                sweep_detected = sweep_info.get("sweep_detected", False)
                sweep_dir = sweep_info.get("sweep_direction")
                sweep_of_low = sweep_detected and sweep_dir == "buy_side"
                sweep_of_high = sweep_detected and sweep_dir == "sell_side"

                status_str = (
                    "ACCUMULATION ZONE (BUY eligible) — High Long Asymmetry"
                    if range_pos <= 0.35
                    else (
                        "DISTRIBUTION ZONE (SELL eligible) — High Short Asymmetry"
                        if range_pos >= 0.65
                        else "EQUILIBRIUM REGIME (Mid-range: Trade expansion breakouts or pullbacks when Uncrowded Tech==Macro Synergy aligns; adopt verified bracket option)"
                    )
                )
                demand_str = (
                    f"{(demand_obs[0].get('price_low') or demand_obs[0].get('low')):.5f} - {(demand_obs[0].get('price_high') or demand_obs[0].get('high')):.5f} (OB)"
                    if demand_obs
                    and (demand_obs[0].get("price_low") or demand_obs[0].get("low"))
                    and (demand_obs[0].get("price_high") or demand_obs[0].get("high"))
                    else "None detected near price"
                )
                supply_str = (
                    f"{(supply_obs[0].get('price_low') or supply_obs[0].get('low')):.5f} - {(supply_obs[0].get('price_high') or supply_obs[0].get('high')):.5f} (OB)"
                    if supply_obs
                    and (supply_obs[0].get("price_low") or supply_obs[0].get("low"))
                    and (supply_obs[0].get("price_high") or supply_obs[0].get("high"))
                    else "None detected near price"
                )
                sweep_str = (
                    "YES (Sweep of Low -> Bullish MSS confirmed)"
                    if sweep_of_low
                    else ("YES (Sweep of High -> Bearish MSS confirmed)" if sweep_of_high else "NO")
                )

                # 4. 3-bar H4 displacement impulse, Kaufman ER & deterministic Regime Telemetry
                h4_disp_bars = (
                    await data_port.get_ohlcv_bars(symbol, "H4", limit=5, as_of=start_time)
                    if data_port is not None
                    else []
                )
                if h4_disp_bars and all(b.get("timestamp") is not None for b in h4_disp_bars):
                    h4_disp_bars = sorted(h4_disp_bars, key=lambda b: b["timestamp"])
                h4_atr_est = (
                    sum(
                        float(b["high"]) - float(b["low"])
                        for b in h4_disp_bars
                        if b.get("high") is not None and b.get("low") is not None
                    )
                    / max(1, len(h4_disp_bars))
                    if h4_disp_bars
                    else (range_span * 0.15 if range_span > 0 else 1.0)
                )
                h4_valid_closes = [float(b["close"]) for b in h4_disp_bars if b.get("close") is not None]
                h4_3bar_disp = 0.0
                if len(h4_valid_closes) >= 4:
                    h4_3bar_disp = h4_valid_closes[-1] - h4_valid_closes[-4]
                elif len(h4_valid_closes) >= 2:
                    h4_3bar_disp = h4_valid_closes[-1] - h4_valid_closes[0]
                h4_impulse_atr = h4_3bar_disp / max(1e-7, h4_atr_est)

                h4_er = 0.0
                if len(h4_valid_closes) >= 2:
                    er_net = abs(h4_valid_closes[-1] - h4_valid_closes[0])
                    er_path = sum(
                        abs(h4_valid_closes[i] - h4_valid_closes[i - 1]) for i in range(1, len(h4_valid_closes))
                    )
                    if er_path > 1e-12:
                        h4_er = er_net / er_path

                regime_telemetry_tag = "STANDARD_INTRADAY_STRUCTURE"
                if abs(h4_impulse_atr) >= 1.25 and (range_pos >= 0.65 or range_pos <= 0.35):
                    regime_telemetry_tag = (
                        "BULLISH_IMPULSE_BREAKOUT -> Engine 1 Trend Continuation (never fade an active >= 1.25x ATR H4 breakout)"
                        if h4_impulse_atr > 0
                        else "BEARISH_IMPULSE_BREAKOUT -> Engine 1 Trend Continuation (never fade an active >= 1.25x ATR H4 breakout)"
                    )
                elif 0.40 <= range_pos <= 0.60 and abs(h4_impulse_atr) < 0.25:
                    regime_telemetry_tag = "EQUILIBRIUM_VALUE_ZONE (0.40 <= pos <= 0.60 with low H4 displacement) -> Tradeable on H1/M15 VWAP reclaim, Asia range breakout, or OB/FVG retest when trend aligns; WAIT if choppy (ER < 0.20)"
                elif range_pos >= 0.62 and h4_impulse_atr < 1.25:
                    regime_telemetry_tag = "UPPER_RANGE_ZONE (pos >= 0.62) -> Pullback-to-value BUY permitted when H4+H1 trend aligns and ADR room >= 30%; SELL only with confirmed structure rejection (never blind-fade a strong trend)"
                elif range_pos <= 0.38:
                    regime_telemetry_tag = "LOWER_RANGE_ZONE (pos <= 0.38) -> Pullback-to-value SELL permitted when H4+H1 trend aligns and ADR room >= 30%; BUY only with confirmed demand/structure hold (never blind-fade a strong trend)"

                crowding_guard_line = (
                    "Crowding & Room Telemetry: Verify remaining ADR room (>= 30%) and M15/H1 structure confirmation; "
                    "aligned trend consensus across specialists is valid when entering at value (VWAP/EMA20/OB/Asia range breakout) rather than blindly chasing exhausted >80% ADR moves."
                )

                anchor_lines.extend(
                    [
                        f"Dealing Range (20-day): High={high_20:.5f}, Low={low_20:.5f}, Close={curr_close:.5f}",
                        f"Range Position Ratio: {range_pos:.2f} ({range_zone})",
                        f"3-Bar H4 Displacement Impulse: {h4_impulse_atr:+.2f}x ATR",
                        f"H4 Efficiency Ratio (Trend Cleanliness): {h4_er:.2f}",
                        f"Deterministic Regime Telemetry: {regime_telemetry_tag}",
                        f"Spatial Status: {status_str}",
                        f"Crowding & Exhaustion Telemetry: {crowding_guard_line}",
                        f"Unmitigated Demand POI: {demand_str}",
                        f"Unmitigated Supply POI: {supply_str}",
                        f"Liquidity Sweep Detected: {sweep_str}",
                    ]
                )
                try:
                    from monika.application.analysis.calculators.causal_telemetry import (
                        compute_quantitative_checks,
                        compute_structural_runway_atr,
                        compute_timeframe_ssr_metrics,
                        evaluate_anti_falling_knife_guard,
                    )

                    ssr_source = h4_disp_bars if len(h4_disp_bars or []) >= 20 else bars
                    ssr_res = compute_timeframe_ssr_metrics(ssr_source or [])
                    runway_res = compute_structural_runway_atr(curr_close, h4_atr_est, smc_zones=obs)
                    knife_res = evaluate_anti_falling_knife_guard(h4_ssr=ssr_res, h1_ssr={"valid": False})
                    q_checks = compute_quantitative_checks(
                        h4_ssr=ssr_res, h1_ssr={"valid": False}, runway=runway_res, knife_guard=knife_res
                    )
                    if ssr_res.get("valid"):
                        anchor_lines.append(
                            f"Causal SSR Telemetry: z20={ssr_res['z20']:+.2f} | rsi2={ssr_res['rsi2']:.1f} | "
                            f"ibs={ssr_res['ibs']:.2f} | atr14={ssr_res['atr14']:.5f}"
                        )
                    anchor_lines.append(
                        f"Structural Runway (ATR): up={runway_res.get('buy_runway_atr')} | "
                        f"down={runway_res.get('sell_runway_atr')} | knife_severity={knife_res.get('knife_severity')} | "
                        f"checks={json.dumps(q_checks)}"
                    )
                except Exception as ct_err:
                    logger.debug(f"[{symbol}] Causal telemetry summary skipped: {ct_err}")
        except Exception as _spatial_err:
            logger.debug(f"Spatial coordinates calculation failed (non-fatal): {_spatial_err}")

        if len(anchor_lines) > 1:
            context_blocks.append(("TARGET ASSET MACRO ANCHOR", "\n".join(anchor_lines)))

        vix_row = await macro_port.get_latest_vix(as_of=start_time.date()) if macro_port is not None else None

        if vix_row and vix_row.get("close") is not None:
            vix_val = float(vix_row["close"])
            risk_cfg = self.settings.get("trading", {}).get("risk", {})
            vix_thresholds = risk_cfg.get("vix_thresholds", {})

            if vix_val >= float(vix_thresholds.get("defensive", 30)):
                # FIX: default sebelumnya 25 (salah) — seharusnya ikut settings.yaml defensive: 30
                vix_context = (
                    f"[WARNING] HIGH VOLATILITY ENVIRONMENT: VIX={vix_val:.1f} "
                    f"(>= {vix_thresholds.get('defensive', 30)} = Defensive threshold)\n"
                    f"MANDATORY: Increase your effective confluence threshold by +2.\n"
                    f"Submit BUY/SELL only under extraordinary high-probability confluence. "
                    f"Prefer WAIT in elevated volatility environments."
                )
                context_blocks.append(("VIX CONTEXT", vix_context))
            elif vix_val >= float(vix_thresholds.get("caution", 25)):
                # Caution zone (25-30): informational warning, NO threshold increase
                vix_context = (
                    f"[WARNING] ELEVATED VOLATILITY: VIX={vix_val:.1f} "
                    f"(Caution zone {vix_thresholds.get('caution', 25)}-{vix_thresholds.get('defensive', 30)}). "
                    f"Standard confluence thresholds apply. Consider reducing position size by 20-30%."
                )
                context_blocks.append(("VIX CONTEXT", vix_context))
    except Exception as e:
        logger.debug(f"VIX context injection failed (non-fatal): {e}")

    weekday = _get_clock().now().weekday()
    always_open = getattr(self, "always_open_assets", ("BTCUSD", "ETHUSD"))
    if weekday in (5, 6) and symbol in always_open:
        weekend_override_note = (
            "[WARNING] WEEKEND TRADING MODE ACTIVE:\n"
            "- Liquidity is reduced (typically 30-50% of weekday volume)\n"
            "- Spreads are wider than normal (factor 1.5-3x)\n"
            "- Gap risk exists when forex/commodity markets reopen Sunday ~21:00 UTC\n"
            f"- MANDATORY: Minimum confluence score for BUY/SELL = {DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE}/{DEFAULT_MAX_CONFLUENCE_SCORE} (SSoT)\n"
            "- MANDATORY: Do NOT enter new BTC positions within 4 hours of Sunday 21:00 UTC\n"
            "  (gap risk from forex/commodity market reopening correlating with BTC)\n"
            f'- If you cannot achieve {DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE}/{DEFAULT_MAX_CONFLUENCE_SCORE} confluence, submit WAIT with trigger: "Weekday session"'
        )
        context_blocks.append(("WEEKEND MODE", weekend_override_note))

    performance_context = await self._get_performance_context(session, symbol)
    if performance_context:
        context_blocks.append(("PERFORMANCE HISTORY", performance_context))

    prev_context = await self._fetch_previous_analysis(session, symbol)
    if prev_context:
        context_blocks.append(("PREVIOUS ANALYSIS", prev_context))

    # Tier 3 Layered & Dynamic Memory with Deduplication
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

        mem_mgr = LayeredMemoryManager(self.settings)
        active_regime = await mem_mgr._detect_regime(session)
        core_mem = await mem_mgr.get_core_memory(session)
        symbol_mem = await mem_mgr.get_symbol_memory(session, symbol, regime=active_regime)
        dynamic_lessons = await self._fetch_dynamic_micro_lessons(session, symbol)

        # Deduplicate text lines across memory sources
        seen_lines = set()
        unified_mem_parts = []

        def _append_deduped(header: str, content: str):
            if not content or not content.strip():
                return
            unique_lines = []
            for line in content.splitlines():
                cleaned = line.strip().lower()
                if len(cleaned) > 15 and cleaned in seen_lines:
                    continue
                if len(cleaned) > 15:
                    seen_lines.add(cleaned)
                unique_lines.append(line)
            if unique_lines:
                unified_mem_parts.append(f"### {header}\n" + "\n".join(unique_lines))

        if core_mem:
            _append_deduped("Core Market Regimes & Rules", core_mem)
        if symbol_mem:
            _append_deduped(f"{symbol} Episodic Memory", symbol_mem)
        if dynamic_lessons:
            _append_deduped("Empirical Vetted Lessons", dynamic_lessons)

        if unified_mem_parts:
            context_blocks.append(("LAYERED AI MEMORY & EMPIRICAL LESSONS", "\n\n".join(unified_mem_parts)))
    except Exception as e:
        logger.debug(f"[{symbol}] Layered memory fetch/dedup failed (non-fatal): {e}")

    # H4: Deterministic Ground-Truth Snapshot
    try:
        from monika.application.analysis.validators.market_snapshot import VerifiedMarketSnapshot

        snapshot = await VerifiedMarketSnapshot().compute(symbol, session, as_of=_get_clock().now(), timeframe="H4")
        if snapshot.get("latest_close") is not None:
            context_blocks.append(
                ("VERIFIED MARKET SNAPSHOT (GROUND TRUTH)", f"```json\n{json.dumps(snapshot, indent=2)}\n```")
            )
    except Exception as e:
        logger.debug(f"[{symbol}] Verified market snapshot injection failed (non-fatal): {e}")

    # H5: Quant Active Strategy Signals (System Edge Intelligence)
    quant_regime: Optional[str] = None
    try:
        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
        from monika.application.analysis.strategies.registry import StrategyRegistry

        try:
            regime_info = await classify_market_regime(session, symbol, self.settings, as_of=start_time)
            quant_regime = regime_info.get("regime") if isinstance(regime_info, dict) else None
        except Exception as rc_err:
            logger.debug(f"[{symbol}] Regime classification fallback in context_builder: {rc_err}")
            quant_regime = None

        edge_signals = await StrategyRegistry.evaluate_all(
            session=session,
            symbol=symbol,
            settings=self.settings,
            current_regime=quant_regime,
            as_of=_get_clock().now(),
        )
        valid_edge_signals = [s for s in edge_signals if getattr(s, "valid", False) and getattr(s, "direction", None)]
        if valid_edge_signals:
            edge_lines = [f"Deterministic Quant Alpha Signals for {symbol}:"]
            for s in valid_edge_signals:
                direction = str(s.direction).upper()
                conf = getattr(s, "confidence", 0.0) or 0.0
                sl_str = f" SL={s.stop_loss:.5f}" if s.stop_loss else ""
                tp_str = f" TP={s.take_profit:.5f}" if s.take_profit else ""
                rat = getattr(s, "rationale", "")
                rat_str = f" — {rat}" if rat else ""
                edge_lines.append(f"- [{s.strategy_id}] {direction} (Confidence: {conf:.1%}){sl_str}{tp_str}{rat_str}")
            edge_lines.append(
                "CONFLUENCE GUIDANCE: Align your decision with verified quant edges. "
                "Opposing a high-confidence quant edge requires extraordinary fundamental justification."
            )
            context_blocks.append(("QUANT ALPHA SIGNALS (EDGE STRATEGIES)", "\n".join(edge_lines)))
    except Exception as e:
        logger.debug(f"[{symbol}] Quant edge signals context injection failed (non-fatal): {e}")

    # H6: Institutional Vector Alpha Factor Engine (offloaded off event loop)
    try:
        import pandas as pd

        from monika.application.services.vector_factor_service import VectorFactorService
        from monika.domain.market.market_data_bus import MarketDataBus

        factor_tf = "H1"
        df_bars: Optional[pd.DataFrame] = None
        try:
            bus = MarketDataBus.get_instance()
            df_bars = bus.get_candles_df(symbol, factor_tf, count=150)
        except Exception:
            df_bars = None

        if df_bars is None or len(df_bars) < 15:
            price_rows = (
                await data_port.get_ohlcv_bars(symbol, factor_tf, limit=150, as_of=start_time)
                if data_port is not None
                else []
            )
            if len(price_rows) >= 15:
                sorted_rows = sorted(price_rows, key=lambda r: r["timestamp"])
                df_bars = pd.DataFrame(
                    [
                        {
                            "open": float(r["open"]),
                            "high": float(r["high"]),
                            "low": float(r["low"]),
                            "close": float(r["close"]),
                            "volume": float(r.get("volume") or 0.0),
                        }
                        for r in sorted_rows
                    ]
                )

        if df_bars is not None and len(df_bars) >= 15:
            vf_res = await VectorFactorService.evaluate_async(
                df_bars,
                symbol=symbol,
                regime=quant_regime or "trending",
                top_k=5,
            )
            if vf_res is not None and vf_res.factor_count > 0:
                context_blocks.append(("INSTITUTIONAL ALPHA FACTOR SIGNALS", vf_res.to_prompt_context()))
    except Exception as e:
        logger.debug(f"[{symbol}] Vector factor engine injection failed (non-fatal): {e}")

    if extra_context:
        context_blocks.append(("ADDITIONAL CONTEXT", extra_context))

    if coherence_injection:
        if not extra_context or (
            coherence_injection.strip() not in extra_context
            and f"[SSVP WARNING — {symbol}]" not in extra_context
            and "SSVP CONTEXT MERGE REQUIRED" not in extra_context
        ):
            context_blocks.append(("SSVP CONTEXT DIVERGENCE", coherence_injection))

    return context_blocks
