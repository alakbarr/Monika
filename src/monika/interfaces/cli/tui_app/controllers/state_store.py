# ==============================================================================
# File: interfaces/cli/tui_app/controllers/state_store.py
# Description: Bounded state & modal log buffer for Monika TUI Dashboard
# ==============================================================================

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import time
from typing import Any, Deque, Dict, List, Optional, Set


@dataclass
class TuiStateStore:
    """Explicit state container replacing implicit mixin attribute bags."""

    start_time: float = field(default_factory=time.time)
    seen_activity_ids: Set[Any] = field(default_factory=set)
    seen_activity_order: Deque[Any] = field(default_factory=lambda: deque(maxlen=1500))
    pending_log_buffer: Deque[str] = field(default_factory=lambda: deque(maxlen=200))
    quotes: Dict[str, float] = field(default_factory=dict)
    pnl_history: List[float] = field(default_factory=list)
    vix_history: List[float] = field(default_factory=list)
    table_snapshots: Dict[str, Any] = field(default_factory=dict)

    ws_status: str = "[OFFLINE] Disconnected"
    cached_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    context_used: int = 0
    context_max: int = 200000
    cache_hit_rate: float = 0.0
    budget_tier: str = "UNVERIFIED"

    kill_switch: bool = False
    system_paused: bool = False
    auto_execute: bool = False
    daily_pnl: float = 0.0
    daily_pnl_pct: Optional[float] = None
    vix: Optional[float] = None
    equity: Optional[float] = None
    real_count: int = 0
    paper_count: int = 0

    def record_activity_id(self, act_id: Any) -> bool:
        """Return True if act_id was unseen, bounding memory with an eviction deque."""
        if act_id in self.seen_activity_ids:
            return False
        if len(self.seen_activity_order) == self.seen_activity_order.maxlen:
            oldest = self.seen_activity_order.popleft()
            self.seen_activity_ids.discard(oldest)
        self.seen_activity_order.append(act_id)
        self.seen_activity_ids.add(act_id)
        return True
