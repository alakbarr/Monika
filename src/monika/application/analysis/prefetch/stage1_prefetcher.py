import asyncio
import json
import logging
from typing import Any, Dict, Union

from monika.application.analysis.prefetch.council_macro_context import (
    COUNCIL_PILLAR_REPRESENTATIVES,
    build_council_macro_and_timesfm_context,
    enrich_stage1_terminal_causal,
)
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.core.config.strategy_profiles import is_macro_regime_council_mode
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.runtime_ports import (
    compress_tool_payload,
    fetch_crypto_orderbook_snapshot,
    fetch_gold_physical_radar,
    get_brent_crude_price,
    get_data_feed_circuit_breaker,
    get_prompt_compressor_factory,
    get_sovereign_yield_spreads,
)

logger = logging.getLogger("TradingAgent.Stage1Prefetcher")

PREFETCH_KEY_TO_TOOL: dict[str, str] = {
    "economic_calendar": "get_economic_calendar",
    "news_digest": "get_news_digest",
    "dxy": "get_dxy",
    "treasury_yields": "get_treasury_yields",
    "interest_rates": "get_interest_rates",
    "fedwatch": "get_fedwatch_probabilities",
    "vix": "get_vix",
    "fear_greed": "get_fear_greed_index",
    "cot_signals": "get_precomputed_cot_signals",
    "surprise_summary": "get_surprise_summary",
    "eurusd_momentum": "get_price_momentum",
    "market_session": "get_market_session",
    "funding_rate": "get_funding_rate",
    "bond_yield_spreads": "get_bond_yield_spreads",
    "central_bank_expectations": "get_central_bank_expectations",
    "prediction_market": "get_prediction_market_odds",
    "fed_net_liquidity_and_stress": "get_fed_net_liquidity_and_stress",
    "treasury_auction_results": "get_treasury_auction_results",
    "macro_cross_report_synthesis": "get_macro_cross_report_synthesis",
    "g10_macro_divergence": "get_g10_macro_divergence",
    "cb_redline_diff": "diff_central_bank_documents",
}

CORE_STAGE1_PREFETCH_TOOLS: frozenset[str] = frozenset(
    {
        "get_economic_calendar",
        "get_treasury_yields",
        "get_vix",
        "get_dxy",
        "get_fedwatch_probabilities",
        "get_news_digest",
    }
)


