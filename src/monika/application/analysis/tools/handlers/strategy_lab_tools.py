# ==============================================================================
# File: application/analysis/tools/handlers/strategy_lab_tools.py
# ==============================================================================

"""Tool handlers for Strategy Lab, Historical Data, Sealed Holdout, and Custom Profiles."""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import hmac
import json
import uuid

import pandas as pd

from monika.application.agent.missions import get_autonomous_mission_service, verify_strategy_8_point_proof
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.application.backtest.historical_data_provisioner import HistoricalCoverageReport, HistoricalDataProvisioner
from monika.application.backtest.indicator_catalog import list_indicator_catalog
from monika.application.backtest.portfolio_strategy_evaluator import (
    PortfolioRiskConfig,
    PortfolioStrategyInput,
    audit_portfolio_sealed_holdout,
    evaluate_portfolio_stage1_explore,
)
from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    load_custom_profiles,
    save_custom_profile,
    verify_profile_certification_signature,
)
from monika.core.config.settings import load_all_config
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.domain.ports.mission_store_port import MissionAcceptanceCriteria, MissionApprovalRecord
from monika.domain.risk._approval_models import _resolve_mandate_secret


def _as_str_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x).strip()]


def _as_float_list(raw: object) -> list[float]:
    if not isinstance(raw, list):
        return []
    return [float(x) for x in raw if isinstance(x, (int, float)) and not isinstance(x, bool)]


