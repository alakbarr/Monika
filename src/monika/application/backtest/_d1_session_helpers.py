"""D1 MT5 broker-shifted session alignment (Bug #13) and shared RiskGate proposal helper for backtests."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

_NY_TZ = ZoneInfo("America/New_York")


def entry_ny_date(entry_time: datetime) -> date:
    """Return canonical ET session date, mapping MT5 21..23 UTC D1 bars and 00:00 UTC cleanly."""
    dt = entry_time.replace(tzinfo=timezone.utc) if entry_time.tzinfo is None else entry_time.astimezone(timezone.utc)
    if dt.hour in (21, 22, 23):
        return (dt + timedelta(hours=4)).date()
    return dt.date() if (dt.hour == 0 and dt.minute == 0) else dt.astimezone(_NY_TZ).date()


def bar_et_date(timestamp: Any) -> date | None:
    """Map a bar timestamp (datetime or ISO string) to its canonical ET session date."""
    if isinstance(timestamp, datetime):
        return entry_ny_date(timestamp)
    if isinstance(timestamp, str):
        try:
            return entry_ny_date(datetime.fromisoformat(timestamp.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def d1_query_start(entry_time: datetime, req_tf: str) -> datetime:
    """Shift D1 start_date back 24h so MT5 21..23 UTC entry-session bars are not skipped."""
    return entry_time - timedelta(hours=24) if req_tf.upper() == "D1" else entry_time


def filter_d1_entry_bars(bars: list[Any], entry_time: datetime) -> list[Any]:
    """Keep D1 bars on or after entry's canonical ET session date."""
    cutoff = entry_ny_date(entry_time)
    return [b for b in bars if (bd := bar_et_date(getattr(b, "timestamp", None))) is not None and bd >= cutoff]


def filter_d1_prior_bars(bars: list[Any], entry_time: datetime) -> list[Any]:
    """Keep strictly causal D1 warmup bars before entry's canonical ET session date."""
    cutoff = entry_ny_date(entry_time)
    return [b for b in bars if (bd := bar_et_date(getattr(b, "timestamp", None))) is not None and bd < cutoff]


def resolve_bar_exit_time(bar_ts: datetime, entry_time: datetime, req_tf: str) -> datetime:
    """Return causal D1 bar close timestamp (MT5 21..23 UTC +24h; never earlier than entry_time)."""
    if req_tf.upper() != "D1":
        return bar_ts
    bt = bar_ts.replace(tzinfo=timezone.utc) if bar_ts.tzinfo is None else bar_ts.astimezone(timezone.utc)
    et = entry_time.replace(tzinfo=timezone.utc) if entry_time.tzinfo is None else entry_time.astimezone(timezone.utc)
    close_ts = bt + timedelta(hours=24) if bt.hour in (21, 22, 23) else bt + timedelta(hours=23, minutes=59)
    return close_ts if close_ts >= et else et + timedelta(minutes=1)


def _clamp_unit(raw: Any, *, high: float) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0.0, min(high, float(raw)))
    return None


def _build_bt_proposal_meta(sizing: Any, analysis: Any | None, pair_group_id: str | None) -> dict[str, Any]:
    raw_meta = getattr(sizing, "metadata", None)
    meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    if analysis is not None:
        for field in ("source_strategy_id", "decision_source"):
            val = getattr(analysis, field, None)
            if val and field not in meta:
                meta[field] = str(val)
    if pair_group_id and "pair_group_id" not in meta:
        meta["pair_group_id"] = pair_group_id
    return meta


async def evaluate_backtest_proposal(
    gate: Any,
    *,
    session: Any,
    symbol: str,
    direction: str,
    sizing: Any,
    account_equity: float,
    analysis: Any | None = None,
    as_of: datetime | None = None,
    simulated_positions: list[Any] | None = None,
    simulated_daily_pnl: float | None = None,
    is_backtest: bool = True,
    is_paper: bool | None = None,
    pair_group_id: str | None = None,
) -> Any:
    """Route backtest RiskGate checks through evaluate_proposal(), falling back only for legacy mock gates."""
    from monika.domain.risk.risk_state_manager import RiskVerdict
    from monika.domain.risk.trade_proposal import TradeProposal

    eval_prop = getattr(gate, "evaluate_proposal", None)
    if callable(eval_prop):
        tp_raw = getattr(sizing, "take_profit", None)
        tp_p = float(tp_raw) if tp_raw is not None else 0.0
        lot_size = float(getattr(sizing, "recommended_lots", 0.0) or 0.0)
        conf_score = _clamp_unit(getattr(analysis, "confluence_score", 0.0) if analysis is not None else 0.0, high=20.0)
        conf_prob = _clamp_unit(getattr(analysis, "confidence", None) if analysis is not None else None, high=1.0)
        try:
            proposal = TradeProposal.from_analysis(
                symbol=symbol,
                decision=direction,
                entry_price=float(getattr(sizing, "entry_price", 0.0) or 0.0),
                stop_loss=float(getattr(sizing, "stop_loss", 0.0) or 0.0),
                take_profit=tp_p,
                lot_size=lot_size,
                confluence_score=conf_score if conf_score is not None else 0.0,
                confidence_override=conf_prob,
                allow_open_tp=not bool(tp_p),
                account_equity=account_equity,
                metadata=_build_bt_proposal_meta(sizing, analysis, pair_group_id),
                analysis=analysis,
            )
        except (TypeError, ValueError) as exc:
            return RiskVerdict(
                approved=False,
                symbol=symbol,
                proposed_lots=lot_size,
                checks_passed=[],
                checks_failed=["trade_proposal_invalid"],
                rejection_reasons=[f"Invalid TradeProposal (fail-closed): {exc}"],
            )
        return await gate.evaluate_proposal(
            session=session,
            proposal=proposal,
            account_equity=account_equity,
            analysis=analysis,
            as_of=as_of,
            is_backtest=is_backtest,
            is_paper=is_paper,
            simulated_positions=simulated_positions,
            simulated_daily_pnl=simulated_daily_pnl,
            pair_group_id=pair_group_id,
        )

    legacy_fn = gate.check if callable(getattr(gate, "check", None)) else gate.evaluate
    return await legacy_fn(
        session=session,
        symbol=symbol,
        direction=direction,
        sizing=sizing,
        account_equity=account_equity,
        analysis=analysis,
        as_of=as_of,
        simulated_positions=simulated_positions,
        simulated_daily_pnl=simulated_daily_pnl,
        simulated_equity=account_equity,
        is_backtest=is_backtest,
    )


__all__ = [
    "bar_et_date",
    "d1_query_start",
    "entry_ny_date",
    "evaluate_backtest_proposal",
    "filter_d1_entry_bars",
    "filter_d1_prior_bars",
    "resolve_bar_exit_time",
]