def prune_stage1_tools(
    base_tools: list[dict[str, Any]],
    satisfied_tools: Union[set[str], frozenset[str]],
    mandatory_conclusion_tool: str = "submit_fundamental_brief",
) -> list[dict[str, Any]]:
    """
    Health-Aware Conditional Tool Pruning for Stage 1 Fundamental Analysis.

    When prefetch data has already been injected into prompt context:
    1. If prefetch is complete (all core indicators satisfied), prunes all read
       tools to force direct synthesis and eliminate turn exhaustion, leaving
       only mandatory_conclusion_tool ('submit_fundamental_brief').
    2. If any core indicator failed during prefetch (e.g. FRED API down), that specific
       tool is preserved alongside mandatory_conclusion_tool so the agent retains
       an operational fallback path.
    3. If satisfied_tools is empty (prefetch failure), returns base_tools unchanged.
    """
    if not satisfied_tools:
        return list(base_tools)

    if CORE_STAGE1_PREFETCH_TOOLS.issubset(satisfied_tools):
        # 100% healthy prefetch: prune all read tools, leaving only mandatory conclusion tool
        return [
            tool
            for tool in base_tools
            if (tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", "")) == mandatory_conclusion_tool
        ]

    # Partial prefetch: keep mandatory conclusion tool and any unsatisfied tools
    pruned: list[dict[str, Any]] = []
    from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_SUBTOOLS_MAP

    for tool in base_tools:
        name = str(tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", ""))
        if name == mandatory_conclusion_tool:
            pruned.append(tool)
        elif name in COMPOSITE_BUNDLE_SUBTOOLS_MAP:
            # Only prune bundle tool if all its constituent subtools are already satisfied
            subtools = set(COMPOSITE_BUNDLE_SUBTOOLS_MAP[name])
            if not subtools.issubset(satisfied_tools):
                pruned.append(tool)
        elif name not in satisfied_tools:
            pruned.append(tool)

    pruned.sort(key=lambda t: str(t.get("name") if isinstance(t, dict) else getattr(t, "name", "")))
    return pruned


class Stage1DataBundler:
    CROSS_ASSET_MOMENTUM_SYMBOLS: tuple[str, ...] = (
        "EURUSD",
        "GBPUSD",
        "USDJPY",
        "AUDUSD",
        "XAUUSD",
        "BTCUSD",
        "XTIUSD",
    )

    def __init__(self, session: Any, settings: dict):
        self.session = session
        self.settings = settings
        self.executor = ToolExecutor(session, settings)

    async def _fetch_cross_asset_momentum_matrix(
        self, existing_eurusd: Dict[str, Any] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Fetch 24h/5d price momentum across all 7 core Stage 1 assets with safe fallback."""
        matrix: dict[str, dict[str, Any]] = {}
        symbols = (
            COUNCIL_PILLAR_REPRESENTATIVES
            if is_macro_regime_council_mode(self.settings)
            else self.CROSS_ASSET_MOMENTUM_SYMBOLS
        )
        for sym in symbols:
            if (
                sym == "EURUSD"
                and isinstance(existing_eurusd, dict)
                and existing_eurusd
                and "error" not in existing_eurusd
                and "pct_change" not in existing_eurusd
                and "change_1d_pct" not in existing_eurusd
                and "change_5d_pct" not in existing_eurusd
            ):
                matrix[sym] = existing_eurusd
                continue
            try:
                res = await self.executor.execute(
                    "get_price_momentum", {"symbol": sym, "timeframe": "H4", "lookback_bars": 6}
                )
                res_1d = res
                has_mom_keys = isinstance(res_1d, dict) and (
                    "pct_change" in res_1d
                    or "change_1d_pct" in res_1d
                    or "change_5d_pct" in res_1d
                    or "error" in res_1d
                )
                res_5d = (
                    await self.executor.execute(
                        "get_price_momentum", {"symbol": sym, "timeframe": "H4", "lookback_bars": 30}
                    )
                    if has_mom_keys
                    else res_1d
                )
                if not isinstance(res_5d, dict) or "error" in res_5d:
                    if (
                        sym == "EURUSD"
                        and isinstance(existing_eurusd, dict)
                        and existing_eurusd
                        and "error" not in existing_eurusd
                    ):
                        res_5d = existing_eurusd
                    elif isinstance(res_1d, dict) and "error" not in res_1d:
                        res_5d = res_1d
                    else:
                        res_5d = await self.executor.execute(
                            "get_price_momentum", {"symbol": sym, "timeframe": "H4", "lookback_bars": 20}
                        )
                if isinstance(res_5d, dict) and "error" not in res_5d:
                    entry: dict[str, Any] = dict(res_5d)
                    valid_1d = isinstance(res_1d, dict) and "error" not in res_1d
                    if has_mom_keys or "pct_change" in entry:
                        entry["change_1d_pct"] = (
                            res_1d.get("pct_change", res_1d.get("change_1d_pct", entry.get("pct_change", "N/A")))
                            if valid_1d
                            else entry.get("pct_change", entry.get("change_1d_pct", "N/A"))
                        )
                        entry["change_5d_pct"] = entry.get(
                            "pct_change", entry.get("change_5d_pct", entry["change_1d_pct"])
                        )
                        entry["trend"] = entry.get("direction", entry.get("trend", "neutral"))
                        entry["direction"] = entry.get("direction", "neutral")
                    res = entry
                else:
                    res = res_5d if isinstance(res_5d, dict) else {"error": "Invalid momentum response"}
                if isinstance(res, dict) and "error" not in res:
                    matrix[sym] = res
            except Exception as exc:
                logger.debug(f"Cross-asset momentum prefetch skipped for {sym}: {exc}")
        return matrix

    @staticmethod
    async def _fetch_crypto_depth() -> Dict[str, Any]:
        snap = await fetch_crypto_orderbook_snapshot("BTCUSD")
        return (
            {
                "exchange": snap.exchange,
                "spread_bps": snap.spread_bps,
                "imbalance_score": snap.imbalance_score,
                "bid_liq_usd": snap.bid_liquidity_usd,
                "ask_liq_usd": snap.ask_liquidity_usd,
                "slippage": snap.slippage_estimates,
            }
            if snap
            else {"error": "L2 depth unavailable"}
        )

    async def _fetch_g10_macro_matrix(self, base_eurusd_g10: object) -> Dict[str, Any]:
        """Build compact G10 macro divergence matrix reusing already-fetched EURUSD payload."""
        g10_matrix: Dict[str, Any] = {}
        if isinstance(base_eurusd_g10, dict) and "error" not in base_eurusd_g10:
            g10_matrix["EURUSD"] = base_eurusd_g10
        for g10_pair in ("GBPUSD", "USDJPY", "AUDUSD"):
            try:
                g_res = await self.executor.execute("get_g10_macro_divergence", {"pair": g10_pair})
                if isinstance(g_res, dict) and "error" not in g_res:
                    g10_matrix[g10_pair] = g_res
            except Exception as g10_exc:
                logger.debug(f"G10 matrix prefetch skipped for {g10_pair}: {g10_exc}")
        return g10_matrix

    async def prefetch_all_data(self) -> tuple[str, set[str], Dict[str, Any]]:
        """
        Executes standard Stage 1 tools asynchronously and returns:
        - compressed_json_str: JSON string for LLM prompt
        - satisfied_tools: set of tool names satisfied via prefetch
        - bundled_data: raw dict of all executed tool responses
        """
        logger.info("Prefetching standard Stage 1 data in parallel...")

        tasks = {
            "economic_calendar": self.executor.execute(
                "get_economic_calendar", {"hours_ahead": 48, "hours_behind": 24}
            ),
            "news_digest": self.executor.execute("get_news_digest", {"hours_back": 12, "max_slice_age_hours": 2.0}),
            "dxy": self.executor.execute("get_dxy", {}),
            "treasury_yields": self.executor.execute("get_treasury_yields", {"days_back": 5}),
            "interest_rates": self.executor.execute("get_interest_rates", {}),
            "fedwatch": self.executor.execute("get_fedwatch_probabilities", {}),
            "vix": self.executor.execute("get_vix", {}),
            "fear_greed": self.executor.execute("get_fear_greed_index", {}),
            "cot_signals": self.executor.execute("get_precomputed_cot_signals", {}),
            "surprise_summary": self.executor.execute("get_surprise_summary", {}),
            "eurusd_momentum": self.executor.execute(
                "get_price_momentum", {"symbol": "EURUSD", "timeframe": "H4", "period": 20}
            ),
            "market_session": self.executor.execute("get_market_session", {}),
            "funding_rate": self.executor.execute("get_funding_rate", {}),
            "bond_yield_spreads": self.executor.execute("get_bond_yield_spreads", {}),
            "central_bank_expectations": self.executor.execute("get_central_bank_expectations", {}),
            "prediction_market": self.executor.execute("get_prediction_market_odds", {}),
            "fed_net_liquidity_and_stress": self.executor.execute("get_fed_net_liquidity_and_stress", {}),
            "treasury_auction_results": self.executor.execute("get_treasury_auction_results", {"tenor": "10Y"}),
            "macro_cross_report_synthesis": self.executor.execute("get_macro_cross_report_synthesis", {}),
            "g10_macro_divergence": self.executor.execute("get_g10_macro_divergence", {"pair": "EURUSD"}),
            "cb_redline_diff": self.executor.execute(
                "diff_central_bank_documents", {"bank": "FED", "doc_type": "STATEMENT"}
            ),
        }

        # Extra parallel zero-browser real-time feeds
        async def _fetch_sovereign_spreads():
            return await get_sovereign_yield_spreads(session=self.session)

        async def _fetch_gold_radar():
            radar = await fetch_gold_physical_radar()
            return (
                {
                    "is_available": radar.is_available,
                    "flow_bias": radar.institutional_flow_bias,
                    "gld_change_pct": radar.gld_1d_change_pct,
                    "conviction": radar.xau_sentiment_conviction,
                    "summary": radar.summary,
                }
                if radar is not None
                else {"is_available": False}
            )

        async def _fetch_brent_crude():
            price = await get_brent_crude_price()
            return {"brent_price": price, "is_available": price is not None}

        external_coros = {
            "crypto_l2_depth": self._fetch_crypto_depth(),
            "gold_physical_radar": _fetch_gold_radar(),
            "brent_crude": _fetch_brent_crude(),
        }
        tasks["sovereign_yield_spreads"] = _fetch_sovereign_spreads()

        # DB-backed executor tasks share a single AsyncSession so run safely in sequence;
        # zero-session HTTP network feeds execute concurrently via asyncio.gather.
        bundled_data: Dict[str, Any] = {}
        ext_keys = list(external_coros.keys())
        ext_results = await asyncio.gather(*(external_coros[k] for k in ext_keys), return_exceptions=True)
        for key, res in zip(ext_keys, ext_results):
            if isinstance(res, BaseException):
                logger.error(f"Concurrent prefetch error for {key}: {res}")
                bundled_data[key] = {"error": str(res)}
            else:
                bundled_data[key] = res

        for key, coro in tasks.items():
            try:
                bundled_data[key] = await coro
            except Exception as e:
                logger.error(f"Prefetch error for {key}: {e}")
                bundled_data[key] = {"error": str(e)}

        try:
            bundled_data["cross_asset_momentum"] = await self._fetch_cross_asset_momentum_matrix(
                existing_eurusd=bundled_data.get("eurusd_momentum")
                if isinstance(bundled_data.get("eurusd_momentum"), dict)
                else None
            )
        except Exception as cam_err:
            logger.debug(f"Cross-asset momentum matrix prefetch non-fatal error: {cam_err}")
            bundled_data["cross_asset_momentum"] = {}

        g10_matrix = await self._fetch_g10_macro_matrix(bundled_data.get("g10_macro_divergence"))
        if g10_matrix:
            bundled_data["g10_macro_matrix"] = g10_matrix

        if is_macro_regime_council_mode(self.settings):
            try:
                council_ctx = await build_council_macro_and_timesfm_context(self.session, self.settings)
                if council_ctx.get("council_macro_pillars"):
                    bundled_data["council_macro_pillars"] = council_ctx["council_macro_pillars"]
                if council_ctx.get("timesfm_pillar_matrix"):
                    bundled_data["timesfm_pillar_matrix"] = council_ctx["timesfm_pillar_matrix"]
            except Exception as cm_err:
                logger.debug(f"Council 5-pillar / TimesFM prefetch non-fatal error: {cm_err}")

        # CME FedWatch Repricing Correlation (Multi-Event Pre vs Post USD Economic Releases or 24h Shift)
        try:
            ec_data = bundled_data.get("economic_calendar", {})
            events_by_time = {}
            if isinstance(ec_data, dict) and isinstance(ec_data.get("events"), list):
                from datetime import datetime, timezone

                import monika.core.primitives.clock as clock

                now_utc = clock.now()
                usd_past_events = []
                for ev in ec_data["events"]:
                    if not isinstance(ev, dict):
                        continue
                    curr = str(ev.get("currency", "")).upper()
                    impact = str(ev.get("impact", "")).lower()
                    ev_time_str = ev.get("event_time")
                    if curr == "USD" and impact in ("high", "medium") and ev_time_str:
                        try:
                            ev_dt = datetime.fromisoformat(ev_time_str.replace("Z", "+00:00"))
                            if ev_dt.tzinfo is None:
                                ev_dt = ev_dt.replace(tzinfo=timezone.utc)
                            if ev_dt <= now_utc:
                                usd_past_events.append((ev_dt, ev))
                        except Exception as exc:
                            logger.debug("Skipping unparseable calendar event time %r: %s", ev_time_str, exc)
                            continue

                if usd_past_events:
                    # Urutkan kronologis dari terlama ke terbaru agar membentuk trajektori
                    usd_past_events.sort(key=lambda x: x[0])
                    for ev_dt, ev in usd_past_events:
                        t_str = ev.get("event_time")
                        if t_str not in events_by_time:
                            events_by_time[t_str] = []
                        events_by_time[t_str].append(ev)

            import re

            def _clean(name):
                return re.sub(r"<[^>]+>", "", name or "").strip()

            all_event_shifts = []

            if events_by_time:
                # Ambil hingga 5 slot waktu rilis USD terbaru dalam 24 jam terakhir
                time_keys = list(events_by_time.keys())[-5:]
                for t_str in time_keys:
                    ev_group = events_by_time[t_str]
                    names = ", ".join([_clean(e.get("event_name")) for e in ev_group if _clean(e.get("event_name"))])
                    fw_comp = await self.executor.execute("get_fedwatch_probabilities", {"event_time": t_str})
                    if isinstance(fw_comp, dict) and fw_comp.get("comparisons"):
                        c = fw_comp["comparisons"][0]
                        all_event_shifts.append(
                            {
                                "event_time": t_str,
                                "events": names or "USD Release",
                                "meeting_date": c.get("meeting_date"),
                                "shift_summary": c.get("shift_summary"),
                                "deltas_pct": c.get("deltas_pct"),
                                "prior_probabilities": c.get("prior_probabilities"),
                                "current_probabilities": c.get("current_probabilities"),
                                "pre_snapshot_time": c.get("pre_snapshot_time"),
                                "post_snapshot_time": c.get("post_snapshot_time"),
                            }
                        )
            else:
                # Fallback: pergeseran temporal 24 jam jika tidak ada event kalender spesifik
                fw_comp = await self.executor.execute("get_fedwatch_probabilities", {"compare_hours_ago": 24})
                if isinstance(fw_comp, dict) and fw_comp.get("comparisons"):
                    c = fw_comp["comparisons"][0]
                    all_event_shifts.append(
                        {
                            "event_time": None,
                            "events": "24h Temporal Shift",
                            "meeting_date": c.get("meeting_date"),
                            "shift_summary": c.get("shift_summary"),
                            "deltas_pct": c.get("deltas_pct"),
                            "prior_probabilities": c.get("prior_probabilities"),
                            "current_probabilities": c.get("current_probabilities"),
                            "pre_snapshot_time": c.get("pre_snapshot_time"),
                            "post_snapshot_time": c.get("post_snapshot_time"),
                        }
                    )

            if all_event_shifts:
                latest_shift = all_event_shifts[-1]
                multi_summary = " | ".join([f"[{s['events']}]: {s['shift_summary']}" for s in all_event_shifts])

                mode_str = "24h_temporal_shift"
                if events_by_time:
                    mode_str = "multi_event_pre_vs_post" if len(all_event_shifts) > 1 else "pre_vs_post_event"

                bundled_data["fedwatch_comparison"] = {
                    "mode": mode_str,
                    "total_events_tracked": len(all_event_shifts),
                    "trajectory_summary": multi_summary,
                    "referenced_event": latest_shift["events"],
                    "event_time": latest_shift["event_time"],
                    "meeting_date": latest_shift.get("meeting_date"),
                    "shift_summary": latest_shift.get("shift_summary"),
                    "deltas_pct": latest_shift.get("deltas_pct"),
                    "prior_probabilities": latest_shift.get("prior_probabilities"),
                    "current_probabilities": latest_shift.get("current_probabilities"),
                    "all_event_shifts": all_event_shifts,
                }
                existing_fw = bundled_data.get("fedwatch")
                if isinstance(existing_fw, dict) and not existing_fw.get("error"):
                    existing_fw["comparisons"] = all_event_shifts
        except Exception as e:
            logger.debug(f"FedWatch repricing correlation non-fatal error: {e}")

        # Compute Real Yield Context for XAUUSD & Dollar Macro Grounding
        try:
            yields_info = bundled_data.get("treasury_yields", {})
            nom_10y = None
            est_breakeven = None
            real_10y = None

            if isinstance(yields_info, dict):
                by_t = yields_info.get("yields_by_tenor", {})
                if isinstance(by_t, dict):
                    if "10Y" in by_t and by_t["10Y"]:
                        nom_10y = by_t["10Y"][0].get("yield_pct")
                    # Dynamic 10Y Breakeven Inflation (T10YIE / 10Y_INFLATION)
                    for k in ("10Y_INFLATION", "T10YIE"):
                        if k in by_t and by_t[k]:
                            est_breakeven = by_t[k][0].get("yield_pct")
                            break
                    # Dynamic 10Y Real Yield (DFII10 / 10Y_REAL)
                    for k in ("10Y_REAL", "DFII10"):
                        if k in by_t and by_t[k]:
                            real_10y = by_t[k][0].get("yield_pct")
                            break
                if nom_10y is None and "us10y" in yields_info:
                    nom_10y = yields_info.get("us10y")

            if nom_10y is not None:
                nom_10y = float(nom_10y)
                is_breakeven_fallback = False
                # Dynamic breakeven / real yield calculation with graceful fallback
                if est_breakeven is not None:
                    est_breakeven = float(est_breakeven)
                elif real_10y is not None:
                    est_breakeven = round(nom_10y - float(real_10y), 2)
                else:
                    # Attempt dynamic median query from recent treasury yields if available
                    try:
                        macro_port = get_macro_data_port(self.session)
                        recent_vals = (
                            await macro_port.get_treasury_yield_values(["10Y_INFLATION", "T10YIE"], limit=30)
                            if macro_port is not None
                            else []
                        )
                        if recent_vals and len(recent_vals) > 0:
                            import statistics

                            est_breakeven = round(float(statistics.median(recent_vals)), 2)
                        else:
                            est_breakeven = None
                            is_breakeven_fallback = True
                    except Exception:
                        est_breakeven = None
                        is_breakeven_fallback = True

                if real_10y is not None:
                    real_10y = round(float(real_10y), 2)
                elif nom_10y is not None and est_breakeven is not None:
                    real_10y = round(nom_10y - est_breakeven, 2)
                else:
                    real_10y = None

                gold_bias = "DYNAMIC_DECOUPLING_WATCH"
                bundled_data["real_yield_context"] = {
                    "nominal_us10y_pct": nom_10y,
                    "estimated_breakeven_inflation_pct": est_breakeven,
                    "real_us10y_yield_pct": real_10y,
                    "is_breakeven_fallback": is_breakeven_fallback,
                    "gold_macro_bias": gold_bias,
                    "interpretation": (
                        f"Real 10Y Yield at {real_10y}%. Rising real yields tighten opportunity cost for Gold ONLY "
                        "when safe-haven sovereign-stress decoupling and central-bank demand are inactive; verify corr_real10y."
                        if real_10y is not None
                        else "Real 10Y Yield data currently unavailable."
                    ),
                }
        except Exception as e:
            logger.debug(f"Real yield precomputation non-fatal error: {e}")

        # Compute unified multi-source aggregated sentiment across traded symbols
        try:
            from monika.application.analysis.prefetch.sentiment_aggregator import SentimentAggregator

            aggregator = SentimentAggregator(self.settings)
            cot_signals = bundled_data.get("cot_signals", {})
            vix_data = bundled_data.get("vix", {})
            funding_data = bundled_data.get("funding_rate", {})

            # Extract latest retail positioning from SystemConfig
            retail_sentiment_map = {}
            try:
                data_port = get_analysis_data_port(self.session)
                for cfg_key in (
                    "myfxbook_sentiment_latest",
                    "fxssi_sentiment_latest",
                    "binance_sentiment_latest",
                ):
                    raw_val = await data_port.get_system_config(cfg_key) if data_port is not None else None
                    if raw_val:
                        try:
                            val_dict = json.loads(raw_val)
                            if isinstance(val_dict, dict):
                                ratios = val_dict.get("ratios") or val_dict.get("positions") or {}
                                if isinstance(ratios, dict):
                                    for s_key, r_info in ratios.items():
                                        s_clean = s_key.upper().replace("/", "").strip()
                                        if s_clean not in retail_sentiment_map and isinstance(r_info, dict):
                                            retail_sentiment_map[s_clean] = r_info
                        except Exception as exc:
                            logger.debug("Stage1Prefetcher cached retail sentiment parse skipped: %s", exc)
            except Exception as ret_cfg_err:
                logger.debug(f"Prefetch retail sentiment query non-fatal: {ret_cfg_err}")

            symbols_to_aggregate = (
                self.settings.get("trading", {}).get("asset_universe")
                or self.settings.get("trading", {}).get("symbols")
                or ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XTIUSD", "BTCUSD", "XBRUSD"]
            )
            aggregated_sentiment_map = {}
            for sym in symbols_to_aggregate:
                try:
                    sent_schema = aggregator.aggregate_sentiment(
                        cot_data=cot_signals,
                        retail_data=retail_sentiment_map.get(sym, {}),
                        risk_data=vix_data,
                        symbol=sym,
                        funding_data=funding_data if "BTC" in sym.upper() else None,
                    )
                    aggregated_sentiment_map[sym] = sent_schema.model_dump()
                except Exception as agg_sym_err:
                    logger.debug(f"Aggregated sentiment failure for {sym}: {agg_sym_err}")

            if aggregated_sentiment_map:
                bundled_data["aggregated_sentiment"] = aggregated_sentiment_map
        except Exception as sent_err:
            logger.debug(f"Aggregated sentiment computation non-fatal error: {sent_err}")

        # Validate macro & market data freshness
        try:
            from monika.application.validation.data_validator import validate_data_freshness

            symbols = (
                self.settings.get("trading", {}).get("asset_universe")
                or self.settings.get("trading", {}).get("symbols")
                or ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XTIUSD", "BTCUSD", "XBRUSD"]
            )
            freshness = await validate_data_freshness(self.session, symbols, ["H1", "H4", "D1"])
            bundled_data["data_freshness_status"] = freshness
            if not freshness.get("ready"):
                notices = (freshness.get("errors") or []) + (freshness.get("warnings") or [])
                logger.warning(f"Stage 1 data freshness validation notices: {notices}")
        except Exception as e:
            logger.debug(f"Data freshness prefetch check non-fatal error: {e}")

        # Update DataFeedCircuitBreaker heartbeats and evaluate critical feeds
        try:
            breaker = get_data_feed_circuit_breaker()
            if breaker is not None:
                ec_data = bundled_data.get("economic_calendar")
                if ec_data and isinstance(ec_data, dict) and "error" not in ec_data and ec_data.get("events"):
                    breaker.record_feed_heartbeat("economic_calendar")
                ty_data = bundled_data.get("treasury_yields")
                if ty_data and isinstance(ty_data, dict) and "error" not in ty_data:
                    breaker.record_feed_heartbeat("fred")
                nd_data = bundled_data.get("news_digest")
                if (
                    nd_data
                    and isinstance(nd_data, dict)
                    and "error" not in nd_data
                    and (nd_data.get("items") or nd_data.get("digest"))
                ):
                    breaker.record_feed_heartbeat("finnhub")

                eval_res = breaker.evaluate_all_feeds(auto_trip=False)
                bundled_data["circuit_breaker_status"] = eval_res
                if breaker.is_tripped():
                    logger.warning(
                        f"[Stage1DataBundler] Data feed circuit breaker is TRIPPED: {breaker.get_tripped_feeds()}"
                    )
        except Exception as cb_err:
            logger.debug(f"Circuit breaker prefetch check non-fatal error: {cb_err}")

        # Direct in-memory computation of satisfied tools (excluding failed tools)
        satisfied_tools = set()
        for key, val in bundled_data.items():
            if isinstance(val, dict) and "error" in val:
                continue
            tool_name = PREFETCH_KEY_TO_TOOL.get(key)
            if tool_name:
                satisfied_tools.add(tool_name)

        logger.info(f"Prefetch complete ({len(satisfied_tools)} tools satisfied). Compressing output for LLM context.")
        terminal_dashboard = self._synthesize_tier1_terminal(bundled_data)
        if "_causal_yield_curve" in terminal_dashboard:
            bundled_data["yield_curve_regime_causal"] = terminal_dashboard.pop("_causal_yield_curve")
        if "_causal_dxy_regime" in terminal_dashboard:
            bundled_data["dxy_regime"] = terminal_dashboard.pop("_causal_dxy_regime")
        bundled_data = {"_tier1_executive_macro_terminal": terminal_dashboard, **bundled_data}
        compressed_json = self._compress_json(bundled_data)
        return compressed_json, satisfied_tools, bundled_data

    def _synthesize_tier1_terminal(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Synthesizes high-saliency Tier 1 Executive Macro Terminal Dashboard."""
        terminal: Dict[str, Any] = {}

        # 1. Causal 4-quadrant curve regime & DXY polarity metrics (SSoT helper)
        enrich_stage1_terminal_causal(data, terminal)

        ry_ctx = data.get("real_yield_context", {})
        if isinstance(ry_ctx, dict) and ry_ctx.get("real_us10y_yield_pct") is not None:
            terminal["real_rates_context"] = (
                f"10Y TIPS Real Yield={ry_ctx.get('real_us10y_yield_pct')}% | Breakeven={ry_ctx.get('estimated_breakeven_inflation_pct', 'N/A')}%"
            )

        # 2. DXY & VIX spot levels
        dxy_data = data.get("dxy", {})
        dxy_val = (
            dxy_data.get("latest", {}).get("close") or dxy_data.get("value") if isinstance(dxy_data, dict) else None
        )
        vix_data = data.get("vix", {})
        vix_val = (
            vix_data.get("latest", {}).get("close") or vix_data.get("value") if isinstance(vix_data, dict) else None
        )
        terminal["market_volatility_dxy_vix"] = f"DXY={dxy_val or 'N/A'} | VIX={vix_val or 'N/A'}"

        # 3. FedWatch Trajectory
        fw_comp = data.get("fedwatch_comparison", {})
        if isinstance(fw_comp, dict) and fw_comp.get("shift_summary"):
            terminal["fedwatch_shift"] = fw_comp.get("shift_summary")

        # 4. Central Bank Rates
        cb_rates = data.get("interest_rates", data.get("central_bank_rates", {}))
        if isinstance(cb_rates, dict) and "rates" in cb_rates:
            rates_obj = cb_rates["rates"]
            if isinstance(rates_obj, dict):
                terminal["central_bank_policy_rates"] = {
                    k: v.get("rate") or v.get("rate_pct")
                    for k, v in rates_obj.items()
                    if isinstance(v, dict) and (v.get("rate") is not None or v.get("rate_pct") is not None)
                }
            elif isinstance(rates_obj, list):
                terminal["central_bank_policy_rates"] = {
                    item.get("bank"): item.get("rate_pct") or item.get("rate")
                    for item in rates_obj
                    if isinstance(item, dict)
                    and item.get("bank")
                    and (item.get("rate_pct") is not None or item.get("rate") is not None)
                }

        # 4b. Central Bank Redline Shift
        cb_diff = data.get("cb_redline_diff", {})
        if isinstance(cb_diff, dict) and cb_diff.get("status") == "success":
            shift = cb_diff.get("monetary_tone_shift", {})
            mods = cb_diff.get("redline_modifications", {})
            add_samples = "; ".join([s.replace("+ [NEW] ", "") for s in mods.get("key_additions", [])[:2]])
            diff_summary = (
                f"{cb_diff.get('bank')} {cb_diff.get('doc_type')}: {shift.get('classification')} "
                f"(Delta: {shift.get('delta_score', 0.0):+.2f})"
            )
            if add_samples:
                diff_summary += f" | Key Additions: {add_samples}"
            terminal["central_bank_redline_shift"] = diff_summary

        # 5. Crypto Funding Rate (if present)
        f_rate = data.get("funding_rate", {})
        if isinstance(f_rate, dict):
            fr_val = f_rate.get("funding_rate") or f_rate.get("average_funding_rate")
            if fr_val is not None:
                terminal["crypto_perp_funding_rate"] = f"{fr_val}%"

        # 6. Cross-Asset 24h/5d Price Momentum & Reconciliation Matrix
        cross_mom = data.get("cross_asset_momentum")
        if isinstance(cross_mom, dict) and cross_mom:
            mom_entries = []
            for sym, m_data in cross_mom.items():
                if not isinstance(m_data, dict) or "error" in m_data:
                    continue
                c_1d = m_data.get(
                    "change_1d_pct",
                    m_data.get("change_24h_pct", m_data.get("change_pct", m_data.get("pct_change", "N/A"))),
                )
                c_5d = m_data.get("change_5d_pct", m_data.get("roc_pct", m_data.get("pct_change", "N/A")))
                trend_str = m_data.get("trend", m_data.get("direction", m_data.get("momentum_bias", "N/A")))
                curr_px = m_data.get("current_price", m_data.get("latest_close"))
                px_str = (
                    f"current_px={curr_px:.2f} | "
                    if isinstance(curr_px, (int, float))
                    else (f"current_px={curr_px} | " if curr_px else "")
                )
                mom_entries.append(f"{sym}: {px_str}change_1d_pct={c_1d}% | change_5d_pct={c_5d}% | trend={trend_str}")
            if mom_entries:
                terminal["cross_asset_momentum_matrix"] = (
                    "[CROSS-ASSET 24H/5D PRICE MOMENTUM & RECONCILIATION MATRIX] "
                    + " ; ".join(mom_entries)
                    + " | CRITICAL SPOT GROUNDING: Use current_px above as the mandatory anchor reference for all price levels and invalidation_level in per_asset_macro_matrix. Do NOT hallucinate obsolete historical price levels. "
                    "ANTI-STICKY RECONCILIATION: Reconcile static yield levels against active 24h/5d cross-asset price momentum. "
                    "Do NOT output a sticky one-way counter-trend bias if 24h & 5d momentum are moving in the opposite direction without a fresh <12h catalyst."
                )

        if isinstance(data.get("council_macro_pillars"), dict) and data["council_macro_pillars"]:
            terminal["council_macro_pillars"] = data["council_macro_pillars"]
        if isinstance(data.get("timesfm_pillar_matrix"), dict) and data["timesfm_pillar_matrix"]:
            terminal["timesfm_pillar_matrix"] = data["timesfm_pillar_matrix"]

        return terminal

    def _compress_json(self, data: Dict[str, Any]) -> str:
        """Compress data to save tokens using caveman logic and context compressor."""
        compressed = compress_tool_payload(data)
        if isinstance(compressed, (str, dict)):
            try:
                compressor_cls = get_prompt_compressor_factory()
                if compressor_cls is not None:
                    compressor = compressor_cls(self.settings)
                    return compressor.compress_stage1_bundle(compressed, max_tokens=6000)
            except Exception as exc:
                logger.debug("Stage1Prefetcher prompt compression fell back to raw JSON: %s", exc)
        return json.dumps(compressed, default=str)
