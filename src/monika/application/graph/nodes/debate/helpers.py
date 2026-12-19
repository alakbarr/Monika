# ==============================================================================
# File: graph/nodes/debate/helpers.py
# ==============================================================================

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any, AsyncContextManager, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.core.config.risk_defaults import DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT
from monika.domain.ports.graph_runtime_port import GraphRuntimePort
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.Debate.Helpers")


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def _graph_runtime() -> GraphRuntimePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_runtime_port", GraphRuntimePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


def get_client_for_task(task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
    return _graph_runtime().get_client_for_task(task_role, settings)


async def _get_recent_sl_streak(session, symbol: str) -> int:
    recent_reasons = await _graph_store().list_recent_closed_paper_exit_reasons(
        symbol=symbol,
        limit=5,
        tx=session,
    )
    streak = 0
    for reason in recent_reasons:
        if reason == "sl_hit":
            streak += 1
        else:
            break
    return streak


async def _get_correlated_exposure_summary(session, symbol: str) -> List[str]:
    from monika.domain.market.dynamic_correlation import get_rolling_correlation

    open_positions = await _graph_store().list_open_positions(tx=session)
    summary = []
    for pos in open_positions:
        if pos.symbol == symbol:
            continue
        try:
            corr, source = await get_rolling_correlation(session, symbol, pos.symbol)
            if abs(corr) > 0.5:
                summary.append(f"{pos.symbol} {pos.direction} (corr={corr:.2f}[{source}])")
        except Exception as exc:
            logger.debug("Debate helper correlation lookup skipped for %s/%s: %s", symbol, pos.symbol, exc)
    return summary


async def _verify_sl_beyond_structure(
    session: Any,
    symbol: str,
    decision: str,
    entry_price: Optional[float],
    sl_price: Optional[float],
    atr: Optional[float] = None,
) -> bool:
    """
    Verifies if a stop-loss is placed beyond market structure (SwingPoint / OrderBlock).
    If structural levels are absent in the database (cold start / tests), evaluates
    against the ATR volatility noise cone (stop_distance >= 1.0 * ATR).
    """
    if entry_price is None or sl_price is None or entry_price <= 0 or sl_price <= 0:
        return False

    dec = str(decision).lower()
    stop_dist = abs(entry_price - sl_price)
    eff_atr = float(atr or 0.0)
    now = clock.now()

    # 1. Try structural verification via DB SwingPoint & OrderBlock
    if hasattr(session, "execute"):
        try:
            struct_points = await _graph_store().list_structural_sl_levels(
                symbol=symbol,
                direction=dec,
                as_of=now,
                limit=5,
                tx=session,
            )
            if struct_points:
                buffer = (0.10 * eff_atr) if eff_atr > 0 else 0.0
                if dec == "buy":
                    return any(sl_price <= (pt + buffer) for pt in struct_points)
                if dec == "sell":
                    return any(sl_price >= (pt - buffer) for pt in struct_points)
        except Exception as e:
            logger.debug(f"[{symbol}] Error querying structural points for SL verification: {e}")

    # 2. Fallback to ATR volatility noise cone
    if eff_atr > 0:
        return stop_dist >= (1.0 * eff_atr)

    # 3. Default to True if neither DB structure nor ATR is present (e.g. unseeded test mock)
    return True


def _extract_numbers_recursive(val: Any) -> List[float]:
    res: List[float] = []
    if isinstance(val, (int, float)):
        res.append(float(val))
    elif isinstance(val, str):
        for match in re.findall(r"\b\d+(?:\.\d+)?\b", val):
            res.append(float(match))
    elif isinstance(val, dict):
        for k, v in val.items():
            if str(k).lower() not in (
                "id",
                "turn",
                "timestamp",
                "rebuttal_strength",
                "dissent_strength",
                "status",
                "round",
                "code",
                "ungrounded_penalty",
            ):
                res.extend(_extract_numbers_recursive(v))
    elif isinstance(val, (list, tuple, set)):
        for item in val:
            res.extend(_extract_numbers_recursive(item))
    return res


def _is_grounded(claim_dict: dict, current_price: float, reference: Optional[Dict[str, Any]] = None) -> bool:
    if not claim_dict or not isinstance(claim_dict, dict):
        return False

    meta_keys = {
        "turn",
        "rebuttal_strength",
        "dissent_strength",
        "id",
        "timestamp",
        "confidence",
        "status",
        "round",
        "code",
        "ungrounded_penalty",
    }
    raw_claim_nums: List[float] = []
    for k, v in claim_dict.items():
        if k not in meta_keys:
            raw_claim_nums.extend(_extract_numbers_recursive(v))

    if not raw_claim_nums:
        return False

    trivial_periods = {14.0, 20.0, 50.0, 100.0, 200.0}
    non_trivial = [n for n in raw_claim_nums if n not in trivial_periods]
    claim_nums = non_trivial if non_trivial else raw_claim_nums

    decimal_figures = [n for n in claim_nums if (n % 1 != 0 or n > 500)]

    ref_nums: List[float] = []
    if reference and isinstance(reference, dict):
        ref_nums = _extract_numbers_recursive(reference)

    def matches_grounding(n: float) -> bool:
        if ref_nums:
            for rn in ref_nums:
                if rn > 0 and (abs(n - rn) / rn <= 0.05 or abs(n - rn) <= 0.001):
                    return True
        if current_price > 0:
            if abs(n - current_price) / current_price <= 0.20:
                return True
        return False

    grounded_count = sum(1 for n in claim_nums if matches_grounding(n))

    # If there are >= 3 decimal figures in the claim, require at least 50% to be grounded
    if len(decimal_figures) >= 3:
        grounded_decimals = sum(1 for n in decimal_figures if matches_grounding(n))
        if (grounded_decimals / len(decimal_figures)) < 0.50:
            return False

    if ref_nums or current_price > 0:
        return grounded_count >= 1

    return len(claim_nums) >= 2


def _apply_deterministic_risk_clamp(pm_decision: dict, risk_stances: dict, actual_risk_state: dict | None) -> dict:
    veto_count = sum(
        1 for stance in ("conservative", "aggressive", "neutral") if risk_stances.get(stance, {}).get("veto_trade")
    )
    multiplier = float(pm_decision.get("recommended_risk_multiplier", 1.0) or 0.0)
    approval = bool(pm_decision.get("approval", False))
    reasons = []
    if veto_count >= 3:
        multiplier = 0.0
        approval = False
        reasons.append(f"deterministic_veto_consensus({veto_count}/3)")
    elif veto_count >= 2:
        daily_dd_limit = float(DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT)
        if actual_risk_state and (actual_risk_state.get("daily_pnl_pct", 0.0) or 0.0) < -daily_dd_limit:
            multiplier = 0.0
            approval = False
            reasons.append(f"deterministic_veto_severe_drawdown({veto_count}/3, daily_pnl < -{daily_dd_limit:.1f}%)")
        else:
            multiplier = min(multiplier, 0.50)
            reasons.append(f"persona_veto_dampened({veto_count}/3, 0.50 cap)")
    elif veto_count >= 1:
        multiplier = min(multiplier, 0.75)
        reasons.append(f"persona_veto_dampened({veto_count}/3, 0.75 cap)")
    if actual_risk_state:
        daily_pnl_pct = actual_risk_state.get("daily_pnl_pct", 0.0)
        heat_pct = actual_risk_state.get("portfolio_heat_pct", 0.0)
        if daily_pnl_pct is not None and daily_pnl_pct < -2.0 and multiplier > 0.5:
            multiplier = 0.5
            reasons.append(f"daily_pnl_{daily_pnl_pct:.2f}pct_cap")
        if heat_pct is not None and heat_pct > 3.0 and multiplier > 0.5:
            multiplier = 0.5
            reasons.append(f"portfolio_heat_{heat_pct:.1f}pct_cap")
    multiplier = max(0.0, min(1.5, multiplier))
    if multiplier <= 0.0:
        approval = False
    pm_decision["recommended_risk_multiplier"] = round(multiplier, 3)
    pm_decision["approval"] = approval
    if reasons:
        pm_decision["deterministic_overrides"] = reasons
        logger.warning(
            f"[PortfolioManager][{'/'.join(reasons)}] clamp applied -> multiplier={multiplier}, approval={approval}"
        )
    return pm_decision


async def compute_actual_risk_state(session, settings: dict, mt5_client=None) -> Dict[str, Any]:
    """Menghitung actual_risk_state (equity, daily_pnl_pct, portfolio_heat_pct)."""
    store = _graph_store()
    today_start = clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
    risk_state_obj = await store.get_latest_risk_state_since(since=today_start, tx=session)
    open_pos_rows = await store.list_open_positions(tx=session)
    open_pos = len(open_pos_rows)

    equity = 10000.0
    if mt5_client:
        try:
            account_info = await mt5_client.get_account_info()
            if account_info and account_info.get("equity", 0) > 0:
                equity = float(account_info["equity"])
        except Exception as e:
            logger.debug(f"[DebateHelpers] Gagal ambil equity live, pakai fallback {equity}: {e}")

    daily_pnl = risk_state_obj.daily_pnl if risk_state_obj else 0.0
    daily_pnl_pct = round((float(daily_pnl) / equity) * 100, 3) if equity > 0 else 0.0

    portfolio_heat_pct = 0.0
    try:
        from monika.core.container import resolve_shared_position_sizer

        sizer = resolve_shared_position_sizer(settings=settings, mt5_client=mt5_client)
        heat_usd = 0.0
        for pos in open_pos_rows:
            if pos.entry_price and pos.stop_loss:
                sl_distance = abs(pos.entry_price - pos.stop_loss)
                spec = await sizer._get_instrument_spec_dynamic(session, pos.symbol)
                if spec and spec.pip_size > 0 and spec.pip_value_per_lot > 0:
                    sl_distance_pips = sl_distance / spec.pip_size
                    heat_usd += sl_distance_pips * spec.pip_value_per_lot * pos.volume
        portfolio_heat_pct = round((heat_usd / equity) * 100, 2) if equity > 0 else 0.0
    except Exception as e:
        logger.debug(f"[DebateHelpers] Perhitungan heat riil gagal, fallback estimasi: {e}")
        portfolio_heat_pct = float(open_pos) * 1.5

    curr_dd = float(risk_state_obj.current_drawdown) if risk_state_obj else 0.0
    risk_cfg = (settings or {}).get("trading", {}).get("risk", {})
    raw_max_pos = risk_cfg.get("max_concurrent_positions", 5) if isinstance(risk_cfg, dict) else 5
    max_concurrent_positions = raw_max_pos if isinstance(raw_max_pos, int) and not isinstance(raw_max_pos, bool) else 5
    return {
        "daily_pnl_pct": daily_pnl_pct,
        "open_positions": open_pos,
        "max_concurrent_positions": max_concurrent_positions,
        "portfolio_heat_pct": portfolio_heat_pct,
        "risk_budget_remaining_pct": max(0.0, 100.0 - curr_dd / 50.0 * 100),
    }


async def inject_coherence_and_intel(
    session, sym: str, bull_thesis: str, user_market_intel: List[Dict[str, Any]]
) -> Tuple[str, List[Dict[str, Any]]]:
    """Menginjeksi CDS Context Divergence Score alert & user operator market intel ke thesis."""
    # 1. CDS Alert
    try:
        mon_key = f"context_drift_{sym}"
        drift_val = await _graph_store().get_latest_system_config_value_by_prefix(mon_key, tx=session)

        if drift_val:
            drift_data = json.loads(drift_val)
            drift_ts = datetime.fromisoformat(drift_data.get("timestamp"))
            if drift_ts.tzinfo is None:
                drift_ts = drift_ts.replace(tzinfo=timezone.utc)
            if (clock.now() - drift_ts).total_seconds() < 7200:
                cds_score = drift_data.get("cds_score", 0)
                if cds_score >= 0.35:
                    alert_msg = (
                        f"\n\n[CRITICAL MACRO CONTEXT ALERT]: "
                        f"The Stage 1 macro brief has a Context Divergence Score of {cds_score:.2f} "
                        f"against recent price action for {sym}. "
                        f"The Bear Analyst MUST aggressively challenge the Bull Thesis on "
                        f"macro grounds if the Bull relies on outdated Stage 1 narrative."
                    )
                    bull_thesis += alert_msg
                    logger.info(f"[{sym}] Debate Node injected CDS alert (Score: {cds_score:.2f})")
    except Exception as _coh_err:
        logger.debug(f"[{sym}] Failed to inject coherence alert in debate: {_coh_err}")

    # 2. Operator Intel
    rel_intel = []
    sym_clean = sym.upper().replace("/", "")
    for item in user_market_intel or []:
        raw_aff = item.get("affected_symbols") or []
        if isinstance(raw_aff, str):
            aff_list = [s.strip() for s in raw_aff.split(",") if s.strip()]
        else:
            aff_list = list(raw_aff)
        aff = [s.upper().replace("/", "") for s in aff_list]
        if not aff or "ALL" in aff or sym_clean in aff:
            rel_intel.append(item)
    if rel_intel:
        intel_block = ["\n\n[OPERATOR MARKET INTELLIGENCE & DIRECTIVES]"]
        for it in rel_intel:
            intel_block.append(f"- ID #{it.get('id')} [{it.get('intel_type', '').upper()}]: {it.get('title')}")
            intel_block.append(
                f"  Directive: {it.get('directive', 'neutral')} | Target Cycle: {it.get('target_cycle', 'continuous')}"
            )
            intel_block.append(f"  Summary: {it.get('summary')}")
        bull_thesis += "\n".join(intel_block)

    return bull_thesis, rel_intel


async def inject_telemetry_reliability_into_fact_sheet(session, fact_sheet: dict) -> dict:
    """
    Injects specialist trust weights and news classification accuracy into the debate FactSheet.
    Allows the Investment Judge to dynamically discount arguments originating from unreliable specialists.
    """
    if not isinstance(fact_sheet, dict):
        return fact_sheet

    # 1. Specialist Reliability & Trust Weights
    try:
        from monika.application.analytics.specialist_tracker import compute_specialist_reliability

        rel = await compute_specialist_reliability(session, days_back=45)
        specialists = rel.get("specialists", {})
        if specialists:
            fact_sheet["specialist_reliability"] = {
                spec: {
                    "accuracy_pct": d.get("accuracy_pct"),
                    "trust_weight": d.get("trust_weight"),
                    "chronically_unreliable": d.get("chronically_unreliable", False),
                    "total_samples": d.get("total", 0),
                }
                for spec, d in specialists.items()
            }
    except Exception as e:
        logger.debug(f"Failed to fetch specialist reliability for FactSheet: {e}")

    # 2. News Classification Directives & Accuracy
    try:
        cfg_val = await _graph_store().get_system_config_value("news_tier_calibration_directives", tx=session)
        if cfg_val:
            data = json.loads(cfg_val)
            fact_sheet["news_calibration_directives"] = data.get("directives", [])
    except Exception as e:
        logger.debug(f"Failed to fetch news calibration directives for FactSheet: {e}")

    return fact_sheet


def resolve_debate_timeout(settings: Optional[Dict[str, Any]] = None, client: Any = None) -> float:
    """
    Resolve the execution timeout for a debate LLM call.
    Considers settings (agent_architecture.debate_turn_timeout_seconds or llm.per_turn_timeout_seconds)
    and dynamically enforces floor based on client thinking level / budget via resolve_stale_timeout_floor.
    """
    cfg = settings or {}
    debate_cfg = cfg.get("agent_architecture", {}) if isinstance(cfg.get("agent_architecture"), dict) else {}
    llm_cfg = cfg.get("llm", {}) if isinstance(cfg.get("llm"), dict) else {}

    raw_timeout = (
        debate_cfg.get("debate_turn_timeout_seconds")
        or debate_cfg.get("turn_timeout_seconds")
        or llm_cfg.get("per_turn_timeout_seconds")
    )
    configured = float(raw_timeout) if raw_timeout is not None else 360.0

    if client is not None:
        try:
            model_name = getattr(client, "model", None)
            thinking_level = getattr(client, "thinking_level", None)
            thinking_budget = getattr(client, "thinking_budget", None)
            caps = getattr(client, "capabilities", None)
            supports_native_thinking = getattr(caps, "supports_native_thinking", False) if caps else False

            floor = _graph_runtime().resolve_stale_timeout_floor(
                model_name=model_name,
                default_timeout=configured,
                thinking_level=thinking_level,
                thinking_budget=thinking_budget,
                supports_native_thinking=supports_native_thinking,
            )
            role_name = getattr(client, "task_role", None) or getattr(client, "role", None)
            roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg.get("task_roles"), dict) else {}
            role_cfg = roles.get(role_name, {}) if isinstance(role_name, str) else {}
            role_pm = role_cfg.get("per_model_timeout_seconds") if isinstance(role_cfg, dict) else None
            if role_pm is not None:
                return max(configured, floor, float(role_pm) + 120.0)
            return max(configured, floor)
        except Exception as e:
            logger.debug(f"Failed to resolve dynamic thinking timeout floor: {e}")

    return configured


