# ==============================================================================
# File: agent/turn_liveness.py
# ==============================================================================

"""
Turn Liveness Sentinel & Activity Deadlock Watchdog (Compatibility Facade).
Active canonical implementation lives in monika.application.agent.harness.turn_liveness.
"""

from __future__ import annotations

from monika.application.agent.harness.turn_liveness import TurnLivenessWatchdog

__all__ = ["TurnLivenessWatchdog"]
