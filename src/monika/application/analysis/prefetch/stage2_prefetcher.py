# ==============================================================================
# File: analysis/stage2_prefetcher.py
# ==============================================================================

"""
Stage 2 Data Bundler (Prefetcher).

Fungsi: Menarik data teknikal dasar (SMC, OHLCV, dll.) sebelum AI Stage 2 berjalan.
Tujuan: Menghemat token & waktu dengan mengubah belasan panggilan tool menjadi satu teks ringkasan (bundle).
"""

import asyncio
import base64
import logging
import math
from pathlib import Path
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.stages.per_asset.bundle_dto import Stage2Bundle
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.runtime_ports import (
    get_timesfm_engine,
)

logger = logging.getLogger("TradingAgent.Stage2Prefetcher")

DEFAULT_SHARED_CACHE_TTL_SECONDS = 1800.0

# Canonical single-source Stage 2 prefetch schema
STAGE2_FETCH_SCHEMA: dict[str, tuple[tuple[str, dict[str, Any]], ...]] = {
    "standard": (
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
    ),
    "symbol": (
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
    ),
}

STANDARD_FETCH_TASKS = list(STAGE2_FETCH_SCHEMA["standard"])
SYMBOL_FETCH_TASKS = list(STAGE2_FETCH_SCHEMA["symbol"])


from monika.application.analysis.prefetch.stage2_formatters import _Stage2FormattersComponent
from monika.application.analysis.prefetch.stage2_report import _stage2_report__format_bundle_report


