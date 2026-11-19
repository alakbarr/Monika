import logging
import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from monika.domain.market.dynamic_correlation import _static_fallback, get_rolling_correlation
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.risk.instruments import get_asset_group

logger = logging.getLogger("TradingAgent.PortfolioCorrelationGate")


async def compute_portfolio_correlation_matrix(
    session: Any, symbols: list[str], as_of: datetime | None = None
) -> dict[str, dict[str, float]]:
    """Menghitung matriks korelasi penuh N x N antar instrumen portofolio aktif."""
    matrix: dict[str, dict[str, float]] = {s: {} for s in symbols}
    for i, s1 in enumerate(symbols):
        matrix[s1][s1] = 1.0
        for s2 in symbols[i + 1 :]:
            corr, _ = await get_rolling_correlation(session, s1, s2, as_of=as_of)
            matrix[s1][s2] = round(corr, 4)
            matrix[s2][s1] = round(corr, 4)
    return matrix


GROUP_POSITION_LIMITS: dict[str, int] = {
    "USD_MAJORS": 3,
    "METALS": 2,
    "US_EQUITIES": 12,
    "INDICES": 2,
    "ENERGY": 1,
    "CRYPTO": 1,
    "OTHER": 2,
}


def resolve_group_position_limits(settings: dict[str, Any] | None = None) -> dict[str, int]:
    """Return profile-aware per-sector concurrent position caps from config/defaults."""
    risk_cfg = (settings or {}).get("trading", {}).get("risk", {}) if isinstance(settings, dict) else {}
    if not isinstance(risk_cfg, dict):
        risk_cfg = {}
    limits = dict(GROUP_POSITION_LIMITS)
    limits["METALS"] = int(risk_cfg.get("metals_max_concurrent", GROUP_POSITION_LIMITS["METALS"]))
    limits["US_EQUITIES"] = int(risk_cfg.get("us_equity_max_concurrent", GROUP_POSITION_LIMITS["US_EQUITIES"]))
    return limits


def _get_usd_directional_delta(symbol: str, direction: str) -> int:
    """
    Menghitung arah eksposur USD untuk pair FX majors dan logam mulia XAU/XAG:
    +1 = Long USD (misal Buy USDJPY, Sell EURUSD, Sell GBPUSD, Sell XAUUSD)
    -1 = Short USD (misal Sell USDJPY, Buy EURUSD, Buy GBPUSD, Buy XAUUSD)
     0 = Komoditas energi (XTIUSD/XBRUSD), crypto (BTCUSD), indeks, saham, atau non-USD
    """
    sym = canonical_symbol(symbol)
    dir_lower = (direction or "").lower()
    if dir_lower not in ("buy", "sell"):
        return 0

    grp = get_asset_group(sym)
    if grp in ("ENERGY", "CRYPTO", "INDICES", "US_EQUITIES"):
        return 0

    if sym.startswith("USD"):
        return 1 if dir_lower == "buy" else -1
    elif sym.endswith("USD"):
        return -1 if dir_lower == "buy" else 1
    return 0


