# ==============================================================================
# File: analysis/stage2_prefetcher.py
# ==============================================================================

"""
Stage 2 Data Bundler (Prefetcher).

Fungsi: Menarik data teknikal dasar (SMC, OHLCV, dll.) sebelum AI Stage 2 berjalan.
Tujuan: Menghemat token & waktu dengan mengubah belasan panggilan tool menjadi satu teks ringkasan (bundle).
"""

import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler


import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.confluence_calculator import (
    calculate_confluence,
    calculate_priced_in_subscores,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    get_prompt_compressor_factory,
    get_write_session_scope,
    resolve_task_client_or_fallback,
)

logger = logging.getLogger("TradingAgent.Stage2Prefetcher")

# Tool yang akan di pre-fetch
# Ini mencakup alur Tahap 2 standar yang biasanya dipanggil manual oleh model
STANDARD_FETCH_TASKS = [
    ("get_fundamental_brief", {}),
    ("get_market_session", {}),
    ("get_dxy", {"days_back": 5}),
    ("get_vix", {"days_back": 5}),
    ("get_open_positions", {}),
    ("get_risk_state", {}),
    ("get_economic_calendar", {"impact_filter": "high_and_medium", "hours_ahead": 48, "hours_behind": 12}),
    ("get_interest_rates", {}),
    ("get_fedwatch_probabilities", {}),
    ("get_bond_yield_spreads", {}),
]

SYMBOL_FETCH_TASKS = [
    # (tool_name, extra_inp) — symbol will be injected
    ("get_technical_indicators", {"timeframe": "D1"}),
    ("get_technical_indicators", {"timeframe": "H4"}),
    ("get_technical_indicators", {"timeframe": "H1"}),
    ("get_technical_indicators", {"timeframe": "M15"}),
    ("get_atr", {"timeframe": "H4"}),
    ("get_price_history", {"timeframe": "H4", "limit": 12}),
    ("get_price_history", {"timeframe": "H1", "limit": 10}),
    ("get_price_history", {"timeframe": "M15", "limit": 8}),
    ("get_swing_points", {"timeframe": "D1", "limit": 4}),
    ("get_swing_points", {"timeframe": "H4", "limit": 6}),
    ("get_swing_points", {"timeframe": "M15", "limit": 6}),
    ("get_structure_breaks", {"timeframe": "D1"}),
    ("get_structure_breaks", {"timeframe": "H4"}),
    ("get_structure_breaks", {"timeframe": "M15"}),
    ("get_smc_zones", {"timeframe": "H4"}),
    ("get_smc_zones", {"timeframe": "M15"}),
    ("get_fibonacci_levels", {"timeframe": "H4"}),
    ("get_liquidity_sweep_context", {}),
    ("get_macro_bias_score", {}),
    ("get_volume_profile_context", {}),
    ("get_volatility_regime", {"timeframe": "H4"}),
    ("get_daily_range_context", {}),
]


_SKIP_RAW_BUNDLE_KEYS = frozenset(
    {
        "timesfm_forecast",
        "user_chart_workspace",
        "user_chart_vision_image",
        "multi_tf_vision_image",
        "stage2_bundle",
        "get_order_flow",
    }
)


def _compress_price_history_section(text: str, keep_bars: int = 10) -> str:
    """Compress OHLCV section to last N bars."""
    lines_list = text.split("\n")
    in_price_section = False
    other_lines: List[str] = []
    price_data_lines: List[str] = []
    for line in lines_list:
        if "── GET PRICE HISTORY" in line.upper():
            in_price_section = True
            other_lines.append(line)
            price_data_lines = []
        elif in_price_section and line.startswith("──"):
            if price_data_lines:
                header = price_data_lines[0]
                kept = price_data_lines[-keep_bars:] if len(price_data_lines) > keep_bars else price_data_lines
                other_lines.extend([header] + kept)
            in_price_section = False
            price_data_lines = []
            other_lines.append(line)
        elif in_price_section:
            price_data_lines.append(line)
        else:
            other_lines.append(line)
    return "\n".join(other_lines)