_FACADE_BASELINE_ATTRS: Dict[str, Any] = {}
_SUBMODULE_BASELINE_ATTRS: Dict[tuple[str, str], Any] = {}
_SUBMODULE_LAST_APPLIED: Dict[tuple[str, str], Any] = {}


def sync_facade_patches():
    """Propagate any monkey-patched module attributes from debate_node facade to sub-agent modules."""
    curr_mod = sys.modules.get("monika.application.graph.nodes.debate_node") or sys.modules.get(
        "graph.nodes.debate_node"
    )
    if not curr_mod:
        return
    mod_names = [
        "monika.application.graph.nodes.debate.bull_advocate_node",
        "monika.application.graph.nodes.debate.bear_dissent_node",
        "monika.application.graph.nodes.debate.rebuttal_node",
        "monika.application.graph.nodes.debate.debate_judge_node",
        "monika.application.graph.nodes.debate.risk_evaluator_node",
        "monika.application.graph.nodes.debate.helpers",
        "graph.nodes.debate.bull_advocate_node",
        "graph.nodes.debate.bear_dissent_node",
        "graph.nodes.debate.rebuttal_node",
        "graph.nodes.debate.debate_judge_node",
        "graph.nodes.debate.risk_evaluator_node",
        "graph.nodes.debate.helpers",
    ]
    mods = [sys.modules[m] for m in mod_names if m in sys.modules]
    props = [
        "get_session",
        "get_client_for_task",
        "generate_bull_advocacy",
        "generate_bull_rebuttal",
        "generate_bear_dissent",
        "evaluate_debate",
        "build_fact_sheet",
        "validate_and_apply_judge_adjustments",
        "analyze_risk_conservative",
        "analyze_risk_aggressive",
        "analyze_risk_neutral",
        "make_portfolio_decision_deterministic",
        "resolve_debate_timeout",
    ]

    global _FACADE_BASELINE_ATTRS
    if not _FACADE_BASELINE_ATTRS:
        for p in props:
            if hasattr(curr_mod, p):
                _FACADE_BASELINE_ATTRS[p] = getattr(curr_mod, p)

    for p in props:
        if hasattr(curr_mod, p):
            val = getattr(curr_mod, p)
            # Propagate if curr_mod was actively patched; otherwise restore only values we previously applied.
            if p in _FACADE_BASELINE_ATTRS and val is not _FACADE_BASELINE_ATTRS[p]:
                for m in mods:
                    if hasattr(m, p) and getattr(m, p) is not val:
                        key = (m.__name__, p)
                        _SUBMODULE_BASELINE_ATTRS.setdefault(key, getattr(m, p))
                        _SUBMODULE_LAST_APPLIED[key] = val
                        setattr(m, p, val)
            else:
                for m in mods:
                    key = (m.__name__, p)
                    if key in _SUBMODULE_BASELINE_ATTRS:
                        baseline = _SUBMODULE_BASELINE_ATTRS.pop(key)
                        last_applied = _SUBMODULE_LAST_APPLIED.pop(key, None)
                        if getattr(m, p, None) is last_applied:
                            setattr(m, p, baseline)
