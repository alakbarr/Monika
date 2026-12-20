"""Pause, drawdown snapshot, verdict log, and risk override query helpers for _RiskStateComponent."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.market.session_info import get_trading_day_start
from monika.infrastructure.database.models import (
    AssetAnalysis,
    OrderLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SystemConfig,
    TradeOutcome,
)


async def get_latest_risk_state(
    repo: Any,
    session: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve latest recorded RiskState row as a dictionary."""
    return await repo._run_read(session, repo._query_risk_state)


async def _query_risk_state(repo: Any, session: AsyncSession) -> Optional[Dict[str, Any]]:
    stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
    res = await session.execute(stmt)
    st = res.scalar_one_or_none()
    if not st:
        return None
    return {
        "id": getattr(st, "id", None),
        "date": getattr(st, "date", None),
        "daily_pnl": float(getattr(st, "daily_pnl", 0.0) or 0.0),
        "current_drawdown": float(getattr(st, "current_drawdown", 0.0) or 0.0),
        "starting_equity": getattr(st, "starting_equity", None),
        "trading_paused": getattr(st, "trading_paused", False),
        "daily_drawdown_pct": getattr(st, "daily_drawdown_pct", None),
        "reason": getattr(st, "reason", None),
        "unpause_at": getattr(st, "unpause_at", None),
    }


async def record_risk_state(
    repo: Any,
    payload: Dict[str, Any],
    session: Optional[Any] = None,
) -> None:
    """Persist or update current daily RiskState metrics."""
    await repo._run_write(session, lambda s: repo._insert_or_update_risk_state(s, payload))


async def _insert_or_update_risk_state(
    repo: Any,
    session: AsyncSession,
    payload: Dict[str, Any],
) -> None:
    now_date = payload.get("date") or clock.now()
    stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
    res = await session.execute(stmt)
    existing = res.scalar_one_or_none()
    if existing:
        for k, v in payload.items():
            if hasattr(existing, k) and k != "id":
                setattr(existing, k, v)
    else:
        state = RiskState(
            date=now_date,
            **{k: v for k, v in payload.items() if hasattr(RiskState, k) and k not in ("id", "date")},
        )
        session.add(state)
    await session.flush()


async def set_system_config_value(
    repo: Any,
    key: str,
    value: Any,
    session: Optional[Any] = None,
) -> None:
    """Update or insert a dynamic configuration value."""
    await repo._run_write(session, lambda s: repo._set_sys_config(s, key, value))


async def _set_sys_config(repo: Any, session: AsyncSession, key: str, value: Any) -> None:
    await SystemConfig.upsert(
        session,
        key=key,
        value=str(value) if value is not None else None,
    )
    await session.flush()


async def get_pause_and_kill_status(
    repo: Any,
    today_start: datetime,
    session: Optional[Any] = None,
) -> Dict[str, Any]:
    """Return SystemConfig pause/kill flags and latest RiskState row since today_start."""
    return await repo._run_read(session, lambda s: repo._query_pause_and_kill_status(s, today_start))


