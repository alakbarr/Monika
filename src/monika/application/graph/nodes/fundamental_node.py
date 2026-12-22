import asyncio
import logging
from typing import Any, AsyncContextManager, Dict, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.analysis.stages._fundamental_brief_lock import is_brief_fresh, resolve_brief_reuse_hours
from monika.application.graph.state import TradingState
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.FundamentalNode")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def normalize_bias(raw: str) -> str:
    """Normalize raw bias strings to canonical bullish, bearish, or neutral."""
    s = (raw or "neutral").strip().lower()
    if any(k in s for k in ("bull", "hawkish", "positive", "strong")):
        return "bullish"
    elif any(k in s for k in ("bear", "dovish", "negative", "weak")):
        return "bearish"
    return "neutral"


async def _try_reuse_fresh_brief(
    scheduler: Any,
    *,
    forced: bool,
    is_weekend_restricted: bool,
) -> Optional[Dict[str, Any]]:
    """Return a cached Stage 1 success payload when a fresh brief exists within ``brief_reuse_hours``."""
    if forced or is_weekend_restricted:
        return None
    reuse_hours = resolve_brief_reuse_hours(getattr(scheduler, "settings", None), default=2.0)
    try:
        async with get_session() as read_session:
            cached_brief: Any = await _graph_store().get_latest_fundamental_brief(as_of=clock.now(), tx=read_session)
        if is_brief_fresh(cached_brief, reuse_hours, now=clock.now()):
            cached_id = cached_brief.get("id") if isinstance(cached_brief, dict) else getattr(cached_brief, "id", None)
            logger.info(
                "[Stage 1 Reuse] Reusing fresh FundamentalBrief #%s within brief_reuse_hours=%.2fh",
                cached_id,
                reuse_hours,
            )
            return {
                "success": True,
                "brief_id": cached_id,
                "reused": True,
                "tool_calls_made": 0,
                "elapsed_seconds": 0.0,
                "input_tokens": 0,
                "output_tokens": 0,
            }
    except Exception as reuse_err:
        logger.debug("Stage 1 fresh-brief reuse check skipped: %s", reuse_err)
    return None


