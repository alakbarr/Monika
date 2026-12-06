# ==============================================================================
# File: infrastructure/database/repositories/custom_indicator_store_repository.py
# ==============================================================================

"""Concrete SQLAlchemy implementation of `CustomIndicatorStorePort`."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import math
from typing import Any, AsyncIterator, Mapping, Optional
import uuid

from sqlalchemy import desc, select

from monika.domain.ports.custom_indicator_store_port import CustomIndicatorStorePort
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.custom_indicators import CustomIndicator


def _safe_json(raw: Optional[str], default: Any = None) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default if default is not None else raw


def _opt_float(val: object) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(str(val))
    except ValueError, TypeError:
        return None
    return fv if math.isfinite(fv) else None


def _serialize_custom_indicator(row: CustomIndicator) -> dict[str, object]:
    return {
        "id": row.id,
        "slug": row.slug,
        "name": row.name,
        "description": row.description,
        "render_mode": row.render_mode,
        "default_params": _safe_json(row.default_params_json, {}),
        "python_code": row.python_code,
        "mql5_code": row.mql5_code,
        "validation_status": row.validation_status,
        "validation_report": _safe_json(row.validation_report_json, None),
        "wilson_lcb": _opt_float(row.wilson_lcb),
        "brier_score": _opt_float(row.brier_score),
        "ece": _opt_float(row.ece),
        "honest_feasibility_stop": bool(row.honest_feasibility_stop),
        "is_active": bool(row.is_active),
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@asynccontextmanager
async def _open_tx(tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    opener: Any = tx_opener if callable(tx_opener) else db_mod.get_session
    async with opener() as owned:
        yield owned


class SqlAlchemyCustomIndicatorRepository(CustomIndicatorStorePort):
    """SQLAlchemy CRUD store for custom quantitative indicators."""

    async def list_indicators(
        self,
        *,
        active_only: bool = False,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(CustomIndicator).order_by(desc(CustomIndicator.updated_at))
            if active_only:
                stmt = stmt.where(CustomIndicator.is_active.is_(True))
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_custom_indicator(r) for r in rows]

    async def get_indicator(
        self,
        indicator_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomIndicator, indicator_id)
            return _serialize_custom_indicator(row) if row else None

    async def get_indicator_by_slug(
        self,
        slug: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        clean = str(slug or "").strip().lower()
        if not clean:
            return None
        async with _open_tx(tx_opener) as session:
            stmt = select(CustomIndicator).where(CustomIndicator.slug == clean)
            row = (await session.execute(stmt)).scalar_one_or_none()
            return _serialize_custom_indicator(row) if row else None

    async def create_indicator(
        self,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = datetime.now(timezone.utc)
        ind_id = str(payload.get("id") or f"ind_{uuid.uuid4().hex[:12]}")
        default_params = payload.get("default_params")
        val_report = payload.get("validation_report")
        async with _open_tx(tx_opener) as session:
            row = CustomIndicator(
                id=ind_id,
                slug=str(payload["slug"]),
                name=str(payload["name"]),
                description=str(payload["description"]) if payload.get("description") is not None else None,
                render_mode=str(payload.get("render_mode") or "oscillator"),
                default_params_json=json.dumps(default_params) if default_params is not None else None,
                python_code=str(payload["python_code"]),
                mql5_code=str(payload["mql5_code"]) if payload.get("mql5_code") is not None else None,
                validation_status=str(payload.get("validation_status") or "unvalidated"),
                validation_report_json=json.dumps(val_report) if val_report is not None else None,
                wilson_lcb=_opt_float(payload.get("wilson_lcb")),
                brier_score=_opt_float(payload.get("brier_score")),
                ece=_opt_float(payload.get("ece")),
                honest_feasibility_stop=bool(payload.get("honest_feasibility_stop", False)),
                is_active=bool(payload.get("is_active", True)),
                created_by=str(payload.get("created_by") or "user"),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_custom_indicator(row)

    async def update_indicator(
        self,
        indicator_id: str,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomIndicator, indicator_id)
            if row is None:
                return None
            if "name" in payload and payload["name"] is not None:
                row.name = str(payload["name"])
            if "slug" in payload and payload["slug"] is not None:
                row.slug = str(payload["slug"])
            if "description" in payload:
                row.description = str(payload["description"]) if payload["description"] is not None else None
            if "render_mode" in payload and payload["render_mode"] is not None:
                row.render_mode = str(payload["render_mode"])
            if "default_params" in payload:
                dp = payload["default_params"]
                row.default_params_json = json.dumps(dp) if dp is not None else None
            if "python_code" in payload and payload["python_code"] is not None:
                row.python_code = str(payload["python_code"])
            if "mql5_code" in payload:
                row.mql5_code = str(payload["mql5_code"]) if payload["mql5_code"] is not None else None
            if "validation_status" in payload and payload["validation_status"] is not None:
                row.validation_status = str(payload["validation_status"])
            if "validation_report" in payload:
                vr = payload["validation_report"]
                row.validation_report_json = json.dumps(vr) if vr is not None else None
            if "wilson_lcb" in payload:
                row.wilson_lcb = _opt_float(payload.get("wilson_lcb"))
            if "brier_score" in payload:
                row.brier_score = _opt_float(payload.get("brier_score"))
            if "ece" in payload:
                row.ece = _opt_float(payload.get("ece"))
            if "honest_feasibility_stop" in payload and payload["honest_feasibility_stop"] is not None:
                row.honest_feasibility_stop = bool(payload["honest_feasibility_stop"])
            if "is_active" in payload and payload["is_active"] is not None:
                row.is_active = bool(payload["is_active"])
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return _serialize_custom_indicator(row)

    async def delete_indicator(
        self,
        indicator_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomIndicator, indicator_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True


__all__ = ["SqlAlchemyCustomIndicatorRepository"]