async def _query_pause_and_kill_status(repo: Any, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
    cfgs = (
        (
            await session.execute(
                select(SystemConfig).where(
                    SystemConfig.key.in_(
                        [
                            "manual_trading_paused",
                            "system_paused",
                            "circuit_breaker_paused",
                            "kill_switch",
                            "system_kill_switch",
                        ]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    pause_configs = [{"key": c.key, "value": c.value} for c in cfgs if c is not None]
    state = (
        await session.execute(
            select(RiskState).where(RiskState.date >= today_start).order_by(desc(RiskState.date)).limit(1)
        )
    ).scalar_one_or_none()
    state_dict = None
    if state is not None:
        state_dict = {
            "id": getattr(state, "id", None),
            "trading_paused": bool(getattr(state, "trading_paused", False)),
            "unpause_at": getattr(state, "unpause_at", None),
            "reason": getattr(state, "reason", None),
        }
    return {"pause_configs": pause_configs, "risk_state": state_dict}


async def record_auto_unpause(
    repo: Any,
    risk_state_id: Optional[int] = None,
    clear_manual_pause_cfg: bool = False,
    clear_trading_paused_cfg: bool = False,
    session: Optional[Any] = None,
) -> None:
    """Persist expiration cleanup for timed trading pauses outside RiskGate.evaluate()."""
    await repo._run_write(
        session,
        lambda s: repo._write_auto_unpause(
            s,
            risk_state_id=risk_state_id,
            clear_manual_pause_cfg=clear_manual_pause_cfg,
            clear_trading_paused_cfg=clear_trading_paused_cfg,
        ),
    )


async def _write_auto_unpause(
    repo: Any,
    session: AsyncSession,
    risk_state_id: Optional[int],
    clear_manual_pause_cfg: bool,
    clear_trading_paused_cfg: bool,
) -> None:
    if risk_state_id is not None:
        state = (await session.execute(select(RiskState).where(RiskState.id == risk_state_id))).scalar_one_or_none()
        if state is not None:
            state.trading_paused = False
            state.unpause_at = None
            state.reason = None
    keys_to_clear: List[str] = []
    if clear_manual_pause_cfg:
        keys_to_clear.append("manual_trading_paused")
    if clear_trading_paused_cfg:
        keys_to_clear.append("trading_paused")
    if keys_to_clear:
        cfgs = (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(keys_to_clear)))).scalars().all()
        for cfg in cfgs:
            cfg.value = "false"
    await session.flush()


async def set_trading_paused(
    repo: Any,
    paused: bool,
    reason: Optional[str] = None,
    duration_hours: Optional[float] = None,
    today_start: Optional[datetime] = None,
    clear_keys: tuple[str, ...] = (),
    session: Optional[Any] = None,
) -> None:
    """Persist manual pause or resume state across RiskState and SystemConfig."""
    await repo._run_write(
        session,
        lambda s: repo._write_trading_paused(
            s,
            paused=paused,
            reason=reason,
            duration_hours=duration_hours,
            today_start=today_start,
            clear_keys=clear_keys,
        ),
    )


async def _write_trading_paused(
    repo: Any,
    session: AsyncSession,
    paused: bool,
    reason: Optional[str],
    duration_hours: Optional[float],
    today_start: Optional[datetime],
    clear_keys: tuple[str, ...],
) -> None:
    eff_today = today_start or get_trading_day_start(repo.settings)
    state = (await session.execute(select(RiskState).where(RiskState.date >= eff_today).limit(1))).scalar_one_or_none()
    now = clock.now()
    if paused:
        unpause_at = (now + timedelta(hours=duration_hours)) if duration_hours and duration_hours > 0 else None
        if state is None:
            state = RiskState(date=now, daily_pnl=0, current_drawdown=0)
            session.add(state)
        state.trading_paused = True
        state.reason = reason
        state.unpause_at = unpause_at
        cfg_val = f"true:{reason or ''}"
        if unpause_at is not None:
            cfg_val += f"|unpause_at:{unpause_at.isoformat()}"
        await repo._set_sys_config(session, "manual_trading_paused", cfg_val)
    else:
        if state is not None:
            state.trading_paused = False
            state.reason = None
            state.unpause_at = None
        target_keys = clear_keys or (
            "manual_trading_paused",
            "trading_paused",
            "system_paused",
            "circuit_breaker_paused",
        )
        cfgs = (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(target_keys)))).scalars().all()
        for cfg in cfgs:
            if cfg and cfg.value:
                cfg.value = "{}" if cfg.key == "circuit_breaker_paused" else "false"
    await session.flush()


async def get_paper_drawdown_snapshot(
    repo: Any,
    week_start: datetime,
    today_start: datetime,
    now: datetime,
    session: Optional[Any] = None,
) -> Dict[str, Any]:
    """Return closed weekly/daily paper trade records and open paper positions with latest prices/anchors."""
    return await repo._run_read(
        session,
        lambda s: repo._query_paper_drawdown_snapshot(s, week_start, today_start, now),
    )


async def _query_paper_drawdown_snapshot(
    repo: Any,
    session: AsyncSession,
    week_start: datetime,
    today_start: datetime,
    now: datetime,
) -> Dict[str, Any]:
    weekly_closed_rows = (
        (
            await session.execute(
                select(PaperTradeRecord).where(
                    PaperTradeRecord.closed_at >= week_start,
                    PaperTradeRecord.closed_at <= now,
                    PaperTradeRecord.status == "closed",
                )
            )
        )
        .scalars()
        .all()
    )
    today_closed_rows = (
        (
            await session.execute(
                select(PaperTradeRecord).where(
                    PaperTradeRecord.status == "closed",
                    PaperTradeRecord.closed_at >= today_start,
                    PaperTradeRecord.closed_at <= now,
                )
            )
        )
        .scalars()
        .all()
    )
    open_papers = (
        (
            await session.execute(
                select(PaperTradeRecord)
                .where(PaperTradeRecord.status == "open")
                .where(PaperTradeRecord.is_pending_fill.is_(False))
                .where(PaperTradeRecord.opened_at <= now)
            )
        )
        .scalars()
        .all()
    )

    def _serialize_closed(t: PaperTradeRecord) -> Dict[str, Any]:
        return {
            "id": t.id,
            "symbol": t.symbol,
            "pnl_pct": t.pnl_pct,
            "accounting_status": t.accounting_status,
        }

    open_symbols = {p.symbol for p in open_papers if getattr(p, "symbol", None)}
    latest_prices_by_sym: Dict[str, float] = {}
    if open_symbols:
        latest_ts_subq = (
            select(
                PriceOHLCV.symbol.label("sym"),
                PriceOHLCV.timeframe.label("tf"),
                func.max(PriceOHLCV.timestamp).label("max_ts"),
            )
            .where(
                PriceOHLCV.symbol.in_(open_symbols),
                PriceOHLCV.timeframe.in_(("M15", "H1", "H4", "D1")),
                PriceOHLCV.timestamp <= now,
            )
            .group_by(PriceOHLCV.symbol, PriceOHLCV.timeframe)
            .subquery()
        )
        price_rows = (
            await session.execute(
                select(PriceOHLCV.symbol, PriceOHLCV.timeframe, PriceOHLCV.close).join(
                    latest_ts_subq,
                    (PriceOHLCV.symbol == latest_ts_subq.c.sym)
                    & (PriceOHLCV.timeframe == latest_ts_subq.c.tf)
                    & (PriceOHLCV.timestamp == latest_ts_subq.c.max_ts),
                )
            )
        ).all()
        sym_tf_map: Dict[Tuple[str, str], float] = {}
        for sym, tf, close_val in price_rows:
            sym_tf_map[(str(sym), str(tf))] = float(close_val)
        for sym in open_symbols:
            for tf_cand in ("M15", "H1", "H4", "D1"):
                if (sym, tf_cand) in sym_tf_map:
                    latest_prices_by_sym[sym] = sym_tf_map[(sym, tf_cand)]
                    break

    missing_aids = {
        int(p.analysis_id) for p in open_papers if p.initial_stop_loss is None and p.analysis_id is not None
    }
    analysis_sl_by_id: Dict[int, float] = {}
    if missing_aids:
        sl_rows = (
            await session.execute(
                select(AssetAnalysis.id, AssetAnalysis.stop_loss).where(AssetAnalysis.id.in_(missing_aids))
            )
        ).all()
        for aid, sl_val in sl_rows:
            if sl_val is not None:
                analysis_sl_by_id[int(aid)] = float(sl_val)

    open_serialized: List[Dict[str, Any]] = []
    for paper in open_papers:
        last_price = latest_prices_by_sym.get(paper.symbol)
        anchor = paper.initial_stop_loss
        if anchor is None and paper.analysis_id is not None:
            anchor = analysis_sl_by_id.get(int(paper.analysis_id))

        open_serialized.append(
            {
                "id": paper.id,
                "symbol": paper.symbol,
                "direction": paper.direction,
                "entry_price": paper.entry_price,
                "initial_stop_loss": anchor,
                "initial_risk_pct": paper.initial_risk_pct,
                "risk_pct": paper.risk_pct,
                "last_db_price": last_price,
            }
        )

    return {
        "weekly_closed": [_serialize_closed(t) for t in weekly_closed_rows],
        "today_closed": [_serialize_closed(t) for t in today_closed_rows],
        "open_papers": open_serialized,
    }


async def get_live_drawdown_snapshot(
    repo: Any,
    week_start: datetime,
    today_start: datetime,
    now: datetime,
    session: Optional[Any] = None,
) -> Dict[str, Any]:
    """Return closed weekly live TradeOutcomes and current trading-day RiskState."""
    return await repo._run_read(
        session,
        lambda s: repo._query_live_drawdown_snapshot(s, week_start, today_start, now),
    )


async def _query_live_drawdown_snapshot(
    repo: Any,
    session: AsyncSession,
    week_start: datetime,
    today_start: datetime,
    now: datetime,
) -> Dict[str, Any]:
    outcomes = (
        (
            await session.execute(
                select(TradeOutcome).where(TradeOutcome.closed_at >= week_start, TradeOutcome.closed_at <= now)
            )
        )
        .scalars()
        .all()
    )
    state = (
        await session.execute(
            select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
        )
    ).scalar_one_or_none()
    open_live_count = int(
        (
            await session.execute(
                select(func.count(Position.id)).where(Position.status == "open", Position.is_paper.is_(False))
            )
        ).scalar()
        or 0
    )
    return {
        "weekly_live_pnl_usd": [float(o.pnl_usd or 0.0) for o in outcomes],
        "today_realized_pnl": float(state.daily_pnl) if state is not None else 0.0,
        "open_live_positions_count": open_live_count,
    }


async def get_risk_gate_read_snapshot(
    repo: Any,
    today_start: datetime,
    session: Optional[Any] = None,
) -> Dict[str, Any]:
    """Return latest RiskState and open position count for status queries."""
    return await repo._run_read(session, lambda s: repo._query_risk_gate_read_snapshot(s, today_start))


async def _query_risk_gate_read_snapshot(repo: Any, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
    state = (
        await session.execute(
            select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if state is None:
        state = (await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(1))).scalar_one_or_none()

    pos_count = int(
        (await session.execute(select(func.count(Position.id)).where(Position.status == "open"))).scalar() or 0
    )
    state_payload = None
    if state is not None:
        state_payload = {
            "date": getattr(state, "date", None),
            "daily_pnl": float(getattr(state, "daily_pnl", 0.0) or 0.0),
            "current_drawdown": float(getattr(state, "current_drawdown", 0.0) or 0.0),
            "trading_paused": bool(getattr(state, "trading_paused", False)),
            "reason": getattr(state, "reason", None),
        }
    return {"state": state_payload, "open_positions_count": pos_count}


async def record_risk_verdict_log(
    repo: Any,
    order_log_payload: Dict[str, Any],
    session: Optional[Any] = None,
) -> None:
    """Persist a RiskGate decision audit entry to OrderLog."""
    await repo._run_write(session, lambda s: repo._write_risk_verdict_log(s, order_log_payload))


async def _write_risk_verdict_log(repo: Any, session: AsyncSession, payload: Dict[str, Any]) -> None:
    record = OrderLog(**payload)
    session.add(record)
    await session.flush()


async def apply_risk_state_pnl_delta(
    repo: Any,
    pnl_delta: float,
    equity: Optional[float],
    max_daily_drawdown_pct: float,
    today_start: datetime,
    session: Optional[Any] = None,
) -> Dict[str, Any]:
    """Update daily RiskState PnL/drawdown and return updated metrics plus auto-pause status."""
    return await repo._run_write(
        session,
        lambda s: repo._write_risk_state_pnl_delta(s, pnl_delta, equity, max_daily_drawdown_pct, today_start),
    )


async def _write_risk_state_pnl_delta(
    repo: Any,
    session: AsyncSession,
    pnl_delta: float,
    equity: Optional[float],
    max_daily_drawdown_pct: float,
    today_start: datetime,
) -> Dict[str, Any]:
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError
    from monika.infrastructure.database import db as db_mod

    bind = session.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    is_pg = dialect_name == "postgresql"

    async with db_mod.transactional_advisory_lock(
        session,
        lock_key="risk_state_daily_update",
        wait_timeout=2.0,
        upgrade_sqlite_write=True,
    ) as lock_ok:
        if not lock_ok:
            raise RuntimeError("Failed acquiring risk_state_daily_update lock (fail-closed)")

        stmt = select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
        if is_pg:
            stmt = stmt.with_for_update()
        state = (await session.execute(stmt)).scalar_one_or_none()
        if state is None:
            new_state = RiskState(
                date=clock.now(),
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
            try:
                async with session.begin_nested():
                    session.add(new_state)
                    await session.flush()
                state = new_state
            except IntegrityError:
                state = (await session.execute(stmt)).scalar_one()

        # Atomic SQL delta update (prevents lost updates across concurrent sessions/processes)
        delta_val = float(pnl_delta)
        new_daily_pnl = float(state.daily_pnl or 0.0) + delta_val
        cur_dd = float(state.current_drawdown or 0.0)
        new_dd = new_daily_pnl if new_daily_pnl < cur_dd else cur_dd
        upd_values: Dict[str, Any] = {
            "daily_pnl": func.coalesce(RiskState.daily_pnl, 0.0) + delta_val,
            "current_drawdown": func.min(
                func.coalesce(RiskState.current_drawdown, 0.0),
                func.coalesce(RiskState.daily_pnl, 0.0) + delta_val,
            )
            if dialect_name == "sqlite"
            else new_dd,
        }
        await session.execute(
            update(RiskState)
            .where(RiskState.id == state.id)
            .values(**upd_values)
            .execution_options(synchronize_session=False)
        )
        await session.refresh(state)
        eff_daily_pnl = float(state.daily_pnl or 0.0)
        eff_dd = float(state.current_drawdown or 0.0)

        newly_paused = False
        drawdown_pct: Optional[float]
        pause_reason: Optional[str] = state.reason
        if equity is None or not math.isfinite(equity) or equity <= 0:
            drawdown_pct = None
            if not state.trading_paused:
                pause_reason = "Auto-paused: missing/non-positive equity (fail-closed)"
                res_pause = await session.execute(
                    update(RiskState)
                    .where(RiskState.id == state.id, RiskState.trading_paused.is_(False))
                    .values(trading_paused=True, reason=pause_reason)
                    .execution_options(synchronize_session=False)
                )
                newly_paused = int(getattr(res_pause, "rowcount", 0) or 0) == 1
        else:
            if getattr(state, "starting_equity", None) is None:
                await session.execute(
                    update(RiskState)
                    .where(RiskState.id == state.id, RiskState.starting_equity.is_(None))
                    .values(starting_equity=float(equity))
                    .execution_options(synchronize_session=False)
                )
                state.starting_equity = float(equity)
            drawdown_pct = (abs(eff_dd) / float(equity) * 100.0) if eff_dd < 0 else 0.0
            if drawdown_pct >= max_daily_drawdown_pct and not state.trading_paused:
                pause_reason = f"Auto-paused: daily drawdown {drawdown_pct:.2f}% >= limit {max_daily_drawdown_pct}%"
                res_pause = await session.execute(
                    update(RiskState)
                    .where(RiskState.id == state.id, RiskState.trading_paused.is_(False))
                    .values(trading_paused=True, reason=pause_reason)
                    .execution_options(synchronize_session=False)
                )
                newly_paused = int(getattr(res_pause, "rowcount", 0) or 0) == 1

        if newly_paused:
            state.trading_paused = True
            state.reason = pause_reason

        await session.flush()
        return {
            "daily_pnl": eff_daily_pnl,
            "current_drawdown": eff_dd,
            "drawdown_pct": drawdown_pct,
            "newly_paused": newly_paused,
            "reason": state.reason,
        }


async def get_and_clear_risk_override(
    repo: Any,
    session: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Consume and delete one-shot risk_override from SystemConfig if present."""
    return await repo._run_write(session, repo._write_consume_risk_override)


async def _write_consume_risk_override(
    repo: Any,
    session: AsyncSession,
    expected_value: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    stmt = select(SystemConfig).where(SystemConfig.key == "risk_override")
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    cfg = (await session.execute(stmt)).scalar_one_or_none()
    if not cfg or not cfg.value:
        return None
    if expected_value is not None and cfg.value != expected_value:
        return None
    try:
        payload = json.loads(cfg.value)
    except ValueError:
        payload = None
    from sqlalchemy import delete as _sa_delete

    await session.execute(
        _sa_delete(SystemConfig).where(
            SystemConfig.key == "risk_override",
            SystemConfig.value == cfg.value,
        )
    )
    await session.flush()
    return payload if isinstance(payload, dict) else None
