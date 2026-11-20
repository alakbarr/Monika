"""Single source of truth (SSOT) for fail-closed paper/dry-run mode resolution."""

from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger("TradingAgent.Domain.Risk.ModeResolver")


def _extract_enabled_flag(raw_value: Any, source_path: str) -> bool:
    """Resolve a paper_trading config node, failing closed to True on invalid types."""
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, Mapping):
        if "enabled" not in raw_value or raw_value["enabled"] is None:
            return True
        enabled = raw_value["enabled"]
        if isinstance(enabled, bool):
            return enabled
        logger.warning(
            "Invalid non-bool type (%s) for %s.enabled; failing closed to paper_trading=True",
            type(enabled).__name__,
            source_path,
        )
        return True
    logger.warning(
        "Invalid non-bool/non-mapping type (%s) for %s; failing closed to paper_trading=True",
        type(raw_value).__name__,
        source_path,
    )
    return True


def resolve_paper_trading_enabled(settings: Any, dry_run: bool = False) -> bool:
    """Resolve whether execution must run in paper/dry-run mode.

    Always fails closed to ``True`` (paper mode) when settings are missing,
    malformed, or contain invalid types, or when ``dry_run=True``.
    """
    if bool(dry_run):
        return True
    if not isinstance(settings, Mapping):
        if settings is not None:
            logger.warning(
                "Invalid settings type (%s) in resolve_paper_trading_enabled; failing closed to True",
                type(settings).__name__,
            )
        return True

    trading_cfg = settings.get("trading")
    if isinstance(trading_cfg, Mapping) and "paper_trading" in trading_cfg:
        paper_cfg = trading_cfg.get("paper_trading")
        if paper_cfg is not None:
            return _extract_enabled_flag(paper_cfg, "trading.paper_trading")

    if "paper_trading" in settings:
        root_pt = settings.get("paper_trading")
        if root_pt is not None:
            return _extract_enabled_flag(root_pt, "paper_trading")

    return True