def _as_int(val: object, default: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    return default


def _as_float(val: object, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    return default


def _serialize_coverage(report: HistoricalCoverageReport) -> dict[str, object]:
    return {
        "status": "success",
        "all_sufficient": report.all_sufficient,
        "missing_targets": [[s, tf] for s, tf in report.missing_targets],
        "warnings": list(report.warnings),
        "items": [
            {
                "symbol": item.symbol,
                "timeframe": item.timeframe,
                "bar_count": item.bar_count,
                "earliest_utc": item.earliest_utc.isoformat() if item.earliest_utc else None,
                "latest_utc": item.latest_utc.isoformat() if item.latest_utc else None,
                "span_weeks": item.span_weeks,
                "sufficient_for_3way_split": item.sufficient_for_3way_split,
                "data_source": item.data_source,
            }
            for item in report.items
        ],
    }


def _parse_risk_config(raw: object) -> PortfolioRiskConfig:
    if not isinstance(raw, dict):
        return PortfolioRiskConfig()
    return PortfolioRiskConfig(
        initial_equity=_as_float(raw.get("initial_equity"), 10000.0),
        risk_percent_per_trade=_as_float(raw.get("risk_percent_per_trade"), 1.0),
        max_concurrent_positions=max(1, _as_int(raw.get("max_concurrent_positions"), 4)),
        currency_exposure_cap=max(1, _as_int(raw.get("currency_exposure_cap"), 2)),
        max_daily_drawdown_percent=_as_float(raw.get("max_daily_drawdown_percent"), 4.0),
        max_weekly_drawdown_percent=_as_float(raw.get("max_weekly_drawdown_percent"), 8.0),
        min_rr_ratio=_as_float(raw.get("min_rr_ratio"), 1.2),
        max_rt_cost_ratio=_as_float(raw.get("max_rt_cost_ratio"), 0.20),
        friction_multiplier=_as_float(raw.get("friction_multiplier"), 1.0),
    )


def _parse_portfolio_inputs(raw_streams: object) -> list[PortfolioStrategyInput]:
    if not isinstance(raw_streams, list) or not raw_streams:
        raise ValueError("Parameter 'streams' harus berupa list non-kosong.")
    inputs: list[PortfolioStrategyInput] = []
    for item in raw_streams:
        if not isinstance(item, dict):
            raise ValueError("Setiap item pada 'streams' harus berupa object.")
        bars = item.get("bars")
        signals = item.get("signals")
        if not isinstance(bars, list) or not isinstance(signals, list):
            raise ValueError("Setiap stream wajib memiliki list 'bars' dan 'signals'.")
        raw_rpt = item.get("risk_per_trade_pct")
        df = pd.DataFrame(bars)
        if "timestamp" in df.columns:
            df.index = pd.to_datetime(df["timestamp"], utc=True)
        inputs.append(
            PortfolioStrategyInput(
                strategy_id=str(item.get("strategy_id") or "custom"),
                symbol=str(item.get("symbol") or "XAUUSD").upper(),
                timeframe=str(item.get("timeframe") or "H1").upper(),
                bars_df=df,
                signals=[s for s in signals if isinstance(s, dict)],
                sl_atr_mult=_as_float(item.get("sl_atr_mult"), 1.6),
                tp_atr_mult=_as_float(item.get("tp_atr_mult"), 3.2),
                max_holding_bars=max(1, _as_int(item.get("max_holding_bars"), 48)),
                cooldown_bars=max(0, _as_int(item.get("cooldown_bars"), 1)),
                risk_per_trade_pct=_as_float(raw_rpt, 0.0) if raw_rpt is not None else None,
            )
        )
    return inputs


def _sign_approval(approval_id: str, action_type: str, profile_id: str, target_mode: str, secret: bytes) -> str:
    msg = json.dumps(
        {"approval_id": approval_id, "action_type": action_type, "profile_id": profile_id, "target_mode": target_mode},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


async def _run_coverage_op(args: dict[str, object], *, ensure: bool) -> dict[str, object]:
    symbols = _as_str_list(args.get("symbols"))
    timeframes = _as_str_list(args.get("timeframes"))
    if not symbols or not timeframes:
        return {"status": "error", "message": "Parameter 'symbols' dan 'timeframes' wajib diisi."}
    prov = HistoricalDataProvisioner()
    days = max(1, _as_int(args.get("days"), 540))
    weeks = max(1, _as_int(args.get("min_required_weeks"), 48))
    fn = prov.ensure_backtest_history if ensure else prov.inspect_coverage
    return _serialize_coverage(await fn(symbols, timeframes, days=days, min_required_weeks=weeks))


async def handle_inspect_historical_data_coverage(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    return await _run_coverage_op(args, ensure=False)


async def handle_sync_historical_data_for_backtest(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    return await _run_coverage_op(args, ensure=True)


async def handle_list_strategy_indicators(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = args, session, kwargs
    indicators = list_indicator_catalog()
    return {"status": "success", "count": len(indicators), "indicators": indicators}


async def handle_list_custom_strategies(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    items = await CustomStrategyService.list_strategies(active_only=bool(args.get("active_only", False)))
    return {"status": "success", "count": len(items), "strategies": items}


async def handle_create_or_update_custom_strategy(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    strategy_id = str(args.get("strategy_id") or "").strip()
    payload = {k: v for k, v in args.items() if k != "strategy_id"}
    if strategy_id:
        updated = await CustomStrategyService.update_strategy(strategy_id, payload)
        if updated is None:
            return {"status": "error", "message": f"Custom strategy '{strategy_id}' tidak ditemukan."}
        return {"status": "success", "action": "updated", "strategy": updated}
    created = await CustomStrategyService.create_strategy(payload)
    return {"status": "success", "action": "created", "strategy": created}


async def handle_run_custom_strategy_backtest(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    strategy_id = str(args.get("strategy_id") or "").strip()
    if not strategy_id:
        return {"status": "error", "message": "Parameter 'strategy_id' wajib diisi."}
    run_id = await CustomStrategyService.run_custom_backtest(
        strategy_id=strategy_id,
        days=max(1, _as_int(args.get("days"), 90)),
        initial_equity=_as_float(args.get("initial_equity"), 10000.0),
        symbol_override=str(args["symbol_override"]).upper() if args.get("symbol_override") else None,
        timeframe_override=str(args["timeframe_override"]).upper() if args.get("timeframe_override") else None,
    )
    analytics = await CustomStrategyService.get_run_analytics(run_id)
    return {
        "status": "success",
        "stage": "explore",
        "holdout_withheld": True,
        "run_id": run_id,
        "analytics": analytics or {},
    }


async def handle_evaluate_strategy_portfolio(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    try:
        inputs = _parse_portfolio_inputs(args.get("streams"))
        risk_cfg = _parse_risk_config(args.get("risk_config"))
        result = evaluate_portfolio_stage1_explore(
            inputs, risk_cfg=risk_cfg, embargo_bars=max(0, _as_int(args.get("embargo_bars"), 24))
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    return {"status": "success", **result}


async def handle_audit_candidate_on_sealed_holdout(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    profile_id = str(args.get("profile_id") or "").strip()
    if not mission_id or not profile_id:
        return {"status": "error", "message": "Parameter 'mission_id' dan 'profile_id' wajib diisi."}

    store = get_autonomous_mission_service()._store
    allowed, used, max_cap = await store.increment_holdout_audits(mission_id)
    if not allowed:
        return {
            "status": "error",
            "code": "HOLDOUT_CAP_EXCEEDED",
            "holdout_audits_used": used,
            "max_holdout_audits": max_cap,
            "message": f"Batas audit sealed holdout tercapai ({used}/{max_cap}).",
        }

    try:
        inputs = _parse_portfolio_inputs(args.get("streams"))
        risk_cfg = _parse_risk_config(args.get("risk_config"))
        audit_res = audit_portfolio_sealed_holdout(
            inputs, risk_cfg=risk_cfg, embargo_bars=max(0, _as_int(args.get("embargo_bars"), 24))
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    mission = await store.get_mission(mission_id)
    criteria = mission.criteria if mission is not None else MissionAcceptanceCriteria()
    oos_res = audit_res["oos_result"]
    stress_res = audit_res["oos_2x_stress_result"]
    cscv_raw = audit_res["cscv_pbo"]
    oos_trades = oos_res["trades"] if isinstance(oos_res, dict) and isinstance(oos_res.get("trades"), list) else []
    oos_pf = _as_float(oos_res.get("profit_factor") if isinstance(oos_res, dict) else None, 0.0)
    stressed_2x_pf = _as_float(stress_res.get("profit_factor") if isinstance(stress_res, dict) else None, 0.0)
    cscv_pbo = _as_float(cscv_raw.get("pbo") if isinstance(cscv_raw, dict) else None, 1.0)
    rt_cost_max = max((_as_float(t.get("rt_cost_ratio"), 0.0) for t in oos_trades if isinstance(t, dict)), default=0.0)
    raw_hashes = args.get("strategy_code_hashes")
    code_hashes = {str(k): str(v) for k, v in raw_hashes.items()} if isinstance(raw_hashes, dict) else {}
    active_secret, _, key_id = _resolve_mandate_secret()

    proof = verify_strategy_8_point_proof(
        profile_id=profile_id,
        verified_run_id=f"holdout_{mission_id}_{used}",
        mission_id=mission_id,
        strategy_code_hashes=code_hashes,
        dataset_hash=str(args.get("dataset_hash") or "unhashed"),
        data_source=str(args.get("data_source") or "local_db"),
        is_pf=_as_float(args.get("is_pf"), 0.0),
        oos_trades=oos_trades,
        n_trials_total=max(1, _as_int(args.get("n_trials_total"), 1)),
        n_distinct_families=max(1, _as_int(args.get("n_distinct_families"), 1)),
        exploration_trial_srs=_as_float_list(args.get("exploration_trial_srs")),
        exploration_p_values=_as_float_list(args.get("exploration_p_values")),
        holdout_peeks=used,
        cscv_pbo=cscv_pbo,
        stressed_2x_pf=stressed_2x_pf,
        plateau_min_pf=min(oos_pf, stressed_2x_pf),
        boundary_leakage=bool(audit_res.get("boundary_leakage", False)),
        rt_cost_ratio_max=rt_cost_max,
        criteria=criteria,
        active_secret=active_secret,
        key_id=key_id,
    )
    return {
        "status": "success",
        "passed": proof.passed,
        "failed_gates": proof.failed_gates,
        "scorecard_lines_id": proof.scorecard_lines_id,
        "metrics_summary": proof.metrics_summary,
        "certification": proof.certification.model_dump() if proof.certification is not None else None,
        "holdout_audits_used": used,
        "max_holdout_audits": max_cap,
    }


async def handle_list_strategy_profiles(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = args, session, kwargs
    profiles = StrategyProfileService.list_profiles()
    return {
        "status": "success",
        "count": len(profiles),
        "profiles": [
            {
                "profile_id": p.profile_id,
                "label": p.label,
                "description": p.description,
                "decision_mode": p.decision_mode,
                "ai_engine": p.ai_engine,
                "asset_universe": list(p.asset_universe),
                "is_custom": p.is_custom,
                "custom_strategy_ids": list(p.custom_strategy_ids),
            }
            for p in profiles
        ],
    }


async def handle_create_custom_strategy_profile(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    raw_profile = args.get("profile")
    if not isinstance(raw_profile, dict):
        return {"status": "error", "message": "Parameter 'profile' harus berupa object."}
    try:
        spec = CustomStrategyProfileSpec.model_validate(raw_profile)
        active_secret, prev_secret, _ = _resolve_mandate_secret()
        saved_path = save_custom_profile(spec, active_secret=active_secret, previous_secret=prev_secret)
    except Exception as exc:
        return {"status": "error", "message": str(exc)}
    return {"status": "success", "profile_id": spec.profile_id, "path": str(saved_path)}


async def handle_propose_activate_strategy_profile(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    profile_id = str(args.get("profile_id") or "").strip()
    mission_id = str(args.get("mission_id") or "").strip()
    rationale = str(args.get("rationale") or "Usulan aktivasi profil strategi setelah verifikasi.")
    try:
        spec = StrategyProfileService.get_profile(profile_id)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    active_secret, prev_secret, _ = _resolve_mandate_secret()
    if spec.is_custom:
        custom_spec = load_custom_profiles().get(spec.profile_id)
        if custom_spec is None:
            return {"status": "error", "message": f"Custom profile '{spec.profile_id}' tidak ditemukan di disk."}
        ok, reason = verify_profile_certification_signature(
            custom_spec, active_secret=active_secret, previous_secret=prev_secret
        )
        if not ok:
            return {"status": "error", "message": f"Sertifikasi profil gagal diverifikasi: {reason}"}

    cfg = load_all_config()
    trading_cfg = cfg.get("trading", {}) if isinstance(cfg, dict) else {}
    paper_cfg = trading_cfg.get("paper_trading", {}) if isinstance(trading_cfg, dict) else {}
    is_paper = bool(paper_cfg.get("enabled", True)) if isinstance(paper_cfg, dict) else True
    target_mode = "PAPER" if is_paper else "LIVE"

    approval_id = f"apr_{uuid.uuid4().hex[:12]}"
    sig = _sign_approval(approval_id, "activate_strategy_profile", spec.profile_id, target_mode, active_secret)
    approval = MissionApprovalRecord(
        approval_id=approval_id,
        mission_id=mission_id or "manual",
        action_type="activate_strategy_profile",
        profile_id=spec.profile_id,
        target_mode=target_mode,
        status="PENDING",
        payload={"rationale": rationale, "is_custom": spec.is_custom},
        hmac_signature=sig,
    )
    if mission_id:
        await get_autonomous_mission_service()._store.create_approval(approval)

    return {
        "status": "pending_approval",
        "requires_hitl": True,
        "applied": False,
        "approval": asdict(approval),
        "message": f"Proposal aktivasi profil '{spec.profile_id}' (mode {target_mode}) menunggu persetujuan HITL.",
    }


async def handle_rollback_strategy_profile(
    args: dict[str, object], session: object = None, **kwargs: object
) -> dict[str, object]:
    _ = session, kwargs
    target_path = str(args["target_path"]) if args.get("target_path") else None
    if bool(args.get("confirmed", False)):
        try:
            prev_pid, written = StrategyProfileService.rollback_previous_profile(target_path=target_path)
        except Exception as exc:
            return {"status": "error", "message": str(exc)}
        return {"status": "success", "applied": True, "rolled_back_to": prev_pid, "path": str(written)}

    mission_id = str(args.get("mission_id") or "").strip()
    active_secret, _, _ = _resolve_mandate_secret()
    approval_id = f"apr_{uuid.uuid4().hex[:12]}"
    sig = _sign_approval(approval_id, "rollback_strategy_profile", "previous", "PAPER", active_secret)
    approval = MissionApprovalRecord(
        approval_id=approval_id,
        mission_id=mission_id or "manual",
        action_type="rollback_strategy_profile",
        profile_id="previous",
        target_mode="PAPER",
        status="PENDING",
        payload={"target_path": target_path},
        hmac_signature=sig,
    )
    if mission_id:
        await get_autonomous_mission_service()._store.create_approval(approval)
    return {
        "status": "pending_approval",
        "requires_hitl": True,
        "applied": False,
        "approval": asdict(approval),
        "message": "Proposal rollback profil strategi menunggu konfirmasi HITL (confirmed=true).",
    }


@register_tool("inspect_historical_data_coverage", category="STRATEGY_LAB", parallel_safe=True)
class InspectHistoricalDataCoverageHandler(ToolHandler):
    name, category, parallel_safe = "inspect_historical_data_coverage", "STRATEGY_LAB", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_inspect_historical_data_coverage(args, session=session, **kwargs)


@register_tool("sync_historical_data_for_backtest", category="STRATEGY_LAB", parallel_safe=False)
class SyncHistoricalDataForBacktestHandler(ToolHandler):
    name, category, parallel_safe = "sync_historical_data_for_backtest", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_sync_historical_data_for_backtest(args, session=session, **kwargs)


@register_tool("list_strategy_indicators", category="STRATEGY_LAB", parallel_safe=True)
class ListStrategyIndicatorsHandler(ToolHandler):
    name, category, parallel_safe = "list_strategy_indicators", "STRATEGY_LAB", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_list_strategy_indicators(args, session=session, **kwargs)


@register_tool("list_custom_strategies", category="STRATEGY_LAB", parallel_safe=True)
class ListCustomStrategiesHandler(ToolHandler):
    name, category, parallel_safe = "list_custom_strategies", "STRATEGY_LAB", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_list_custom_strategies(args, session=session, **kwargs)


@register_tool("create_or_update_custom_strategy", category="STRATEGY_LAB", parallel_safe=False)
class CreateOrUpdateCustomStrategyHandler(ToolHandler):
    name, category, parallel_safe = "create_or_update_custom_strategy", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_create_or_update_custom_strategy(args, session=session, **kwargs)


@register_tool(
    "run_custom_strategy_backtest",
    category="STRATEGY_LAB",
    parallel_safe=False,
    defer_loading=True,
    input_examples=[
        {
            "strategy_id": "london_orb_v2",
            "days": 90,
            "initial_equity": 10000.0,
            "symbol_override": "EURUSD",
            "timeframe_override": "H1",
        },
        {"strategy_id": "gold_atr_pullback", "days": 180, "initial_equity": 25000.0},
    ],
)
class RunCustomStrategyBacktestHandler(ToolHandler):
    name, category, parallel_safe = "run_custom_strategy_backtest", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_run_custom_strategy_backtest(args, session=session, **kwargs)


@register_tool("evaluate_strategy_portfolio", category="STRATEGY_LAB", parallel_safe=True)
class EvaluateStrategyPortfolioHandler(ToolHandler):
    name, category, parallel_safe = "evaluate_strategy_portfolio", "STRATEGY_LAB", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_evaluate_strategy_portfolio(args, session=session, **kwargs)


@register_tool("audit_candidate_on_sealed_holdout", category="STRATEGY_LAB", parallel_safe=False)
class AuditCandidateOnSealedHoldoutHandler(ToolHandler):
    name, category, parallel_safe = "audit_candidate_on_sealed_holdout", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_audit_candidate_on_sealed_holdout(args, session=session, **kwargs)


@register_tool("list_strategy_profiles", category="STRATEGY_LAB", parallel_safe=True)
class ListStrategyProfilesHandler(ToolHandler):
    name, category, parallel_safe = "list_strategy_profiles", "STRATEGY_LAB", True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_list_strategy_profiles(args, session=session, **kwargs)


@register_tool("create_custom_strategy_profile", category="STRATEGY_LAB", parallel_safe=False)
class CreateCustomStrategyProfileHandler(ToolHandler):
    name, category, parallel_safe = "create_custom_strategy_profile", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_create_custom_strategy_profile(args, session=session, **kwargs)


@register_tool("propose_activate_strategy_profile", category="STRATEGY_LAB", parallel_safe=False)
class ProposeActivateStrategyProfileHandler(ToolHandler):
    name, category, parallel_safe = "propose_activate_strategy_profile", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_propose_activate_strategy_profile(args, session=session, **kwargs)


@register_tool("rollback_strategy_profile", category="STRATEGY_LAB", parallel_safe=False)
class RollbackStrategyProfileHandler(ToolHandler):
    name, category, parallel_safe = "rollback_strategy_profile", "STRATEGY_LAB", False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        return await handle_rollback_strategy_profile(args, session=session, **kwargs)
