from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.container import get_container
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def compute_strategy_pair_stats(
    session: object,
    settings: dict[str, Any],
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, dict[str, Any]]:
    """Per (strategy_id, symbol): trades, win_rate, profit_factor, expectancy_R."""
    repo = _resolve_store(store)
    days_back = int(
        settings.get("trading", {}).get("edge_strategy", {}).get("stats_tracker", {}).get("review_days_back", 60)
    )
    since = datetime.now(UTC) - timedelta(days=days_back)
    rows = await repo.list_closed_trades_with_analysis(
        closed_since=since,
        exit_reasons=MARKET_OUTCOME_EXIT_REASONS,
        decision_source="edge_registry",
        inner_join=True,
        tx=session,
    )
    stats: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row.analysis_source_strategy_id or "unknown", row.analysis_symbol or row.trade.symbol)
        s = stats.setdefault(key, {"n": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0})
        s["n"] += 1
        pnl = row.trade.pnl_pct or 0.0
        if pnl > 0:
            s["wins"] += 1
            s["gross_win"] += pnl
        else:
            s["gross_loss"] += abs(pnl)
    out: dict[str, dict[str, Any]] = {}
    for (strat, sym), s in stats.items():
        pf = (
            min(99.99, s["gross_win"] / s["gross_loss"])
            if s["gross_loss"] > 0
            else (99.99 if s["gross_win"] > 0 else 0.0)
        )
        out[f"{strat}_{sym}"] = {
            "strategy_id": strat,
            "symbol": sym,
            "trades": s["n"],
            "win_rate_pct": round(s["wins"] / s["n"] * 100, 1) if s["n"] else 0.0,
            "profit_factor": round(pf, 2),
        }
    return out


async def apply_disable_flags(
    session: object,
    settings: dict[str, Any],
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> list[str]:
    """Writes SystemConfig 'strategy_disabled_{strategy_id}_{symbol}'='true' for underperformers."""
    repo = _resolve_store(store)
    st_cfg = settings.get("trading", {}).get("edge_strategy", {}).get("stats_tracker", {})
    min_sample = int(st_cfg.get("min_sample_size", 20))
    min_profit_factor = float(st_cfg.get("min_profit_factor", 1.0))
    stats = await compute_strategy_pair_stats(session, settings, store=repo)
    disabled: list[str] = []
    for s in stats.values():
        cfg_key = f"strategy_disabled_{s['strategy_id']}_{s['symbol']}"
        should_disable = s["trades"] >= min_sample and s["profit_factor"] < min_profit_factor
        val = "true" if should_disable else "false"
        await repo.upsert_config_value(cfg_key, val, commit=False, tx=session)
        if should_disable:
            disabled.append(f"{s['strategy_id']}_{s['symbol']}")
    await repo.commit_tx(session)
    return disabled
