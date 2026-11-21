# ==============================================================================
# File: backtest/engines/futures_engine.py
# Monika Commodity & Index Futures Simulation Engine
# ==============================================================================

"""
Futures Exchange Simulation Engine:
  1. Contract point multiplier scaling (ES $50, MES $5, GC $100, CL $1,000).
  2. Initial and Maintenance Margin requirements.
  3. Exchange clearing fees per contract (CME/NYMEX/COMEX schedules).
  4. Daily mark-to-market variation margin settlement.
"""

from monika.domain.execution.market_friction import FuturesContractSpec
from monika.domain.execution.market_friction import FuturesFriction as FuturesEngine

__all__ = ["FuturesContractSpec", "FuturesEngine"]
