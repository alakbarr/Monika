"""GraphCycleScheduler dispatch bridge for Macro-Regime Archetype Council cycles."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import inspect
import logging
from typing import Any

from monika.application.analysis.council.macro_council_runner import MacroCouncilRunner
from monika.application.bootstrap import resolve_port
from monika.core.risk.quant_scorecard import MACRO_COUNCIL_SLOT, is_macro_council_source
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.model_provider_port import ModelProviderGatewayPort
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort
from monika.domain.risk.portfolio_correlation_gate import fetch_open_exposure_positions

logger = logging.getLogger("TradingAgent.MacroCouncilDispatch")


async def dispatch_macro_council_cycle(
    scheduler: Any,
    *,
    active_symbols: Sequence[str],
    start: datetime,
    summary: dict[str, Any],
    cycle_id: str,
) -> dict[str, Any]:
    """Run one Macro-Regime Council cycle under GraphCycleScheduler's cycle lock."""
    settings = scheduler.settings or {}
    model_gateway = resolve_port("model_provider_port", ModelProviderGatewayPort)
    strategy_store = resolve_port("scheduler_risk_store", SchedulerRiskStorePort)
    is_paper = bool(
        getattr(scheduler, "dry_run", False)
        or settings.get("trading", {}).get("paper_trading", {}).get("enabled", True)
    )
    auto_exec = bool(settings.get("trading", {}).get("auto_execute", False))
    exec_svc = getattr(scheduler, "_execution_service", None)

    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    async with _gcs.get_session() as session:
        analysis_port = get_analysis_data_port(session)
        macro_port = get_macro_data_port(session)
        memory_port = get_memory_store_port(session)
        if analysis_port is None or macro_port is None:
            summary["macro_council"] = {"status": "skipped", "reason": "missing_data_ports"}
            return summary

        open_rows = await fetch_open_exposure_positions(session, is_paper=is_paper)
        open_council = sum(
            1 for r in open_rows if is_macro_council_source(r.get("source_strategy_id"), r.get("decision_source"))
        )
        open_active_symbols = [str(r.get("symbol") or "").strip() for r in open_rows if r.get("symbol")]

        runner = MacroCouncilRunner(
            settings=settings,
            model_gateway=model_gateway,
            analysis_data=analysis_port,
            macro_data=macro_port,
            memory_store=memory_port,
        )
        cycle_res = await runner.run_cycle(
            symbols=active_symbols,
            decision_time_utc=start,
            open_council_positions=open_council,
            open_symbols=open_active_symbols,
        )

        executed_items: list[dict[str, Any]] = []
        for item in cycle_res.get("approved", []):
            payload = MacroCouncilRunner.build_analysis_payload(item, generated_at=start)
            trailing_json = payload.pop("_trailing_override_json")
            confluence_json = payload.pop("confluence_factors_json")
            analysis: Any = strategy_store.build_edge_asset_analysis(**payload)
            analysis.confluence_factors_json = confluence_json
            setattr(analysis, "_trailing_override_json", trailing_json)
            session.add(analysis)
            await session.flush()
            if auto_exec and exec_svc is not None:
                exec_res = await exec_svc.execute_analysis(session, analysis)
                executed_items.append(
                    {
                        "symbol": item["symbol"],
                        "executed": bool(getattr(exec_res, "executed", False)),
                        "risk_approved": bool(getattr(exec_res, "risk_approved", False)),
                    }
                )

        elapsed = (datetime.now(timezone.utc) - start).total_seconds()
        approved_list = cycle_res.get("approved", [])
        decisions_buy = sum(1 for it in approved_list if str(it.get("direction", "")).lower() == "buy")
        decisions_sell = sum(1 for it in approved_list if str(it.get("direction", "")).lower() == "sell")
        cycle_store = resolve_port("scheduler_cycle_store", SchedulerCycleStorePort)
        cycle_store.add_cycle_performance(
            record={
                "cycle_at": start,
                "elapsed_seconds": elapsed,
                "stage1_success": cycle_res.get("status") == "completed",
                "stage1_tokens_in": 0,
                "stage1_tokens_out": 0,
                "assets_analyzed": int(cycle_res.get("candidates_scanned", 0)),
                "assets_skipped": 0,
                "decisions_buy": decisions_buy,
                "decisions_sell": decisions_sell,
                "decisions_wait": len(cycle_res.get("rejected", [])),
                "decisions_avoid": 0,
                "stage2_tokens_in": 0,
                "stage2_tokens_out": 0,
                "trades_proposed": len(approved_list),
                "trades_executed": sum(1 for ex in executed_items if ex.get("executed")),
                "api_cost_usd": 0.0,
            },
            tx=session,
        )
        commit_res = cycle_store.commit_tx(tx=session)
        if inspect.isawaitable(commit_res):
            await commit_res

    summary["elapsed_total_s"] = elapsed
    summary["macro_council"] = {
        "cycle_id": cycle_id,
        "status": cycle_res["status"],
        "source_strategy_id": MACRO_COUNCIL_SLOT,
        "candidates_scanned": cycle_res["candidates_scanned"],
        "candidates_deliberated": cycle_res.get("candidates_deliberated", 0),
        "approved_count": len(cycle_res.get("approved", [])),
        "rejected_count": len(cycle_res.get("rejected", [])),
        "executed_items": executed_items,
    }
    logger.info(
        f"[MacroCouncil] Cycle {cycle_id} completed in {elapsed:.1f}s: "
        f"scanned={cycle_res['candidates_scanned']}, approved={len(cycle_res.get('approved', []))}"
    )
    return summary
