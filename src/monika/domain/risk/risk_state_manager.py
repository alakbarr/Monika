# ==============================================================================
# File: domain/risk/risk_state_manager.py
# ==============================================================================

"""
Verdict persistence, risk state pause/resume lifecycle, hot-reload overrides, and scorecard builders for RiskGate.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, UTC
from typing import Any

import monika.core.primitives.clock as clock
from monika.domain.market.session_info import get_daily_risk_cutoff, get_trading_day_start
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)


@dataclass
class RiskVerdict:
    """Hasil pengecekan dari Risk Gate."""

    approved: bool
    symbol: str
    proposed_lots: float
    checks_passed: list[str]
    checks_failed: list[str]
    rejection_reasons: list[str] = field(default_factory=list)
    checked_at: datetime = field(default_factory=clock.now)
    degraded_reasons: list[str] = field(default_factory=list)
    degraded_sizing_multiplier: float = 1.0

    def summary(self) -> str:
        status = "APPROVED" if self.approved else "REJECTED"
        reasons = f" — {'; '.join(self.rejection_reasons)}" if self.rejection_reasons else ""
        return f"RiskGate [{status}] {self.symbol} {self.proposed_lots}lots{reasons}"


def evaluate_circuit_breaker_pause(val: Any, now_utc: datetime) -> tuple[bool, str]:
    """Evaluate `circuit_breaker_paused` JSON ledger against active unexpired components."""
    if not isinstance(val, str) or not val.strip() or val.strip().lower() in ("false", "0", "no", "off", "{}"):
        return True, "ok"
    try:
        cb_payload = json.loads(val)
    except ValueError:
        return False, f"Trading is blocked by circuit_breaker_paused: {val}"
    comps = cb_payload.get("components") if isinstance(cb_payload, dict) else None
    if not isinstance(comps, dict):
        return False, "Trading is blocked by circuit_breaker_paused: malformed payload"
    for comp_name, entry in comps.items():
        if isinstance(entry, dict) and entry.get("expires_at"):
            try:
                exp_dt = datetime.fromisoformat(str(entry["expires_at"]))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=UTC)
                if now_utc < exp_dt:
                    return (
                        False,
                        f"Trading is blocked by circuit_breaker[{comp_name}]: {entry.get('reason') or 'active'}",
                    )
                continue
            except ValueError:
                return False, f"Trading is blocked by circuit_breaker[{comp_name}]: invalid expiry"
        return False, f"Trading is blocked by circuit_breaker[{comp_name}]: unbounded active quarantine"
    return True, "ok"


def apply_parameter_update(gate: Any, new_risk_cfg: dict[str, Any]) -> None:
    """Hot-reload risk parameters dynamically without restarting (supports optional TTL override)."""
    if not new_risk_cfg or not isinstance(new_risk_cfg, dict):
        return
    cfg = (
        new_risk_cfg.get("trading", {}).get("risk", {})
        if "trading" in new_risk_cfg
        else new_risk_cfg.get("risk", new_risk_cfg)
    )
    if not isinstance(cfg, dict):
        return

    import threading as _threading

    lock = getattr(gate, "_override_lock", None)
    if lock is None:
        lock = _threading.RLock()
        gate._override_lock = lock
    with lock:
        ttl_secs = cfg.get("ttl_seconds")
        expires_at = cfg.get("expires_at")
        if ttl_secs is not None or expires_at is not None:
            now_ts = time.time()
            target_exp = float(expires_at) if expires_at is not None else now_ts + float(ttl_secs or 0.0)
            if not gate._risk_override_baseline:
                cur_risk = (
                    dict(gate.settings.get("trading", {}).get("risk", {})) if isinstance(gate.settings, dict) else {}
                )
                gate._risk_override_baseline = cur_risk
            gate._risk_override_expires_at = target_exp

        if "max_daily_drawdown_percent" in cfg:
            gate.max_daily_drawdown_pct = float(cfg["max_daily_drawdown_percent"])
        for w_key in ("max_weekly_drawdown_percent", "max_weekly_drawdown_pct"):
            if w_key in cfg and cfg[w_key] is not None:
                gate.max_weekly_drawdown_pct = float(cfg[w_key])
                break
        if "max_portfolio_heat_pct" in cfg:
            gate.max_portfolio_heat_pct = float(cfg["max_portfolio_heat_pct"])
        from monika.domain.risk._risk_gate_heat_wiring import apply_heat_and_cppi_parameter_update

        apply_heat_and_cppi_parameter_update(gate, cfg)
        if "max_concurrent_positions" in cfg:
            gate.max_concurrent = int(cfg["max_concurrent_positions"])
        if "max_daily_trades" in cfg:
            gate.max_daily_trades = int(cfg["max_daily_trades"])
        if "us_equity_max_concurrent" in cfg:
            gate.us_equity_max_concurrent = int(cfg["us_equity_max_concurrent"])
        if "metals_max_concurrent" in cfg:
            gate.metals_max_concurrent = int(cfg["metals_max_concurrent"])
        if "metals_risk_multiplier" in cfg:
            gate.metals_risk_multiplier = float(cfg["metals_risk_multiplier"])
        if "slot_decay_weights" in cfg and isinstance(cfg["slot_decay_weights"], list):
            gate.slot_decay_weights = [float(w) for w in cfg["slot_decay_weights"]]
        for r_key in ("risk_percent_per_trade", "max_risk_per_trade_percent", "risk_per_trade_pct"):
            if r_key in cfg and cfg[r_key] is not None:
                gate.max_risk_pct = float(cfg[r_key])
                break
        if "correlation_limit" in cfg:
            gate.correlation_limit = int(cfg["correlation_limit"])
        if "news_window_minutes" in cfg:
            gate.news_window_minutes = int(cfg["news_window_minutes"])
        if "correlation_threshold" in cfg and hasattr(gate, "dynamic_correlation_matrix"):
            gate.dynamic_correlation_matrix.correlation_threshold = float(cfg["correlation_threshold"])

        if isinstance(gate.settings, dict):
            gate.settings.setdefault("trading", {}).setdefault("risk", {}).update(cfg)
        gate._override_generation = int(getattr(gate, "_override_generation", 0)) + 1
    logger.info(
        f"[RiskGate] Risk parameters hot-reloaded: "
        f"max_risk={gate.max_risk_pct}%, max_daily_dd={gate.max_daily_drawdown_pct}%, "
        f"max_weekly_dd={gate.max_weekly_drawdown_pct}%, max_heat={gate.max_portfolio_heat_pct}%, "
        f"max_concurrent={gate.max_concurrent}, news_window={gate.news_window_minutes}m"
    )


def clear_expired_override(gate: Any, now_ts: float | None = None) -> bool:
    """Expire temporary TTL risk overrides automatically and restore baseline values."""
    import threading as _threading

    lock = getattr(gate, "_override_lock", None)
    if lock is None:
        lock = _threading.RLock()
        gate._override_lock = lock
    with lock:
        if gate._risk_override_expires_at is None:
            return False
        cur_ts = now_ts if now_ts is not None else time.time()
        if cur_ts < gate._risk_override_expires_at:
            return False
        baseline = dict(gate._risk_override_baseline)
        gate._risk_override_expires_at = None
        gate._risk_override_baseline = {}
        if baseline:
            if isinstance(gate.settings, dict):
                gate.settings.setdefault("trading", {}).setdefault("risk", {}).update(baseline)
            gate.update_parameters(baseline)
        gate._override_generation = int(getattr(gate, "_override_generation", 0)) + 1
    logger.info("[RiskGate] Expired TTL risk_override cleanly and restored baseline risk parameters.")
    return True


async def sync_override_from_db(gate: Any, session: Any) -> None:
    """Read and enforce TTL expiration of persisted SystemConfig 'risk_override'."""
    try:
        repo = gate.data_provider()
        if repo is None:
            return
        gen_before = int(getattr(gate, "_override_generation", 0))
        raw_val = await repo.get_system_config_value("risk_override", default=None, session=session)
        if not raw_val:
            return
        payload = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
        if not isinstance(payload, dict):
            return
        # Drop stale DB read if an in-memory update happened concurrently.
        if int(getattr(gate, "_override_generation", 0)) != gen_before:
            return
        now_ts = time.time()
        expires_at = payload.get("expires_at")
        if expires_at is not None and float(expires_at) <= now_ts:
            if hasattr(repo, "get_and_clear_risk_override"):
                await repo.get_and_clear_risk_override(session=session)
            gate.clear_expired_override_if_needed(now_ts=now_ts)
            return
        gate.update_parameters(payload)
    except Exception as exc:
        logger.debug(f"[RiskGate] sync_risk_override_from_db non-fatal: {exc}")


async def record_verdict_log(
    gate: Any, session: Any, symbol: str, direction: str, sizing: SizingResult, verdict: RiskVerdict
) -> None:
    """Record risk gate verdict audit entry via RiskRepositoryPort."""
    repo = gate.data_provider()
    if repo is None or not hasattr(repo, "record_risk_verdict_log"):
        return
    payload = {
        "action": "risk_check",
        "symbol": symbol,
        "params_json": json.dumps(
            {
                "direction": direction,
                "proposed_lots": sizing.recommended_lots,
                "risk_amount_usd": sizing.risk_amount_usd,
                "risk_percent": sizing.risk_percent,
                "sl_pips": getattr(sizing, "sl_distance_pips", getattr(sizing, "sl_pips", 0.0)),
                "rr_ratio": sizing.rr_ratio,
            }
        ),
        "requested_by": "strategy_pipeline",
        "approved_by": "risk_gate" if verdict.approved else None,
        "result": json.dumps(
            {
                "approved": verdict.approved,
                "checks_passed": verdict.checks_passed,
                "checks_failed": verdict.checks_failed,
                "rejection_reasons": verdict.rejection_reasons,
            }
        ),
    }
    await repo.record_risk_verdict_log(payload, session=session)


async def dispatch_post_eval_effects(
    gate: Any,
    session: Any,
    symbol: str,
    direction: str,
    sizing: SizingResult,
    verdict: RiskVerdict,
) -> None:
    """Persist deferred auto-unpause, verdict log, crypto audit ledger, domain events, and metrics."""
    pending_unpause = getattr(gate, "_pending_auto_unpause", None)
    if isinstance(pending_unpause, dict):
        gate._pending_auto_unpause = None
        try:
            repo = gate.data_provider()
            if repo is not None and hasattr(repo, "record_auto_unpause"):
                await repo.record_auto_unpause(
                    risk_state_id=pending_unpause.get("risk_state_id"),
                    clear_manual_pause_cfg=bool(pending_unpause.get("clear_manual_pause_cfg", False)),
                    clear_trading_paused_cfg=bool(pending_unpause.get("clear_trading_paused_cfg", False)),
                    session=session,
                )
        except Exception as exc:
            logger.warning(f"Failed to persist post-eval auto-unpause: {exc}")

    await gate._log_verdict(session, symbol, direction, sizing, verdict)

    try:
        from monika.domain.ports import get_default_audit_ledger

        ledger = (
            getattr(gate._collaborators, "audit_ledger", None)
            if getattr(gate, "_collaborators", None) is not None
            else None
        ) or get_default_audit_ledger()
        if ledger is not None:
            audit_payload = {
                "symbol": symbol,
                "direction": direction,
                "approved": verdict.approved,
                "proposed_lots": sizing.recommended_lots if sizing else 0.0,
                "checks_passed": list(verdict.checks_passed),
                "checks_failed": list(verdict.checks_failed),
            }
            if hasattr(ledger, "append_async"):
                await ledger.append_async("risk.verdict", audit_payload)
            elif hasattr(ledger, "append_record"):
                await asyncio.to_thread(ledger.append_record, "risk.verdict", audit_payload)
    except Exception as ledger_err:
        logger.warning("CryptoAuditLedger verdict append failed: %s", ledger_err)

    try:
        from monika.domain.ports import get_default_event_publisher

        event_store_cls = get_default_event_publisher()
        if event_store_cls and hasattr(event_store_cls, "emit"):
            await event_store_cls.emit(
                session=session,
                event_type="risk.verdict",
                payload={
                    "symbol": symbol,
                    "direction": direction,
                    "approved": verdict.approved,
                    "proposed_lots": sizing.recommended_lots,
                    "checks_passed": verdict.checks_passed,
                    "checks_failed": verdict.checks_failed,
                    "rejection_reasons": verdict.rejection_reasons,
                },
                correlation_id=f"risk_{symbol}_{clock.now().strftime('%Y%m%d%H%M%S')}",
                actor="risk_gate",
            )
    except Exception as e:
        logger.debug(f"Event store emit risk.verdict failed: {e}")

    try:
        from monika.core.telemetry.metrics_exporter import metrics

        counter_name = "risk_checks_approved_total" if verdict.approved else "risk_checks_rejected_total"
        metrics.inc_counter(counter_name, 1.0, labels={"symbol": symbol})
    except Exception as exc:
        logger.debug("Risk verdict metrics increment skipped: %s", exc)


async def update_risk_state_pnl(
    gate: Any,
    session: Any,
    pnl_delta: float,
    equity: float | None = None,
) -> None:
    """Update daily RiskState after position close via RiskRepositoryPort."""
    repo = gate.data_provider()
    if repo is None:
        raise RuntimeError("RiskDataProvider unavailable for update_risk_state")
    today_start = get_trading_day_start(gate.settings)
    res = await repo.apply_risk_state_pnl_delta(
        pnl_delta=pnl_delta,
        equity=equity,
        max_daily_drawdown_pct=gate.max_daily_drawdown_pct,
        today_start=today_start,
        session=session,
    )
    if res.get("newly_paused"):
        reason = res.get("reason") or "Daily drawdown limit breached"
        logger.warning(f"TRADING AUTO-PAUSED: {reason}")
        try:
            from monika.domain.ports import get_default_notifier

            notifier = get_default_notifier()
            if notifier and hasattr(notifier, "send_critical"):
                await notifier.send_critical(f"[STOP] <b>TRADING AUTO-PAUSED</b>\n{reason}")
        except Exception as e:
            logger.error(f"Failed to notify auto-pause: {e}")

    if session is not None and hasattr(session, "commit"):
        await session.commit()
    raw_dd_pct = res.get("drawdown_pct")
    dd_pct_str = f"{float(raw_dd_pct):.2f}%" if raw_dd_pct is not None else "UNKNOWN (fail-closed)"
    logger.info(
        f"RiskState updated: daily_pnl=${float(res.get('daily_pnl', 0.0)):.2f}, "
        f"drawdown=${float(res.get('current_drawdown', 0.0)):.2f} ({dd_pct_str}), "
        f"paused={bool(res.get('newly_paused', False))}"
    )


async def pause_trading_state(gate: Any, session: Any, reason: str, duration_hours: float | None = None) -> None:
    """Manually pause trading with optional timed auto-unpause via RiskRepositoryPort."""
    repo = gate.data_provider()
    if repo is None:
        raise RuntimeError("RiskDataProvider unavailable for pause_trading")
    today_start = get_trading_day_start(gate.settings)
    await repo.set_trading_paused(
        paused=True,
        reason=reason,
        duration_hours=duration_hours,
        today_start=today_start,
        session=session,
    )
    if session is not None and hasattr(session, "commit"):
        await session.commit()
    logger.warning(f"Trading manually PAUSED: {reason}")


async def clear_edge_pause(gate: Any, session: Any) -> None:
    """Clear EdgeTracker auto-pause flag via RiskRepositoryPort."""
    repo = gate.data_provider()
    if repo is None:
        raise RuntimeError("RiskDataProvider unavailable for clear_edge_status_pause")
    await repo.set_trading_paused(
        paused=False,
        clear_keys=("trading_paused",),
        session=session,
    )


async def resume_trading_state(
    gate: Any,
    session: Any,
    *,
    allow_clear_emergency: bool = False,
    clear_disk_flag: bool = False,
) -> None:
    """Manually resume trading via RiskRepositoryPort with emergency kill-switch guard."""
    from monika.core.paths import get_data_dir

    repo = gate.data_provider()
    if repo is None:
        raise RuntimeError("RiskDataProvider unavailable for resume_trading")
    today_start = get_trading_day_start(gate.settings)

    if not allow_clear_emergency:
        disk_flag_active = (get_data_dir() / "kill_switch.flag").exists()
        cb_active = False
        if callable(gate._kill_switch_callback):
            try:
                cb_active = bool(gate._kill_switch_callback())
            except Exception:
                cb_active = True
        ks_cfg = await repo.get_system_config_value("kill_switch", default=None, session=session)
        db_ks_active = str(ks_cfg or "").strip().lower() in ("true", "1", "yes", "on")
        snap = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=session)
        state_row = snap.get("state") if isinstance(snap, dict) else None
        pause_reason = str(state_row.get("reason") or "") if isinstance(state_row, dict) else ""
        emergency_reason = pause_reason.startswith(("KILL SWITCH:", "Auto-paused:"))
        if disk_flag_active or cb_active or db_ks_active or emergency_reason:
            raise PermissionError(
                "Emergency halt (kill switch / ESTOP / auto-pause) cannot be cleared without allow_clear_emergency=True."
            )
        clear_keys: tuple[str, ...] = (
            "manual_trading_paused",
            "trading_paused",
            "system_paused",
            "circuit_breaker_paused",
        )
    else:
        clear_keys = (
            "manual_trading_paused",
            "kill_switch",
            "trading_paused",
            "system_paused",
            "circuit_breaker_paused",
        )
        if clear_disk_flag and callable(gate._clear_kill_switch_callback):
            gate._clear_kill_switch_callback()

    await repo.set_trading_paused(
        paused=False,
        today_start=today_start,
        clear_keys=clear_keys,
        session=session,
    )

    try:
        from monika.domain.ports import get_default_suspended_symbols_provider

        provider_factory = get_default_suspended_symbols_provider()
        if provider_factory is not None:
            tracker = provider_factory(gate.settings)
            await tracker.unsuspend_all(session)
    except Exception as e:
        logger.debug(f"Failed to clear suspended symbols on resume: {e}")

    if session is not None and hasattr(session, "commit"):
        await session.commit()
    logger.info(
        "Trading manually RESUMED (allow_clear_emergency=%s, clear_disk_flag=%s)",
        allow_clear_emergency,
        clear_disk_flag,
    )


async def build_current_scorecard(
    gate: Any,
    session: Any,
    symbol: str = "EURUSD",
    equity: float | None = None,
) -> dict[str, Any]:
    """Generate deterministic Risk Gate scorecard evaluation for live inspection."""
    from monika.domain.risk.instruments.instruments import get_instrument_spec

    is_paper = gate._resolve_is_paper(None)
    eq: float = 0.0
    if equity is not None:
        eq_cand = float(equity)
        if math.isfinite(eq_cand) and eq_cand > 0:
            eq = eq_cand
    elif is_paper:
        eq = gate._resolve_paper_initial_balance()
    elif gate._mt5 is not None and hasattr(gate._mt5, "get_account_info"):
        try:
            async with asyncio.timeout(2.0):
                acc = await gate._mt5.get_account_info()
            if isinstance(acc, dict):
                raw_eq = acc.get("normalized_equity") if acc.get("is_cent_account") else acc.get("equity")
                if raw_eq is not None and math.isfinite(float(raw_eq)) and float(raw_eq) > 0:
                    eq = float(raw_eq)
        except Exception:
            eq = 0.0

    spec = get_instrument_spec(symbol)
    sym_up = symbol.strip().upper()
    if "JPY" in sym_up:
        entry_px = 150.0
    elif any(tag in sym_up for tag in ("XAU", "GOLD", "BTC", "ETH", "US30", "SPX", "NAS")):
        entry_px = 2000.0
    else:
        entry_px = 1.1000
    pip_size = float(spec.pip_size) if spec and spec.pip_size > 0 else (0.01 if "JPY" in sym_up else 0.0001)
    pip_value = float(spec.pip_value_per_lot) if spec and spec.pip_value_per_lot > 0 else 10.0
    lots = float(spec.min_lot) if spec and spec.min_lot > 0 else 0.01
    sl_pips = 20.0
    sl_dist = sl_pips * pip_size
    risk_usd = round(lots * sl_pips * pip_value, 4)
    risk_pct = round((risk_usd / eq) * 100.0, 4) if eq > 0 else gate.max_risk_pct
    dummy_sizing = SizingResult(
        symbol=symbol,
        direction="BUY",
        entry_price=entry_px,
        stop_loss=round(entry_px - sl_dist, 6),
        take_profit=round(entry_px + (2.0 * sl_dist), 6),
        account_equity=eq,
        risk_percent=risk_pct,
        risk_amount_usd=risk_usd,
        sl_distance_price=sl_dist,
        sl_distance_pips=sl_pips,
        pip_value_per_lot=pip_value,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=2.0,
        is_valid=eq > 0,
    )

    checks_data: dict[str, Any] = {}
    passed: list[str] = []
    failed: list[str] = []

    checks = [
        ("daily_trade_count", gate._check_daily_trade_count(session)),
        ("trading_not_paused", gate._check_not_paused(session)),
        ("edge_status_not_paused", gate._check_edge_status_not_paused(session)),
        ("vix_threshold", gate._check_vix_threshold(session)),
        ("flash_crash_cooldown", gate._check_flash_crash_cooldown(symbol, is_backtest=False)),
        ("sizing_valid", gate._check_sizing_valid(dummy_sizing)),
        ("lot_size", gate._check_lot_size(dummy_sizing)),
        ("daily_drawdown", gate._check_daily_drawdown(session, eq)),
        ("weekly_drawdown", gate._check_weekly_drawdown(session, eq)),
        ("max_concurrent_positions", gate._check_max_positions(session)),
        ("no_duplicate_symbol", gate._check_no_duplicate(session, symbol)),
        ("portfolio_heat", gate._check_total_portfolio_heat(session, dummy_sizing, eq)),
        ("weekend_proximity", gate.assess_weekend_gap_risk(session, symbol)),
        ("rollover_window", gate._check_rollover_window(symbol)),
        ("post_sl_cooldown", gate._check_post_loss_cooldown(session, symbol)),
        ("news_window", gate._check_news_window(session, symbol)),
        ("correlation_exposure", gate._check_correlation(session, symbol, "buy")),
        ("consecutive_losses", gate._check_consecutive_losses(session, symbol)),
        ("data_freshness", gate._check_data_freshness(session, symbol)),
        ("timesfm_expectancy", gate._check_timesfm_expectancy(session, symbol, "buy", dummy_sizing)),
        ("schmitt_regime", gate._check_schmitt_regime(session, symbol)),
        ("macro_regime", gate._check_macro_regime(session, symbol, "buy")),
        ("vpin_toxicity", gate._check_vpin_toxicity(session, symbol)),
        ("adv_liquidity_floor", gate._check_adv_liquidity(session, symbol, dummy_sizing)),
        ("copula_tail_risk", gate._check_copula_tail_risk(session, symbol)),
        ("bounded_mandate", gate._check_bounded_mandate(session, symbol, dummy_sizing)),
    ]

    for name, coro in checks:
        try:
            ok, reason = await coro
            checks_data[name] = {"passed": bool(ok), "reason": str(reason)}
            if ok:
                passed.append(name)
            else:
                failed.append(name)
        except Exception as e:
            checks_data[name] = {"passed": False, "reason": f"Check error: {e}"}
            failed.append(name)

    checks_data["evidence_gate"] = {"passed": True, "reason": "skipped_requires_proposal"}

    return {
        "symbol": symbol,
        "account_equity": eq,
        "total_checks": len(checks),
        "passed_count": len(passed),
        "failed_count": len(failed),
        "pass_rate_pct": round((len(passed) / len(checks)) * 100, 1) if checks else 0.0,
        "checks_passed": passed,
        "checks_failed": failed,
        "checks": checks_data,
        "timestamp": datetime.now(UTC).isoformat(),
    }


async def fetch_current_risk_state(session: Any | None = None, settings: dict | None = None) -> dict:
    """Return portfolio risk & drawdown status snapshot via RiskRepositoryPort."""
    from monika.core.config.settings import (
        get_paper_trading_config,
        is_explicit_paper_mode,
        is_live_broker_account_payload,
    )
    from monika.domain.ports import get_default_broker_client, get_default_risk_data_provider

    repo = get_default_risk_data_provider(settings=settings, session=session)
    if repo is None:
        return {"status": "unavailable", "message": "RiskDataProvider unavailable"}

    today_start = get_daily_risk_cutoff(clock.now(), (settings or {}).get("trading", {}).get("risk", {}))
    try:
        snap = await repo.get_risk_gate_read_snapshot(today_start=today_start, session=session)
    except Exception:
        if session is None:
            return {"status": "unavailable", "message": "No active DB session"}
        raise
    risk_row = snap.get("state")
    pos_count = int(snap.get("open_positions_count") or 0)
    max_dd = float((settings or {}).get("trading", {}).get("risk", {}).get("max_daily_drawdown_percent", 4.0))
    pt_cfg = get_paper_trading_config(settings)
    is_paper = bool(pt_cfg.get("enabled", True))

    live_equity: float | None = None
    try:
        client: Any = get_default_broker_client(settings)
        if client and hasattr(client, "get_account_info"):
            try:
                async with asyncio.timeout(2.0):
                    acc = await client.get_account_info()
                if isinstance(acc, dict):
                    # In explicit paper trading mode (or when account carries live broker metadata),
                    # never leak a live MT5 terminal's equity into paper-mode risk state.
                    if (
                        is_paper
                        and (is_explicit_paper_mode(settings) or is_live_broker_account_payload(acc))
                        and not bool(acc.get("is_paper", False))
                    ):
                        acc = None
                if isinstance(acc, dict):
                    raw_eq = acc.get("normalized_equity") if acc.get("is_cent_account") else acc.get("equity")
                    if raw_eq is not None:
                        val = float(raw_eq)
                        if math.isfinite(val) and val > 0:
                            live_equity = val
            except Exception as exc:
                logger.debug("Live broker account payload probe failed during hydration: %s", exc)
    except Exception as exc:
        logger.debug("Broker account equity hydration fallback triggered: %s", exc)

    from monika.core.config.trading_mode import resolve_trading_mode

    mode_spec = resolve_trading_mode(settings)
    equity_available = live_equity is not None
    if not equity_available and is_paper and not mode_spec.initial_balance_invalid:
        live_equity = float(mode_spec.initial_balance)
        equity_available = True

    if isinstance(risk_row, dict):
        row_date = risk_row.get("date")
        date_iso = row_date.isoformat() if isinstance(row_date, datetime) else row_date
        dd_usd = float(risk_row.get("current_drawdown") or 0.0)
        dd_pct: float | None = (
            round((abs(dd_usd) / live_equity) * 100.0, 2)
            if (equity_available and live_equity and live_equity > 0)
            else None
        )
        return {
            "date": date_iso,
            "starting_equity": live_equity,
            "current_equity": live_equity,
            "equity_available": equity_available,
            "current_drawdown_usd": round(dd_usd, 2),
            "current_drawdown_pct": dd_pct,
            "max_drawdown_limit_pct": max_dd,
            "is_trading_paused": bool(risk_row.get("trading_paused", False)),
            "pause_reason": risk_row.get("reason"),
            "open_positions_count": pos_count,
            "status": "paused" if risk_row.get("trading_paused") else "normal",
        }
    return {
        "status": "normal",
        "starting_equity": live_equity,
        "current_equity": live_equity,
        "equity_available": equity_available,
        "current_drawdown_usd": 0.0,
        "current_drawdown_pct": 0.0 if equity_available else None,
        "max_drawdown_limit_pct": max_dd,
        "is_trading_paused": False,
        "open_positions_count": pos_count,
    }


__all__ = [
    "RiskVerdict",
    "apply_parameter_update",
    "build_current_scorecard",
    "clear_edge_pause",
    "clear_expired_override",
    "dispatch_post_eval_effects",
    "fetch_current_risk_state",
    "pause_trading_state",
    "record_verdict_log",
    "resume_trading_state",
    "sync_override_from_db",
    "update_risk_state_pnl",
]
