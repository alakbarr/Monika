"""Read-only CPPI sizing hook invoked once inside PositionSizer.calculate_with_session()."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import logging
import math
from typing import Any

import monika.core.primitives.clock as clock
from monika.domain.risk.cppi_governor import (
    cppi_nav_state_key,
    evaluate_linear_cppi_multiplier,
    parse_cppi_nav_state,
)

logger = logging.getLogger("monika.domain.risk.position_sizing")


def _extract_cppi_config(risk_cfg: dict[str, Any]) -> dict[str, Any] | None:
    raw = risk_cfg.get("cppi_governor")
    if isinstance(raw, dict):
        return raw
    dump_fn = getattr(raw, "model_dump", None)
    if callable(dump_fn):
        dumped = dump_fn()
        return dumped if isinstance(dumped, dict) else None
    return None


def _resolve_hard_single_trade_cap(settings_dict: dict[str, Any], risk_cfg: dict[str, Any]) -> float:
    from monika.core.config.risk_defaults import get_timesfm_config

    tfm_cfg = get_timesfm_config(settings_dict)
    raw_sz = tfm_cfg.get("sizing")
    sizing_cfg: dict[str, Any] = raw_sz if isinstance(raw_sz, dict) else {}
    raw_cap = sizing_cfg.get("hard_single_trade_cap_pct") or risk_cfg.get("hard_single_trade_cap_pct") or 3.50
    try:
        val = float(raw_cap)
        return val if (math.isfinite(val) and val > 0.0) else 3.50
    except TypeError, ValueError:
        return 3.50


async def apply_readonly_cppi_sizing(
    *,
    session: Any,
    symbol: str,
    account_equity: float,
    risk_pct: float,
    risk_ceiling: float | None,
    risk_cfg: dict[str, Any],
    settings_dict: dict[str, Any],
    is_paper: bool,
    is_backtest_run: bool,
    as_of: datetime | None = None,
    cppi_multiplier_override: float | None = None,
    source_strategy_id: str | None = None,
    crisis_hedge: bool = False,
) -> tuple[float, float | None, dict[str, Any] | None]:
    """Apply read-only linear Decimal CPPI multiplier outside `min_risk_multiplier_floor`.

    Zero DB writes happen inside this hook: persisted `cppi_nav_state_{paper|live}_v1` is read
    only via `repo.get_system_config_value(...)`.
    """
    # Preserve upstream fail-closed vetoes (e.g., TimesFM 0.0 veto)
    if not math.isfinite(risk_pct) or risk_pct <= 0.0:
        return risk_pct, risk_ceiling, None

    cppi_cfg = _extract_cppi_config(risk_cfg)
    hard_cap_pct = _resolve_hard_single_trade_cap(settings_dict, risk_cfg)

    if is_backtest_run:
        if cppi_multiplier_override is None:
            if risk_ceiling is not None and risk_pct > risk_ceiling:
                risk_pct = risk_ceiling
            return risk_pct, risk_ceiling, None
        if not math.isfinite(cppi_multiplier_override) or cppi_multiplier_override <= 0.0:
            return 0.0, risk_ceiling, {"multiplier": 0.0, "reason": "invalid_backtest_override_fail_closed"}
        eff_mult = float(cppi_multiplier_override)
        risk_pct *= eff_mult
        if risk_ceiling is not None and eff_mult > 1.0:
            risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_mult)
        if risk_ceiling is not None and risk_pct > risk_ceiling:
            risk_pct = risk_ceiling
        return risk_pct, risk_ceiling, {"multiplier": eff_mult, "reason": "backtest_override"}

    if cppi_cfg is None or not bool(cppi_cfg.get("enabled", False)):
        if risk_ceiling is not None and risk_pct > risk_ceiling:
            risk_pct = risk_ceiling
        return risk_pct, risk_ceiling, None

    now_utc = as_of or clock.now()
    nav_units: Any = Decimal("1")
    hwm_nav: Any = account_equity
    state_source = "equity_bootstrap"

    if session is None:
        hwm_nav = None
        state_source = "no_session_fail_closed"
    else:
        try:
            from monika.domain.ports import get_default_risk_data_provider

            repo = get_default_risk_data_provider(session=session)
            if repo is not None:
                raw_state = await repo.get_system_config_value(
                    cppi_nav_state_key(is_paper), default=None, session=session
                )
                parsed = parse_cppi_nav_state(raw_state)
                if parsed is not None:
                    nav_units = parsed["units"]
                    hwm_nav = parsed["hwm_nav"]
                    state_source = "persisted_nav_state"
                elif not is_paper:
                    hwm_nav = None
                    state_source = "live_missing_nav_fail_closed"
            elif not is_paper:
                hwm_nav = None
                state_source = "live_missing_repo_fail_closed"
        except Exception as exc:
            logger.warning("[%s] CPPI state read failed (fail-closed defensive fallback): %s", symbol, exc)
            hwm_nav = None

    from monika.domain.market.instrument_identity import resolve_instrument_identity

    exempt_fri = resolve_instrument_identity(symbol).is_24_7
    if bool(risk_cfg.get("three_track_isolation_enabled", False)):
        from monika.domain.risk.three_track_isolation import classify_three_track, evaluate_track_local_cppi

        track_id = classify_three_track(source_strategy_id)
        decision = evaluate_track_local_cppi(
            track=track_id,
            track_equity=account_equity,
            track_hwm_equity=hwm_nav,
            utc_now=now_utc,
            crisis_hedge=crisis_hedge,
            exempt_friday_cap=exempt_fri,
        )
    else:
        decision = evaluate_linear_cppi_multiplier(
            current_equity=account_equity,
            hwm_equity=hwm_nav,
            utc_now=now_utc,
            dd_floor_pct=cppi_cfg.get("dd_floor_pct", 14.0),
            min_multiplier=cppi_cfg.get("min_multiplier", 0.30),
            max_boost_multiplier=cppi_cfg.get("max_boost_multiplier", 1.40),
            friday_cap_all_day=bool(cppi_cfg.get("friday_cap_all_day", True)),
            friday_max_multiplier=cppi_cfg.get("friday_max_multiplier", 1.00),
            stale_mtm_fallback_multiplier=cppi_cfg.get("stale_mtm_fallback_multiplier", 0.50),
            nav_units=nav_units,
            exempt_friday_cap=exempt_fri,
        )
    eff_mult = float(decision.multiplier)
    risk_pct *= eff_mult
    if risk_ceiling is not None and eff_mult > 1.0:
        risk_ceiling = min(hard_cap_pct, risk_ceiling * eff_mult)
    if risk_ceiling is not None and risk_pct > risk_ceiling:
        risk_pct = risk_ceiling
    if risk_pct > hard_cap_pct:
        risk_pct = hard_cap_pct

    meta = {**decision.to_metadata(), "state_source": state_source, "is_paper": bool(is_paper)}
    logger.info(
        "[%s] CPPI sizing governor applied: %.4fx (dd=%.2f%%, friday_capped=%s, reason=%s, source=%s)",
        symbol,
        eff_mult,
        meta["drawdown_pct"],
        decision.friday_capped,
        decision.reason,
        state_source,
    )
    return risk_pct, risk_ceiling, meta


async def resolve_session_risk_and_cppi(
    *,
    sizer: Any,
    session: Any,
    symbol: str,
    direction: str,
    entry_price: float,
    account_equity: float,
    risk_pct: float,
    base_risk_pct: float,
    risk_ceiling: float | None,
    risk_cfg: dict[str, Any],
    settings_dict: dict[str, Any],
    vix_level: float | None,
    as_of: datetime | None,
    is_paper: bool,
    is_backtest_run: bool,
    enforce_ceiling: bool,
    deterministic_quant: bool,
    source_strategy_id: str | None = None,
    timesfm_meta: dict[str, Any] | None = None,
    cppi_multiplier_override: float | None = None,
    vix3m_level: float | None = None,
    vix3m_trading_days_age: int | None = None,
) -> tuple[float, float | None, bool, float, dict[str, Any] | None]:
    """Run session/TimesFM/SelectiveVixShield multipliers followed once by read-only CPPI outside global floor."""
    from monika.domain.risk._sizing_core import (
        apply_dynamic_session_risk_multipliers_with_ceiling,
        apply_timesfm_sizing_multiplier,
    )
    from monika.domain.risk.selective_vix_shield import (
        evaluate_selective_vix_shield,
        extract_selective_vix_shield_config,
        is_strategy_vix_shielded,
    )

    shield_cfg = extract_selective_vix_shield_config(risk_cfg)
    shield_applies = bool(shield_cfg and shield_cfg.get("enabled", False)) and is_strategy_vix_shielded(
        source_strategy_id, shield_cfg
    )

    streak_applied = False
    streak_scale_mult = 1.0
    if not deterministic_quant:
        (
            risk_pct,
            risk_ceiling,
            streak_applied,
            streak_scale_mult,
        ) = await apply_dynamic_session_risk_multipliers_with_ceiling(
            sizer,
            session,
            symbol,
            direction,
            entry_price,
            risk_pct,
            base_risk_pct,
            risk_ceiling,
            risk_cfg,
            settings_dict,
            vix_level,
            as_of,
            is_paper,
            enforce_ceiling,
            source_strategy_id=source_strategy_id,
            timesfm_meta=timesfm_meta,
            skip_vix_scaling=shield_applies,
            is_backtest_run=is_backtest_run,
        )
    else:
        risk_pct, risk_ceiling = await apply_timesfm_sizing_multiplier(
            session,
            symbol,
            direction,
            entry_price,
            risk_pct,
            risk_ceiling,
            risk_cfg,
            settings_dict,
            as_of,
            enforce_ceiling,
            source_strategy_id=source_strategy_id,
            timesfm_meta=timesfm_meta,
            deterministic_quant=True,
            is_backtest_run=is_backtest_run,
        )

    if shield_applies:
        eff_vix = vix_level
        eff_vix3m = vix3m_level
        eff_age = vix3m_trading_days_age
        if eff_vix3m is None and session is not None:
            try:
                from monika.domain.ports import get_default_risk_data_provider

                repo = get_default_risk_data_provider(session=session)
                if repo is not None:
                    db_vix, db_vix3m, db_age = await repo.get_recent_vix_term_structure(session=session, as_of=as_of)
                    if eff_vix is None and db_vix is not None:
                        eff_vix = db_vix
                    eff_vix3m = db_vix3m
                    if eff_age is None:
                        eff_age = db_age
            except Exception as exc:
                logger.warning("[%s] VIX3M term-structure read failed (fail-closed): %s", symbol, exc)
                eff_vix3m = None
                eff_age = None
        shield_mult, _shield_reason = evaluate_selective_vix_shield(
            strategy_id=source_strategy_id,
            vix=eff_vix,
            vix3m=eff_vix3m,
            trading_days_age=eff_age,
            cfg=shield_cfg,
        )
        risk_pct *= shield_mult
        if shield_mult < 1.0 and risk_ceiling is not None:
            risk_ceiling *= shield_mult

    risk_pct, risk_ceiling, cppi_meta = await apply_readonly_cppi_sizing(
        session=session,
        symbol=symbol,
        account_equity=account_equity,
        risk_pct=risk_pct,
        risk_ceiling=risk_ceiling,
        risk_cfg=risk_cfg,
        settings_dict=settings_dict,
        is_paper=is_paper,
        is_backtest_run=is_backtest_run,
        as_of=as_of,
        cppi_multiplier_override=cppi_multiplier_override,
        source_strategy_id=source_strategy_id,
    )
    return risk_pct, risk_ceiling, streak_applied, streak_scale_mult, cppi_meta


def build_sizing_result(
    *,
    result_cls: Any,
    p1: tuple[Any, ...],
    p2: tuple[Any, ...],
    is_valid: bool,
    rejections: list[str],
    spec: Any,
    streak_applied: bool,
    streak_scale_mult: float,
    cppi_meta: Any,
    emit_log: bool,
    is_backtest_run: bool,
) -> Any:
    meta: dict[str, Any] = (
        {"streak_scaled": streak_applied, "streak_scale_mult": streak_scale_mult} if streak_applied else {}
    )
    if isinstance(cppi_meta, dict):
        meta["cppi"] = cppi_meta
    src_tag = getattr(spec, "_source", "default")
    final_p2 = p2 if is_valid else (*p2[:4], 0.0, p2[5])
    result = result_cls(*p1, *final_p2, is_valid, rejections, instrument_spec_source=src_tag, metadata=meta)
    if emit_log:
        log_level = logging.DEBUG if is_backtest_run else (logging.INFO if is_valid else logging.WARNING)
        logger.log(log_level, f"PositionSizing: {result.summary()}")
    return result


__all__ = ["apply_readonly_cppi_sizing", "build_sizing_result", "resolve_session_risk_and_cppi"]
