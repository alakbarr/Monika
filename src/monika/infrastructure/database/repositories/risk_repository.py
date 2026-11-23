# ==============================================================================
# File: infrastructure/database/repositories/risk_repository.py
# ==============================================================================

"""
SQLAlchemy Risk Repository.

Implements RiskRepositoryPort (and RiskDataProviderProtocol) by isolating all
SQL queries and read/write session management from pure domain risk logic.
Composes three internal domain mixins: _RiskExposureComponent, _RiskStateComponent,
and _RiskMarketContextComponent.
"""

from __future__ import annotations

from monika.domain.ports import RiskRepositoryPort
from monika.infrastructure.database.repositories._risk_base import (
    _ACTIVE_ORDER_STATUSES,
    _RiskRepositoryBase,
    _as_utc,
)
from monika.infrastructure.database.repositories._risk_exposure_mixin import _RiskExposureComponent
from monika.infrastructure.database.repositories._risk_market_context_mixin import _RiskMarketContextComponent
from monika.infrastructure.database.repositories._risk_state_mixin import _RiskStateComponent


class SqlAlchemyRiskRepository(
    _RiskExposureComponent,
    _RiskStateComponent,
    _RiskMarketContextComponent,
    _RiskRepositoryBase,
    RiskRepositoryPort,
):
    """Concrete SQLAlchemy repository fulfilling RiskRepositoryPort."""


__all__ = [
    "SqlAlchemyRiskRepository",
    "_ACTIVE_ORDER_STATUSES",
    "_RiskExposureComponent",
    "_RiskExposureMixin",
    "_RiskMarketContextComponent",
    "_RiskMarketContextMixin",
    "_RiskStateComponent",
    "_RiskStateMixin",
    "_as_utc",
]

_RiskExposureMixin = _RiskExposureComponent
_RiskMarketContextMixin = _RiskMarketContextComponent
_RiskStateMixin = _RiskStateComponent
