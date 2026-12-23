# ==============================================================================
# File: analysis/stages/per_asset/runner_mixins/batch_orchestrator.py
# Description: Batch orchestration and parallel execution mixin for PerAssetRunner
# ==============================================================================

import asyncio
import logging
from typing import Any, Optional

from monika.application.analysis.stages.per_asset.runner_mixins.base import (
    _RunnerComponentBase,
    _get_asyncio,
)
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.application.plugins.engine.hooks import PluginHook
from monika.application.plugins.project_hooks_loader import emit_lifecycle_hook_safe

logger = logging.getLogger("TradingAgent.PerAssetStage")


class BatchOrchestratorComponent(_RunnerComponentBase):
    """Mixin handling multi-asset batch coordination, parallel worker execution, and activity logging."""

    async def _fetch_stage1_confidence(self, session: Any) -> float:
        """P2-2: Fetch stage1 confidence fresh per-call instead of caching on shared instance.
        Fixes race condition where NewsWatcher/TriggerChecker/PositionExitReviewer call
        run_one() concurrently on the same instance and read stale cross-cycle values.
        """
        from monika.application.calibration.confidence_calibrator import get_calibrated_confidence

        try:
            data_port = get_analysis_data_port(session)
            brief = await data_port.get_latest_fundamental_brief() if data_port is not None else None
            raw_conf = brief["confidence"] if (brief and brief.get("confidence") is not None) else 0.50
            return await get_calibrated_confidence(session, raw_conf)
        except Exception:
            return 0.50

    async def _resolve_scanner_targets(
        self,
        session: Any,
        *,
        macro_regime: str = "NEUTRAL",
        candidate_universe: Optional[list[str]] = None,
        manual_override_symbols: Optional[list[str] | set[str]] = None,
        blackout_symbols: Optional[list[str] | set[str]] = None,
        quant_occupied_symbols: Optional[list[str] | set[str]] = None,
    ) -> list[str]:
        """Run Tier-0 Multi-TF scanner + Tier-1 Decision Model triage (stage2_prescreen) with guards."""
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        scanner_cfg = trading_cfg.get("scanner", {}) if isinstance(trading_cfg, dict) else {}
        base_universe = list(candidate_universe) if candidate_universe is not None else list(self.asset_universe)
        if not isinstance(scanner_cfg, dict) or not bool(scanner_cfg.get("enabled", False)):
            return base_universe

        manual_set = {
            str(s).strip().upper() for s in (manual_override_symbols or scanner_cfg.get("manual_override") or ()) if s
        }
        blackout_set = {
            str(s).strip().upper() for s in (blackout_symbols or scanner_cfg.get("blackout_symbols") or ()) if s
        }
        quant_set = {
            str(s).strip().upper()
            for s in (quant_occupied_symbols or scanner_cfg.get("quant_occupied_symbols") or ())
            if s
        }

        from monika.application.analysis.scanner.decision_opportunity_triage import triage_scanner_candidates
        from monika.application.analysis.scanner.multitf_opportunity_scanner import load_and_scan_from_store
        from monika.core.container import invoke_runtime_hook, resolve_port
        from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
        from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

        universe: list[Any] = list(base_universe)
        if candidate_universe is None and scanner_cfg.get("universe_mode") == "mt5_liquid":
            try:
                gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
                broker_client = getattr(self, "mt5_client", None)
                discovered = await gateway.discover_broker_universe(
                    broker_client,
                    include_equities=bool(scanner_cfg.get("include_equities", False)),
                    base_watchlist=base_universe,
                )
                if discovered:
                    universe = discovered
            except Exception as disc_exc:
                logger.debug(f"Scanner universe discovery fallback to watchlist: {disc_exc}")

        filtered_universe: list[Any] = []
        blocked_guards: dict[str, str] = {}
        for item in universe:
            sym_u = str(item.get("symbol") if isinstance(item, dict) else item).strip().upper()
            if sym_u in manual_set:
                filtered_universe.append(item)
            elif sym_u in blackout_set:
                blocked_guards[sym_u] = "calendar_blackout"
            elif sym_u in quant_set:
                blocked_guards[sym_u] = "quant_occupied"
            else:
                filtered_universe.append(item)

        if not filtered_universe and not manual_set:
            self._last_scanner_summary = {"guards": {"blocked": blocked_guards, "manual_override": sorted(manual_set)}}
            return []

        try:
            store = resolve_port("tool_market_store", ToolMarketStorePort)
        except Exception as store_exc:
            logger.debug(f"ToolMarketStorePort unavailable for scanner triage: {store_exc}")
            safe_fallback = [
                str(s)
                for s in base_universe
                if str(s).strip().upper() in manual_set
                or (str(s).strip().upper() not in blackout_set and str(s).strip().upper() not in quant_set)
            ]
            return safe_fallback

        scan_res = await load_and_scan_from_store(
            store,
            tx=session,
            universe=filtered_universe,
            profile=str(scanner_cfg.get("profile") or "dual_tf_core"),
            max_spread_atr_ratio=float(scanner_cfg.get("max_spread_atr_ratio", 0.12)),
        )
        candidates = list(scan_res.get("candidates") or [])
        if not candidates:
            has_bars = any(str(r.get("reason")) not in ("insufficient_bars",) for r in (scan_res.get("rejected") or []))
            promoted: list[str] = [] if has_bars else [str(s) for s in filtered_universe]
        else:
            triage_client = None
            if bool(scanner_cfg.get("triage_enabled", True)):
                try:
                    AgentRuntimeFacade = invoke_runtime_hook("get_agent_runtime_facade_cls")
                    triage_client = AgentRuntimeFacade.resolve_llm_client("stage2_prescreen", self.settings)
                except Exception as cli_exc:
                    logger.debug(f"stage2_prescreen client unavailable for scanner triage: {cli_exc}")

            triage_res = await triage_scanner_candidates(
                candidates,
                client=triage_client,
                macro_regime=macro_regime,
                min_candidates=int(scanner_cfg.get("min_llm_candidates", 1)),
                max_candidates=int(scanner_cfg.get("max_llm_candidates", 8)),
            )
            self._last_scanner_summary = {
                "scan": scan_res,
                "triage": triage_res,
                "guards": {"blocked": blocked_guards, "manual_override": sorted(manual_set)},
            }
            promoted = [str(c["symbol"]) for c in (triage_res.get("promoted") or []) if c.get("symbol")]

        if manual_set:
            seen = {p.strip().upper() for p in promoted}
            for ms in sorted(manual_set):
                if ms not in seen:
                    promoted.append(ms)
        return promoted

    async def run_all(
        self,
        session_factory: Any,
        symbols: Optional[list[str]] = None,
        extra_context: Optional[str] = None,
        per_symbol_contexts: Optional[dict] = None,
        is_secondary: bool = False,
        use_session_trigger_client: bool = False,
        skip_cooldown: bool = False,
        bypass_prescreen: bool = False,
        user_market_intel: Optional[list] = None,
        enable_scanner: bool = False,
        manual_override_symbols: Optional[list[str] | set[str]] = None,
        blackout_symbols: Optional[list[str] | set[str]] = None,
        quant_occupied_symbols: Optional[list[str] | set[str]] = None,
    ) -> dict[str, dict]:
        """Menjalankan siklus analisis untuk daftar simbol (bisa berurutan atau paralel)."""

        def _format_intel_for_symbol(sym: str, intel_list: Optional[list]) -> str:
            if not intel_list:
                return ""
            relevant = []
            sym_clean = sym.upper().replace("/", "")
            for item in intel_list:
                raw_aff = item.get("affected_symbols") or []
                if isinstance(raw_aff, str):
                    aff_list = [s.strip() for s in raw_aff.split(",") if s.strip()]
                else:
                    aff_list = list(raw_aff)
                aff = [s.upper().replace("/", "") for s in aff_list]
                if not aff or "ALL" in aff or sym_clean in aff:
                    relevant.append(item)
            if not relevant:
                return ""
            lines = ["[OPERATOR MARKET INTELLIGENCE & DIRECTIVES FOR THIS ASSET]"]
            for it in relevant:
                lines.append(f"• ID #{it.get('id')} [{it.get('intel_type', '').upper()}]: {it.get('title')}")
                lines.append(
                    f"  Directive: {it.get('directive', 'neutral')} | Target Cycle: {it.get('target_cycle', 'continuous')}"
                )
                lines.append(f"  Summary: {it.get('summary')}")
                if it.get("full_content"):
                    lines.append(f"  Details: {it.get('full_content')[:400]}")
            return "\n".join(lines)

        stage1_confidence = 0.50
        stage1_regime = "NEUTRAL"
        scanner_targets: Optional[list[str]] = None
        try:
            async with session_factory() as session:
                data_port = get_analysis_data_port(session)
                brief = await data_port.get_latest_fundamental_brief() if data_port is not None else None
                if brief and brief.get("confidence") is not None:
                    stage1_confidence = brief["confidence"]
                if brief and brief.get("risk_sentiment"):
                    stage1_regime = str(brief["risk_sentiment"])
                if symbols is None or enable_scanner:
                    scanner_targets = await self._resolve_scanner_targets(
                        session,
                        macro_regime=stage1_regime,
                        candidate_universe=symbols,
                        manual_override_symbols=manual_override_symbols,
                        blackout_symbols=blackout_symbols,
                        quant_occupied_symbols=quant_occupied_symbols,
                    )
        except Exception as e:
            logger.debug(f"Stage1 confidence fetch failed (non-fatal): {e}")

        targets = (
            scanner_targets
            if scanner_targets is not None
            else (symbols if symbols is not None else self.asset_universe)
        )
        logger.info(f"Running per-asset analysis for {len(targets)} symbols: {targets}")
        await emit_lifecycle_hook_safe(PluginHook.PRE_STAGE2, symbols=targets)
        try:
            from monika.application.analysis.event_broadcaster import emit_analysis_event

            emit_analysis_event("analysis_step_start", {"step": "prefetch_data", "symbols": targets})
        except Exception as exc:
            logger.debug("BatchOrchestrator step_start event broadcast skipped: %s", exc)

        if self.run_parallel:
            # Limit concurrent API calls untuk menghindari rate limiting & provider congestion
            from asyncio import Semaphore

            max_concurrency = int(self.settings.get("trading", {}).get("parallel_max_concurrency", 2))
            sem = Semaphore(max(1, max_concurrency))

            async def run_one_with_session_and_sem(symbol):
                async with sem:
                    async with session_factory() as session:
                        symbol_context = (per_symbol_contexts or {}).get(symbol, "")
                        intel_context = _format_intel_for_symbol(symbol, user_market_intel)
                        combined_context = "\n\n".join(filter(None, [extra_context, symbol_context, intel_context]))
                        return symbol, await self.run_one(
                            session,
                            symbol,
                            combined_context or None,
                            skip_cooldown=skip_cooldown,
                            is_secondary=is_secondary,
                            bypass_prescreen=bypass_prescreen,
                            use_session_trigger_client=use_session_trigger_client,
                            stage1_confidence=stage1_confidence,
                        )

            tasks = [run_one_with_session_and_sem(sym) for sym in targets]
            results_list = await asyncio.gather(*tasks, return_exceptions=True)
            results = {}
            for item in results_list:
                if isinstance(item, BaseException):
                    logger.error(f"Per-asset parallel error: {item}")
                else:
                    sym, res = item
                    results[sym] = res
            for sym in targets:
                if sym not in results:
                    results[sym] = {
                        "success": False,
                        "decision": "error",
                        "symbol": sym,
                        "error": "Unhandled exception during parallel execution",
                    }
            await emit_lifecycle_hook_safe(PluginHook.POST_STAGE2, symbols=targets, results=results)
            return results
        else:
            # Berurutan
            results = {}
            for symbol in targets:
                async with session_factory() as session:
                    symbol_context = (per_symbol_contexts or {}).get(symbol, "")
                    intel_context = _format_intel_for_symbol(symbol, user_market_intel)
                    combined_context = "\n\n".join(filter(None, [extra_context, symbol_context, intel_context]))
                    try:
                        result = await self.run_one(
                            session,
                            symbol,
                            combined_context or None,
                            skip_cooldown=skip_cooldown,
                            is_secondary=is_secondary,
                            bypass_prescreen=bypass_prescreen,
                            use_session_trigger_client=use_session_trigger_client,
                            stage1_confidence=stage1_confidence,
                        )
                    except Exception as e:
                        logger.error(f"[{symbol}] run_one raised unhandled exception — isolating: {e}", exc_info=True)
                        result = {
                            "success": False,
                            "symbol": symbol,
                            "decision": "error",
                            "error": str(e),
                            "elapsed_seconds": 0,
                        }
                    results[symbol] = result
                    await _get_asyncio().sleep(1)

            try:
                from monika.application.analysis.event_broadcaster import emit_analysis_event

                total_in = sum(r.get("input_tokens", 0) for r in results.values() if isinstance(r, dict))
                total_out = sum(r.get("output_tokens", 0) for r in results.values() if isinstance(r, dict))
                emit_analysis_event(
                    "analysis_step_complete",
                    {
                        "step": "prefetch_data",
                        "symbols": targets,
                        "input_tokens": total_in,
                        "output_tokens": total_out,
                    },
                )
            except Exception as exc:
                logger.debug("BatchOrchestrator step_complete event broadcast skipped: %s", exc)

            await emit_lifecycle_hook_safe(PluginHook.POST_STAGE2, symbols=targets, results=results)
            return results

    async def _log(self, session: Any, description: str, category: str = "analysis") -> None:
        """Log a stage event to activity_log."""
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is not None:
                await mem_port.log_activity({"category": category, "description": description, "actor": "system"})
        except Exception as e:
            logger.debug(f"Activity log write failed (non-fatal): {e}")


BatchOrchestratorMixin = BatchOrchestratorComponent
