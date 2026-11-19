# ==============================================================================
# File: infrastructure/database/repositories/risk_repository.py
# ==============================================================================

"""
SQLAlchemy Risk Repository.

Implements RiskRepositoryPort (and RiskDataProviderProtocol) by isolating all
SQL queries and read/write session management from pure domain risk logic.
Composes three internal domain mixins: _RiskExposureMixin, _RiskStateMixin,
and _RiskMarketContextMixin.
"""

from __future__ import annotations

from monika.domain.ports import RiskRepositoryPort
from monika.infrastructure.database.repositories._risk_base import (
    _ACTIVE_ORDER_STATUSES,
    _RiskRepositoryBase,
    _as_utc,
)
from monika.infrastructure.database.repositories._risk_exposure_mixin import _RiskExposureMixin
from monika.infrastructure.database.repositories._risk_market_context_mixin import _RiskMarketContextMixin
from monika.infrastructure.database.repositories._risk_state_mixin import _RiskStateMixin


class SqlAlchemyRiskRepository(
    _RiskExposureMixin,
    _RiskStateMixin,
    _RiskMarketContextMixin,
    _RiskRepositoryBase,
    RiskRepositoryPort,
):
    """Concrete SQLAlchemy repository fulfilling RiskRepositoryPort."""


__all__ = [
    "SqlAlchemyRiskRepository",
    "_ACTIVE_ORDER_STATUSES",
    "_RiskExposureMixin",
    "_RiskMarketContextMixin",
    "_RiskStateMixin",
    "_as_utc",
]
