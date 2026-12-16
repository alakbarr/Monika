"""Single source of truth (SSOT) for fail-closed paper/dry-run mode resolution."""

from __future__ import annotations

from typing import Any

from monika.core.config.trading_mode import resolve_trading_mode


def resolve_paper_trading_enabled(settings: Any, dry_run: bool = False) -> bool:
    """Resolve whether execution must run in paper/dry-run mode.

    Always fails closed to ``True`` (paper mode) when settings are missing,
    malformed, conflicting, or contain invalid types, or when ``dry_run=True``.
    """
    return resolve_trading_mode(settings, dry_run=dry_run).is_paper