def _format_order_flow_microstructure_lines(symbol: str, data: Dict[str, Any]) -> List[str]:
    """Render typed Stage2Bundle order-flow and Rust microstructure section."""
    from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle

    bundle_dto = data.get("stage2_bundle")
    if not isinstance(bundle_dto, Stage2Bundle):
        bundle_dto = Stage2Bundle.from_raw_tools(symbol, data)
    of_mode = bundle_dto.order_flow_mode or "unavailable"
    out = ["── ORDER FLOW & MICROSTRUCTURE ──"]
    if (
        of_mode == "unavailable"
        and bundle_dto.kyle_lambda is None
        and bundle_dto.amihud_illiquidity is None
        and bundle_dto.roll_spread is None
    ):
        out.append("Mode: unavailable")
        return out
    out.append(
        f"Mode: {of_mode} | OBI: {bundle_dto.orderbook_imbalance} | CVD: {bundle_dto.cvd} | VPIN: {bundle_dto.vpin}"
    )
    out.append(
        f"Kyle Lambda: {bundle_dto.kyle_lambda} | Amihud Illiquidity: {bundle_dto.amihud_illiquidity} | Roll Spread: {bundle_dto.roll_spread}"
    )
    out.append("")
    return out


async def _stage2_report__format_bundle_report(
    self: "Stage2DataBundler",
    *,
    symbol: str,
    data: Dict[str, Any],
    lines: List[str],
    cot_code: Optional[str],
    effective_read_only: bool,
    fetch_errors: List[str],
) -> tuple[str, dict]:
    now = clock.now()
    ts = now.strftime("%Y-%m-%d %H:%M UTC")
    ws_bundle_summary = data.get("user_chart_workspace")
    if isinstance(ws_bundle_summary, dict) and ws_bundle_summary.get("formatted_report"):
        lines.append(
            f"── USER-CONFIGURED CHART & INDICATOR WORKSPACE ──\n{str(ws_bundle_summary['formatted_report']).strip()}"
        )
        lines.append("")

    raw_atr_h4 = data.get("get_atr_H4") or data.get("get_atr")
    atr_h4_val: Optional[float] = None
    if isinstance(raw_atr_h4, dict):
        cand_atr = raw_atr_h4.get("atr") or raw_atr_h4.get("value")
        if isinstance(cand_atr, (int, float)) and float(cand_atr) > 0:
            atr_h4_val = float(cand_atr)
    elif isinstance(raw_atr_h4, (int, float)) and float(raw_atr_h4) > 0:
        atr_h4_val = float(raw_atr_h4)

    raw_drc = data.get("get_daily_range_context")
    if isinstance(raw_drc, dict) and "error" not in raw_drc and atr_h4_val and atr_h4_val > 0:
        prec = self.get_symbol_precision(symbol)
        orig_sl_max = float(raw_drc.get("target_sl_max_distance", 0.0))
        eff_sl_max = max(orig_sl_max, round(1.25 * atr_h4_val, prec))
        if eff_sl_max > orig_sl_max:
            raw_drc["atr_harmonized"] = True
            raw_drc["target_tp_min_distance"] = round(
                max(float(raw_drc.get("target_tp_min_distance", 0.0)), round(1.50 * atr_h4_val, prec)),
                6,
            )
        eff_tp_max = max(float(raw_drc.get("target_tp_max_distance", 0.0)), round(1.65 * eff_sl_max, prec))
        raw_drc["target_sl_max_distance"] = round(eff_sl_max, 6)
        raw_drc["target_tp_max_distance"] = round(eff_tp_max, 6)

    for key, value in data.items():
        if key in _SKIP_RAW_BUNDLE_KEYS:
            continue  # Formatted cleanly in dedicated blocks or multimodal image pipeline
        label = key.upper().replace("_", " ")
        lines.append(f"── {label} ──")
        if "GET PRICE HISTORY" in label:
            lines.append(self._compress_history(value, symbol))
        elif "GET TECHNICAL INDICATORS" in label:
            lines.append(self._format_technical_readable(value))
        elif "GET ECONOMIC CALENDAR" in label:
            lines.append(self._format_calendar_compact(value, symbol))
        elif "SMC ZONES" in label:
            lines.append(self._format_smc_compact(value))
        elif "STRUCTURE BREAKS" in label:
            lines.append(self._format_structure_breaks_compact(value))
        elif "SWING POINTS" in label:
            lines.append(self._format_swing_points_compact(value))
        elif "GET FUNDAMENTAL BRIEF" in label and isinstance(value, dict):
            matrix = value.get("per_asset_macro_matrix", {})
            sym_ctx = matrix.get(symbol) or matrix.get(symbol.replace("/", ""))
            if sym_ctx:
                lines.append(f"🎯 TARGET SYMBOL MACRO ANCHOR ({symbol}):")
                lines.append(
                    f"  • Bias: {sym_ctx.get('directional_bias', '').upper()} (Confidence: {sym_ctx.get('confidence')})"
                )
                lines.append(f"  • Structural Driver: {sym_ctx.get('structural_driver')}")
                lines.append(f"  • Tactical Catalyst: {sym_ctx.get('tactical_catalyst')}")
                lines.append(f"  • Invalidation: {sym_ctx.get('invalidation_level')}")
                pi_score = value.get("asset_priced_in_scores", {}).get(symbol)
                if pi_score is not None:
                    lines.append(f"  • Asset Priced-In Score: {pi_score}/10")
                lines.append("")
            lines.append(self._compress_json(value))
        else:
            lines.append(self._compress_json(value))
        lines.append("")

    if fetch_errors:
        lines.append("── FAILED FETCHES (call these tools manually if needed) ──")
        lines.extend(f"  • {e}" for e in fetch_errors)
        lines.append("")

    cot_msg = ", get_cot_report" if cot_code and "cot_report" in data else ""
    # Build explicit allowed/blocked tool list
    always_allowed = ["get_news_items", "get_economic_calendar"]
    asset_specific_allowed = []
    if symbol in ("XTIUSD", "XBRUSD") and "eia_oil_inventory" not in data:
        asset_specific_allowed.append("get_eia_oil_inventory (MANDATORY for oil analysis)")

    failed_tools_allowed = [e.split(":")[0].strip() for e in fetch_errors] if fetch_errors else []

    all_allowed = always_allowed + asset_specific_allowed + failed_tools_allowed

    eia_blocked = ", get_eia_oil_inventory" if "eia_oil_inventory" in data else ""
    stablecoin_blocked = ", get_stablecoin_liquidity" if "stablecoin_liquidity" in data else ""
    lines.append(f"""
# EFFICIENCY PROTOCOL — READ BEFORE CALLING ANY TOOL

ALLOWED TOOLS (not in bundle):
{chr(10).join(f"  - {t}" for t in all_allowed)}

DO NOT CALL — DATA ALREADY LOADED ABOVE:
  - get_fundamental_brief, get_market_session, get_dxy, get_vix
  - get_open_positions, get_risk_state, get_technical_indicators
  - get_atr, get_price_history, get_smc_zones, get_structure_breaks
  - get_swing_points, get_fibonacci_levels{cot_msg}{f", get_fear_greed_index, get_funding_rate, get_retail_sentiment" if symbol == "BTCUSD" else ""}{stablecoin_blocked}{f", get_retail_sentiment" if symbol in ("EURUSD", "GBPUSD", "AUDUSD", "USDJPY", "XAUUSD") else ""}{f", get_fxssi_sentiment" if symbol in ("XTIUSD", "XBRUSD") else ""}{eia_blocked}

Calling blocked tools wastes tokens on duplicate data and reduces analysis time budget.
""")

    # Inject computed confluence potential
    try:
        calc_res = await calculate_confluence(self.executor.session, symbol, settings=self.executor.settings)
        lines.append("── COMPUTED CONFLUENCE SCORE (PRE-HOC) ──")
        lines.append(f"Base BUY potential score: {calc_res.get('buy_potential_score', 0)}")
        lines.append(f"Base SELL potential score: {calc_res.get('sell_potential_score', 0)}")
        lines.append(f"Reference entry price for potential: {calc_res.get('reference_price', 0)}")
        lines.append(
            "NOTE: This is an unbracketed baseline (excludes R:R bonus +1, ADR target bonus +1, and specific execution geometry). An unbracketed baseline of 3-5 routinely achieves an effective score of 7-9 upon selecting valid SL/TP brackets and confirmed setup factors. Do NOT default to WAIT based solely on this baseline."
        )
        lines.append("")

        # Inject priced-in subscores
        pi_scores = await calculate_priced_in_subscores(self.executor.session, symbol)
        data["priced_in_subscores"] = pi_scores
        data["confluence_precompute"] = calc_res

        try:
            from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context

            try:
                adr_ctx = await compute_daily_range_context(
                    self.executor.session, symbol, self.executor.settings, atr_h4=atr_h4_val
                )
            except TypeError:
                adr_ctx = await compute_daily_range_context(self.executor.session, symbol, self.executor.settings)
            if "error" not in adr_ctx:
                if atr_h4_val and atr_h4_val > 0:
                    prec = self.get_symbol_precision(symbol)
                    orig_sl_max = float(adr_ctx.get("target_sl_max_distance", 0.0))
                    eff_sl_max = max(
                        orig_sl_max,
                        round(1.25 * atr_h4_val, prec),
                    )
                    if eff_sl_max > orig_sl_max:
                        adr_ctx["atr_harmonized"] = True
                        adr_ctx["target_tp_min_distance"] = round(
                            max(
                                float(adr_ctx.get("target_tp_min_distance", 0.0)),
                                round(1.50 * atr_h4_val, prec),
                            ),
                            6,
                        )
                    eff_tp_max = max(
                        float(adr_ctx.get("target_tp_max_distance", 0.0)),
                        round(1.65 * eff_sl_max, prec),
                    )
                    adr_ctx["target_sl_max_distance"] = round(eff_sl_max, 6)
                    adr_ctx["target_tp_max_distance"] = round(eff_tp_max, 6)
                is_harmonized = bool(adr_ctx.get("atr_harmonized"))
                sl_pct_cfg = float(
                    self.executor.settings.get("trading", {}).get("risk", {}).get("intraday_max_sl_adr_pct", 0.75)
                )
                tp_band_label = "(Harmonized w/ H4 ATR floor)" if is_harmonized else "(40%-90% of ADR)"
                sl_max_label = "(Harmonized w/ H4 ATR floor)" if is_harmonized else f"({sl_pct_cfg * 100:.0f}% of ADR)"
                lines.append("── DAILY RANGE CONTEXT (ADR) — MANDATORY INTRADAY TP/SL TARGET BAND ──")
                lines.append(f"{adr_ctx['lookback_days']}-day ADR: {adr_ctx['adr']:.5f}")
                lines.append(
                    f"Today's range so far: {adr_ctx['today_range_so_far']:.5f} ({adr_ctx['today_range_pct_of_adr']:.0%} of ADR)"
                )
                lines.append(
                    f"Room remaining today: {adr_ctx['room_remaining_pct']:.0%} ({adr_ctx['session_recommendation']})"
                )
                lines.append(
                    f"MANDATORY TP distance band: {adr_ctx['target_tp_min_distance']:.5f} to {adr_ctx['target_tp_max_distance']:.5f} {tp_band_label}"
                )
                lines.append(f"MANDATORY SL max distance: {adr_ctx['target_sl_max_distance']:.5f} {sl_max_label}")
                lines.append(
                    "Your submit_asset_analysis call will be REJECTED if TP falls outside this band or SL exceeds the max."
                )
                lines.append("")
                data["daily_range_context"] = adr_ctx
            else:
                lines.append(f"── DAILY RANGE CONTEXT (ADR) — UNAVAILABLE ({adr_ctx.get('error')}) ──")
                lines.append("ADR-band gating skipped this cycle; standard ATR-based SL sizing still applies.")
                lines.append("")
        except Exception as e:
            logger.error(f"Failed to compute daily range context for {symbol}: {e}")

        # TimesFM 3.0 Statistical Distribution Block
        if "timesfm_forecast" in data and data["timesfm_forecast"]:
            tfm = data["timesfm_forecast"]
            q_dict = tfm.get("quantiles", {})
            q10 = round(q_dict["q10"][-1], 5) if ("q10" in q_dict and q_dict["q10"]) else "N/A"
            q50 = round(q_dict["q50"][-1], 5) if ("q50" in q_dict and q_dict["q50"]) else "N/A"
            q90 = round(q_dict["q90"][-1], 5) if ("q90" in q_dict and q_dict["q90"]) else "N/A"
            lines.append("── GOOGLE TIMESFM 3.0 MULTIVARIATE STATISTICAL DISTRIBUTION (24H) ──")
            lines.append(
                f"Expected 24h Range: {tfm.get('expected_range')} | Volatility Expansion: {tfm.get('volatility_expansion_ratio')}x"
            )
            lines.append(
                f"Quantile Skew: {tfm.get('quantile_skew')} | Key Distribution Bounds (Q10/Q50/Q90): {q10} / {q50} / {q90}"
            )
            lines.append(
                "MANDATORY GROUNDING: Proposed TP must be statistically reachable (BUY TP <= Q90, SELL TP >= Q10)."
            )
            lines.append("")

        # Historical Pattern Similarity Screening Block
        try:
            ps_cfg = self.settings.get("pattern_similarity", {})
            if ps_cfg.get("enabled", True) and ps_cfg.get("inject_to_prefetch", True):
                from monika.application.services.pattern_similarity import PatternSimilarityEngine

                pattern_client = resolve_task_client_or_fallback(
                    "pattern_context_verifier",
                    self.settings,
                    fallback=getattr(self.executor, "llm_client", None),
                )
                ps_engine = PatternSimilarityEngine(session=self.executor.session, settings=self.settings)
                ps_result = await ps_engine.screen(symbol=symbol, llm_client=pattern_client)

                if ps_result:
                    lines.append(ps_result.format_for_prompt())
                    lines.append("")
                    data["pattern_similarity"] = ps_result

                    if not effective_read_only and (
                        ps_result.has_significant_results() or ps_result.overall_bias != "neutral"
                    ):
                        cache_payload = {
                            "symbol": symbol,
                            "screened_at": ps_result.screening_timestamp,
                            "overall_bias": ps_result.overall_bias,
                            "confidence": ps_result.confidence,
                            "consensus_bullish_pct": ps_result.consensus_bullish_pct,
                            "consensus_bearish_pct": ps_result.consensus_bearish_pct,
                            "has_timeframe_conflict": ps_result.has_timeframe_conflict,
                            "significant_timeframes_json": json.dumps(ps_result.significant_timeframes),
                            "per_timeframe_json": json.dumps(
                                {
                                    tf: {
                                        "match_count": res.match_count,
                                        "avg_similarity": res.avg_similarity,
                                        "bias": res.statistics.directional_bias,
                                        "p_value": res.statistics.p_value,
                                    }
                                    for tf, res in ps_result.per_timeframe.items()
                                }
                            ),
                        }
                        async with get_write_session_scope() as write_sess:
                            write_port = get_analysis_data_port(write_sess)
                            if write_port is not None:
                                await write_port.save_pattern_screening_cache(cache_payload)
        except Exception as e:
            logger.debug(f"Failed to prefetch pattern similarity for {symbol}: {e}")

        lines.append("── AUTOMATED PRICED-IN SUBSCORES ──")
        lines.append(f"Method 1 (FedWatch): {pi_scores['fedwatch']}/3")
        lines.append(f"Method 2 (COT Extreme): {pi_scores['cot']}/3")
        lines.append(f"Method 3 (Price vs ATR Momentum): {pi_scores['momentum']}/3")
        lines.append(f"Total Automated Score: {pi_scores['total_auto']}/9")
        lines.append(
            "INSTRUCTION: For your final `priced_in_score`, take this Total Automated Score and add Method 4 (News Saturation) based on get_news_items:"
        )
        lines.append(
            "  Method 4 score: +2 if heavy saturation (5+ headlines on same theme), +1 if moderate (2-4 headlines), 0 if low/none."
        )
        lines.append("  Final priced_in_score = Total Automated Score + Method 4 score (min 1, max 10).")
        lines.append("")

        # Persist automated PI score for enforcement in tool_executor (skip during read-only/backtest runs)
        if not effective_read_only:
            try:
                auto_pi_key = f"auto_pi_score_{symbol}"
                auto_pi_data = json.dumps(
                    {
                        "total_auto": pi_scores["total_auto"],
                        "breakdown": {
                            "fedwatch": pi_scores["fedwatch"],
                            "cot": pi_scores["cot"],
                            "momentum": pi_scores["momentum"],
                        },
                        "computed_at": datetime.now(timezone.utc).isoformat(),
                        "symbol": symbol,
                    }
                )
                async with get_write_session_scope() as write_sess:
                    write_port = get_analysis_data_port(write_sess)
                    if write_port is not None:
                        await write_port.set_system_config(auto_pi_key, auto_pi_data)
            except Exception as e:
                logger.warning(f"[{symbol}] Failed to persist auto-PI score: {e}")
    except Exception as e:
        logger.error(f"Failed to calculate pre-hoc confluence: {e}")
        try:
            if self.executor and hasattr(self.executor, "session") and self.executor.session:
                await self.executor.session.rollback()
        except Exception as exc:
            logger.debug("Stage2Report session rollback skipped (primary path): %s", exc)

    # Inject alpha lessons
    try:
        mem_port = get_memory_store_port(self.executor.session)
        all_lessons = await mem_port.get_recent_reflections(symbol=symbol, limit=12) if mem_port is not None else []
        recent_lessons = [
            rl for rl in all_lessons if rl.get("alpha_lesson") and rl.get("status") in (None, "resolved")
        ][:3]
        if recent_lessons:
            data["recent_alpha_lessons"] = [rl["alpha_lesson"] for rl in recent_lessons if rl.get("alpha_lesson")]
            lines.append("── RECENT ALPHA LESSONS ──")
            for rl in recent_lessons:
                resolved_at = rl.get("resolved_at")
                created_at = rl.get("created_at")
                date_str = (
                    resolved_at.strftime("%Y-%m-%d")
                    if resolved_at
                    else (created_at.strftime("%Y-%m-%d") if created_at else "Recent")
                )
                alpha_ret = rl.get("alpha_return")
                alpha_str = f"{alpha_ret:.2f}%" if alpha_ret is not None else "N/A"
                bench_name = rl.get("benchmark_name")
                bench_str = f" vs {bench_name}" if bench_name else ""
                lines.append(f"[{date_str}] Alpha: {alpha_str}{bench_str}")
                lines.append(f"Lesson: {rl['alpha_lesson']}")
            lines.append("")
    except Exception as e:
        logger.error(f"Failed to fetch alpha lessons: {e}")
        try:
            if self.executor and hasattr(self.executor, "session") and self.executor.session:
                await self.executor.session.rollback()
        except Exception as exc:
            logger.debug("Stage2Report session rollback skipped (primary path): %s", exc)

    # Quantitative Playbook Signal Screener (Pillar 1: Institutional Screener)
    try:
        from monika.domain.market.playbook_screener import PlaybookScreener

        h1_data = data.get("get_price_history_H1", {})
        h1_bars = (
            h1_data.get("bars", []) if isinstance(h1_data, dict) else (h1_data if isinstance(h1_data, list) else [])
        )
        if not h1_bars:
            h4_data = data.get("get_price_history_H4", {})
            h1_bars = (
                h4_data.get("bars", []) if isinstance(h4_data, dict) else (h4_data if isinstance(h4_data, list) else [])
            )

        h1_tech = data.get("get_technical_indicators_H1", {})
        h1_indicators = h1_tech.get("indicators", h1_tech) if isinstance(h1_tech, dict) else {}

        macro_bias = None
        if isinstance(data.get("get_fundamental_brief"), dict):
            macro_bias = data.get("get_fundamental_brief", {}).get("macro_bias")

        cooldown_set = set()
        try:
            from monika.application.analysis.memory.playbook_lifecycle import (
                PlaybookLifecycleManager,
                PlaybookState,
            )

            plm = PlaybookLifecycleManager()
            for pb_name, pb_meta in plm.list_all_playbooks().items():
                if getattr(pb_meta, "state", None) in (PlaybookState.STALE, PlaybookState.ARCHIVED):
                    cooldown_set.add(pb_name)
        except Exception as plm_err:
            logger.debug(f"[{symbol}] Failed to read playbook cooldown state (non-fatal): {plm_err}")

        screening_report = PlaybookScreener.screen(
            symbol=symbol,
            bars=h1_bars,
            indicators=h1_indicators,
            now_utc=now,
            macro_regime=macro_bias,
            cooldown_playbooks=cooldown_set,
        )
        data["playbook_screening"] = screening_report
        if screening_report.active_signals:
            data["active_playbook_id"] = screening_report.active_signals[0].playbook_name

        lines.append(screening_report.format_for_prompt())
        lines.append("")
    except Exception as pb_screen_err:
        logger.debug(f"[{symbol}] Playbook screener execution non-fatal: {pb_screen_err}")

    lines.extend(_format_order_flow_microstructure_lines(symbol, data))

    # Inject snapshot timestamp into bundle tail metadata
    lines.append(f"── BUNDLE METADATA ──\nData snapshot time: {ts}\n")

    # Pengecekan ukuran memori (token limit protection):
    raw_bundle = "\n".join(lines)

    max_bundle_chars = 14000
    if hasattr(self, "executor") and hasattr(self.executor, "settings") and self.executor.settings:
        max_bundle_chars = self.executor.settings.get("analysis", {}).get("stage2_max_bundle_chars", 14000)

    if len(raw_bundle) > max_bundle_chars:
        dropped_sections = []
        logger.info(
            f"[{symbol}] Bundle size {len(raw_bundle)} chars exceeds threshold ({max_bundle_chars}). Compressing..."
        )

        # Priority: Remove price history bars first (most verbose), keep SMC zones 100% intact
        # Step 1: Compress price history to last 10 bars instead of 30 (and drop no-op unavailable DOM stub)
        raw_bundle = _compress_price_history_section("\n".join(lines), keep_bars=10).replace(
            "── ORDER FLOW & MICROSTRUCTURE ──\nMode: unavailable\n", ""
        )
        dropped_sections.append("price_history (dikompresi ke 10 bar terakhir)")

        # Step 2: Jika masih terlalu besar, remove retail sentiment (less critical than SMC structure)
        if len(raw_bundle) > max_bundle_chars:
            raw_bundle_lines = raw_bundle.split("\n")
            filtered_lines = [
                l
                for l in raw_bundle_lines
                if not any(x in l.upper() for x in ["RETAIL SENTIMENT", "FXSSI", "BINANCE SENTIMENT"])
            ]
            raw_bundle = "\n".join(filtered_lines)
            dropped_sections.append("retail/FXSSI/Binance sentiment (dihapus)")

        # Step 3: Jika masih terlalu besar, pangkas recent news ke 4 headline teratas
        if len(raw_bundle) > max_bundle_chars:

            def compress_news_section(text: str) -> str:
                lines_list = text.split("\n")
                in_news = False
                news_lines = []
                res_lines = []
                for line in lines_list:
                    if "── RECENT NEWS" in line.upper():
                        in_news = True
                        res_lines.append(line)
                        news_lines = []
                    elif in_news and line.startswith("──"):
                        if news_lines:
                            try:
                                import json

                                news_data = json.loads("\n".join(news_lines))
                                if isinstance(news_data, dict) and "items" in news_data:
                                    news_data["items"] = news_data["items"][:4]
                                    news_data["count"] = len(news_data["items"])
                                    res_lines.append(json.dumps(news_data, separators=(",", ":")))
                                else:
                                    res_lines.extend(news_lines[:5])
                            except Exception:
                                res_lines.extend(news_lines[:5])
                        in_news = False
                        news_lines = []
                        res_lines.append(line)
                    elif in_news:
                        news_lines.append(line)
                    else:
                        res_lines.append(line)
                return "\n".join(res_lines)

            raw_bundle = compress_news_section(raw_bundle)
            dropped_sections.append("recent news (dipangkas ke 4 headline teratas)")

        # Step 4: Last resort - remove D1 swing points (H4 swing points dan SMC zones TETAP UTUH)
        if len(raw_bundle) > max_bundle_chars:
            raw_bundle_lines = raw_bundle.split("\n")
            filtered_lines = [l for l in raw_bundle_lines if "SWING POINTS D1" not in l.upper()]
            raw_bundle = "\n".join(filtered_lines)
            dropped_sections.append("swing points D1 (dihapus total)")

        raw_bundle += (
            f"\n\n[PERINGATAN] BUNDLE COMPRESSION NOTICE: Bagian berikut dipotong/dihapus karena batas ukuran: "
            f"{', '.join(dropped_sections)}. Jika data ini krusial untuk keputusanmu, panggil tool "
            f"terkait secara manual sebelum submit.\n"
        )

        # NOTE: Hard warning only if bundle is extremely large (> 200000 chars)
        if len(raw_bundle) > 200000:
            logger.warning(
                f"[{symbol}] Bundle unusually large ({len(raw_bundle)} chars) after compression — proceeding anyway"
            )

    bundle = raw_bundle
    try:
        compressor_cls = get_prompt_compressor_factory()
        if compressor_cls is not None:
            compressor = compressor_cls(self.executor.settings if hasattr(self, "executor") else self.settings)
            bundle = compressor.compress_stage2_bundle(bundle, symbol=symbol, max_tokens=16000)
    except Exception as exc:
        logger.debug("Stage2Report bundle compression skipped for %s: %s", symbol, exc)
    logger.info(f"[{symbol}] Stage2 bundle ready: {len(data)} datasets, {len(bundle)} chars")
    return bundle, data
