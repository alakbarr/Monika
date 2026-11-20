"""
Generation-tracked deduplication for repeated market data fetches.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("TradingAgent.DataDedup")


class DataFetchDeduplicator:
    """
    Tracks market data query results within an analysis cycle.
    Returns lightweight stubs for redundant queries whose data has not changed,
    while automatically invalidating on context compaction to preserve reasoning grounds.
    """

    DEDUP_CANDIDATE_TOOLS = frozenset(
        {
            "get_price_history",
            "get_technical_indicators",
            "get_atr",
            "get_open_positions",
            "get_account_info",
            "get_dxy",
            "get_vix",
            "get_news_items",
            "get_news_digest",
            "get_smc_zones",
            "get_structure_breaks",
            "get_swing_points",
            "get_liquidity_pools",
            "get_fair_value_gaps",
            "get_order_blocks",
            "get_indicator_snapshot",
            "get_cot_report",
            "get_economic_calendar",
            "get_fedwatch_probabilities",
            "get_retail_sentiment",
            "get_social_sentiment",
        }
    )

    MAX_CACHE_ENTRIES = 500

    def __init__(self, maxsize: int = 500):
        self._maxsize = maxsize
        self._cache: OrderedDict[str, Tuple[str, int]] = OrderedDict()  # key -> (content_hash, generation)
        self._generation: int = 1

    def _make_key(self, tool_name: str, args: Dict[str, Any]) -> str:
        try:
            serialized_args = json.dumps(args, sort_keys=True, default=str)
        except Exception:
            serialized_args = str(args)
        args_hash = hashlib.sha256(serialized_args.encode("utf-8")).hexdigest()[:8]
        return f"{tool_name}:{args_hash}"

    def check_and_record(self, tool_name: str, args: Dict[str, Any], result_str: str) -> Optional[str]:
        """
        If result_str is identical to a prior call with same args in the current generation,
        returns a deduplication notice. Otherwise records and returns None.
        """
        if tool_name not in self.DEDUP_CANDIDATE_TOOLS:
            return None

        if not result_str or len(result_str) < 50:
            return None

        key = self._make_key(tool_name, args)
        content_hash = hashlib.sha256(result_str.encode("utf-8")).hexdigest()[:12]

        if key in self._cache:
            prev_hash, prev_gen = self._cache[key]
            if prev_hash == content_hash and prev_gen == self._generation:
                self._cache.move_to_end(key)
                return f"[Data unchanged since previous fetch in this cycle (gen {self._generation}). Refer to earlier tool observation.]"
            del self._cache[key]
        elif len(self._cache) >= self._maxsize:
            self._cache.popitem(last=False)

        self._cache[key] = (content_hash, self._generation)
        return None

    def invalidate_on_compaction(self) -> None:
        """Increments generation counter and clears cached results after context compaction."""
        self._generation += 1
        self._cache.clear()
        logger.debug(f"[DataDedup] Cache invalidated for context compaction (generation={self._generation}).")
