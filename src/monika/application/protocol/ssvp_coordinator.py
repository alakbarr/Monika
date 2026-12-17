"""
SSVP Coordinator — Shared State Verification Protocol
Implements research-compliant SSVP with selective, threshold-gated synchronization.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.core.primitives import clock
from monika.core.serialization import safe_json_loads
from monika.domain.ports.protocol_store_port import ProtocolStorePort

logger = logging.getLogger("TradingAgent.SSVPCoordinator")


class SSVPCoordinator:
    """Coordinates context synchronization between Stage 1 and Stage 2 agents."""

    def __init__(
        self,
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> None:
        self.settings = settings or {}
        self._store = store
        from monika.application.protocol.enhanced_cds import get_cds_thresholds

        self.thresholds = get_cds_thresholds(settings)
        self.warning_threshold = self.thresholds["warning"]
        self.sync_threshold = self.thresholds["sync_trigger"]
        self.block_threshold = self.thresholds["block_buysell"]
        self.abort_threshold = self.thresholds["abort_all"]

    def _get_store(self) -> ProtocolStorePort:
        return resolve_port("protocol_store", ProtocolStorePort, self._store)

    async def _refresh_thresholds(self, session: Any) -> None:
        """Refresh dynamic thresholds from database."""
        from monika.application.protocol.enhanced_cds import get_cds_thresholds_async

        self.thresholds = await get_cds_thresholds_async(session, self.settings, store=self._get_store())
        self.warning_threshold = self.thresholds["warning"]
        self.sync_threshold = self.thresholds["sync_trigger"]
        self.block_threshold = self.thresholds["block_buysell"]
        self.abort_threshold = self.thresholds["abort_all"]

    async def check_pre_stage2_sync(self, session: Any, settings: dict[str, Any]) -> tuple[bool, float, str]:
        """Pre-Stage-2 SSVP check. Fails closed (`CDS=1.0`) if brief is missing or invalid."""
        from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

        repo = self._get_store()
        brief = await repo.get_latest_brief(tx=session)
        if not brief or not brief.structured_json:
            return False, 1.0, "No fundamental brief available"

        await self._refresh_thresholds(session)

        brief_data = safe_json_loads(brief.structured_json, None, expected_type=dict)
        if brief_data is None:
            return False, 1.0, "Cannot parse fundamental brief"

        is_safe, contamination_issues, contamination_risk = await BriefContaminationGuard.validate_brief_integrity(
            session, brief_data, settings, store=repo
        )

        if not is_safe:
            msg = (
                f"[SSVP ABORT] Brief integrity validation failed: {contamination_issues}. "
                f"contamination_risk={contamination_risk:.2f}"
            )
            logger.warning(msg)
            return False, 1.0, msg

        asset_universe = settings.get("trading", {}).get("asset_universe", [])
        per_symbol_safety = await BriefContaminationGuard.compute_per_symbol_safety(
            session, brief_data, asset_universe, settings, store=repo
        )

        cds_values = [float(v["cds"]) for v in per_symbol_safety.values()]
        max_cds = max(cds_values) if cds_values else 0.0
        avg_cds = sum(cds_values) / len(cds_values) if cds_values else 0.0

        abort_count = sum(1 for v in per_symbol_safety.values() if v["safety_level"] == "abort")
        blocked_count = sum(1 for v in per_symbol_safety.values() if v["safety_level"] in ("abort", "block_buysell"))
        total_count = len(per_symbol_safety)

        logger.info(
            "[SSVP] Pre-Stage-2 sync check: max_cds=%.3f, avg_cds=%.3f, aborted=%d/%d, blocked=%d/%d, brief_contamination_risk=%.2f",
            max_cds,
            avg_cds,
            abort_count,
            total_count,
            blocked_count,
            total_count,
            contamination_risk,
        )

        budget_val = await repo.get_system_config_value("api_cost_tracking", tx=session)
        budget_remaining_pct = 100.0
        if budget_val:
            try:
                history = json.loads(budget_val)
                if isinstance(history, list):
                    now = clock.now()
                    current_day = now.strftime("%Y-%m-%d")
                    today_entries = [
                        e
                        for e in history
                        if isinstance(e, dict) and str(e.get("cycle_date", "")).startswith(current_day)
                    ]
                    cost_cfg = settings.get("cost_tracking", {}) or {}
                    daily_limit = int(cost_cfg.get("daily_token_limit") or 0)
                    if daily_limit > 0:
                        daily_tokens = sum(
                            int(e.get("stage1_tokens", 0) or 0) + int(e.get("stage2_tokens", 0) or 0)
                            for e in today_entries
                        )
                        daily_pct_used = (daily_tokens / daily_limit) * 100.0
                        budget_remaining_pct = max(0.0, 100.0 - daily_pct_used)
                    else:
                        raw_trading = cost_cfg.get("trading")
                        trading_cfg: dict[str, Any] = raw_trading if isinstance(raw_trading, dict) else {}
                        enforce_usd = bool(trading_cfg.get("enforce", cost_cfg.get("enforce", True)))
                        raw_usd_cap = trading_cfg.get("daily_budget_usd", cost_cfg.get("daily_budget_usd"))
                        daily_usd_cap = float(raw_usd_cap) if raw_usd_cap is not None else 0.0
                        if enforce_usd and daily_usd_cap > 0.0:
                            daily_usd_spent = sum(
                                float(e.get("total_cost_usd", e.get("estimated_cost_usd", 0.0)) or 0.0)
                                for e in today_entries
                            )
                            daily_pct_used = (daily_usd_spent / daily_usd_cap) * 100.0
                            budget_remaining_pct = max(0.0, 100.0 - daily_pct_used)
            except Exception as exc:
                logger.debug("SSVP daily token budget calculation skipped: %s", exc)

        abort_ratio_threshold = 0.8 if budget_remaining_pct < 15.0 else 0.6
        if budget_remaining_pct < 15.0:
            logger.warning(
                "[SSVP] Daily token budget < 15%% (remaining %.1f%%). Limiting fallback triggers.",
                budget_remaining_pct,
            )

        if total_count > 0 and abort_count / total_count > abort_ratio_threshold:
            msg = (
                f"[SSVP ABORT] Majority of assets ({abort_count}/{total_count}) "
                f"have CDS >= {self.abort_threshold}. "
                f"Stage 1 brief has high contamination risk. "
                f"Triggering Stage 1 re-run. avg_cds={avg_cds:.3f} (budget remaining: {budget_remaining_pct:.1f}%)"
            )
            logger.warning(msg)
            return False, max_cds, msg

        contamination_note = ""
        if contamination_risk > 0.50:
            contamination_note = f" [BRIEF WARNING: contamination_risk={contamination_risk:.2f}]"

        msg = f"[SSVP] Proceeding with per-symbol protection. max_cds={max_cds:.3f}{contamination_note}"
        return True, max_cds, msg

    async def compute_per_symbol_contexts(
        self, session: Any, brief_data: dict[str, Any], symbols: list[str]
    ) -> dict[str, str]:
        """Compute per-symbol SSVP context injection strings."""
        from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard

        await self._refresh_thresholds(session)
        per_symbol_safety = await BriefContaminationGuard.compute_per_symbol_safety(
            session, brief_data, symbols, self.settings, store=self._get_store()
        )

        contexts: dict[str, str] = {}
        for symbol, safety_info in per_symbol_safety.items():
            cds = float(safety_info["cds"])
            if cds >= self.warning_threshold:
                contexts[symbol] = str(safety_info["context"])
                logger.info(
                    "[SSVP] %s: CDS=%.3f safety=%s -> context injected",
                    symbol,
                    cds,
                    safety_info["safety_level"],
                )
            else:
                contexts[symbol] = ""
        return contexts

    async def compute_post_stage2_sync(
        self, session: Any, pa_results: dict[str, Any]
    ) -> tuple[dict[str, Any], list[str]]:
        """Post-Stage-2 cross-agent synchronization with selective lower-confidence suppression."""
        ssvp_enabled = self.settings.get("ssvp", {}).get("cross_agent_sync_enabled", True)
        if not ssvp_enabled:
            return pa_results, []

        from monika.application.protocol.cross_agent_sync import CrossAgentSynchronizer

        synchronizer = CrossAgentSynchronizer(
            contradiction_threshold=self.settings.get("ssvp", {}).get("cross_agent_contradiction_threshold", 0.65)
        )
        pairs_with_contradiction = synchronizer.detect_contradictions(pa_results)
        if not pairs_with_contradiction:
            return pa_results, []

        for pair_info in pairs_with_contradiction:
            logger.warning(
                "[SSVP Cross-Agent] Contradiction: %s (%s) vs %s (%s), expected_corr=%.2f, suspect=%s",
                pair_info["sym1"],
                pair_info["dir1"],
                pair_info["sym2"],
                pair_info["dir2"],
                pair_info["expected_corr"],
                pair_info["suspect"],
            )

        updated_results, suppressed = synchronizer.apply_selective_suppression(pa_results, pairs_with_contradiction)
        return updated_results, suppressed

    def build_reconciliation_context(
        self,
        symbol: Optional[str] = None,
        cds: Optional[float] = None,
        breakdown: Optional[dict[str, Any]] = None,
    ) -> str:
        """Build reconciliation context string for a symbol."""
        if symbol is None or cds is None or cds < self.warning_threshold:
            return ""

        from monika.application.protocol.brief_contamination_guard import (
            _build_contextmerge_prompt,
            _build_warning_context,
        )

        effective_breakdown = breakdown or {}
        if cds < self.sync_threshold:
            return _build_warning_context(symbol, cds, effective_breakdown)
        if cds < self.block_threshold:
            return _build_contextmerge_prompt(symbol, cds, effective_breakdown, force_wait=False)
        return _build_contextmerge_prompt(symbol, cds, effective_breakdown, force_wait=True)