async def fundamental_analysis_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Node untuk menjalankan analisis fundamental (Stage 1).
    Memanggil LLM client untuk membuat narasi makro.
    """
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    forced = configurable.get("forced", False) if isinstance(configurable, dict) else False
    summary = state.get("summary", {})

    if scheduler is None:
        logger.error("Scheduler not found in config")
        return {"summary": summary, "should_pause": True}

    # Cek Smart Skip
    skip_fn = getattr(scheduler, "should_skip_full_cycle", getattr(scheduler, "_should_skip_full_cycle", None))
    should_skip, skip_reason = await skip_fn() if skip_fn is not None else (False, "")
    if should_skip:
        logger.info(f"[Optimization] Full cycle skipped: {skip_reason}")
        summary["skipped_reason"] = skip_reason
        log_fn = getattr(scheduler, "log", getattr(scheduler, "_log", None))
        if log_fn is not None:
            async with get_session() as session:
                await log_fn(session, f"Smart skip: {skip_reason}")
        return {"summary": summary, "should_pause": True}

    weekend_symbols_override = state.get("weekend_symbols_override")
    is_weekend_restricted = weekend_symbols_override is not None and len(weekend_symbols_override) > 0

    fund_result = await _try_reuse_fresh_brief(
        scheduler, forced=bool(forced), is_weekend_restricted=is_weekend_restricted
    )
    last_error, max_attempts = None, 3
    if fund_result is None:
        logger.info(
            "[Step 6/7] Weekend mode: running abbreviated Stage 1 (crypto-focused)..."
            if is_weekend_restricted
            else "[Step 6/7] Running Fundamental Stage (Stage 1 — Fundamental Analysis)..."
        )
    for attempt in range(0 if fund_result is not None else max_attempts):
        if attempt > 0:
            # Deadline-bounded exponential backoff
            base_backoff = float(state.get("retry_backoff_seconds", 2.0)) if isinstance(state, dict) else 2.0
            wait_time = min(base_backoff * (2 ** (attempt - 1)), 5.0)
            logger.warning(f"Stage 1 attempt {attempt + 1}/{max_attempts}, waiting {wait_time:.1f}s...")
            await asyncio.sleep(wait_time)

        try:
            fundamental_stage = getattr(scheduler, "fundamental_stage", getattr(scheduler, "_fundamental", None))
            if fundamental_stage is None:
                raise RuntimeError("Fundamental stage not available on scheduler")
            fund_result = await fundamental_stage.run(
                None,
                forced=forced,
                weekend_btc_only_mode=is_weekend_restricted,
                user_market_intel=state.get("user_market_intel"),
            )
        except Exception as e:
            last_error = str(e)
            logger.error(f"Stage 1 attempt {attempt + 1} exception: {e}")

            # Classify error - permanent errors tidak perlu retry
            PERMANENT_PATTERNS = [
                "AuthenticationError",
                "invalid_api_key",
                "API key",
                "Invalid model",
                "model_not_found",
            ]
            if any(p in str(e) for p in PERMANENT_PATTERNS):
                logger.critical(f"Permanent error in Stage 1, stopping retry: {e}")
                fund_result = {"success": False, "error": str(e), "_permanent": True}
                break
            continue

        if fund_result and fund_result.get("success"):
            break

        # Check for permanent error inside returned result dict
        err_str = str((fund_result or {}).get("error") or "")
        PERMANENT_PATTERNS = [
            "AuthenticationError",
            "invalid_api_key",
            "API key",
            "Invalid model",
            "model_not_found",
        ]
        if any(p in err_str for p in PERMANENT_PATTERNS):
            logger.critical(f"Permanent error in Stage 1 result, stopping retry: {err_str}")
            fund_result["_permanent"] = True
            break

    fund_result = fund_result or {}

    summary["fundamental"] = {
        "success": fund_result.get("success", False),
        "brief_id": fund_result.get("brief_id"),
        "tool_calls": fund_result.get("tool_calls_made", 0),
        "elapsed_s": fund_result.get("elapsed_seconds", 0.0),
        "input_tokens": fund_result.get("input_tokens", 0),
        "output_tokens": fund_result.get("output_tokens", 0),
    }

    if not fund_result.get("success"):
        record_fail_fn = getattr(scheduler, "record_stage1_failure", None)
        if record_fail_fn is not None:
            consecutive_failures = record_fail_fn()
        else:
            scheduler._stage1_consecutive_failures = getattr(scheduler, "_stage1_consecutive_failures", 0) + 1
            consecutive_failures = scheduler._stage1_consecutive_failures
        max_failures = getattr(
            scheduler, "max_stage1_failures_before_alert", getattr(scheduler, "_max_stage1_failures_before_alert", 2)
        )
        logger.error(f"Fundamental Stage failed — skipping per-asset stage (failures: {consecutive_failures})")
        if consecutive_failures >= max_failures:
            try:
                await _graph_runtime().send_critical(
                    f"[KRITIS] <b>Stage 1 Consecutive Failures: {consecutive_failures}</b>\n"
                    f"Last error: {fund_result.get('error', 'unknown')[:200]}"
                )
            except Exception as notif_err:
                logger.error(f"Failed to send Stage 1 critical alert: {notif_err}")

        summary["per_asset"] = {"skipped": True, "reason": "fundamental_failed"}

        try:
            cycle_id_val = state.get("cycle_id")
            s1_in = int(summary.get("fundamental", {}).get("input_tokens", 0) or 0)
            s1_out = int(summary.get("fundamental", {}).get("output_tokens", 0) or 0)
            async with get_session() as session:
                cost_usd = await _graph_store().log_cycle_cost(
                    stage1_in=s1_in,
                    stage1_out=s1_out,
                    stage2_in=0,
                    stage2_out=0,
                    settings=scheduler.settings,
                    cycle_id=cycle_id_val,
                    tx=session,
                )
                summary["api_cost_usd"] = cost_usd
        except Exception as e:
            logger.error(f"Failed to log cycle cost on stage 1 fail: {e}")

        retry_count = state.get("fundamental_retry_count", 0) + 1

        if fund_result and fund_result.get("_permanent"):
            return {
                "summary": summary,
                "node_errors": {"fundamental": fund_result.get("error", "permanent_error")},
                "should_pause": True,
                "fundamental_retry_count": 99,  # Prevent any further retry
            }

        return {
            "summary": summary,
            "node_errors": {"fundamental": fund_result.get("error", "unknown") if fund_result else last_error},
            "should_pause": True,
            "fundamental_retry_count": retry_count,
        }
    else:
        reset_fail_fn = getattr(scheduler, "reset_stage1_failures", None)
        if reset_fail_fn is not None:
            reset_fail_fn()
        elif hasattr(scheduler, "_stage1_consecutive_failures"):
            scheduler._stage1_consecutive_failures = 0

        # --- FUNDAMENTAL NARRATIVE SHIFT DETECTION ---
        try:
            from monika.core.serialization import coerce_str_dict, safe_json_loads

            store = _graph_store()
            now_dt = clock.now()
            async with get_session() as session:
                new_brief: Any = await store.get_latest_fundamental_brief(as_of=now_dt, offset=0, tx=session)
                prev_brief: Any = await store.get_latest_fundamental_brief(as_of=now_dt, offset=1, tx=session)

                if new_brief and prev_brief and new_brief.structured_json and prev_brief.structured_json:
                    new_struct = safe_json_loads(new_brief.structured_json, {}, expected_type=dict)
                    prev_struct = safe_json_loads(prev_brief.structured_json, {}, expected_type=dict)
                    new_bias = coerce_str_dict(new_struct.get("currency_bias"))
                    prev_bias = coerce_str_dict(prev_struct.get("currency_bias"))

                    reversals = {}
                    for currency in ["USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "XBR", "BTC"]:
                        raw_new = new_bias.get(currency)
                        if raw_new is None and currency in ("XTI", "XBR"):
                            raw_new = new_bias.get("OIL")
                        raw_prev = prev_bias.get(currency)
                        if raw_prev is None and currency in ("XTI", "XBR"):
                            raw_prev = prev_bias.get("OIL")
                        new_b = normalize_bias(raw_new or "neutral")
                        prev_b = normalize_bias(raw_prev or "neutral")
                        if (new_b == "bullish" and prev_b == "bearish") or (new_b == "bearish" and prev_b == "bullish"):
                            reversals[currency] = {"from": prev_b, "to": new_b}

                    if reversals:
                        POSITION_CURRENCIES = {
                            "EURUSD": ["EUR", "USD"],
                            "GBPUSD": ["GBP", "USD"],
                            "USDJPY": ["USD", "JPY"],
                            "AUDUSD": ["AUD", "USD"],
                            "XAUUSD": ["XAU", "USD"],
                            "XTIUSD": ["XTI", "USD"],
                            "XBRUSD": ["XBR", "USD"],
                            "BTCUSD": ["BTC", "USD"],
                        }

                        open_positions = await store.list_open_positions(tx=session)

                        affected_positions = []
                        for pos in open_positions:
                            currencies = POSITION_CURRENCIES.get(pos.symbol, [])
                            for curr in currencies:
                                if curr in reversals:
                                    reversal = reversals[curr]
                                    is_problematic = False
                                    if pos.direction == "buy":
                                        base, quote = (
                                            (currencies[0], currencies[1]) if len(currencies) == 2 else (None, None)
                                        )
                                        if base == curr and reversal["to"] == "bearish":
                                            is_problematic = True
                                        elif quote == curr and reversal["to"] == "bullish":
                                            is_problematic = True
                                    elif pos.direction == "sell":
                                        base, quote = (
                                            (currencies[0], currencies[1]) if len(currencies) == 2 else (None, None)
                                        )
                                        if base == curr and reversal["to"] == "bullish":
                                            is_problematic = True
                                        elif quote == curr and reversal["to"] == "bearish":
                                            is_problematic = True

                                    if is_problematic:
                                        affected_positions.append(
                                            {
                                                "symbol": pos.symbol,
                                                "direction": pos.direction,
                                                "ticket": pos.broker_ticket,
                                                "reason": f"{curr} bias reversed: {reversal['from']} → {reversal['to']}",
                                            }
                                        )
                                        break

                        if affected_positions:
                            summary["fundamental_shift_alert"] = {
                                "reversals": reversals,
                                "affected_positions": affected_positions,
                            }
                            alert_lines = ["[PERINGATAN] <b>FUNDAMENTAL NARRATIVE SHIFT DETECTED</b>\n"]
                            for curr, rev in reversals.items():
                                alert_lines.append(f"• {curr}: {rev['from']} → <b>{rev['to']}</b>")
                            alert_lines.append("\n<b>Positions at risk:</b>")
                            for pos in affected_positions:
                                alert_lines.append(
                                    f"• {pos['symbol']} {pos['direction'].upper()} (ticket {pos['ticket']}): {pos['reason']}"
                                )
                            alert_lines.append("\nConsider reviewing these positions manually.")
                            await _graph_runtime().send_warning("\n".join(alert_lines))
                            logger.warning(f"Fundamental shift detected affecting {len(affected_positions)} positions")
        except Exception as e:
            logger.debug(f"Fundamental shift detection failed (non-fatal): {e}")

        # SSVP: Verify context coherence after Stage 1 completes
        from monika.application.protocol.ssvp_coordinator import SSVPCoordinator

        ssvp = SSVPCoordinator(settings=scheduler.settings)
        async with get_session() as ssvp_session:
            should_proceed, cds_score, ssvp_msg = await ssvp.check_pre_stage2_sync(ssvp_session, scheduler.settings)

            # Hitung per-symbol context dan ekstrak regime/vix/confidence untuk downstream nodes
            brief: Any = await _graph_store().get_latest_fundamental_brief(as_of=clock.now(), tx=ssvp_session)

            per_symbol_contexts = {}
            market_regime = "unknown"
            vix_level = None
            brief_confidence = None
            extracted_brief_id = fund_result.get("brief_id")
            if brief:
                if not extracted_brief_id:
                    extracted_brief_id = getattr(brief, "id", None)
                brief_confidence = brief.confidence
                if brief.risk_sentiment:
                    market_regime = brief.risk_sentiment
                if brief.structured_json:
                    try:
                        from monika.core.serialization import finite_float_or_none, normalize_brief_structured_dict

                        brief_data = normalize_brief_structured_dict(brief.structured_json)
                        if isinstance(brief_data, dict):
                            market_regime = (
                                brief_data.get("macro_regime") or brief_data.get("risk_sentiment") or market_regime
                            )
                            kdp = brief_data.get("key_data_points_used")
                            kdp_dict = kdp if isinstance(kdp, dict) else {}
                            vix_level = brief_data.get("vix_level") or kdp_dict.get("vix_close")
                            if brief_confidence is None:
                                brief_confidence = finite_float_or_none(brief_data.get("confidence"))
                            per_symbol_contexts = await ssvp.compute_per_symbol_contexts(
                                ssvp_session, brief_data, scheduler.asset_universe
                            )
                    except Exception as e:
                        logger.debug(f"Per-symbol context computation failed (non-fatal): {e}")

        summary["ssvp_cds_score"] = cds_score
        summary["ssvp_message"] = ssvp_msg

        if not should_proceed and state.get("ssvp_retry_count", 0) < 1:
            # CDS terlalu tinggi setelah Stage 1 fresh run — tanda masalah data bukan brief
            logger.error(
                f"[SSVP] CDS={cds_score:.2f} masih tinggi setelah Stage 1 fresh. Market data mungkin inconsistent."
            )
            # Proceed dengan warning, jangan loop infinite
            summary["ssvp_warning"] = f"CDS high post-fresh-brief: {ssvp_msg}"

        # Store reconciliation context untuk Stage 2
        ssvp_context = ssvp_msg if ssvp_msg else ""
        summary["ssvp_reconciliation_context"] = ssvp_context

        is_blocked = (not should_proceed) and state.get("ssvp_retry_count", 0) < 2
        new_retry_count = state.get("ssvp_retry_count", 0) + (1 if not should_proceed else 0)

        return {
            "summary": summary,
            "brief_id": extracted_brief_id,
            "market_regime": str(market_regime),
            "vix_level": vix_level,
            "brief_confidence": brief_confidence,
            "ssvp_per_symbol_contexts": per_symbol_contexts,
            "ssvp_blocked": is_blocked,
            "ssvp_retry_count": new_retry_count,
            "ssvp_cds_score": cds_score,
            "ssvp_reconciliation_context": ssvp_context,
            "should_pause": False,
            "fundamental_retry_count": 0,
        }
