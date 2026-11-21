import logging
import math
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from monika.core.config.risk_defaults import DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger(__name__)


class AdaptiveRiskPolicy:
    """
    Single source of truth for effective risk thresholds per symbol.
    Uses Wilson score intervals for statistical significance to adjust thresholds dynamically.
    """

    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings
        self.base_min_confluence = int(
            settings.get("trading", {}).get("auto_execute_min_confluence", DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE)
        )
        self.max_score_inflation = settings.get("trading", {}).get("risk", {}).get("max_score_inflation", 2)

    def _clamp_threshold(self, value: int) -> int:
        """Adaptive policy may move the configured threshold by at most one point."""
        lower = max(1, self.base_min_confluence - 1)
        upper = min(20, self.base_min_confluence + 1)
        return max(lower, min(upper, int(value)))

    async def get_effective_threshold(
        self, session: Any, symbol: str, as_of: Optional[datetime] = None
    ) -> Tuple[int, str]:
        """
        Returns the effective min_confluence score required for a symbol and the reason.
        If the symbol has a statistically significant high win rate, we can lower the threshold.
        If the symbol has a low win rate, we increase the threshold.
        """
        from datetime import timedelta

        import monika.core.primitives.clock as clock
        from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS

        lookback_days = int(self.settings.get("trading", {}).get("risk", {}).get("adaptive_policy_lookback_days", 60))
        max_trades_cap = int(self.settings.get("trading", {}).get("risk", {}).get("adaptive_policy_max_trades", 100))

        ref_time = as_of or clock.now()
        since_time = ref_time - timedelta(days=lookback_days)

        port = get_analysis_data_port(session)
        all_closed = (
            await port.get_paper_trades(symbol=symbol, status="closed", limit=max_trades_cap * 2, as_of=ref_time)
            if port is not None
            else []
        )
        filtered = [
            t
            for t in all_closed
            if t.get("exit_reason") in MARKET_OUTCOME_EXIT_REASONS
            and t.get("closed_at") is not None
            and t["closed_at"] >= since_time
            and t["closed_at"] <= ref_time
        ][:max_trades_cap]

        n = len(filtered)
        wins = sum(1 for t in filtered if (t.get("pnl_pct") or 0.0) > 0)

        # If we don't have enough data, use base threshold
        min_trades_required = (
            self.settings.get("trading", {})
            .get("risk", {})
            .get("strategy_min_sample_size", self.settings.get("trading", {}).get("min_paper_trades_before_live", 50))
        )
        if n < min_trades_required:
            return self.base_min_confluence, f"Insufficient data ({n}/{min_trades_required}), using base threshold."

        # Wilson score interval (lower bound) for 90% confidence
        z = 1.645
        p = wins / n
        denominator = 1 + z**2 / n
        centre_adjusted_prob = p + z**2 / (2 * n)
        adjusted_standard_deviation = math.sqrt((p * (1 - p) + z**2 / (4 * n)) / n)

        wilson_lower = (centre_adjusted_prob - z * adjusted_standard_deviation) / denominator

        target_win_rate = self.settings.get("trading", {}).get("min_paper_win_rate_pct", 45) / 100.0

        # Policy decisions
        if wilson_lower > target_win_rate + 0.1:
            # Strong statistical edge, we can afford to be slightly more aggressive
            effective_threshold = self._clamp_threshold(self.base_min_confluence - 1)
            reason = f"Strong edge detected (Wilson lower {wilson_lower:.1%} > {target_win_rate + 0.1:.1%}). Relaxing threshold to {effective_threshold}."
        elif wilson_lower < target_win_rate - 0.15:
            # Genuinely weak edge — tighten moderately
            effective_threshold = self._clamp_threshold(self.base_min_confluence + 1)
            reason = f"Weak edge detected (Wilson lower {wilson_lower:.1%} < {target_win_rate - 0.15:.1%}). Tightening threshold to {effective_threshold}."
        else:
            effective_threshold = self.base_min_confluence
            reason = f"Average edge (Wilson lower {wilson_lower:.1%}). Using base threshold {effective_threshold}."

        return effective_threshold, reason
