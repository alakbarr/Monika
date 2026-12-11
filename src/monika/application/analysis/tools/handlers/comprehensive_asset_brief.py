"""Single-call Comprehensive Institutional Asset Brief tool handler (SSR + SMC + Macro + Brackets)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
import inspect
import logging
import math
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.causal_telemetry import (
    build_v6_bracket_options,
    coerce_ohlcv_bar_rows,
    compute_dxy_regime_metrics,
    compute_macro_decoupling_metrics,
    compute_quantitative_checks,
    compute_structural_runway_atr,
    compute_timeframe_ssr_metrics,
    evaluate_anti_falling_knife_guard,
)
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.application.bootstrap import resolve_port
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_symbol, resolve_instrument_identity
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

logger = logging.getLogger("TradingAgent.Tools.ComprehensiveBrief")


async def _maybe_await(res: object) -> Any:
    if inspect.isawaitable(res):
        return await res
    return res


def _clean_symbol_input(raw: object) -> str:
    return canonical_symbol(str(raw or "").strip())


def _compact_zone(item: object) -> dict[str, Any]:
    if isinstance(item, Mapping):
        return {str(k): v for k, v in item.items() if v is not None}
    out: dict[str, Any] = {}
    for attr in (
        "zone_type",
        "direction",
        "price",
        "level",
        "price_high",
        "price_low",
        "gap_high",
        "gap_low",
        "zone_high",
        "zone_low",
        "high",
        "low",
        "timeframe",
    ):
        val = getattr(item, attr, None)
        if val is not None:
            out[attr] = val
    return out


async def handle_get_comprehensive_asset_brief(
    args: dict[str, Any],
    *,
    session: Any = None,
    **kwargs: object,
) -> dict[str, Any]:
    """Assemble verified live price, D1/H4/H1/M15 SSR, DXY/macro regime, SMC runway, and V7 brackets."""
    _ = kwargs
    raw_sym = str(args.get("symbol") or "").strip().upper()
    if not raw_sym:
        return {"status": "error", "error": "Parameter 'symbol' wajib diisi."}

    canon = _clean_symbol_input(raw_sym)
    eff_tf = str(args.get("timeframe") or "H4").strip().upper()
    include_news = bool(args.get("include_news", True))
    now_utc = clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=UTC)

    tf_ssr: dict[str, dict[str, Any]] = {}
    sr_zones: list[dict[str, Any]] = []
    smc_zones: list[dict[str, Any]] = []
    latest_price: Optional[float] = None
    live_quote: dict[str, Any] = {}

    # 1. Live broker tick / quote (best-effort via ToolMarketRuntimePort)
    try:
        rt_port = resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)
        broker = rt_port.get_broker_client()
        if broker is not None:
            sym_info_fn = getattr(broker, "get_symbol_info", None)
            if callable(sym_info_fn):
                sym_info = await _maybe_await(sym_info_fn(raw_sym))
                if isinstance(sym_info, Mapping):
                    bid = sym_info.get("bid")
                    ask = sym_info.get("ask")
                    spread_pts = sym_info.get("spread")
                    if isinstance(bid, (int, float)) and float(bid) > 0.0:
                        latest_price = float(bid)
                    live_quote = {
                        "bid": bid,
                        "ask": ask,
                        "spread_points": spread_pts,
                        "stops_level": sym_info.get("stops_level"),
                    }
    except Exception as rt_exc:
        logger.debug(f"[{canon}] Runtime broker quote lookup skipped: {rt_exc}")

    # 2. Historical OHLCV & SMC/SR structures via ToolMarketStorePort
    closes_d1: list[float] = []
    if session is not None:
        try:
            mkt_store = resolve_port("tool_market_store", ToolMarketStorePort)
            for tf in ("D1", "H4", "H1", "M15"):
                bars = await mkt_store.list_ohlcv_bars(
                    symbol=canon, timeframe=tf, ascending=False, limit=40, tx=session
                )
                bar_list = coerce_ohlcv_bar_rows(bars)
                tf_ssr[tf] = compute_timeframe_ssr_metrics(bar_list)
                if tf == "D1" and bar_list:
                    closes_d1 = [float(b["close"]) for b in bar_list if isinstance(b.get("close"), (int, float))]
                if latest_price is None and bar_list:
                    last_c = bar_list[-1].get("close")
                    if isinstance(last_c, (int, float)) and float(last_c) > 0.0:
                        latest_price = float(last_c)

            sr_raw = await mkt_store.list_sr_zones(symbol=canon, timeframe=eff_tf, limit=8, tx=session)
            sr_zones = [_compact_zone(z) for z in sr_raw]
            ob_raw = await mkt_store.list_order_blocks(symbol=canon, timeframe=eff_tf, limit=6, tx=session)
            fvg_raw = await mkt_store.list_fvg_zones(symbol=canon, timeframe=eff_tf, limit=6, tx=session)
            smc_zones = [_compact_zone(z) for z in (*ob_raw, *fvg_raw)]
        except Exception as mkt_exc:
            logger.debug(f"[{canon}] ToolMarketStore lookup error: {mkt_exc}")

    # 3. Macro context, DXY regime, decoupling, Stage-1 brief & calendar via MacroDataPort
    dxy_regime: dict[str, Any] = {"valid": False, "usd_polarity": "UNKNOWN"}
    decoupling: dict[str, Any] = {"decoupling_summary": "INSUFFICIENT_HISTORY"}
    upcoming_events: list[dict[str, Any]] = []
    recent_news: list[dict[str, Any]] = []
    stage1_brief_summary: dict[str, Any] = {}
    macro_crisis_veto = False

    if session is not None:
        try:
            macro_port = get_macro_data_port(session)
            if macro_port is not None:
                dxy_rows = await macro_port.get_latest_dxy(limit=25, as_of=now_utc)
                dxy_bars = [
                    {
                        "timestamp": r.get("record_date") or r.get("date") or idx,
                        "open": r.get("close") or r.get("value"),
                        "high": r.get("close") or r.get("value"),
                        "low": r.get("close") or r.get("value"),
                        "close": r.get("close") or r.get("value"),
                    }
                    for idx, r in enumerate(reversed(list(dxy_rows)))
                    if isinstance(r, Mapping)
                ]
                dxy_regime = compute_dxy_regime_metrics(dxy_bars)
                dxy_closes = [float(b["close"]) for b in dxy_bars if isinstance(b.get("close"), (int, float))]
                if closes_d1 and dxy_closes:
                    decoupling = compute_macro_decoupling_metrics(closes_d1, dxy_closes=dxy_closes)

                cal_rows = await macro_port.get_economic_calendar(
                    start_time=now_utc - timedelta(hours=2),
                    end_time=now_utc + timedelta(hours=48),
                    impacts=["HIGH"],
                    limit=8,
                )
                upcoming_events = [dict(ev) for ev in cal_rows if isinstance(ev, Mapping)][:6]

                brief = await macro_port.get_latest_fundamental_brief(as_of=now_utc)
                if isinstance(brief, Mapping):
                    sentiment = str(brief.get("risk_sentiment") or "UNKNOWN")
                    stage1_brief_summary = {
                        "risk_sentiment": sentiment,
                        "confidence": brief.get("confidence"),
                        "generated_at": str(brief.get("generated_at") or ""),
                    }
                    macro_crisis_veto = "CRISIS" in sentiment.upper()

                if include_news:
                    news_rows = await macro_port.get_news_items_window(
                        start_time=now_utc - timedelta(hours=24),
                        end_time=now_utc,
                        impacts=["BREAKING", "HIGH"],
                    )
                    recent_news = [dict(n) for n in news_rows if isinstance(n, Mapping)][:5]
        except Exception as macro_exc:
            logger.debug(f"[{canon}] MacroDataPort lookup error: {macro_exc}")

    # 4. Open exposure check via ToolTradeIntelStorePort
    open_positions_count = 0
    if session is not None:
        try:
            ti_store = resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)
            open_pos = await ti_store.list_open_positions(tx=session, symbol=canon)
            open_positions_count = len(open_pos)
        except Exception as pos_exc:
            logger.debug(f"[{canon}] Open positions check skipped: {pos_exc}")

    # 5. Deterministic Runway, Anti-Falling-Knife Guard, Quantitative Checks, & V7 Brackets
    h4_ssr = tf_ssr.get("H4", {"valid": False})
    h1_ssr = tf_ssr.get("H1", {"valid": False})
    d1_ssr = tf_ssr.get("D1", {"valid": False})
    eff_atr = h4_ssr.get("atr14") or h1_ssr.get("atr14")

    runway = compute_structural_runway_atr(
        float(latest_price or 0.0),
        float(eff_atr or 0.0),
        sr_zones=sr_zones,
        smc_zones=smc_zones,
    )
    knife_guard = evaluate_anti_falling_knife_guard(
        h4_ssr=h4_ssr,
        h1_ssr=h1_ssr,
        d1_ssr=d1_ssr,
        macro_crisis_veto=macro_crisis_veto,
    )

    ccys = get_symbol_currencies(canon)
    is_usd_base = len(ccys) >= 1 and ccys[0] == "USD"
    is_usd_quote = len(ccys) >= 2 and ccys[1] == "USD"
    q_checks = compute_quantitative_checks(
        h4_ssr=h4_ssr,
        h1_ssr=h1_ssr,
        dxy_regime=dxy_regime,
        runway=runway,
        knife_guard=knife_guard,
        symbol_is_usd_base=is_usd_base,
        symbol_is_usd_quote=is_usd_quote,
    )
    brackets = (
        build_v6_bracket_options(canon, float(latest_price), float(eff_atr))
        if (
            latest_price is not None
            and math.isfinite(latest_price)
            and latest_price > 0.0
            and eff_atr is not None
            and float(eff_atr) > 0.0
        )
        else {"valid": False, "error": "insufficient_price_or_atr"}
    )

    ident = resolve_instrument_identity(canon)
    return {
        "status": "success" if latest_price is not None else "partial_offline",
        "symbol": canon,
        "requested_symbol": raw_sym,
        "asset_class": ident.asset_class,
        "pip_size": ident.pip_size,
        "generated_at_utc": now_utc.isoformat(),
        "current_price": latest_price,
        "live_quote": live_quote,
        "open_positions_on_symbol": open_positions_count,
        "timeframe_ssr": tf_ssr,
        "dxy_regime": dxy_regime,
        "macro_decoupling": decoupling,
        "stage1_macro_brief": stage1_brief_summary,
        "upcoming_high_impact_events": upcoming_events,
        "recent_breaking_high_news": recent_news,
        "structural_runway_atr": runway,
        "sr_zones": sr_zones[:6],
        "smc_zones": smc_zones[:6],
        "anti_falling_knife_guard": knife_guard,
        "quantitative_checks": q_checks,
        "v7_brackets": brackets,
    }


@register_tool(
    "get_comprehensive_asset_brief",
    aliases=["comprehensive_asset_brief", "asset_brief"],
    category="TECHNICAL",
    parallel_safe=True,
)
class ComprehensiveAssetBriefHandler(ToolHandler):
    name = "get_comprehensive_asset_brief"
    category = "TECHNICAL"
    parallel_safe = True

    async def execute(
        self,
        args: dict[str, Any],
        session: Any = None,
        executor: Any = None,
        **kwargs: object,
    ) -> object:
        eff_session = session or getattr(executor, "session", None)
        return await handle_get_comprehensive_asset_brief(args, session=eff_session, **kwargs)


__all__ = ["ComprehensiveAssetBriefHandler", "handle_get_comprehensive_asset_brief"]
