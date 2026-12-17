from collections.abc import Iterable
import inspect
import json
import logging
from types import SimpleNamespace
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.FactSheet")


async def build_fact_sheet(session: Any, analysis_id: Any) -> Dict[str, Any]:
    """
    Build a deterministically verified fact sheet for the debate node.
    This prevents AI hallucination during debates by providing an exact ground-truth reference.
    """
    port = get_analysis_data_port(session)
    if not isinstance(analysis_id, (int, str)):
        analysis = analysis_id
    else:
        ana_dict = await port.get_analysis_by_id(int(analysis_id)) if port is not None else None
        analysis = SimpleNamespace(**ana_dict) if ana_dict is not None else None

    if not analysis:
        raise ValueError(f"Analysis {analysis_id} not found for fact sheet")

    as_of_fact = getattr(analysis, "generated_at", None) or clock.get_simulated_now() or clock.now()
    eod_cutoff = clock.get_eod_cutoff(as_of_fact)

    entry_zone = {}
    if entry_zone_str := analysis.entry_zone:
        try:
            entry_zone = json.loads(entry_zone_str)
        except Exception as exc:
            logger.debug("FactSheet entry_zone JSON parse skipped: %s", exc)

    entry_price = entry_zone.get("price") or analysis.price_at_analysis or 0
    sl = analysis.stop_loss or 0
    tp = analysis.take_profit or 0
    sl_dist = abs(entry_price - sl) if sl != 0 else 0
    tp_dist = abs(entry_price - tp) if tp != 0 else 0
    rr_calculated = tp_dist / sl_dist if sl_dist > 0 else 0

    # Fetch ATR
    atr_row = (
        await port.get_latest_indicator(analysis.symbol, "H4", "ATR_14", as_of=as_of_fact) if port is not None else None
    )

    atr = 0
    if atr_row:
        try:
            raw_val = atr_row.get("value_json")
            raw = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
            atr = float((raw.get("atr", 0) if isinstance(raw, dict) else raw) or 0)
        except Exception as exc:
            logger.debug("FactSheet ATR value_json parse skipped: %s", exc)

    # Check FVG & OB proximity
    smc_zones = (
        await port.get_active_smc_zones(analysis.symbol, ["H4", "H1"], as_of=as_of_fact, limit=5)
        if (entry_price and entry_price > 0 and port is not None)
        else {"fvg_zones": [], "order_blocks": []}
    )
    nearest_fvg = "NONE"
    fvg_distance = float("inf")
    fvg_list = smc_zones.get("fvg_zones") or smc_zones.get("fvgs") or []
    for fvg in fvg_list:
        mid = (float(fvg["gap_high"]) + float(fvg["gap_low"])) / 2
        dist = abs(entry_price - mid)
        if dist < fvg_distance:
            fvg_distance = dist
            nearest_fvg = f"FVG {fvg['direction']}: {float(fvg['gap_low']):.5f}-{float(fvg['gap_high']):.5f}"

    nearest_ob = "NONE"
    ob_distance = float("inf")
    ob_list = smc_zones.get("order_blocks") or smc_zones.get("obs") or []
    for ob in ob_list:
        mid = (float(ob["price_high"]) + float(ob["price_low"])) / 2
        dist = abs(entry_price - mid)
        if dist < ob_distance:
            ob_distance = dist
            nearest_ob = f"OB {ob['direction']}: {float(ob['price_low']):.5f}-{float(ob['price_high']):.5f}"

    # Fetch currency bias and DXY
    brief = await port.get_latest_fundamental_brief(as_of=as_of_fact) if port is not None else None

    currency_bias_str = "N/A"
    if brief and brief.get("structured_json"):
        try:
            b_data = json.loads(brief["structured_json"])
            currency_bias_str = b_data.get("currency_bias") or "N/A"
        except Exception as exc:
            logger.debug("FactSheet currency_bias parse skipped: %s", exc)

    macro = get_macro_data_port(session)
    dxy_rows = await macro.get_latest_dxy(limit=5, as_of=eod_cutoff) if macro is not None else []
    dxy_trend = "unknown"
    if len(dxy_rows) >= 3:
        dxy_trend = "strengthening" if float(dxy_rows[0]["close"]) > float(dxy_rows[-1]["close"]) else "weakening"

    from monika.core.risk.quant_scorecard import extract_confluence_factors

    confluence_factors = extract_confluence_factors(analysis.confluence_factors_json)

    # Fetch historical win rate for this symbol
    historical_positions = (
        await port.get_closed_positions(symbol=analysis.symbol, as_of=as_of_fact) if port is not None else []
    )

    win_rate = 0.0
    total_trades = len(historical_positions)
    if total_trades > 0:
        winning_trades = sum(1 for p in historical_positions if p.get("pnl") and p["pnl"] > 0)
        win_rate = winning_trades / total_trades
    else:
        try:
            paper_trades = (
                await port.get_paper_trades(symbol=analysis.symbol, status="closed", as_of=as_of_fact)
                if port is not None
                else []
            )
            total_trades = len(paper_trades)
            if total_trades > 0:
                winning_trades = sum(
                    1
                    for p in paper_trades
                    if (p.get("pnl_pct") or 0) > 0 or (p.get("pnl") or 0) > 0 or (p.get("realized_pnl") or 0) > 0
                )
                win_rate = winning_trades / total_trades
        except Exception as exc:
            logger.debug("FactSheet trade history stats skipped: %s", exc)

    core_mem_str = None
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

        mem_mgr = LayeredMemoryManager({})
        core_mem_str = await mem_mgr.get_core_memory(session)
    except Exception as exc:
        logger.debug("FactSheet core memory load skipped: %s", exc)

    vix_val = None
    try:
        vix_row = await macro.get_latest_vix(as_of=eod_cutoff) if macro is not None else None
        if vix_row and vix_row.get("close") is not None:
            vix_val = round(float(vix_row["close"]), 1)
    except Exception as exc:
        logger.debug("FactSheet VIX lookup skipped: %s", exc)

    chronicle_str = None
    sys_cfg: Dict[str, Any] = {}
    try:
        from monika.application.analysis.memory.chronicle_writer import ChronicleWriter
        from monika.core.config.settings import load_all_config

        sys_cfg = load_all_config()
        c_writer = ChronicleWriter(sys_cfg)
        chronicle_str = await c_writer.get_condensed_chronicle_bullets(session, analysis.symbol, days_back=30, limit=4)
        if not chronicle_str:
            chronicle_str = await c_writer.get_chronicle_for_symbol(session, analysis.symbol, days_back=30, limit=3)
    except Exception as c_err:
        logger.debug(f"FactSheet chronicle fetch failed: {c_err}")

    # Order Flow & Liquidity Delta
    order_flow_data = {
        "mode": "SYNTHETIC_TICK_RULE",
        "book_imbalance": 0.0,
        "cvd_session": 0.0,
        "cvd_divergence": "NONE",
    }
    try:
        from monika.application.services.order_flow_service import fetch_latest_order_flow

        of_snap = await fetch_latest_order_flow(session, analysis.symbol)
        if of_snap:
            order_flow_data = {
                "mode": of_snap.mode,
                "book_imbalance": of_snap.order_book_imbalance,
                "cvd_session": of_snap.cvd_session_delta,
                "cvd_divergence": of_snap.cvd_divergence,
                "vpin": getattr(of_snap, "vpin", None),
            }
    except Exception as of_err:
        logger.debug(f"FactSheet order flow fetch note: {of_err}")

    curr_px = float(entry_price or getattr(analysis, "price_at_analysis", 0) or 0.0)
    atr_val = float(atr or 0.0)
    dealing_range_pos = 0.5
    h4_impulse_atr = 0.0
    h4_rows: list[Any] = []
    try:
        d1_rows = (
            await port.get_ohlcv_bars(analysis.symbol, "D1", limit=20, as_of=as_of_fact) if port is not None else []
        )
        h4_rows = (
            await port.get_ohlcv_bars(analysis.symbol, "H4", limit=20, as_of=as_of_fact) if port is not None else []
        )
        dr_rows = d1_rows or h4_rows
        if dr_rows:
            if all(r.get("timestamp") is not None for r in dr_rows):
                dr_rows = sorted(dr_rows, key=lambda r: r["timestamp"])
            dr_highs = [float(r["high"]) for r in dr_rows if r.get("high") is not None]
            dr_lows = [float(r["low"]) for r in dr_rows if r.get("low") is not None]
            dr_closes = [float(r["close"]) for r in dr_rows if r.get("close") is not None]
            ref_px_dr = curr_px if curr_px > 0 else (dr_closes[-1] if dr_closes else 0.0)
            if dr_highs and dr_lows and max(dr_highs) > min(dr_lows) and ref_px_dr > 0:
                raw_pos = (ref_px_dr - min(dr_lows)) / (max(dr_highs) - min(dr_lows))
                dealing_range_pos = round(max(0.0, min(1.0, raw_pos)), 4)
        if h4_rows:
            if all(r.get("timestamp") is not None for r in h4_rows):
                h4_rows = sorted(h4_rows, key=lambda r: r["timestamp"])
            highs = [float(r["high"]) for r in h4_rows if r.get("high") is not None]
            lows = [float(r["low"]) for r in h4_rows if r.get("low") is not None]
            closes = [float(r["close"]) for r in h4_rows if r.get("close") is not None]
            ref_px = curr_px if curr_px > 0 else (closes[-1] if closes else 0.0)
            if atr_val <= 0 and highs and lows and len(highs) == len(lows):
                atr_val = float(sum(h - l for h, l in zip(highs, lows)) / len(highs))
            if len(closes) >= 4 and atr_val > 0 and ref_px > 0:
                h4_impulse_atr = round((ref_px - closes[-4]) / atr_val, 4)
            elif len(closes) >= 2 and atr_val > 0 and ref_px > 0:
                h4_impulse_atr = round((ref_px - closes[0]) / atr_val, 4)
    except Exception as h4_err:
        logger.debug(f"FactSheet H4 dealing range/impulse calculation note: {h4_err}")

    biases_dict: Dict[str, str] = {}
    raw_spec = getattr(analysis, "specialist_biases_json", None)
    if raw_spec:
        try:
            parsed_spec = json.loads(raw_spec) if isinstance(raw_spec, str) else raw_spec
            if isinstance(parsed_spec, dict):
                inner_biases = parsed_spec.get("biases")
                if isinstance(inner_biases, dict):
                    biases_dict = {str(k).lower(): str(v).lower() for k, v in inner_biases.items() if v}
                else:
                    biases_dict = {
                        str(k).lower(): str(v).lower()
                        for k, v in parsed_spec.items()
                        if k in ("technical", "sentiment", "macro") and isinstance(v, str)
                    }
        except Exception as exc:
            logger.debug("FactSheet specialist output parse skipped: %s", exc)

    from monika.application.analysis.stages.per_asset.specialist_council import (
        compute_specialist_consensus_summary,
    )

    spec_summary = compute_specialist_consensus_summary(biases_dict, dealing_range_pos=dealing_range_pos)
    synergy_state = spec_summary["synergy_state"]
    dominant_bias = spec_summary["dominant_bias"]

    specialist_consensus = {
        "biases": biases_dict,
        "synergy_state": synergy_state,
        "dominant_bias": dominant_bias,
    }

    from monika.core.config.risk_defaults import DEFAULT_DEALING_RANGE_DISCOUNT, DEFAULT_DEALING_RANGE_PREMIUM

    if 0.40 <= dealing_range_pos <= 0.60 and abs(h4_impulse_atr) < 0.25:
        regime_classification = "EQUILIBRIUM_DEAD_ZONE_CHOP"
    elif synergy_state == "crowded_tech_sent_trap_vs_macro":
        regime_classification = "CROWDED_TECH_SENT_TRAP_VS_MACRO"
    elif h4_impulse_atr >= 1.25:
        regime_classification = "BULLISH_IMPULSE_BREAKOUT"
    elif h4_impulse_atr <= -1.25:
        regime_classification = "BEARISH_IMPULSE_BREAKOUT"
    elif dealing_range_pos >= DEFAULT_DEALING_RANGE_PREMIUM and h4_impulse_atr < 1.25:
        regime_classification = "PREMIUM_DISTRIBUTION_ZONE"
    elif dealing_range_pos <= DEFAULT_DEALING_RANGE_DISCOUNT:
        regime_classification = "DISCOUNT_ACCUMULATION_ZONE"
    else:
        regime_classification = "MID_RANGE_DIRECTIONAL_FLOW"

    daily_range_context: Dict[str, Any] = {}
    try:
        from monika.application.analysis.calculators.daily_range_calculator import compute_daily_range_context

        adr_res = await compute_daily_range_context(
            session, analysis.symbol, sys_cfg or {}, atr_h4=atr_val if atr_val > 0 else None
        )
        if isinstance(adr_res, dict):
            daily_range_context = adr_res
    except Exception as adr_err:
        logger.debug(f"FactSheet daily_range_context note: {adr_err}")

    bracket_options: Dict[str, Any] = {}
    try:
        from monika.application.analysis.calculators.invariant_calculator import generate_concrete_bracket_options

        eff_atr = atr_val if atr_val > 0 else (curr_px * 0.005 if curr_px > 0 else 0.0)
        eff_adr = float(daily_range_context.get("adr_5d") or 0.0) if daily_range_context else 0.0
        if eff_adr <= 0.0:
            eff_adr = 2.2 * eff_atr
        if curr_px > 0 and eff_atr > 0:
            bracket_options = generate_concrete_bracket_options(
                symbol=analysis.symbol,
                current_price=curr_px,
                atr=eff_atr,
                adr_5d=eff_adr,
                regime_classification=regime_classification,
                h4_impulse_atr=h4_impulse_atr,
            )
    except Exception as bo_err:
        logger.debug(f"FactSheet bracket_options note: {bo_err}")

    active_market_session = "Standard Trading"
    try:
        from monika.domain.market.session_info import get_current_market_session

        s_info = get_current_market_session(as_of_fact)
        if isinstance(s_info, dict) and s_info.get("active_sessions"):
            active_market_session = "+".join(s_info["active_sessions"])
    except Exception as s_err:
        logger.debug(f"FactSheet session fetch note: {s_err}")

    from monika.domain.execution.market_friction import default_friction_for_symbol
    from monika.domain.risk.instruments.instruments import get_instrument_spec

    friction_profile = default_friction_for_symbol(analysis.symbol)
    spread_pips = round(float(friction_profile["spread_pips"]), 3)
    inst_spec = get_instrument_spec(analysis.symbol)
    spread_price = float(friction_profile["spread_pips"]) * float(inst_spec.pip_size) if inst_spec is not None else 0.0
    spread_to_sl_pct = round((spread_price / sl_dist) * 100.0, 2) if (spread_price > 0.0 and sl_dist > 0.0) else None

    # Populate all 7 DebateEvidenceAuditor precheck telemetry fields cleanly without blocking fallbacks
    minutes_to_event: Optional[float] = None
    news_blackout_4h = False
    try:
        cal_fn = getattr(macro, "get_economic_calendar", None) if macro is not None else None
        if callable(cal_fn):
            from datetime import datetime, timedelta, timezone

            ref_t = (
                as_of_fact.replace(tzinfo=timezone.utc)
                if isinstance(as_of_fact, datetime) and as_of_fact.tzinfo is None
                else as_of_fact
            )
            if isinstance(ref_t, datetime):
                raw_ev = cal_fn(
                    start_time=ref_t,
                    end_time=ref_t + timedelta(hours=4),
                    impacts=["HIGH"],
                    limit=5,
                )
                ev_rows_obj = await raw_ev if inspect.isawaitable(raw_ev) else raw_ev
                ev_rows = list(ev_rows_obj) if isinstance(ev_rows_obj, Iterable) else []
                for ev in ev_rows:
                    ev_ts = ev.get("event_time") or ev.get("scheduled_at") if isinstance(ev, dict) else None
                    if isinstance(ev_ts, str):
                        try:
                            ev_ts = datetime.fromisoformat(ev_ts.replace("Z", "+00:00"))
                        except ValueError:
                            ev_ts = None
                    if isinstance(ev_ts, datetime):
                        ev_utc = ev_ts.replace(tzinfo=timezone.utc) if ev_ts.tzinfo is None else ev_ts
                        diff_m = (ev_utc - ref_t).total_seconds() / 60.0
                        if 0.0 <= diff_m <= 240.0 and (minutes_to_event is None or diff_m < minutes_to_event):
                            minutes_to_event = round(diff_m, 1)
                news_blackout_4h = minutes_to_event is not None and minutes_to_event <= 240.0
    except Exception as cal_err:
        logger.debug(f"FactSheet calendar precheck note: {cal_err}")

    priced_in_val: Optional[int] = getattr(analysis, "priced_in_score", None)
    if priced_in_val is None and brief and brief.get("structured_json"):
        try:
            pi_scores = json.loads(brief["structured_json"]).get("asset_priced_in_scores", {})
            raw_pi = pi_scores.get(analysis.symbol) if isinstance(pi_scores, dict) else None
            if raw_pi is not None:
                priced_in_val = int(raw_pi)
        except Exception as exc:
            logger.debug("FactSheet priced-in score parse skipped: %s", exc)

    distance_ema20_atr: Optional[float] = None
    causal_ssr: Dict[str, Any] = {}
    try:
        from monika.application.analysis.calculators.causal_telemetry import compute_timeframe_ssr_metrics

        if len(h4_rows) >= 20:
            causal_ssr = compute_timeframe_ssr_metrics(h4_rows)
            if causal_ssr.get("valid") and causal_ssr.get("z20") is not None:
                distance_ema20_atr = round(float(causal_ssr["z20"]), 3)
    except Exception as ssr_err:
        logger.debug(f"FactSheet causal SSR note: {ssr_err}")

    retail_same_side_pct: Optional[float] = None
    try:
        cfg_fn = getattr(port, "get_system_config", None) if port is not None else None
        if callable(cfg_fn):
            raw_cfg = cfg_fn("fxssi_sentiment_latest")
            raw_fxssi = await raw_cfg if inspect.isawaitable(raw_cfg) else raw_cfg
            if isinstance(raw_fxssi, str) and raw_fxssi.strip():
                fx_ratios = json.loads(raw_fxssi).get("ratios") or {}
                sym_rat = fx_ratios.get(str(analysis.symbol).upper())
                if isinstance(sym_rat, dict):
                    dec_low = str(getattr(analysis, "decision", "") or "").lower()
                    raw_pct = sym_rat.get("long_pct") if dec_low == "buy" else sym_rat.get("short_pct")
                    if isinstance(raw_pct, (int, float)):
                        retail_same_side_pct = float(raw_pct)
    except Exception as sent_err:
        logger.debug(f"FactSheet retail crowding note: {sent_err}")

    vpin_val: Optional[float] = None
    if isinstance(order_flow_data.get("vpin"), (int, float)):
        vpin_val = float(order_flow_data["vpin"])

    live_spread = getattr(analysis, "spread_pips", None)
    spread_ratio = (
        round(float(live_spread) / max(0.01, float(spread_pips)), 3)
        if isinstance(live_spread, (int, float)) and spread_pips > 0
        else 1.0
    )

    fact_sheet = {
        "symbol": analysis.symbol,
        "proposed_decision": analysis.decision,
        "entry_price": entry_price,
        "stop_loss": sl,
        "take_profit": tp,
        "sl_dist": sl_dist,
        "tp_dist": tp_dist,
        "risk_reward_ratio": round(rr_calculated, 2),
        "confluence_score": analysis.confluence_score,
        "confluence_factors": confluence_factors,
        "rationale": analysis.rationale,
        "atr": round(atr_val, 5),
        "atr_14_h4": round(atr_val, 5),
        "dealing_range_pos": dealing_range_pos,
        "h4_impulse_atr": h4_impulse_atr,
        "specialist_consensus": specialist_consensus,
        "regime_classification": regime_classification,
        "daily_range_context": daily_range_context,
        "bracket_options": bracket_options,
        "nearest_fvg": nearest_fvg,
        "fvg_distance": round(fvg_distance, 5) if fvg_distance != float("inf") else None,
        "nearest_ob": nearest_ob,
        "ob_distance": round(ob_distance, 5) if ob_distance != float("inf") else None,
        "currency_bias": currency_bias_str,
        "dxy_trend": dxy_trend,
        "vix": vix_val,
        "fundamental_brief_confidence": (
            brief.get("confidence") if isinstance(brief, dict) else getattr(brief, "confidence", None)
        )
        if brief
        else None,
        "historical_win_rate_pct": round(win_rate * 100, 1),
        "historical_trades_count": total_trades,
        "active_core_regime_and_lessons": core_mem_str[:400] if core_mem_str else None,
        "active_market_chronicle": chronicle_str,
        "order_flow": order_flow_data,
        "active_market_session": active_market_session,
        "broker_spread_pips": spread_pips,
        "spread_to_sl_pct": spread_to_sl_pct,
        "news_blackout_4h": news_blackout_4h,
        "minutes_to_event": minutes_to_event,
        "spread_ratio": spread_ratio,
        "vpin": vpin_val,
        "priced_in_score": priced_in_val,
        "distance_from_ema20_atr": distance_ema20_atr,
        "retail_same_side_crowding_pct": retail_same_side_pct,
        "causal_ssr_h4": causal_ssr if causal_ssr.get("valid") else None,
    }

    try:
        from monika.application.graph.nodes.debate.helpers import inject_telemetry_reliability_into_fact_sheet

        fact_sheet = await inject_telemetry_reliability_into_fact_sheet(session, fact_sheet)
    except Exception as t_err:
        logger.debug(f"FactSheet telemetry injection error: {t_err}")

    # Inject empirical OHLCV market grounding table to strictly anchor debate agents
    try:
        from monika.application.analysis.grounding.market_grounding import MarketGroundingEngine

        fact_sheet["empirical_market_grounding"] = await MarketGroundingEngine.build_grounding_table(
            symbol=analysis.symbol, session=session, days_back=30, as_of=as_of_fact
        )
    except Exception as g_err:
        logger.debug(f"FactSheet grounding injection note: {g_err}")
        fact_sheet["empirical_market_grounding"] = ""

    # Inject user chart workspace summary and telemetry for debate agents (Wave 2)
    try:
        from monika.application.services.technical_indicator_service import TechnicalIndicatorService
        from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config

        workspace_config = normalize_chart_workspace_config(
            await port.resolve_chart_workspace_config(analysis.symbol) if port is not None else {}
        )
        tech_svc = TechnicalIndicatorService(session)
        ws_summary = await tech_svc.compute_multi_tf_workspace_summary(analysis.symbol, workspace_config)
        if ws_summary and ws_summary.get("overall_bias") and ws_summary.get("formatted_report"):
            fact_sheet["user_chart_workspace_telemetry"] = (
                f"[USER CHART WORKSPACE TELEMETRY]\n{str(ws_summary['formatted_report']).strip()}"
            )
            fact_sheet["user_chart_workspace_bias"] = ws_summary["overall_bias"]
            fact_sheet["user_chart_workspace_confluence_adj"] = ws_summary.get("confluence_adjustment", 0)
    except Exception as ws_err:
        logger.debug(f"FactSheet user chart workspace fetch note: {ws_err}")

    return fact_sheet
