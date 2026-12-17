# ==============================================================================
# File: analysis/stages/per_asset/runner_mixins/prescreen.py
# Description: Fast pre-screening filter mixin for PerAssetRunner
# ==============================================================================

import logging
import math
from typing import Any, Optional, Tuple

from monika.application.analysis.stages.per_asset.runner_mixins.base import (
    _RunnerComponentBase,
    _get_clock,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.PerAssetStage")

PRESCREEN_SYSTEM_PROMPT = """You are Monika's rapid pre-screening opportunity evaluator.
Your role is to assess whether market conditions, technical volatility, and current regime warrant full in-depth analysis.
Adhere strictly to the required decision rules and schema:
1. Return decision 'YES' if price is within striking distance of strong S/R zones, active volatility, or valid trend setup.
2. Return decision 'NO' if market is closed, risk is paused, momentum is dead (<12 ADX), or extreme uncontrollable volatility exists.
Provide concise, objective evaluations."""


class PrescreenComponent(_RunnerComponentBase):
    """Mixin handling fast LLM pre-screening and price-action momentum filters."""

    async def _run_prescreen(self, session: Any, symbol: str) -> Tuple[bool, str]:
        """
        Penyaringan (prescreen) kilat via Haiku. Menghemat token jika setup sangat tidak layak.
        Returns: (should_analyze: bool, alasan: str)
        """
        data_port = get_analysis_data_port(session)
        macro_port = get_macro_data_port(session)
        vix_row = None  # NEW: always initialized regardless of branch taken
        adx_val: Optional[float] = None  # NEW
        h4_atr_val: Optional[float] = None
        skip_qual: dict = {}
        risk_state: dict = {}
        # === NEW: FORCE-ANALYZE ON PRICE MOVEMENT ===
        try:
            last_analysis_time = self._last_analysis_time.get(symbol)
            if last_analysis_time and data_port is not None:
                now_clk = _get_clock().now()
                bars_now = await data_port.get_ohlcv_bars(symbol, "M15", limit=1, as_of=now_clk)
                price_now = float(bars_now[0]["close"]) if bars_now else None
                bars_then = await data_port.get_ohlcv_bars(symbol, "M15", limit=1, as_of=last_analysis_time)
                price_then = float(bars_then[0]["close"]) if bars_then else None
                atr_row = await data_port.get_latest_indicator(symbol, "H4", "ATR_14")
                if price_now and price_then and atr_row:
                    import json as _j

                    atr_raw = _j.loads(atr_row["value_json"])
                    atr_val = (
                        atr_raw.get("atr", atr_raw.get("value", 0)) if isinstance(atr_raw, dict) else float(atr_raw)
                    )
                    if atr_val and atr_val > 0:
                        h4_atr_val = float(atr_val)
                    if atr_val and abs(price_now - price_then) / atr_val >= 0.75:
                        return (
                            True,
                            f"Pergerakan harga signifikan sejak analisis terakhir "
                            f"({abs(price_now - price_then) / atr_val:.2f}x ATR) — force ANALYZE",
                        )
        except Exception as e:
            logger.debug(f"Price-move prescreen check failed: {e}")

        # === NEW (Phase 3B): SMART RE-ANALYSIS GATE / FLAT-MARKET CHECK ===
        try:
            from datetime import timezone

            open_pos_list = await data_port.get_open_positions(limit=100) if data_port is not None else []
            open_pos = next((p for p in open_pos_list if p.get("symbol") == symbol), None)

            # If open_pos is not None: do NOT skip via flat-market check (always allow analysis to monitor/manage open position).
            if open_pos is None and data_port is not None:
                recent_analyses = await data_port.get_recent_analyses(symbol=symbol, limit=1)
                last_analysis = recent_analyses[0] if recent_analyses else None

                if last_analysis and last_analysis.get("decision") and str(last_analysis["decision"]).lower() == "wait":
                    now_u = _get_clock().now()
                    raw_created = last_analysis.get("created_at") or last_analysis.get("generated_at")
                    if raw_created is not None:
                        created_at = (
                            raw_created.replace(tzinfo=timezone.utc) if raw_created.tzinfo is None else raw_created
                        )
                        age_minutes = (now_u - created_at).total_seconds() / 60.0
                        if 0 <= age_minutes < 60.0:
                            bars_now = await data_port.get_ohlcv_bars(symbol, "M15", limit=1, as_of=now_u)
                            price_now = float(bars_now[0]["close"]) if bars_now else None

                            ref_price = last_analysis.get("price_at_analysis") or price_now
                            if price_now is not None and ref_price is not None:
                                atr_row = await data_port.get_latest_indicator(symbol, "H4", "ATR_14")
                                if atr_row is None:
                                    atr_row = await data_port.get_latest_indicator(symbol, "H4", "ATR")
                                if atr_row is None:
                                    atr_row = await data_port.get_latest_indicator(symbol, "H1", "ATR_14")
                                if atr_row is None:
                                    atr_row = await data_port.get_latest_indicator(symbol, "H1", "ATR")

                                if atr_row:
                                    import json as _j

                                    raw_vj = atr_row["value_json"]
                                    atr_raw = _j.loads(raw_vj) if isinstance(raw_vj, str) else raw_vj
                                    atr_val = (
                                        float(atr_raw.get("atr", atr_raw.get("value", 0)))
                                        if isinstance(atr_raw, dict)
                                        else float(atr_raw)
                                    )
                                    if atr_val and atr_val > 0:
                                        h4_atr_val = float(atr_val)
                                        price_delta = abs(float(price_now) - float(ref_price))
                                        if price_delta / atr_val < 0.25:
                                            return (
                                                False,
                                                f"Quick flat-market check: price moved only {price_delta / atr_val:.2f}x ATR (<0.25x) since WAIT posture {int(age_minutes)}m ago — reusing WAIT posture",
                                            )
        except Exception as e:
            logger.debug(f"Flat-market prescreen check failed: {e}")

        # === QUICK LOCAL PRE-CHECK (no API call) ===
        try:
            from monika.application.calibration.prescreen_calibrator import compute_prescreen_skip_quality

            skip_qual = await compute_prescreen_skip_quality(session)

            local_quality = skip_qual.get("local_heuristic", {})
            local_false_skip_rate = (
                local_quality.get("false_skip_rate_pct", 0) if isinstance(local_quality, dict) else 0
            )

            # If false skip rate is >35%, we disable local deterministic gates so we don't miss trades
            if local_false_skip_rate <= 35:
                import json as _j

                # Quick VIX check (system-level pause threshold)
                vix_row = await macro_port.get_latest_vix() if macro_port is not None else None

                SAFE_HAVEN_SYMBOLS = {"XAUUSD", "USDJPY"}
                clean_sym = str(symbol).strip().upper().replace("/", "")
                if (
                    vix_row
                    and vix_row.get("close") is not None
                    and float(vix_row["close"]) >= 35
                    and clean_sym not in SAFE_HAVEN_SYMBOLS
                ):
                    return (False, f"Quick local check: VIX={float(vix_row['close']):.1f} >= 35 (non-safe-haven pause)")

                # Quick ADX check — extreme ranging
                adx_row = (
                    await data_port.get_latest_indicator(symbol, "D1", "ADX_14") if data_port is not None else None
                )

                if adx_row:
                    adx_data = _j.loads(adx_row["value_json"])
                    raw_adx = adx_data.get("adx") if isinstance(adx_data, dict) else adx_data
                    if raw_adx is not None and not isinstance(raw_adx, bool):
                        cand_adx = float(raw_adx)
                        if math.isfinite(cand_adx) and cand_adx >= 0.0:
                            adx_val = cand_adx
                    if adx_val is not None and adx_val < 10:  # Extremely flat
                        return (False, f"Quick local check: ADX={adx_val:.1f} < 10 (dead market, no signal value)")
            else:
                logger.info(
                    f"[{symbol}] Local prescreen gates bypassed due to high false-skip rate ({local_false_skip_rate}%)"
                )
        except Exception as e:
            logger.debug(f"Quick local pre-check failed (non-fatal): {e}")

        # === NEW P1 (Phase 2.7): Quick Calendar Prescreen ===
        try:
            from datetime import timedelta as _td

            from monika.domain.market.currency_utils import get_symbol_currencies

            sym_currencies = get_symbol_currencies(symbol)
            cal_rows = (
                await macro_port.get_economic_calendar(
                    start_time=_get_clock().now(),
                    end_time=_get_clock().now() + _td(minutes=15),
                    currencies=list(sym_currencies),
                    impacts=["high", "High", "HIGH"],
                    limit=1,
                )
                if macro_port is not None
                else []
            )
            upcoming_cal = cal_rows[0] if cal_rows else None
            if upcoming_cal:
                # Force skip if major news < 15m (harmonized with PreFlightTurnGate)
                return (
                    False,
                    f"Quick local check: High-impact event '{upcoming_cal.get('event_name', '')}' in < 15m. Avoiding entry.",
                )
        except Exception as e:
            logger.debug(f"Prescreen calendar check failed: {e}")

        if not self._prescreen_client:
            return True, "prescreen disabled - no client"

        # Risk state check - lightweight
        try:
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            executor = ToolExecutor(session, settings=self.settings, symbol=symbol)
            risk_state = await executor.execute("get_risk_state", {})
            if risk_state.get("trading_paused"):
                return False, f"Risk state: trading paused ({risk_state.get('pause_reason', 'unknown')})"
        except Exception as exc:
            logger.debug("Prescreen risk_state check skipped: %s", exc)

        # Get minimal context for AI decision
        now_utc = _get_clock().now()
        weekday = now_utc.weekday()
        hour = now_utc.hour

        if weekday >= 5 and symbol not in self.always_open_assets:
            return False, "Market closed (weekend, non-crypto)"

        bias_note = ""
        try:
            llm_quality = skip_qual.get("llm_prescreen", {}) if skip_qual else {}
            llm_false_skip_rate = llm_quality.get("false_skip_rate_pct", 0) if isinstance(llm_quality, dict) else 0
            if llm_false_skip_rate > 35:
                bias_note = (
                    "\nNOTE: Recent calibration shows high false-skip rate. Evaluate strictly on structural proximity "
                    "and volatility evidence: return YES when price is near an active structural POI or momentum "
                    "is expanding; return NO only when confirmed in low-volatility range chop far from structural levels."
                )
        except Exception as e:
            logger.debug(f"Prescreen calibration extraction failed: {e}")

        bias_note_default = (
            "\nEVALUATION MANDATE: Balance opportunity capture against pipeline computational cost. "
            "Return YES if price is within 1.0x H4 ATR of an active structural level (OB/FVG/SR) or has active trend/momentum. "
            "Return NO if market is in dead consolidation, far from structural levels, or lacks directional catalyst."
        )
        bias_note = bias_note if bias_note else bias_note_default

        # --- NEW: Extract nearest_zone_note ---
        nearest_zone_note = "active market structure"
        try:
            now_clk = _get_clock().now()
            bars_close = (
                await data_port.get_ohlcv_bars(symbol, "M15", limit=1, as_of=now_clk) if data_port is not None else []
            )
            last_close = float(bars_close[0]["close"]) if bars_close else None
            if last_close:
                zones = await data_port.get_sr_zones(symbol=symbol, timeframes=["H4"]) if data_port is not None else []
                if zones:
                    nearest = min(
                        zones,
                        key=lambda z: min(
                            abs(float(z["price_high"]) - last_close), abs(float(z["price_low"]) - last_close)
                        ),
                    )
                    dist_pct = (
                        min(
                            abs(float(nearest["price_high"]) - last_close),
                            abs(float(nearest["price_low"]) - last_close),
                        )
                        / last_close
                        * 100
                    )
                    nearest_zone_note = f"{dist_pct:.2f}% from nearest S/R zone (strength={nearest.get('strength')})"
                else:
                    swings = (
                        await data_port.get_swing_points(symbol=symbol, timeframe="H4", limit=4)
                        if data_port is not None
                        else []
                    )
                    if swings:
                        nearest_sw = min(swings, key=lambda s: abs(float(s["price"]) - last_close))
                        dist_pct = abs(float(nearest_sw["price"]) - last_close) / last_close * 100
                        nearest_zone_note = f"{dist_pct:.2f}% from nearest H4 swing {nearest_sw.get('type')}"
                    else:
                        nearest_zone_note = "S/R in calculation; volatility active (H4 ATR ready)"
        except Exception as e:
            logger.debug(f"Prescreen nearest zone check failed: {e}")
        # --- END NEW ---

        PRESCREEN_SCHEMA = {
            "type": "object",
            "properties": {"reason": {"type": "string"}, "decision": {"type": "string", "enum": ["YES", "NO"]}},
            "required": ["reason", "decision"],
        }

        from monika.domain.execution.market_friction import default_friction_for_symbol

        est_spread_pips = float(default_friction_for_symbol(symbol)["spread_pips"])
        adx_label = (
            f"{adx_val:.1f} ({'ranging' if adx_val < 15 else ('trending' if adx_val > 25 else 'weak')})"
            if adx_val is not None
            else "unavailable"
        )
        atr_label = f"{h4_atr_val:.5f}" if h4_atr_val is not None else "unavailable"

        prompt = f"""Quick trading opportunity check for {symbol}. Evaluate whether we should proceed with full Stage 2 analysis.

Context:
- UTC time: {hour}:00, Day: {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][weekday]}
- Asset type: {"24/7 crypto" if symbol in self.always_open_assets else "forex/commodity"}
- VIX: {"normal" if not vix_row else (str(round(float(vix_row["close"]), 1)) + (" HIGH" if float(vix_row["close"]) > 22 else " NORMAL"))}
- ADX: {adx_label}
- H4 ATR: {atr_label} | Est. Spread: {est_spread_pips:.2f} pips
- Risk state: {"PAUSED" if risk_state and risk_state.get("trading_paused") else "ACTIVE"}
- Proximity: {nearest_zone_note}

Rule:
- Return YES if price is within 1.0% of a strong S/R zone (strength>=3) OR within 1.0x ATR H4 OR standard risk/vix conditions hold.
- Return NO if: Risk paused OR market closed OR ADX dead (<12) OR VIX extreme (>35).{bias_note}
"""

        try:
            if hasattr(self._prescreen_client, "thinking_budget"):
                self._prescreen_client.thinking_budget = 0
            if hasattr(self._prescreen_client, "thinking_level"):
                self._prescreen_client.thinking_level = "none"
            from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
            from monika.core.primitives.decision_primitives import build_prescreen_questions

            prescreen_decision_q = build_prescreen_questions(symbol)
            padded_system_prompt = PromptCompiler.compile_role_system_prompt(
                PRESCREEN_SYSTEM_PROMPT,
                task_role="stage2_prescreen",
                client=self._prescreen_client,
                settings=getattr(self, "settings", None),
                force_anchor_for_capable=True,
            )

            resp = await self._prescreen_client.classify_json(
                prompt=prompt,
                system_prompt=padded_system_prompt,
                schema=PRESCREEN_SCHEMA,
                decision_questions=prescreen_decision_q,
                temperature=0.0,
            )
            if resp and "reason" not in resp and "opportunity_score" in resp:
                resp["reason"] = f"opportunity_score={resp['opportunity_score']}"
            if resp and resp.get("decision") == "YES":
                return True, resp.get("reason", "")[:80]
            elif resp and resp.get("decision") == "NO":
                # --- NEW: BYPASS PRESCREEN ONLY IF FRESH BREAKING CATALYST OR EXPLICIT MACRO DRIVER ---
                try:
                    from datetime import timedelta

                    from monika.application.protocol.context_coherence import SYMBOL_CURRENCY_MAP

                    pair_info = SYMBOL_CURRENCY_MAP.get(symbol, {})
                    base_c, quote_c = pair_info.get("base"), pair_info.get("quote")
                    now_clk = _get_clock().now()
                    if base_c and quote_c and macro_port is not None:
                        is_commodity_or_crypto = any(
                            k in symbol.upper() for k in ("XAU", "XTI", "XBR", "BTC", "ETH", "SOL", "GOLD", "OIL")
                        )
                        breaking_rows = await macro_port.get_news_items_window(
                            start_time=now_clk - timedelta(minutes=60),
                            end_time=now_clk,
                            impacts=["BREAKING"],
                        )
                        recent_breaking = next(
                            (
                                r
                                for r in breaking_rows
                                if base_c in (r.get("currency_tags") or "")
                                or (not is_commodity_or_crypto and quote_c in (r.get("currency_tags") or ""))
                            ),
                            None,
                        )
                        if recent_breaking:
                            logger.info(
                                f"[{symbol}] Prescreen returned NO, but bypassing due to recent BREAKING news catalyst"
                            )
                            return True, "forced_by_macro_override_breaking_news"

                    brief = (
                        await data_port.get_latest_fundamental_brief(as_of=now_clk) if data_port is not None else None
                    )
                    if brief and brief.get("confidence") and brief["confidence"] >= 0.85:
                        matrix = brief.get("per_asset_macro_matrix")
                        if not matrix and brief.get("structured_json"):
                            try:
                                import json

                                b_data = json.loads(brief["structured_json"])
                                matrix = b_data.get("per_asset_macro_matrix", {})
                            except Exception:
                                matrix = {}
                        matrix = matrix or {}
                        sym_entry = matrix.get(symbol) or matrix.get(symbol.replace("/", ""))
                        if sym_entry and sym_entry.get("tactical_catalyst"):
                            logger.info(
                                f"[{symbol}] Prescreen returned NO, but bypassing due to high conviction macro catalyst ({brief['confidence']:.2f})"
                            )
                            return True, "forced_by_macro_override_tactical_catalyst"
                except Exception as e:
                    logger.debug(f"[{symbol}] Override check failed: {e}")
                # --- END NEW ---
                return False, resp.get("reason", "")[:80]
            else:
                logger.warning(f"[Prescreen][{symbol}] Ambiguous LLM response ({resp!r}); failing closed.")
                return False, "prescreen ambiguous - fail closed"
        except Exception as e:
            logger.warning(f"[Prescreen][{symbol}] Prescreen error ({e}); failing closed.")
            return False, f"prescreen error - fail closed: {str(e)[:40]}"


PrescreenMixin = PrescreenComponent
