# ==============================================================================
# File: scheduler/_edge_strategy_evaluators.py
# ==============================================================================

"""Ensemble conviction arbitration, level optimization, and reactive graph routing for EdgeStrategyRunner."""

from datetime import datetime, timedelta, timezone
import inspect
import json
import logging
import math
from typing import Any, Optional
import uuid

from monika.application.analysis.strategies.base_strategy import EdgeSignal
from monika.application.scheduler._edge_calendar_and_expiry import compute_leg_force_close_iso

logger = logging.getLogger(__name__)

_PENTA_SLEEVES: tuple[str, ...] = (
    "connors_rsi2_equity",
    "index_ibs_pullback",
    "metals_donchian_trend",
    "london_gold_breakout",
    "crypto_donchian_h4",
    "equity_intraday_gap_fade",
)


async def arbitrate_and_route_candidates(
    runner: Any,
    session: Any,
    symbol: str,
    candidates: list[EdgeSignal],
    now_ts: float,
    regime_dict: Optional[dict],
) -> None:
    """De-duplicate per-symbol candidate signals, arbitrate conflicts, and route selected signals."""
    from monika.application.scheduler import edge_strategy_runner as _esr

    directions = {(c.direction or "").lower() for c in candidates}
    if "buy" in directions and "sell" in directions:
        buy_candidates = [c for c in candidates if (c.direction or "").lower() == "buy"]
        sell_candidates = [c for c in candidates if (c.direction or "").lower() == "sell"]

        decay_mon = _esr.get_strategy_decay_monitor()

        def _get_strat_weight(s: EdgeSignal) -> float:
            health = decay_mon.get_health(s.strategy_id)
            state_val = getattr(health.state, "value", _esr.DecayState.ACTIVE.value).lower()
            multiplier = 1.0
            if state_val in (_esr.DecayState.MONITORING.value.lower(), "incubating"):
                multiplier = 0.8
            elif state_val in (_esr.DecayState.DECAYED.value.lower(), "degraded"):
                multiplier = 0.5
            return float(s.confidence or 0.5) * multiplier

        w_buy = sum(_get_strat_weight(c) for c in buy_candidates)
        w_sell = sum(_get_strat_weight(c) for c in sell_candidates)
        total_w = w_buy + w_sell

        buy_ratio = w_buy / total_w if total_w > 0 else 0.5
        sell_ratio = w_sell / total_w if total_w > 0 else 0.5

        if buy_ratio >= 0.70 and (w_buy - w_sell) >= 0.35:
            candidates = buy_candidates
            _esr.logger.info(
                f"[Ensemble] BUY conviction supermajority ({buy_ratio:.1%}, weight={w_buy:.2f} vs {w_sell:.2f}) "
                f"overrode dissenting sell signal(s) on {symbol}."
            )
        elif sell_ratio >= 0.70 and (w_sell - w_buy) >= 0.35:
            candidates = sell_candidates
            _esr.logger.info(
                f"[Ensemble] SELL conviction supermajority ({sell_ratio:.1%}, weight={w_sell:.2f} vs {w_buy:.2f}) "
                f"overrode dissenting buy signal(s) on {symbol}."
            )
        else:
            conflict_ids = [c.strategy_id for c in candidates]
            _esr.logger.warning(
                f"[Ensemble] Conflicting buy & sell signals on {symbol} across strategies {conflict_ids} "
                f"without supermajority (BUY={buy_ratio:.1%}, SELL={sell_ratio:.1%}). "
                f"Suppressing all to prevent market churn/whip."
            )
            return

    signals_to_route: list[EdgeSignal] = []
    if len(candidates) == 1:
        signals_to_route = [candidates[0]]
    else:
        ranked = sorted(
            candidates,
            key=lambda s: (
                float(getattr(s, "confidence", 0.0) or 0.0),
                float(getattr(s, "sharpe", 0.0) or s.meta.get("sharpe", 0.0) or 0.0),
            ),
            reverse=True,
        )
        orthogonal_multi = any(
            bool((getattr(c, "meta", None) or {}).get("orthogonal_portfolio"))
            or bool((getattr(c, "meta", None) or {}).get("pretrade_profile"))
            or c.strategy_id
            in (
                "asia_brk_metals",
                "metals_donchian_trend",
                "connors_rsi2_equity",
                "index_ibs_pullback",
                "crypto_donchian_h4",
                "equity_intraday_gap_fade",
                "london_gold_breakout",
                "cta_d1_trend",
            )
            for c in candidates
        )
        if orthogonal_multi:
            # S1 > S5 priority dedup on the same equity symbol
            present_sids = {c.strategy_id for c in ranked}
            if "connors_rsi2_equity" in present_sids and "equity_intraday_gap_fade" in present_sids:
                ranked = [c for c in ranked if c.strategy_id != "equity_intraday_gap_fade"]
            seen_sids: set[str] = set()
            for sig_item in ranked:
                if sig_item.strategy_id not in seen_sids:
                    seen_sids.add(sig_item.strategy_id)
                    signals_to_route.append(sig_item)
            _esr.logger.info(
                f"[ParallelQuant] Routing {len(signals_to_route)} orthogonal signals on {symbol}: "
                f"{[s.strategy_id for s in signals_to_route]}"
            )
        else:
            chosen_signal = ranked[0]
            base_conf = float(chosen_signal.confidence or 0.5)
            boosted_conf = min(base_conf + 0.05, 0.95)
            chosen_signal.confidence = boosted_conf
            all_ids = [c.strategy_id for c in candidates]
            chosen_signal.meta["ensemble_confirmed"] = True
            chosen_signal.meta["ensemble_strategies"] = all_ids
            _esr.logger.info(
                f"[Ensemble] Multi-strategy concordance on {symbol} ({all_ids}). "
                f"Selected {chosen_signal.strategy_id} with boosted confidence {boosted_conf:.2f}."
            )
            signals_to_route = [chosen_signal]

    for c in candidates:
        runner._signal_cooldowns[(c.strategy_id, symbol)] = now_ts

    for route_sig in signals_to_route:
        try:
            await runner._materialize_and_route(session, route_sig, regime_dict=regime_dict)
        except Exception as e:
            _esr.logger.error(f"[{route_sig.strategy_id}] routing failed for {symbol}: {e}")
            await session.rollback()


