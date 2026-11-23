# ==============================================================================
# File: infrastructure/database/repositories/tool_trade_intel_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for ToolTradeIntelStorePort (PR R3.4 Slice C).
"""

from __future__ import annotations

from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort
from monika.infrastructure.database.repositories.tool_trade_intel_repository_ops import (
    _ToolTradeIntelOpsComponent,
)
from monika.infrastructure.database.repositories.tool_trade_intel_repository_query import (
    _ToolTradeIntelQueryComponent,
)


class SqlAlchemyToolTradeIntelRepository(
    _ToolTradeIntelQueryComponent,
    _ToolTradeIntelOpsComponent,
    ToolTradeIntelStorePort,
):
    """Concrete SQLAlchemy persistence adapter for trade-intel and DB tool handlers."""


__all__ = ["SqlAlchemyToolTradeIntelRepository"]