def check_single_proposal_concentration(
    symbol: str,
    direction: str,
    open_positions: list[Any],
    max_usd_exposure: int = 3,
    settings: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Enforce systemic net-USD and sector/group position limits for one candidate trade."""
    dir_lower = (direction or "").lower()
    if dir_lower not in ("buy", "sell"):
        return True, "concentration_non_directional"

    eff_group_limits = resolve_group_position_limits(settings)
    net_usd_exposure = 0
    group_counts: dict[str, int] = {k: 0 for k in eff_group_limits}
    for pos in open_positions:
        p_sym = str(getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else "") or "").strip()
        if not p_sym:
            continue
        p_dir = str(
            getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "") or ""
        ).lower()
        grp = get_asset_group(p_sym)
        net_usd_exposure += _get_usd_directional_delta(p_sym, p_dir)
        group_counts[grp] = group_counts.get(grp, 0) + 1

    grp = get_asset_group(symbol)
    usd_delta = _get_usd_directional_delta(symbol, dir_lower)
    max_grp_limit = eff_group_limits.get(grp, 2)

    if usd_delta != 0 and abs(net_usd_exposure + usd_delta) > max_usd_exposure:
        bias_str = "Long-USD" if (net_usd_exposure + usd_delta) > 0 else "Short-USD"
        return (
            False,
            f"Systemic concentration cap: aggregate net {bias_str} positions would exceed {max_usd_exposure}.",
        )

    if group_counts.get(grp, 0) + 1 > max_grp_limit:
        return (
            False,
            f"Sector concentration cap: {grp} positions ({group_counts.get(grp, 0) + 1}) would exceed limit of {max_grp_limit}.",
        )

    return True, "concentration_ok"


async def fetch_open_exposure_positions(
    session: Any | None,
    is_paper: bool | None = None,
    exclude_order_id: int | None = None,
) -> list[Any]:
    """Fetch open portfolio exposures (Position / PaperTradeRecord / active Orders) scoped by is_paper."""
    if session is None:
        return []

    from sqlalchemy import select
    from monika.domain.entities.order_status import OrderStatus
    from monika.domain.models_resolver import resolve_model

    Position = resolve_model("Position")
    PaperTradeRecord = resolve_model("PaperTradeRecord")
    Order = resolve_model("Order")

    if is_paper is None:
        if Position is None:
            return []
        res = await session.execute(select(Position).where(Position.status == "open"))
        return list(res.scalars().all())

    exposures: list[Any] = []
    seen_order_ids: set[Any] = set()
    if is_paper:
        if PaperTradeRecord is not None:
            p_res = await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))
            for row in p_res.scalars().all():
                exposures.append(row)
        if Position is not None:
            pos_res = await session.execute(
                select(Position).where(Position.status == "open", Position.is_paper == True)
            )
            pos_rows = list(pos_res.scalars().all())
            if not exposures:
                exposures.extend(pos_rows)
                for row in pos_rows:
                    if getattr(row, "order_id", None) is not None:
                        seen_order_ids.add(row.order_id)
    elif Position is not None:
        pos_res = await session.execute(select(Position).where(Position.status == "open", Position.is_paper == False))
        for row in pos_res.scalars().all():
            exposures.append(row)
            if getattr(row, "order_id", None) is not None:
                seen_order_ids.add(row.order_id)

    if Order is not None:
        active_statuses = [
            OrderStatus.ACCEPTED,
            OrderStatus.SUBMITTED,
            OrderStatus.INTENT_COMMITTED,
            OrderStatus.PARTIALLY_FILLED,
        ]
        ord_stmt = select(Order).where(Order.status.in_(active_statuses))
        if hasattr(Order, "is_paper"):
            ord_stmt = ord_stmt.where(Order.is_paper == is_paper)
        if exclude_order_id is not None and hasattr(Order, "id"):
            ord_stmt = ord_stmt.where(Order.id != exclude_order_id)
        ord_res = await session.execute(ord_stmt)
        for ord_row in ord_res.scalars().all():
            row_id = getattr(ord_row, "id", None)
            if exclude_order_id is not None and row_id == exclude_order_id:
                continue
            if row_id in seen_order_ids:
                continue
            exposures.append(ord_row)

    return exposures


async def filter_correlated_proposals(
    session: Any | None,
    actionable_trades: list,
    threshold: float = 0.65,
    max_usd_exposure: int = 3,
    as_of: datetime | None = None,
    settings: dict[str, Any] | None = None,
    is_paper: bool | None = None,
) -> tuple[list, list]:
    """
    Menyaring proposal trade yang berkorelasi tinggi atau menumpuk risiko sistemik USD agregat,
    dengan memperhitungkan posisi terbuka yang sudah ada di database (isolated is_paper).
    """
    if not actionable_trades:
        return ([], [])

    # 0. Query existing open exposures to enforce true portfolio risk (fail-closed if DB query errors)
    open_positions: list[Any] = []
    if session is not None:
        query_ok = False
        try:
            open_positions = await fetch_open_exposure_positions(session, is_paper=is_paper)
            query_ok = True
        except Exception as primary_err:
            try:
                from monika.domain.risk.ports import get_default_risk_data_provider

                repo = get_default_risk_data_provider(session=session)
                if repo is not None:
                    open_positions = await repo.get_open_positions(
                        is_paper=bool(is_paper) if is_paper is not None else False,
                        session=session,
                    )
                    query_ok = True
            except Exception as e:
                logger.error(f"Correlation Gate: Failed to query open positions (fail-closed): {e}")
            if not query_ok:
                reason = f"Fail-Closed: unable to query open portfolio exposures ({primary_err})"
                return ([], [(sym, r, reason) for sym, r in actionable_trades])

    # Calculate starting net USD exposure and sector counts from existing open positions
    eff_group_limits = resolve_group_position_limits(settings)

    net_usd_exposure = 0
    group_counts: dict[str, int] = {k: 0 for k in eff_group_limits}
    for pos in open_positions:
        p_dir = str(
            getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "") or ""
        ).lower()
        p_sym = str(getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else "") or "")
        grp = get_asset_group(p_sym)
        if grp != "US_EQUITIES":
            net_usd_exposure += _get_usd_directional_delta(p_sym, p_dir)
        group_counts[grp] = group_counts.get(grp, 0) + 1

    sorted_trades = sorted(actionable_trades, key=lambda x: x[1].get("confidence") or 0.0, reverse=True)
    kept_trades = []
    rejected_trades = []

    for sym, r in sorted_trades:
        direction = r.get("decision", "wait").lower()
        if direction not in ("buy", "sell"):
            continue

        grp = get_asset_group(sym)
        # US Equities use dedicated cluster caps/slot-decay and do not count toward FX USD delta
        usd_delta = 0 if grp == "US_EQUITIES" else _get_usd_directional_delta(sym, direction)
        max_grp_limit = eff_group_limits.get(grp, 2)

        # 1. Systemic Net USD Concentration Check (including open positions)
        if usd_delta != 0 and abs(net_usd_exposure + usd_delta) > max_usd_exposure:
            bias_str = "Long-USD" if (net_usd_exposure + usd_delta) > 0 else "Short-USD"
            reason = f"Systemic concentration cap: aggregate net {bias_str} positions would exceed {max_usd_exposure}."
            logger.info(f"Correlation Gate: Rejected {sym} {direction}. {reason}")
            rejected_trades.append((sym, r, reason))
            continue

        # 2. Sector Concentration Check
        if group_counts.get(grp, 0) + 1 > max_grp_limit:
            reason = f"Sector concentration cap: {grp} positions ({group_counts.get(grp, 0) + 1}) would exceed limit of {max_grp_limit}."
            logger.info(f"Correlation Gate: Rejected {sym} {direction}. {reason}")
            rejected_trades.append((sym, r, reason))
            continue

        # 2b. Pairwise Dynamic Correlation Check against existing open positions
        conflict_found = False
        conflict_reason = ""
        is_eq_slot_decay = grp == "US_EQUITIES" and bool(
            r.get("slot_decay_eligible") or r.get("source_strategy_id") == "connors_rsi2_equity"
        )
        eq_corr_thresh = max(threshold, 0.90)

        for pos in open_positions:
            pos_sym = str(getattr(pos, "symbol", None) or (pos.get("symbol") if isinstance(pos, dict) else "") or "")
            pos_dir = str(
                getattr(pos, "direction", None) or (pos.get("direction") if isinstance(pos, dict) else "") or ""
            ).lower()
            if canonical_symbol(pos_sym) == canonical_symbol(sym):
                continue
            pos_grp = get_asset_group(pos_sym)
            pair_thresh = eq_corr_thresh if (is_eq_slot_decay and pos_grp == "US_EQUITIES") else threshold
            if session is not None:
                corr, source = await get_rolling_correlation(session, sym, pos_sym, as_of=as_of)
            else:
                corr, source = _static_fallback(sym, pos_sym), "static_fallback"
            if corr is None or (isinstance(corr, float) and math.isnan(corr)):
                corr = 0.0
                source = "neutral_fallback"
            same_dir = direction == pos_dir
            effective_corr = corr if same_dir else -corr
            if effective_corr >= pair_thresh:
                conflict_found = True
                conflict_reason = f"Correlated with open position {pos_sym} (effective_corr={effective_corr:.2f}, raw={corr:.2f} [{source}])"
                break

        if conflict_found:
            logger.info(f"Correlation Gate: Rejected {sym} {direction}. {conflict_reason}")
            rejected_trades.append((sym, r, conflict_reason))
            continue

        # 3. Pairwise Dynamic Correlation Check against kept candidates in current batch
        conflict_found = False
        conflict_reason = ""

        for kept_sym, kept_r in kept_trades:
            kept_direction = kept_r.get("decision", "wait").lower()
            kept_grp = get_asset_group(kept_sym)
            pair_thresh = eq_corr_thresh if (is_eq_slot_decay and kept_grp == "US_EQUITIES") else threshold
            if session is not None:
                corr, source = await get_rolling_correlation(session, sym, kept_sym, as_of=as_of)
            else:
                corr, source = _static_fallback(sym, kept_sym), "static_fallback"

            if corr is None or (isinstance(corr, float) and math.isnan(corr)):
                logger.info(
                    f"Correlation Gate: Correlation data unavailable for {sym}-{kept_sym}. Defaulting to neutral 0.0 fallback."
                )
                corr = 0.0
                source = "neutral_fallback"

            same_dir = direction == kept_direction
            effective_corr = corr if same_dir else -corr
            if effective_corr >= pair_thresh:
                conflict_found = True
                rel_desc = (
                    f"both {direction}" if same_dir else f"{direction} vs {kept_direction} with negative correlation"
                )
                conflict_reason = f"Correlated with {kept_sym} (effective_corr={effective_corr:.2f}, raw={corr:.2f} [{source}], {rel_desc})"
                break

        if conflict_found:
            logger.info(f"Correlation Gate: Rejected {sym} {direction}. {conflict_reason}")
            rejected_trades.append((sym, r, conflict_reason))
        else:
            kept_trades.append((sym, r))
            net_usd_exposure += usd_delta
            group_counts[grp] = group_counts.get(grp, 0) + 1

    return (kept_trades, rejected_trades)