async def materialize_and_route(
    runner: Any,
    session: Any,
    sig: Any,
    regime_dict: Optional[dict] = None,
) -> None:
    """Resolve price/SL/TP levels, run SignalArbitrator, persist AssetAnalysis, and invoke ReactiveStateGraph."""
    from monika.application.scheduler import edge_strategy_runner as _esr

    if sig.entry_price is None:
        sig.entry_price = await runner._resolve_reference_price(session, sig)
        if sig.entry_price is None:
            _esr.logger.error(f"[{sig.strategy_id}] No reference price for {sig.symbol}, cannot route.")
            return

    if sig.stop_loss is None or sig.take_profit is None:
        exit_style = getattr(sig, "exit_style", "intraday_adr")

        if exit_style == "intraday_adr":
            from monika.application.analysis.calculators.intraday_level_optimizer import compute_optimal_levels

            levels = await compute_optimal_levels(
                session,
                sig.symbol,
                sig.direction,
                sig.entry_price,
                runner.settings,
                existing_sl=sig.stop_loss,
                existing_tp=sig.take_profit,
            )
            if "error" in levels:
                _esr.logger.error(
                    f"[{sig.strategy_id}] compute_optimal_levels failed for {sig.symbol}: {levels['error']}"
                )
                return
            if not levels.get("entry_allowed", True):
                reason = levels.get("rejection_reason", "ADR room exhausted this cycle")
                _esr.logger.info(
                    f"[{sig.strategy_id}] {sig.symbol}: Entry not allowed by level optimizer ({reason}), skipping."
                )
                return
            tp_candidates = levels.get("top_tp_candidates") or []
            sl_candidates = levels.get("top_sl_candidates") or []
            if sig.take_profit is None:
                if not tp_candidates:
                    _esr.logger.error(f"[{sig.strategy_id}] No TP candidate for {sig.symbol}.")
                    return
                sig.take_profit = float(tp_candidates[0]["price"])
            if sig.stop_loss is None:
                if not sl_candidates:
                    _esr.logger.error(f"[{sig.strategy_id}] No SL candidate for {sig.symbol}.")
                    return
                sig.stop_loss = float(sl_candidates[0]["price"])

        elif exit_style == "trend_trailing":
            from monika.application.analysis.calculators.intraday_level_optimizer import _get_atr

            atr = await _get_atr(session, sig.symbol)
            if atr is None or not math.isfinite(float(atr)) or float(atr) <= 0:
                _esr.logger.error(f"[{sig.strategy_id}] Invalid ATR for {sig.symbol}, cannot compute trend SL.")
                return

            trend_cfg = runner.settings.get("trading", {}).get("edge_strategy", {}).get("trend_trailing") or {}
            risk_cfg = runner.settings.get("trading", {}).get("risk", {})
            min_rr = float(risk_cfg.get("min_rr_ratio", 1.5))
            mult_map = risk_cfg.get("min_sl_atr_multiplier_by_symbol", {})
            default_sl_mult = trend_cfg.get("sl_atr_multiplier", 1.5)
            mult = mult_map.get(sig.symbol, mult_map.get("default", default_sl_mult))

            sl_dist = atr * max(mult, 1.0)
            tp_mult = float(trend_cfg.get("tp_sl_multiplier", 2.5))
            tp_dist = sl_dist * max(tp_mult, min_rr)

            if trend_cfg.get("use_adr_cap", True):
                try:
                    from monika.application.analysis.calculators.daily_range_calculator import (
                        compute_daily_range_context,
                    )

                    adr_ctx = await compute_daily_range_context(session, sig.symbol, runner.settings)
                    if "error" not in adr_ctx and adr_ctx.get("adr"):
                        max_tp_adr = adr_ctx["adr"] * float(trend_cfg.get("max_tp_adr_multiple", 1.5))
                        if tp_dist > max_tp_adr and max_tp_adr >= sl_dist * min_rr:
                            tp_dist = max_tp_adr
                except Exception as e:
                    _esr.logger.debug(f"ADR cap calculation failed for {sig.symbol} (non-fatal): {e}")

            if sig.direction == "buy":
                sig.stop_loss = sig.stop_loss or (sig.entry_price - sl_dist)
                sig.take_profit = sig.take_profit or (sig.entry_price + tp_dist)
            else:
                sig.stop_loss = sig.stop_loss or (sig.entry_price + sl_dist)
                sig.take_profit = sig.take_profit or (sig.entry_price - tp_dist)

    vals: dict[str, float] = {}
    for name, val in [
        ("entry_price", sig.entry_price),
        ("stop_loss", sig.stop_loss),
        ("take_profit", sig.take_profit),
    ]:
        if val is None or not math.isfinite(float(val)) or float(val) <= 0:
            _esr.logger.error(
                f"[{sig.strategy_id}] Failed to fully resolve valid finite entry/SL/TP for {sig.symbol} ({name}={val})."
            )
            return
        vals[name] = float(val)

    risk_cfg = (runner.settings or {}).get("trading", {}).get("risk", {})
    min_rr = float(risk_cfg.get("min_rr_ratio", 1.5))
    sl_dist = abs(vals["entry_price"] - vals["stop_loss"])
    tp_dist = abs(vals["take_profit"] - vals["entry_price"])
    if not math.isfinite(sl_dist) or sl_dist <= 0 or not math.isfinite(tp_dist):
        _esr.logger.error(f"[{sig.strategy_id}] Invalid zero SL distance for {sig.symbol}. Aborting route.")
        return
    actual_rr = tp_dist / sl_dist
    if not math.isfinite(actual_rr) or actual_rr < min_rr:
        _esr.logger.info(
            f"[{sig.strategy_id}] {sig.symbol} suppressed: R:R ratio {actual_rr:.2f} < minimum {min_rr:.2f} "
            f"(Entry={sig.entry_price}, SL={sig.stop_loss}, TP={sig.take_profit})"
        )
        return

    exempt = set(
        runner.settings.get("trading", {}).get("edge_strategy", {}).get("macro_gate_exempt_strategies", ["gap_fade"])
    )
    sig_meta = sig.meta if isinstance(getattr(sig, "meta", None), dict) else {}
    if sig.strategy_id not in exempt and not sig_meta.get("macro_gate_exempt"):
        from monika.application.analysis.calculators.macro_bias_filter import evaluate_macro_alignment

        macro = await evaluate_macro_alignment(session, sig.symbol, sig.direction, runner.settings)
        if macro.get("strong_conflict"):
            _esr.logger.info(
                f"[{sig.strategy_id}] {sig.symbol} {sig.direction} blocked by macro gate: {macro['reasons']}"
            )
            return

    from monika.application.analysis.arbitration.signal_arbitrator import SignalArbitrator

    cognitive_audit_meta: Optional[dict[str, Any]] = None
    analysis_cfg = (runner.settings or {}).get("analysis", {})
    cog_cfg = analysis_cfg.get("cognitive_auditor") if isinstance(analysis_cfg, dict) else None
    zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, dict) else None
    cog_enabled = (
        bool(cog_cfg.get("enabled"))
        if isinstance(cog_cfg, dict) and cog_cfg.get("enabled") is not None
        else (bool(zoma_cfg.get("enabled", True)) if isinstance(zoma_cfg, dict) else True)
    )
    if sig.strategy_id in _PENTA_SLEEVES and cog_enabled:
        from monika.application.analysis.council.cognitive_strategy_auditor import (
            audit_edge_candidate,
            resolve_cognitive_track,
        )
        from monika.domain.ports.analysis_repository import get_analysis_data_port
        from monika.domain.ports.macro_data_port import get_macro_data_port

        gw = getattr(runner, "model_gateway", None)
        if gw is None:
            try:
                from monika.core.container import resolve_port
                from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

                gw = resolve_port("model_provider_port", ModelProviderGatewayPort)
            except Exception:
                gw = None

        macro_brief_payload: Optional[dict[str, Any]] = None
        macro_port = get_macro_data_port(session)
        if macro_port is not None:
            try:
                macro_brief_payload = await macro_port.get_latest_fundamental_brief(as_of=_esr.clock.now())
            except Exception:
                macro_brief_payload = None

        bars_by_tf: Optional[dict[str, Any]] = None
        if resolve_cognitive_track(sig.strategy_id) == "track2_multimodal":
            ana_port = get_analysis_data_port(session)
            if ana_port is not None:
                bars_by_tf = {}
                for tf_n, lim_n in (("D1", 260), ("H4", 55), ("H1", 55), ("M15", 55)):
                    try:
                        tf_rows = await ana_port.get_ohlcv_bars(sig.symbol, tf_n, limit=lim_n, as_of=_esr.clock.now())
                        if tf_rows:
                            bars_by_tf[tf_n] = tf_rows
                    except Exception as exc:
                        logger.debug("Edge strategy OHLCV bar load skipped for %s/%s: %s", sig.symbol, tf_n, exc)

        cognitive_audit_meta = await audit_edge_candidate(
            {
                "symbol": sig.symbol,
                "strategy_id": sig.strategy_id,
                "direction": str(sig.direction or "").upper(),
                "entry_price": vals["entry_price"],
                "stop_loss": vals["stop_loss"],
                "take_profit": vals["take_profit"],
                "rationale": sig.rationale,
            },
            settings=runner.settings,
            model_gateway=gw,
            macro_brief=macro_brief_payload,
            bars_by_tf=bars_by_tf,
            telemetry=sig_meta,
            as_of=_esr.clock.now(),
        )
        sig.meta["cognitive_audit"] = cognitive_audit_meta
        _esr.logger.debug(
            f"[{sig.strategy_id}] {sig.symbol} cognitive_audit status={cognitive_audit_meta.get('status')} "
            f"approved={cognitive_audit_meta.get('approved', True)} track={cognitive_audit_meta.get('track')}"
        )
        if not cognitive_audit_meta.get("approved", True):
            _esr.logger.info(
                f"[{sig.strategy_id}] {sig.symbol} vetoed by cognitive auditor ({cognitive_audit_meta.get('track')}): "
                f"{cognitive_audit_meta.get('rationale')}"
            )
            return

    store = _esr._risk_store()
    arbitrator = SignalArbitrator(runner.settings)

    vix_val = 15.0
    try:
        latest_vix = await store.get_latest_vix_close(tx=session)
        if latest_vix is not None:
            vix_val = float(latest_vix)
    except Exception as exc:
        logger.debug("Edge strategy VIX lookup skipped: %s", exc)

    if regime_dict is None:
        regime_dict = {}
        try:
            from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime

            regime_dict = await classify_market_regime(session, sig.symbol, runner.settings)
        except Exception as exc:
            logger.debug("Edge strategy regime classification skipped for %s: %s", sig.symbol, exc)

    recent_llm: Optional[dict[str, Any]] = None
    try:
        recent_llm = await store.get_latest_llm_analysis_payload(symbol=sig.symbol, tx=session)
    except Exception as e:
        _esr.logger.debug(f"Could not query recent LLM decision for arbitration (non-fatal): {e}")

    llm_dict = None
    if isinstance(recent_llm, dict) and isinstance(recent_llm.get("generated_at"), datetime):
        gen_raw: datetime = recent_llm["generated_at"]
        gen_at = gen_raw.replace(tzinfo=timezone.utc) if gen_raw.tzinfo is None else gen_raw
        if (_esr.clock.now() - gen_at).total_seconds() < 21600:
            ez = {}
            try:
                raw_ez = recent_llm.get("entry_zone")
                ez = json.loads(raw_ez) if isinstance(raw_ez, str) and raw_ez else {}
            except Exception as exc:
                logger.debug("Edge strategy prior LLM entry_zone parse skipped: %s", exc)
            llm_dict = {
                "decision": recent_llm.get("decision"),
                "confidence": recent_llm.get("confidence"),
                "risk_multiplier": recent_llm.get("risk_multiplier"),
                "entry_price": ez.get("price"),
                "stop_loss": recent_llm.get("stop_loss"),
                "take_profit": recent_llm.get("take_profit"),
                "rationale": recent_llm.get("rationale"),
                "decision_source": recent_llm.get("decision_source"),
            }

    arb_res = await arbitrator.arbitrate(
        session=session,
        symbol=sig.symbol,
        quant_signal=sig,
        llm_decision=llm_dict,
        vix_level=vix_val,
        regime_info=regime_dict,
    )

    if arb_res.decision in ("avoid", "wait"):
        _esr.logger.info(
            f"[{sig.strategy_id}] {sig.symbol} suppressed by SignalArbitrator: {arb_res.arbitration_reason}"
        )
        return

    sig.confidence = arb_res.confidence
    cog_mult = (
        float((sig.meta.get("cognitive_audit") or {}).get("sizing_multiplier", 1.0))
        if isinstance(sig.meta.get("cognitive_audit"), dict)
        else 1.0
    )
    sig.meta["size_multiplier"] = round(float(arb_res.risk_multiplier) * cog_mult, 4)
    sig.rationale = f"{sig.rationale} | [Arbitrator: {arb_res.selected_source}]"

    pair_group_id = None
    if sig.paired_leg:
        pair_group_id = str(uuid.uuid4())

    async def _materialize_leg(leg: EdgeSignal, is_hedge: bool = False):
        entry_type = "market"
        entry_price_val = leg.entry_price
        if hasattr(leg, "meta") and isinstance(leg.meta, dict):
            if leg.meta.get("entry_type") == "limit" and leg.meta.get("limit_price"):
                entry_type = "limit"
                entry_price_val = float(leg.meta["limit_price"])

        analysis: Any = store.build_edge_asset_analysis(
            symbol=leg.symbol,
            generated_at=_esr.clock.now(),
            decision=str(leg.direction or ""),
            confidence=float(leg.confidence or 0.0),
            entry_zone=json.dumps({"type": entry_type, "price": entry_price_val}),
            price_at_analysis=leg.entry_price,
            stop_loss=leg.stop_loss,
            take_profit=leg.take_profit,
            invalidation=f"Strategy exit: {leg.strategy_id}",
            rationale=str(leg.rationale or ""),
            decision_source="edge_registry",
            risk_multiplier=float(leg.meta.get("size_multiplier", 1.0)),
            source_strategy_id=leg.strategy_id,
            pair_group_id=pair_group_id,
        )
        scorecard = _esr.build_quant_scorecard(
            strategy_id=leg.strategy_id,
            direction=leg.direction,
            confidence=leg.confidence,
            entry_price=entry_price_val,
            stop_loss=leg.stop_loss,
            take_profit=leg.take_profit,
            regime=str((leg.meta or {}).get("regime") or "UNKNOWN"),
            evidence_status=_esr.StrategyRegistry.get_tier(leg.strategy_id).value,
        )
        _esr.attach_quant_scorecard(analysis, scorecard)
        if isinstance(getattr(leg, "meta", None), dict) and leg.meta.get("cognitive_audit"):
            try:
                cur_spec = json.loads(getattr(analysis, "specialist_biases_json", None) or "{}")
                if not isinstance(cur_spec, dict):
                    cur_spec = {}
            except Exception:
                cur_spec = {}
            cur_spec["cognitive_audit"] = leg.meta["cognitive_audit"]
            analysis.specialist_biases_json = json.dumps(cur_spec, default=str)
        session.add(analysis)

        try:
            if hasattr(session, "flush"):
                fl_res = session.flush()
                if inspect.isawaitable(fl_res):
                    await fl_res
        except Exception as e:
            if hasattr(session, "rollback"):
                rb_res = session.rollback()
                if inspect.isawaitable(rb_res):
                    await rb_res
            _esr.logger.error(f"[{leg.strategy_id}] Failed to flush analysis for {leg.symbol}: {e}")
            return None

        max_hold = getattr(leg, "max_hold_minutes", None)
        if max_hold is not None and max_hold > 0:
            fire_at = compute_leg_force_close_iso(_esr.clock.now(), leg)
            session.add(
                store.build_trade_trigger(
                    asset_analysis_id=analysis.id,
                    trigger_type="force_close",
                    condition_json=json.dumps(
                        {
                            "fire_at": fire_at,
                            "symbol": leg.symbol,
                            "reason": f"{leg.strategy_id} max_hold_minutes={max_hold} reached "
                            f"(force_session_close={getattr(leg, 'force_session_close', False)})",
                        }
                    ),
                    status="pending",
                )
            )

        ttl_mins = getattr(leg, "ttl_minutes", None)
        if ttl_mins is not None and ttl_mins > 0:
            expire_at = (_esr.clock.now() + timedelta(minutes=float(ttl_mins))).isoformat()
            session.add(
                store.build_trade_trigger(
                    asset_analysis_id=analysis.id,
                    trigger_type="cancel_pending",
                    condition_json=json.dumps(
                        {
                            "fire_at": expire_at,
                            "symbol": leg.symbol,
                            "reason": f"{leg.strategy_id} ttl_minutes={ttl_mins} reached (order validity expired)",
                        }
                    ),
                    status="pending",
                )
            )

        return analysis

    try:
        primary_analysis = await _materialize_leg(sig)
        if not primary_analysis:
            return

        sig_by_analysis_id: dict[int, EdgeSignal] = {primary_analysis.id: sig}
        analyses_to_execute = [primary_analysis]
        if sig.paired_leg:
            hedge_analysis = await _materialize_leg(sig.paired_leg, is_hedge=True)
            if not hedge_analysis:
                _esr.logger.error(
                    f"[{sig.strategy_id}] Failed to materialize hedge leg for {sig.symbol}. Aborting pair."
                )
                if hasattr(session, "rollback"):
                    rb_res = session.rollback()
                    if inspect.isawaitable(rb_res):
                        await rb_res
                return
            sig_by_analysis_id[hedge_analysis.id] = sig.paired_leg
            analyses_to_execute.append(hedge_analysis)

        await session.commit()
        if hasattr(session, "refresh"):
            for ana in analyses_to_execute:
                ref_res = session.refresh(ana)
                if inspect.isawaitable(ref_res):
                    await ref_res
    except Exception as mat_err:
        if hasattr(session, "rollback"):
            rb_res = session.rollback()
            if inspect.isawaitable(rb_res):
                await rb_res
        _esr.logger.error(f"[{sig.strategy_id}] Atomized leg materialization failed: {mat_err}")
        return

    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    tier = _esr.StrategyRegistry.get_tier(sig.strategy_id, symbol=sig.symbol)
    is_live = not resolve_paper_trading_enabled(runner.settings)
    if is_live and tier != _esr.StrategyTier.VALIDATED:
        _esr.logger.warning(
            f"[{sig.strategy_id}] Blocked from live execution: StrategyTier is {tier.value}. "
            f"Requires VALIDATED status in evidence store. Persisted in shadow analysis mode only."
        )
        primary_analysis.execution_status = "shadow_only"
        primary_analysis.execution_notes = f"Live execution blocked: unvalidated alpha (tier={tier.value})"
        try:
            await session.commit()
        except Exception as exc:
            logger.debug("Edge strategy unvalidated-alpha block note commit skipped: %s", exc)
        return

    try:
        from monika.application.graph.reactive_graph import get_reactive_graph

        reactive_graph = get_reactive_graph()
        actionable_legs: list[tuple[str, dict[str, Any]]] = []
        for a in analyses_to_execute:
            leg_sig = sig_by_analysis_id.get(a.id, sig)
            raw_meta = getattr(leg_sig, "meta", None) if leg_sig is not None else None
            leg_meta = raw_meta if isinstance(raw_meta, dict) else {}
            leg_payload: dict[str, Any] = {
                "analysis_id": a.id,
                "decision": a.decision.lower(),
                "confidence": a.confidence,
                "stop_loss": a.stop_loss,
                "take_profit": a.take_profit,
                "source_strategy_id": a.source_strategy_id,
                "decision_source": a.decision_source or "edge_registry",
                "pair_group_id": pair_group_id,
                "arbitrated_by": f"edge_strategy_runner:{sig.strategy_id}",
            }
            if isinstance(leg_meta.get("trailing_override"), dict):
                leg_payload["trailing_override"] = dict(leg_meta["trailing_override"])
                leg_payload["trailing_override_json"] = json.dumps(leg_meta["trailing_override"])
            for flag_key in (
                "pretrade_profile",
                "macro_gate_exempt",
                "slot_decay_eligible",
                "atr",
                "timesfm_3frame",
                "timesfm_forecast",
                "timesfm_risk_multiplier",
            ):
                if flag_key in leg_meta and leg_meta[flag_key] is not None:
                    leg_payload[flag_key] = leg_meta[flag_key]
            actionable_legs.append((a.symbol, leg_payload))
        regime_name = (regime_dict.get("regime", "normal") if regime_dict else "normal").lower()
        reactive_state = {
            "symbols": [a.symbol for a in analyses_to_execute],
            "actionable_trades": actionable_legs,
            "event_type": "edge_signal",
            "extra_context": f"Edge strategy execution: {sig.strategy_id}",
            "event_data": {
                "strategy_id": sig.strategy_id,
                "analyses": analyses_to_execute,
                "pair_group_id": pair_group_id,
                "regime_dict": regime_dict,
            },
            "market_regime": regime_name,
            "summary": {},
            "errors": [],
            "should_pause": False,
        }
        config = {
            "configurable": {
                "scheduler": runner,
                "session": session,
                "analyses": analyses_to_execute,
            }
        }
        _esr.logger.info(f"[{sig.strategy_id}] Routing edge signal through LangGraph ReactiveStateGraph...")
        await reactive_graph.ainvoke(reactive_state, config=config)
    except Exception as e:
        await session.rollback()
        _esr.logger.error(f"[{sig.strategy_id}] Reactive graph execution failed for {sig.symbol}: {e}", exc_info=True)