class Stage2DataBundler(_Stage2FormattersComponent):
    """Pre-fetches and formats all Stage 2 data into a compact structured report."""

    def _prepare_shared_global_cache(self, cycle_id: Optional[str], cache_ttl_seconds: float, now_ts: float) -> dict:
        if not hasattr(self, "_shared_global_cache"):
            self._shared_global_cache = {}
        cached_cycle = getattr(self, "_shared_global_cache_cycle_id", None)
        cached_at = float(getattr(self, "_shared_global_cache_at", 0.0) or 0.0)
        cache_expired = (cycle_id is not None and cached_cycle != cycle_id) or (
            cached_at > 0.0 and (now_ts - cached_at) > max(0.0, float(cache_ttl_seconds))
        )
        if cache_expired:
            self._shared_global_cache = {}
        return self._shared_global_cache

    async def _hydrate_order_flow_and_bundle(self, symbol: str, data: dict[str, Any], now: Any) -> Stage2Bundle:
        of_payload: dict[str, Any] = {"order_flow_mode": "unavailable"}
        try:
            from monika.application.services.order_flow_service import OrderFlowService

            of_snap = await OrderFlowService.fetch_latest_order_flow(self.executor.session, symbol)
            if of_snap is not None:
                snap_dict = of_snap.to_dict()
                of_payload = {
                    "order_flow_mode": str(snap_dict.get("mode") or "unavailable"),
                    "orderbook_imbalance": snap_dict.get("order_book_imbalance"),
                    "cvd": snap_dict.get("cvd_session_delta"),
                    "vpin": snap_dict.get("vpin"),
                }
        except Exception as of_err:
            logger.debug(f"[{symbol}] OrderFlow hydration fallback to unavailable: {of_err}")
        try:
            import pandas as pd
            from monika.domain.indicators.microstructure import get_microstructure_metrics

            bar_src = data.get("get_price_history_H1") or data.get("get_price_history_H4") or {}
            raw_bars = (
                bar_src.get("bars") or bar_src.get("candles") or bar_src.get("data")
                if isinstance(bar_src, dict)
                else (bar_src if isinstance(bar_src, list) else [])
            )
            if isinstance(raw_bars, list) and len(raw_bars) >= 20:
                df_micro = pd.DataFrame(raw_bars)
                if "close" in df_micro.columns and "volume" in df_micro.columns:
                    micro = get_microstructure_metrics(symbol=symbol, ohlcv_df=df_micro)
                    for mk in ("kyle_lambda", "amihud_illiquidity", "roll_spread"):
                        mv = micro.get(mk)
                        if isinstance(mv, (int, float)) and not isinstance(mv, bool) and math.isfinite(float(mv)):
                            of_payload[mk] = float(mv)
        except Exception as micro_err:
            logger.debug(f"[{symbol}] Microstructure hydration skipped: {micro_err}")
        data["get_order_flow"] = of_payload
        try:
            from monika.application.validation.data_validator import is_forex_market_closed

            weekend_freeze = bool(is_forex_market_closed(now))
        except Exception:
            weekend_freeze = False
        return Stage2Bundle.from_raw_tools(symbol, data, weekend_freeze=weekend_freeze)

    async def _populate_shared_global_cache(
        self,
        data: dict[str, Any],
        fetch_errors: list[str],
        cycle_id: Optional[str],
        cache_ttl_seconds: float,
    ) -> None:
        now_ts = clock.now().timestamp()
        shared_cache = self._prepare_shared_global_cache(cycle_id, cache_ttl_seconds, now_ts)
        if shared_cache:
            data.update(shared_cache)
        else:
            for tool_name, inp in STAGE2_FETCH_SCHEMA["standard"]:
                try:
                    async with asyncio.timeout(10.0):
                        result = await self.executor.execute(tool_name, dict(inp))
                        if "error" not in result:
                            data[tool_name] = result
                            shared_cache[tool_name] = result
                except Exception as e:
                    fetch_errors.append(self._format_fetch_error(tool_name, e))
            self._shared_global_cache_cycle_id = cycle_id
            self._shared_global_cache_at = now_ts
        for alias, src_key in (
            ("interest_rates", "get_interest_rates"),
            ("fedwatch_probabilities", "get_fedwatch_probabilities"),
            ("bond_yield_spreads", "get_bond_yield_spreads"),
        ):
            if src_key in data:
                data[alias] = data[src_key]
                shared_cache[alias] = data[src_key]

    async def fetch_bundle(
        self,
        symbol: str,
        cot_code: Optional[str] = None,
        read_only: Optional[bool] = None,
        *,
        cycle_id: Optional[str] = None,
        cache_ttl_seconds: float = DEFAULT_SHARED_CACHE_TTL_SECONDS,
    ) -> tuple[str, dict]:
        """Menarik seluruh dataset yang dibutuhkan dan memformatnya menjadi string konteks. Mengembalikan `("", {})` jika gagal total."""
        effective_read_only = self.read_only if read_only is None else bool(read_only)
        if not cot_code:
            from monika.domain.market.instrument_identity import KNOWN_INSTRUMENTS

            inst = KNOWN_INSTRUMENTS.get(symbol)
            if inst and inst.cot_code and inst.asset_class != "CRYPTO":
                cot_code = inst.cot_code

        # NEW: Validate core shared data first (SSVP insight)
        core_data_issues = []
        core_is_valid = True
        try:
            from monika.application.analysis.validators.core_data_validator import CoreDataValidator

            validator = CoreDataValidator(self.executor.session, self.settings or self.executor.settings or {})
            core_is_valid, core_data, issues = await validator.validate_and_fetch_core_data()
            if issues:
                core_data_issues = issues
            if not core_is_valid:
                dxy_or_vix_fatal = any("implausible" in iss and ("DXY" in iss or "VIX" in iss) for iss in issues)
                if dxy_or_vix_fatal:
                    logger.error(f"[{symbol}] Core market data invalid: {issues}. Fetch bundle aborted.")
                    return (
                        f"[PERINGATAN] CORE DATA INVALID: {'; '.join(issues)}\nPlease WAIT until data is resolved.",
                        {},
                    )
                else:
                    logger.warning(
                        f"[{symbol}] Core data validation issues: {issues}. Continuing bundle generation in degraded mode."
                    )
        except Exception as e:
            logger.debug(f"CoreDataValidator failed (non-fatal): {e}")

        # Validate pipeline data freshness
        freshness_warnings = []
        try:
            from monika.application.validation.data_validator import validate_data_freshness

            freshness = await validate_data_freshness(
                self.executor.session, [symbol], ["M15", "H1", "H4", "D1"], require_macro_data=False
            )
            if not freshness.get("ready", True):
                freshness_warnings = freshness.get("errors", []) + freshness.get("warnings", [])
            elif freshness.get("warnings"):
                freshness_warnings = freshness.get("warnings", [])
        except Exception as e:
            logger.debug(f"Data freshness check failed (non-fatal): {e}")

        data = {}
        if core_data_issues:
            data["core_data_warnings"] = core_data_issues
            if not core_is_valid:
                data["core_data_critical_warnings"] = core_data_issues
        if freshness_warnings:
            data["data_freshness_warnings"] = freshness_warnings
        fetch_errors = []

        await self._populate_shared_global_cache(data, fetch_errors, cycle_id, cache_ttl_seconds)

        for tool_name, extra_inp in STAGE2_FETCH_SCHEMA["symbol"]:
            inp = {"symbol": symbol, **extra_inp}
            tf = extra_inp.get("timeframe")
            task_key = f"{tool_name}_{tf}" if tf else tool_name
            try:
                async with asyncio.timeout(10.0):
                    result = await self.executor.execute(tool_name, inp)
                    if "error" not in result:
                        data[task_key] = result
            except Exception as e:
                fetch_errors.append(self._format_fetch_error(task_key, e))

        # D1 price history untuk seluruh aset (pola mingguan dan struktur makro)
        try:
            result = await self.executor.execute(
                "get_price_history", {"symbol": symbol, "timeframe": "D1", "limit": 40}
            )
            if "error" not in result:
                data["price_history_D1_recent"] = result
        except Exception as e:
            fetch_errors.append(self._format_fetch_error("price_history_D1", e))

        # Compute 20-bar D1 Dealing Range SSoT (falling back to 50-bar H4 when D1 absent)
        try:
            from monika.core.config.risk_defaults import (
                DEFAULT_DEALING_RANGE_DISCOUNT,
                DEFAULT_DEALING_RANGE_PREMIUM,
            )

            def _extract_valid_bars(src: Any) -> list[dict]:
                raw: list = []
                if isinstance(src, list):
                    raw = src
                elif isinstance(src, dict):
                    cand = src.get("bars") or src.get("candles") or src.get("data")
                    if isinstance(cand, list):
                        raw = cand
                return [
                    b
                    for b in raw
                    if isinstance(b, dict)
                    and b.get("high") is not None
                    and b.get("low") is not None
                    and b.get("close") is not None
                ]

            valid_d1_bars = _extract_valid_bars(data.get("price_history_D1_recent", {}))
            if valid_d1_bars:
                valid_dr_bars, dr_window = valid_d1_bars, 20
            else:
                valid_dr_bars, dr_window = _extract_valid_bars(data.get("get_price_history_H4", {})), 50
            if valid_dr_bars:
                bars_window = valid_dr_bars[-dr_window:]
                dr_high = max(float(b["high"]) for b in bars_window)
                dr_low = min(float(b["low"]) for b in bars_window)
                curr_close = float(bars_window[-1]["close"])
                if dr_high > dr_low:
                    pos = round((curr_close - dr_low) / (dr_high - dr_low), 4)
                    zone = (
                        "DISCOUNT_ACCUMULATION_ZONE"
                        if pos <= DEFAULT_DEALING_RANGE_DISCOUNT
                        else (
                            "PREMIUM_DISTRIBUTION_ZONE" if pos >= DEFAULT_DEALING_RANGE_PREMIUM else "EQUILIBRIUM_ZONE"
                        )
                    )
                    data["dealing_range_pos"] = {
                        "position": pos,
                        "zone": zone,
                        "range_high": dr_high,
                        "range_low": dr_low,
                        "current_price": curr_close,
                    }
        except Exception as e:
            logger.debug(f"[{symbol}] Failed to compute dealing_range_pos: {e}")

        # IMP-3: Market regime detection
        try:
            regime_result = await self.executor.execute("get_market_regime", {"symbols": [symbol], "timeframe": "D1"})
            if "error" not in regime_result:
                data["market_regime"] = regime_result
        except Exception as e:
            fetch_errors.append(self._format_fetch_error("market_regime", e))

        # Always fetch both D1 structure breaks and SMC zones for macro structural context
        if "get_structure_breaks_D1" in data:
            data["structure_breaks_D1"] = data["get_structure_breaks_D1"]
        else:
            try:
                r_sb = await self.executor.execute("get_structure_breaks", {"symbol": symbol, "timeframe": "D1"})
                if "error" not in r_sb:
                    data["structure_breaks_D1"] = r_sb
            except Exception as e:
                logger.debug(f"[{symbol}] Failed to fetch structure_breaks_D1: {e}")

        try:
            r_smc = await self.executor.execute("get_smc_zones", {"symbol": symbol, "timeframe": "D1"})
            if "error" not in r_smc:
                data["smc_zones_D1"] = r_smc
        except Exception as e:
            logger.debug(f"[{symbol}] Failed to fetch smc_zones_D1: {e}")

        # Task 2.2: Add asset-specific sentiment tools
        try:
            if symbol == "BTCUSD":
                res1 = await self.executor.execute("get_fear_greed_index", {})
                if "error" not in res1:
                    data["fear_greed_index"] = res1
                res2 = await self.executor.execute("get_funding_rate", {"symbol": "BTC"})
                if "error" not in res2:
                    data["funding_rate"] = res2
                res3 = await self.executor.execute("get_retail_sentiment", {"symbol": "BTCUSD"})
                if "error" not in res3:
                    data["binance_sentiment"] = res3
                res_sc = await self.executor.execute("get_stablecoin_liquidity", {})
                if "error" not in res_sc:
                    data["stablecoin_liquidity"] = res_sc
            elif symbol in ("ETHUSD", "SOLUSD"):
                res_sc = await self.executor.execute("get_stablecoin_liquidity", {})
                if "error" not in res_sc:
                    data["stablecoin_liquidity"] = res_sc
            elif symbol in ("XTIUSD", "XBRUSD"):
                res = await self.executor.execute("get_fxssi_sentiment", {"symbol": symbol})
                if "error" not in res:
                    data["fxssi_sentiment"] = res
                res_eia = await self.executor.execute("get_eia_oil_inventory", {})
                if "error" not in res_eia:
                    data["eia_oil_inventory"] = res_eia
            else:
                res = await self.executor.execute("get_retail_sentiment", {"symbol": symbol})
                if "error" not in res:
                    data["retail_sentiment"] = res
        except Exception as e:
            fetch_errors.append(self._format_fetch_error("asset_sentiment", e))

        # Data COT (opsional)
        if cot_code:
            try:
                result = await self.executor.execute("get_cot_report", {"market_codes": [cot_code]})
                if "error" not in result:
                    data["cot_report"] = result
            except Exception as e:
                fetch_errors.append(self._format_fetch_error("cot_report", e))

        try:
            from monika.application.protocol.context_coherence import get_base_quote_tags

            currency_filter = get_base_quote_tags(symbol)
            news_res = await self.executor.execute(
                "get_news_items",
                {
                    "currency": currency_filter,
                    "currency_filter": currency_filter,
                    "symbol": symbol,
                    "hours_back": 12,
                    "limit": 8,
                },
            )
            if "error" not in news_res:
                import textwrap
                import unicodedata

                compact_news = []
                raw_items = news_res.get("news") or news_res.get("items") or news_res.get("news_items") or []
                for n in raw_items[:8]:
                    import html as _html
                    import re as _re

                    raw_str = unicodedata.normalize("NFKC", str(n.get("title", "")))
                    cleaned_title = _re.sub(
                        r"<\/?untrusted_external_content[^>]*>", "", raw_str, flags=_re.IGNORECASE
                    ).strip()
                    escaped_title = _html.escape(cleaned_title)
                    short_title = (
                        textwrap.shorten(escaped_title, width=150, placeholder="...")
                        if len(escaped_title) > 150
                        else escaped_title
                    )
                    safe_title = f"<untrusted_external_content>{short_title}</untrusted_external_content>"
                    compact_news.append(
                        {
                            "title": safe_title,
                            "sentiment_tags": n.get("currency_tags", ""),
                            "source": n.get("source", ""),
                            "published_at": str(n.get("published_at") or n.get("timestamp") or ""),
                        }
                    )
                data["recent_news"] = {"count": len(compact_news), "items": compact_news}
        except Exception as e:
            fetch_errors.append(self._format_fetch_error("recent_news", e))

        # TimesFM 3.0 Multivariate Forecast fetch
        try:
            tfm_cls = get_timesfm_engine()
            if tfm_cls is not None:
                tfm_engine = tfm_cls(self.settings)
                tfm_fc = await tfm_engine.get_latest_forecast(
                    self.executor.session, symbol, timeframe="H1", max_age_hours=8.0
                )
                if tfm_fc and not tfm_fc.get("is_fallback", False):
                    data["timesfm_forecast"] = tfm_fc
        except Exception as e:
            fetch_errors.append(self._format_fetch_error("timesfm_forecast", e))

        # User-configured chart workspace & indicators (Wave 2 Cognitive Pipeline)
        try:
            from monika.application.analysis.tools.domain.multimodal_tools import VisionImageProcessor
            from monika.application.services.technical_indicator_service import TechnicalIndicatorService
            from monika.application.analytics.chart_generator import generate_configured_workspace_chart_async
            from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config

            data_port = get_analysis_data_port(self.executor.session)
            raw_ws_cfg = await data_port.resolve_chart_workspace_config(symbol) if data_port is not None else {}
            workspace_config = normalize_chart_workspace_config(raw_ws_cfg)
            tech_svc = TechnicalIndicatorService(self.executor.session, self.executor.settings)
            ws_summary = await tech_svc.compute_multi_tf_workspace_summary(symbol, workspace_config)
            data["user_chart_workspace"] = ws_summary

            if workspace_config.get("vision_sync_enabled", True):
                primary_tf = ws_summary.get("primary_timeframe", "H4")
                chart_tf = primary_tf

                async def _get_cached_or_load(tf_name: str) -> Any:
                    cached = tech_svc.get_cached_workspace_df(symbol, tf_name)
                    if cached is not None:
                        return cached
                    return await tech_svc._load_ohlcv(symbol, tf_name)

                df = tech_svc.get_cached_workspace_df(symbol, primary_tf)
                if df is None and not ws_summary.get("timeframes", {}).get(primary_tf):
                    df = await tech_svc._load_ohlcv(symbol, primary_tf)
                if (df is None or len(df) < 20) and primary_tf != "H4":
                    h4_df = await _get_cached_or_load("H4")
                    if h4_df is not None and len(h4_df) >= 20:
                        df = h4_df
                        chart_tf = "H4"
                if df is not None and len(df) >= 20:
                    chart_res = await generate_configured_workspace_chart_async(
                        df.tail(150),
                        symbol,
                        chart_tf,
                        workspace_config=workspace_config,
                        save_to_disk=True,
                    )
                    raw_bytes = None
                    png_path = None
                    if isinstance(chart_res, tuple) and len(chart_res) == 2:
                        buf, png_path = chart_res
                        if buf is not None and hasattr(buf, "getvalue"):
                            raw_bytes = buf.getvalue()
                    elif isinstance(chart_res, str):
                        png_path = chart_res

                    def _read_and_cleanup_chart_sync(
                        path_str: Optional[str], current_bytes: Optional[bytes]
                    ) -> Optional[bytes]:
                        if not path_str:
                            return current_bytes
                        p = Path(path_str)
                        if current_bytes is None and p.exists():
                            current_bytes = p.read_bytes()
                        if p.exists():
                            try:
                                p.unlink(missing_ok=True)
                            except OSError as exc:
                                logger.debug("Non-fatal temp chart unlink failed for %s: %s", path_str, exc)
                        return current_bytes

                    raw_bytes = await asyncio.to_thread(_read_and_cleanup_chart_sync, png_path, raw_bytes)

                    if raw_bytes:
                        clamped_bytes, mime_type = await asyncio.to_thread(
                            VisionImageProcessor.clamp_image_to_budget, raw_bytes
                        )
                        b64_data = base64.b64encode(clamped_bytes).decode("ascii")
                        data["user_chart_vision_image"] = {
                            "media_type": mime_type,
                            "data": b64_data,
                            "timeframe": chart_tf,
                        }

                from monika.application.analysis.validators.multi_tf_chart_renderer import render_multi_tf_chart_png

                multi_bars: dict[str, Any] = {}
                for tf_key in ("D1", "H4", "H1", "M15"):
                    tf_df = df if (df is not None and tf_key == chart_tf) else await _get_cached_or_load(tf_key)
                    if tf_df is not None and len(tf_df) >= 2:
                        multi_bars[tf_key] = tf_df
                if multi_bars:
                    b64_mtf, meta_mtf = await asyncio.to_thread(
                        render_multi_tf_chart_png, symbol, bars_by_tf=multi_bars
                    )
                    if b64_mtf:
                        clamped_mtf, mime_mtf = await asyncio.to_thread(
                            VisionImageProcessor.clamp_image_to_budget, base64.b64decode(b64_mtf)
                        )
                        data["multi_tf_vision_image"] = {
                            "media_type": mime_mtf,
                            "data": base64.b64encode(clamped_mtf).decode("ascii"),
                            "timeframe": meta_mtf.get("timeframe", "D1+H4+H1+M15"),
                            "manifest": meta_mtf,
                        }
        except Exception as exc:
            logger.warning(f"[{symbol}] User chart workspace prefetch failed (non-fatal): {exc}")

        if fetch_errors:
            logger.warning(f"[{symbol}] Stage2 fetch errors: {', '.join(fetch_errors)}")

        if not data:
            logger.warning(f"[{symbol}] Stage2 pre-bundle completely failed — AI will use tools")
            return "", {}

        now = clock.now()
        data["stage2_bundle"] = await self._hydrate_order_flow_and_bundle(symbol, data, now)
        staleness_warnings = self._check_bundle_freshness(data, now)

        # Format ke dalam bundel yang mudah dibaca (clean markdown tanpa unicode box-drawing overhead)
        lines = [
            f"### PRE-FETCHED DATA BUNDLE: {symbol}",
            "TEMPORAL CONSISTENCY LOCK: All data below fetched in consistent cycle window. DO NOT re-fetch existing types.",
            "",
        ]

        if staleness_warnings:
            lines.append("── DATA STALENESS WARNINGS ──")
            lines.extend(staleness_warnings)
            lines.append("Consider calling get_price_history manually to check, or use WAIT decision.")
            lines.append("")

        # Phase 5: Bypass data coherence check if cost_mode is 'lite'
        settings = self.executor.settings if hasattr(self.executor, "settings") else {}
        cost_mode = settings.get("trading", {}).get("cost_mode", "standard")

        if cost_mode != "lite":
            from monika.application.validation.data_validator import check_data_coherence

            active_settings = self.settings or settings or {}
            coherence = await check_data_coherence(
                self.executor.session,
                symbol,
                max_ohlcv_age_hours=active_settings.get("data_quality", {}).get("max_ohlcv_age_hours"),
                max_indicator_age_hours=active_settings.get("data_quality", {}).get("max_indicator_age_hours"),
            )

            if not coherence["coherent"]:
                coherence_warning = "[PERINGATAN] DATA COHERENCE ISSUES DETECTED:\n"
                for issue in coherence["issues"]:
                    coherence_warning += f"  • {issue}\n"
                coherence_warning += "Consider submitting WAIT decision until data is refreshed.\n"
                lines.append("── DATA COHERENCE CHECK ──")
                lines.append(coherence_warning)
                lines.append("")
        else:
            lines.append("── DATA COHERENCE CHECK (BYPASSED - LITE MODE) ──\n")

        # IMP-10: Temporal consistency check
        try:
            from monika.application.validation.data_temporal_validator import DataTemporalValidator

            temporal_warning = await DataTemporalValidator.validate_and_warn(self.executor.session, symbol)
            if temporal_warning:
                lines.append("── TEMPORAL DATA COHERENCE ──")
                lines.append(temporal_warning)
                lines.append("")
        except Exception as e:
            logger.debug(f"Temporal validation failed (non-fatal): {e}")
        # === CROSS-DATA COHERENCE CHECK (SSVP-inspired) ===
        try:
            from monika.application.protocol.context_coherence import compute_bundle_coherence_issues

            coherence_issues = compute_bundle_coherence_issues(data)
            if coherence_issues:
                lines.append("── [PERINGATAN]  CROSS-DATA COHERENCE ALERTS (READ BEFORE PROCEEDING) ──")
                lines.append("These contradictions were detected across multiple data sources in this bundle.")
                lines.append("You MUST explicitly address each one before submitting your final decision.")
                lines.append("")
                for i, issue in enumerate(coherence_issues, 1):
                    lines.append(f"  ALERT {i}: {issue}")
                lines.append("")
                lines.append(
                    "Resolution options: (A) Trust the more current/specific source, "
                    "(B) WAIT for contradiction to resolve, (C) Apply strict interpretation."
                )
                lines.append("Do NOT proceed to submit BUY/SELL with unresolved coherence alerts.")
                lines.append("")
        except Exception as _coh_err:
            logger.debug(f"Bundle coherence check failed (non-fatal): {_coh_err}")
        # === END COHERENCE CHECK ===

        # Multi-timeframe trend alignment summary
        d1_ind = data.get("get_technical_indicators_D1", {}).get("indicators", {})
        h4_ind = data.get("get_technical_indicators_H4", {}).get("indicators", {})
        if d1_ind or h4_ind:
            lines.append("── MULTI-TIMEFRAME TREND ALIGNMENT ──")

            def _get_trend_bias(ind_dict):
                bull = 0
                bear = 0
                rsi_data = ind_dict.get("RSI_14", {})
                rsi_val = rsi_data.get("value") if isinstance(rsi_data, dict) else rsi_data
                if isinstance(rsi_val, dict):
                    rsi_val = rsi_val.get("rsi", 50)
                if isinstance(rsi_val, (int, float)):
                    if rsi_val > 55:
                        bull += 1
                    elif rsi_val < 45:
                        bear += 1

                macd_data = ind_dict.get("MACD", {})
                macd_val = macd_data.get("value") if isinstance(macd_data, dict) else macd_data
                if isinstance(macd_val, dict):
                    hist = macd_val.get("histogram")
                    if hist is not None:
                        if hist > 0:
                            bull += 1
                        elif hist < 0:
                            bear += 1

                sma20 = (
                    ind_dict.get("SMA_20", {}).get("value")
                    if isinstance(ind_dict.get("SMA_20"), dict)
                    else ind_dict.get("SMA_20")
                )
                sma50 = (
                    ind_dict.get("SMA_50", {}).get("value")
                    if isinstance(ind_dict.get("SMA_50"), dict)
                    else ind_dict.get("SMA_50")
                )
                if isinstance(sma20, (int, float)) and isinstance(sma50, (int, float)):
                    if sma20 > sma50:
                        bull += 1
                    elif sma20 < sma50:
                        bear += 1

                if bull > bear:
                    return "BULLISH"
                if bear > bull:
                    return "BEARISH"
                return "NEUTRAL"

            d1_bias = _get_trend_bias(d1_ind)
            h4_bias = _get_trend_bias(h4_ind)
            align_status = (
                "ALIGNED"
                if d1_bias == h4_bias and d1_bias != "NEUTRAL"
                else "PULLBACK_SETUP"
                if (d1_bias in ("BULLISH", "BEARISH") and h4_bias in ("BULLISH", "BEARISH") and d1_bias != h4_bias)
                else "NEUTRAL/PARTIAL"
            )
            lines.append(f"D1 Technical Bias: {d1_bias} | H4 Technical Bias: {h4_bias} | Alignment: {align_status}")
            if align_status == "PULLBACK_SETUP":
                if d1_bias == "BULLISH" and h4_bias == "BEARISH":
                    lines.append(
                        "Multi-TF Structure: D1 Bullish trend with H4 corrective pullback into discount. "
                        "Look for Bullish SMC/structure confirmation (FVG, Order Block, Value Area Low). "
                        "Do NOT force WAIT solely due to pullback if key level confirms."
                    )
                else:
                    lines.append(
                        "Multi-TF Structure: D1 Bearish trend with H4 corrective rally into premium. "
                        "Look for Bearish SMC/structure confirmation (FVG, Order Block, Value Area High). "
                        "Do NOT force WAIT solely due to pullback if key level confirms."
                    )
            lines.append("")

        return await self._format_bundle_report(
            symbol=symbol,
            data=data,
            lines=lines,
            cot_code=cot_code,
            effective_read_only=effective_read_only,
            fetch_errors=fetch_errors,
        )

    async def _format_bundle_report(self, *args: Any, **kwargs: Any) -> Any:
        return await _stage2_report__format_bundle_report(self, *args, **kwargs)
