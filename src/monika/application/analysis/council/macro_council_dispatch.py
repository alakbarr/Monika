"""GraphCycleScheduler dispatch bridge for Macro-Regime Archetype Council cycles."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import inspect
import logging
from typing import Any, Optional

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


async def _resolve_observational_brief(
    analysis_port: Any,
    reference_time: datetime,
) -> tuple[Optional[int], Optional[float]]:
    """Lookup latest Global Macro Brief ID and age strictly for observational lineage."""
    getter = getattr(analysis_port, "get_latest_fundamental_brief", None)
    if not callable(getter):
        return None, None
    try:
        res = getter()
        brief = await res if inspect.isawaitable(res) else res
        if not isinstance(brief, dict):
            return None, None
        raw_id = brief.get("id")
        brief_id = int(raw_id) if isinstance(raw_id, (int, float)) and not isinstance(raw_id, bool) else None
        gen_at = brief.get("generated_at")
        if isinstance(gen_at, str):
            gen_at = datetime.fromisoformat(gen_at.replace("Z", "+00:00"))
        age_hours: Optional[float] = None
        if isinstance(gen_at, datetime):
            gen_aware = gen_at if gen_at.tzinfo is not None else gen_at.replace(tzinfo=timezone.utc)
            ref_aware = (
                reference_time if reference_time.tzinfo is not None else reference_time.replace(tzinfo=timezone.utc)
            )
            age_hours = round(max(0.0, (ref_aware - gen_aware).total_seconds() / 3600.0), 2)
        return brief_id, age_hours
    except Exception as err:
        logger.debug(f"[MacroCouncilDispatch] Observational brief lookup skipped: {err}")
        return None, None


def _apply_audit_fields(
    analysis: Any,
    audit_fields: Optional[dict[str, Any]],
    *,
    obs_brief_id: Optional[int],
    obs_brief_age_h: Optional[float],
    cycle_id: str,
) -> None:
    if isinstance(audit_fields, dict):
        for col, val in audit_fields.items():
            if val is not None:
                setattr(analysis, col, val)
    if obs_brief_id is not None:
        analysis.brief_id = obs_brief_id
    if obs_brief_age_h is not None:
        analysis.brief_age_at_analysis_hours = obs_brief_age_h
    analysis.context_snapshot_id = cycle_id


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
    from monika.core.config.trading_mode import resolve_trading_mode

    is_paper = resolve_trading_mode(settings, dry_run=bool(getattr(scheduler, "dry_run", False))).is_paper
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

        shared_s1_cache = getattr(scheduler, "_macro_council_stage1_cache", None)
        if not isinstance(shared_s1_cache, dict):
            shared_s1_cache = {}
            setattr(scheduler, "_macro_council_stage1_cache", shared_s1_cache)

        runner = MacroCouncilRunner(
            settings=settings,
            model_gateway=model_gateway,
            analysis_data=analysis_port,
            macro_data=macro_port,
            memory_store=memory_port,
            stage1_cache=shared_s1_cache,
        )
        cycle_res = await runner.run_cycle(
            symbols=active_symbols,
            decision_time_utc=start,
            open_council_positions=open_council,
            open_symbols=open_active_symbols,
        )

        obs_brief_id, obs_brief_age_h = await _resolve_observational_brief(analysis_port, start)

        executed_items: list[dict[str, Any]] = []
        for item in cycle_res.get("approved", []):
            payload = MacroCouncilRunner.build_analysis_payload(item, generated_at=start)
            trailing_json = payload.pop("_trailing_override_json")
            confluence_json = payload.pop("confluence_factors_json")
            audit_fields = payload.pop("_audit_fields", None)
            analysis: Any = strategy_store.build_edge_asset_analysis(**payload)
            analysis.confluence_factors_json = confluence_json
            setattr(analysis, "_trailing_override_json", trailing_json)
            _apply_audit_fields(
                analysis,
                audit_fields,
                obs_brief_id=obs_brief_id,
                obs_brief_age_h=obs_brief_age_h,
                cycle_id=cycle_id,
            )
            session.add(analysis)
            await session.flush()
            if auto_exec and exec_svc is not None:
                exec_res = await exec_svc.execute_analysis(session, analysis)
                is_exec = bool(getattr(exec_res, "executed", False))
                is_risk_ok = bool(getattr(exec_res, "risk_approved", False))
                analysis.execution_status = "executed" if is_exec else ("approved" if is_risk_ok else "rejected")
                note_reason = getattr(exec_res, "reason", None) or getattr(exec_res, "error", None)
                if note_reason:
                    analysis.execution_notes = str(note_reason)
                executed_items.append(
                    {
                        "symbol": item["symbol"],
                        "executed": is_exec,
                        "risk_approved": is_risk_ok,
                    }
                )

        rejected_list = cycle_res.get("rejected", [])
        for rej in rejected_list:
            rej_payload = MacroCouncilRunner.build_rejected_analysis_payload(rej, generated_at=start)
            rej_payload.pop("_trailing_override_json", None)
            rej_confluence_json = rej_payload.pop("confluence_factors_json")
            rej_audit_fields = rej_payload.pop("_audit_fields", None)
            rej_analysis: Any = strategy_store.build_edge_asset_analysis(**rej_payload)
            rej_analysis.confluence_factors_json = rej_confluence_json
            _apply_audit_fields(
                rej_analysis,
                rej_audit_fields,
                obs_brief_id=obs_brief_id,
                obs_brief_age_h=obs_brief_age_h,
                cycle_id=cycle_id,
            )
            session.add(rej_analysis)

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
                "assets_skipped": int(cycle_res.get("sub_cluster_skips", 0)),
                "decisions_buy": decisions_buy,
                "decisions_sell": decisions_sell,
                "decisions_wait": 0,
                "decisions_avoid": len(rejected_list),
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
