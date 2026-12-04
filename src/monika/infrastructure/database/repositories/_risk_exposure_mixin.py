"""Exposure and active position/order queries mixin for SqlAlchemyRiskRepository."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.entities.order_status import OrderStatus
from monika.infrastructure.database.models import (
    AssetAnalysis,
    Order,
    PaperTradeRecord,
    Position,
)
from monika.infrastructure.database.repositories._risk_base import (
    _ACTIVE_ORDER_STATUSES,
    _RiskRepositoryBase,
)


class _RiskExposureComponent(_RiskRepositoryBase):
    async def get_open_positions(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return list of active open positions as standardized dictionaries."""
        return await self._run_read(session, lambda s: self._query_open_positions(s, is_paper))

    async def _query_open_positions(
        self,
        session: AsyncSession,
        is_paper: bool,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if is_paper:
            stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "open")
            res = await session.execute(stmt)
            for rec in res.scalars().all():
                results.append(
                    {
                        "id": rec.id,
                        "symbol": rec.symbol,
                        "direction": rec.direction,
                        "lots": float(rec.requested_lot) if rec.requested_lot is not None else 0.0,
                        "entry_price": float(rec.entry_price or 0.0),
                        "stop_loss": float(rec.stop_loss or 0.0) if rec.stop_loss else None,
                        "take_profit": float(rec.take_profit or 0.0) if rec.take_profit else None,
                        "source_strategy_id": getattr(rec, "source_strategy_id", None),
                        "decision_source": getattr(rec, "decision_source", None),
                        "is_paper": True,
                    }
                )
        else:
            stmt = select(Position).where(Position.status == "open", Position.is_paper.is_(False))
            res = await session.execute(stmt)
            for pos in res.scalars().all():
                ticket = pos.mt5_ticket or pos.id
                results.append(
                    {
                        "id": ticket,
                        "ticket": ticket,
                        "symbol": pos.symbol,
                        "direction": str(pos.direction).upper(),
                        "lots": float(pos.volume or 0.0),
                        "entry_price": float(pos.entry_price or 0.0),
                        "stop_loss": float(pos.sl or 0.0) if pos.sl else None,
                        "take_profit": float(pos.tp or 0.0) if pos.tp else None,
                        "source_strategy_id": getattr(pos, "source_strategy_id", None),
                        "decision_source": getattr(pos, "decision_source", None),
                        "is_paper": False,
                    }
                )
        return results

    async def get_open_exposure_positions(
        self,
        is_paper: Optional[bool] = None,
        exclude_order_id: Optional[Any] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return all open Position, PaperTradeRecord, and in-flight Order exposures."""
        return await self._run_read(
            session,
            lambda s: self._query_open_exposure_positions(s, is_paper, exclude_order_id),
        )

    async def _query_open_exposure_positions(
        self,
        session: AsyncSession,
        is_paper: Optional[bool],
        exclude_order_id: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        positions_list: List[Dict[str, Any]] = []
        seen_order_ids: set[Any] = set()

        def _pos_dict(p: Position, *, paper_flag: bool) -> Dict[str, Any]:
            vol = getattr(p, "volume", None)
            return {
                "id": p.id,
                "order_id": getattr(p, "order_id", None),
                "symbol": p.symbol,
                "direction": p.direction,
                "volume": vol,
                "lots": vol,
                "entry_price": getattr(p, "entry_price", None),
                "sl": getattr(p, "sl", None),
                "stop_loss": getattr(p, "sl", None),
                "source_strategy_id": getattr(p, "source_strategy_id", None),
                "decision_source": getattr(p, "decision_source", None),
                "is_paper": paper_flag,
            }

        if is_paper is None:
            res = await session.execute(select(Position).where(Position.status == "open"))
            for p in res.scalars().all():
                positions_list.append(_pos_dict(p, paper_flag=bool(getattr(p, "is_paper", False))))
            return positions_list
        if is_paper:
            seen_analysis_keys: set[tuple[str, int]] = set()
            p_res = await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))
            for p in p_res.scalars().all():
                aid = getattr(p, "analysis_id", None)
                if aid is not None:
                    seen_analysis_keys.add((str(p.symbol or "").upper(), int(aid)))
                positions_list.append(
                    {
                        "id": p.id,
                        "analysis_id": aid,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "volume": getattr(p, "requested_lot", None),
                        "lots": getattr(p, "requested_lot", None),
                        "requested_lot": getattr(p, "requested_lot", None),
                        "risk_pct": getattr(p, "risk_pct", None),
                        "initial_risk_pct": getattr(p, "initial_risk_pct", None),
                        "entry_price": getattr(p, "entry_price", None),
                        "sl": getattr(p, "stop_loss", None),
                        "stop_loss": getattr(p, "stop_loss", None),
                        "source_strategy_id": getattr(p, "source_strategy_id", None),
                        "decision_source": getattr(p, "decision_source", None),
                        "is_paper": True,
                    }
                )
            pos_res = await session.execute(
                select(Position).where(Position.status == "open", Position.is_paper.is_(True))
            )
            for p in pos_res.scalars().all():
                oid = getattr(p, "order_id", None)
                if oid is not None:
                    seen_order_ids.add(oid)
                pos_aid = getattr(p, "analysis_id", None)
                if pos_aid is not None and (str(p.symbol or "").upper(), int(pos_aid)) in seen_analysis_keys:
                    continue
                positions_list.append(_pos_dict(p, paper_flag=True))
        else:
            pos_res = await session.execute(
                select(Position).where(Position.status == "open", Position.is_paper.is_(False))
            )
            for p in pos_res.scalars().all():
                oid = getattr(p, "order_id", None)
                if oid is not None:
                    seen_order_ids.add(oid)
                positions_list.append(_pos_dict(p, paper_flag=False))

        ord_stmt = select(Order).where(Order.status.in_(_ACTIVE_ORDER_STATUSES)).where(Order.is_paper == is_paper)
        if exclude_order_id is not None:
            ord_stmt = ord_stmt.where(Order.id != exclude_order_id)
        ord_res = await session.execute(ord_stmt)
        for o in ord_res.scalars().all():
            if o.id in seen_order_ids:
                continue
            vol = getattr(o, "requested_volume", None)
            positions_list.append(
                {
                    "id": o.id,
                    "symbol": o.symbol,
                    "direction": o.direction,
                    "volume": vol,
                    "lots": vol,
                    "entry_price": getattr(o, "requested_price", None),
                    "source_strategy_id": getattr(o, "source_strategy_id", None),
                    "decision_source": getattr(o, "decision_source", None),
                    "is_pending": True,
                }
            )
        return positions_list

    async def get_conflicting_order(
        self,
        symbol: str,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve any pending or submitted order for symbol to prevent double submission."""
        return await self._run_read(session, lambda s: self._query_conflicting_order(s, symbol, is_paper))

    async def _query_conflicting_order(
        self,
        session: AsyncSession,
        symbol: str,
        is_paper: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        stmt = (
            select(Order).where(Order.symbol == symbol.upper().strip()).where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        )
        if is_paper is not None and hasattr(Order, "is_paper"):
            stmt = stmt.where(Order.is_paper == is_paper)
        res = await session.execute(stmt.limit(1))
        ord_row = res.scalar_one_or_none()
        if not ord_row:
            return None
        return {
            "id": ord_row.id,
            "symbol": ord_row.symbol,
            "status": ord_row.status.value if hasattr(ord_row.status, "value") else str(ord_row.status),
            "direction": ord_row.direction,
            "volume": float(ord_row.requested_volume),
            "source_strategy_id": getattr(ord_row, "source_strategy_id", None),
            "decision_source": getattr(ord_row, "decision_source", None),
        }

    async def get_active_exposure_snapshot(
        self,
        symbol: str,
        is_paper: Optional[bool] = None,
        pair_group_id: Optional[str] = None,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return counts and row metadata for active pending orders, open paper trades, and open positions."""
        return await self._run_read(
            session,
            lambda s: self._query_active_exposure_snapshot(s, symbol, is_paper, pair_group_id),
        )

    async def _query_active_exposure_snapshot(
        self,
        session: AsyncSession,
        symbol: str,
        is_paper: Optional[bool],
        pair_group_id: Optional[str],
    ) -> Dict[str, Any]:
        if is_paper is True:
            open_count_stmt = select(func.count(PaperTradeRecord.id)).where(PaperTradeRecord.status == "open")
        elif is_paper is False:
            open_count_stmt = select(func.count(Position.id)).where(
                Position.status == "open",
                Position.is_paper.is_(False),
            )
        else:
            open_count_stmt = select(func.count(Position.id)).where(Position.status == "open")
        open_count = int((await session.execute(open_count_stmt)).scalar_one_or_none() or 0)

        heat_statuses = (
            OrderStatus.PENDING_SUBMIT,
            OrderStatus.INTENT_COMMITTED,
            OrderStatus.SUBMITTED,
            OrderStatus.ACCEPTED,
        )
        pending_orders_stmt = select(Order).where(
            Order.status.in_((*_ACTIVE_ORDER_STATUSES, OrderStatus.PENDING_SUBMIT))
        )
        if is_paper is not None and hasattr(Order, "is_paper"):
            pending_orders_stmt = pending_orders_stmt.where(Order.is_paper == is_paper)
        pending_order_ids: List[str] = []
        pending_heat_orders: List[Dict[str, Any]] = []
        for p_ord in (await session.execute(pending_orders_stmt)).scalars().all():
            p_stat = getattr(p_ord, "status", None)
            if p_stat in _ACTIVE_ORDER_STATUSES:
                pending_order_ids.append(str(p_ord.id))
            if p_stat in heat_statuses:
                p_entry = getattr(p_ord, "requested_price", None)
                p_sl = getattr(p_ord, "stop_loss", None)
                p_vol = getattr(p_ord, "requested_volume", None)
                if p_entry and p_entry > 0 and p_sl and p_sl > 0 and p_vol and p_vol > 0:
                    pending_heat_orders.append(
                        {
                            "id": p_ord.id,
                            "order_id": p_ord.id,
                            "symbol": p_ord.symbol,
                            "direction": p_ord.direction,
                            "entry_price": float(p_entry),
                            "sl": float(p_sl),
                            "stop_loss": float(p_sl),
                            "tp": getattr(p_ord, "take_profit", None),
                            "take_profit": getattr(p_ord, "take_profit", None),
                            "lots": float(p_vol),
                            "volume": float(p_vol),
                            "source_strategy_id": getattr(p_ord, "source_strategy_id", None),
                            "decision_source": getattr(p_ord, "decision_source", None),
                            "is_paper": bool(getattr(p_ord, "is_paper", True)),
                        }
                    )
        pending_count = len(pending_order_ids)

        pending_stmt = (
            select(Order.id, Order.source_strategy_id, Order.direction, Order.decision_source)
            .where(Order.symbol == symbol)
            .where(Order.status.in_(_ACTIVE_ORDER_STATUSES))
        )
        if is_paper is not None and hasattr(Order, "is_paper"):
            pending_stmt = pending_stmt.where(Order.is_paper == is_paper)
        pending_rows = [tuple(r) for r in (await session.execute(pending_stmt)).all()]

        paper_rows: List[Tuple[Any, ...]] = []
        if is_paper:
            p_res = await session.execute(
                select(
                    PaperTradeRecord.id,
                    PaperTradeRecord.source_strategy_id,
                    PaperTradeRecord.direction,
                    PaperTradeRecord.decision_source,
                )
                .where(PaperTradeRecord.symbol == symbol)
                .where(PaperTradeRecord.status == "open")
            )
            paper_rows = [tuple(r) for r in p_res.all()]

        outside_pair_conflict_id: Optional[Any] = None
        pair_group_count = 0
        if pair_group_id:
            conflict_stmt = (
                select(Position.id)
                .where(Position.symbol == symbol)
                .where(Position.status == "open")
                .where((Position.pair_group_id != pair_group_id) | (Position.pair_group_id.is_(None)))
            )
            if is_paper is not None:
                conflict_stmt = conflict_stmt.where(Position.is_paper == is_paper)
            outside_pair_conflict_id = (await session.execute(conflict_stmt.limit(1))).scalar_one_or_none()

            group_stmt = (
                select(func.count(Position.id))
                .where(Position.symbol == symbol)
                .where(Position.status == "open")
                .where(Position.pair_group_id == pair_group_id)
            )
            if is_paper is not None:
                group_stmt = group_stmt.where(Position.is_paper == is_paper)
            pair_group_count = int((await session.execute(group_stmt)).scalar_one_or_none() or 0)

        existing_stmt = (
            select(Position.id, Position.source_strategy_id, Position.direction, Position.decision_source)
            .where(Position.symbol == symbol)
            .where(Position.status == "open")
        )
        if is_paper is not None:
            existing_stmt = existing_stmt.where(Position.is_paper == is_paper)
        existing_rows = [tuple(r) for r in (await session.execute(existing_stmt)).all()]

        return {
            "open_count": open_count,
            "pending_count": pending_count,
            "pending_order_ids": pending_order_ids,
            "pending_rows": pending_rows,
            "pending_heat_orders": pending_heat_orders,
            "paper_rows": paper_rows,
            "outside_pair_conflict_id": outside_pair_conflict_id,
            "pair_group_count": pair_group_count,
            "existing_rows": existing_rows,
        }

    async def get_analysis_factor_slot(
        self,
        analysis_id: int,
        session: Optional[Any] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Return (source_strategy_id, decision_source) for an AssetAnalysis row."""
        return await self._run_read(session, lambda s: self._query_analysis_factor_slot(s, analysis_id))

    async def _query_analysis_factor_slot(
        self,
        session: AsyncSession,
        analysis_id: int,
    ) -> Tuple[Optional[str], Optional[str]]:
        ana_row = await session.get(AssetAnalysis, analysis_id)
        if ana_row is None:
            return None, None
        return getattr(ana_row, "source_strategy_id", None), getattr(ana_row, "decision_source", None)

    async def get_open_positions_detailed(
        self,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Return detailed open Position/PaperTradeRecord dicts for portfolio heat & factor checks."""
        return await self._run_read(session, lambda s: self._query_open_positions_detailed(s, is_paper))

    async def _query_open_positions_detailed(
        self,
        session: AsyncSession,
        is_paper: Optional[bool],
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        if is_paper is True:
            paper_recs = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                .scalars()
                .all()
            )
            for p in paper_recs:
                rows.append(
                    {
                        "id": p.id,
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "entry_price": p.entry_price,
                        "sl": p.stop_loss,
                        "stop_loss": p.stop_loss,
                        "tp": p.take_profit,
                        "take_profit": p.take_profit,
                        "lots": p.requested_lot,
                        "volume": p.requested_lot,
                        "requested_lot": p.requested_lot,
                        "risk_pct": p.initial_risk_pct if p.initial_risk_pct is not None else p.risk_pct,
                        "initial_risk_pct": p.initial_risk_pct,
                        "analysis_id": p.analysis_id,
                        "source_strategy_id": getattr(p, "source_strategy_id", None),
                        "decision_source": getattr(p, "decision_source", None),
                        "is_paper": True,
                    }
                )
            return rows

        stmt = select(Position).where(Position.status == "open")
        if is_paper is False:
            stmt = stmt.where(Position.is_paper.is_(False))
        pos_recs = (await session.execute(stmt)).scalars().all()
        for pos in pos_recs:
            rows.append(
                {
                    "id": pos.id,
                    "symbol": pos.symbol,
                    "direction": pos.direction,
                    "entry_price": pos.entry_price,
                    "sl": pos.sl,
                    "stop_loss": pos.sl,
                    "tp": pos.tp,
                    "take_profit": pos.tp,
                    "lots": pos.volume,
                    "volume": pos.volume,
                    "analysis_id": getattr(pos, "analysis_id", None),
                    "source_strategy_id": getattr(pos, "source_strategy_id", None),
                    "decision_source": getattr(pos, "decision_source", None),
                    "pair_group_id": getattr(pos, "pair_group_id", None),
                    "is_paper": bool(getattr(pos, "is_paper", False)),
                }
            )
        return rows

    async def get_active_other_symbols(
        self,
        exclude_symbol: str,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> List[str]:
        """Return distinct open Position symbols excluding exclude_symbol."""
        return await self._run_read(
            session,
            lambda s: self._query_active_other_symbols(s, exclude_symbol, is_paper),
        )

    async def _query_active_other_symbols(
        self,
        session: AsyncSession,
        exclude_symbol: str,
        is_paper: Optional[bool],
    ) -> List[str]:
        stmt = select(Position.symbol).where(Position.symbol != exclude_symbol).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == is_paper)
        return [str(sym) for sym in (await session.execute(stmt.distinct())).scalars().all() if sym]

    async def count_open_positions(
        self,
        is_paper: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> int:
        """Count currently open Position rows optionally scoped by is_paper."""
        return await self._run_read(session, lambda s: self._query_count_open_positions(s, is_paper))

    async def _query_count_open_positions(self, session: AsyncSession, is_paper: Optional[bool]) -> int:
        stmt = select(func.count(Position.id)).where(Position.status == "open")
        if is_paper is not None:
            stmt = stmt.where(Position.is_paper == is_paper)
        return int((await session.execute(stmt)).scalar_one_or_none() or 0)


_RiskExposureMixin = _RiskExposureComponent
