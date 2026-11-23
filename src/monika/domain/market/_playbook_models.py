"""
Empirical Playbook Specifications, Signals, Reports, and In-Memory Registry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache

logger = logging.getLogger("monika.domain.market.playbook_screener")


@dataclass
class PlaybookSpec:
    """Formal specification of an empirical trading playbook."""

    name: str
    symbol: str
    regime: str
    timeframe: str
    min_rr: float
    profit_factor: float
    win_rate: float
    sharpe_ratio: float
    max_drawdown_pct: float
    sl_atr_mult: float = 1.5
    tp_atr_mult: float = 3.0
    max_hold_bars: int = 24
    description: str = ""
    status: str = "active"
    file_path: Optional[Path] = None
    legacy_unvalidated: bool = False
    legacy_t_statistic: Optional[float] = None


@dataclass
class PlaybookTriggerSignal:
    """Deterministic trade signal emitted by an empirical playbook."""

    playbook_name: str
    symbol: str
    direction: str  # "BUY" or "SELL"
    entry_price: float
    sl_price: float
    tp_price: float
    sl_distance: float
    tp_distance: float
    rr_ratio: float
    max_hold_bars: int
    historical_pf: float
    historical_win_rate: float
    historical_sharpe: float
    historical_max_dd: float
    trigger_reasons: List[str]
    macro_alignment: str = "NEUTRAL"  # "ALIGNED", "NEUTRAL", or "OPPOSED"
    confidence: float = 0.75
    legacy_unvalidated: bool = False


@dataclass
class PlaybookScreeningReport:
    """Structured report returned by the Playbook Screener."""

    symbol: str
    evaluated_at: datetime
    active_signals: List[PlaybookTriggerSignal] = field(default_factory=list)
    monitoring_playbooks: List[Dict[str, str]] = field(default_factory=list)
    cooldown_playbooks: List[str] = field(default_factory=list)
    total_evaluated: int = 0
    legacy_unvalidated_count: int = 0

    def format_for_prompt(self) -> str:
        """Format screening result as a concise, high-confluence prompt card for LLM."""
        lines = [
            f"-- QUANTITATIVE PLAYBOOK SIGNAL SCREENER ({self.symbol}) --",
            f"Evaluated: {self.total_evaluated} Empirical Playbooks | UTC Time: {self.evaluated_at.strftime('%Y-%m-%d %H:%M UTC')}",
            "",
        ]
        if self.legacy_unvalidated_count > 0:
            lines.append(
                f"[LEGACY UNVALIDATED STATISTICAL PRIOR] {self.legacy_unvalidated_count}/{self.total_evaluated} "
                "catalog playbooks carry unvalidated in-sample priors (do NOT treat historical PF/WR as live certainty)."
            )
            lines.append("")

        if self.cooldown_playbooks:
            lines.append(f"[COOLDOWN / CIRCUIT-BREAKER] {', '.join(self.cooldown_playbooks)}")
            lines.append("  (Temporarily suppressed due to 3 consecutive losses; undergoing 48h revalidation)")
            lines.append("")

        if self.active_signals:
            for sig in self.active_signals:
                lines.append(f"[TRIGGERED: {sig.playbook_name.upper()}]")
                lines.append(
                    f"  * Direction: {sig.direction} | Macro Alignment: {sig.macro_alignment} | Confidence: {sig.confidence:.2f}"
                )
                sharpe_label = (
                    f"Sharpe {sig.historical_sharpe:.2f}"
                    if sig.historical_sharpe > 0.0 and not sig.legacy_unvalidated
                    else "Sharpe N/A (legacy in-sample prior)"
                )
                lines.append(
                    f"  * Empirical Prior: PF {sig.historical_pf:.2f} | WinRate {sig.historical_win_rate:.1%} | "
                    f"{sharpe_label} | Max DD {sig.historical_max_dd:.1f}%"
                )
                if sig.legacy_unvalidated:
                    lines.append(
                        "  * [LEGACY UNVALIDATED STATISTICAL PRIOR] Historical in-sample stats ONLY (not walk-forward / "
                        "live-validated); require independent current SMC & RiskGate confirmation."
                    )
                lines.append("  * Trigger Conditions Met:")
                for r in sig.trigger_reasons:
                    lines.append(f"    - {r}")
                lines.append("  * Calibrated Order Invariants:")
                lines.append(f"    - Entry: {sig.entry_price}")
                lines.append(f"    - Stop-Loss: {sig.sl_price} (Buffer: {sig.sl_distance:.4f} pts)")
                lines.append(f"    - Take-Profit: {sig.tp_price} (Target: {sig.tp_distance:.4f} pts)")
                lines.append(f"    - Contractual R:R: 1:{sig.rr_ratio:.2f} | Max Hold: {sig.max_hold_bars} H1 bars")
                lines.append(
                    f"  * ACTION DIRECTIVE: If validated by SMC/Orderflow, submit with playbook_id: '{sig.playbook_name}'."
                )
                lines.append("")
        else:
            lines.append(
                f"[INACTIVE] All {self.total_evaluated} empirical playbooks currently inactive (conditions or session window unmet)."
            )
            lines.append("  Directive: Proceed with universal SMC/ICT structure or submit WAIT if no confluence.")
            lines.append("")

        if self.monitoring_playbooks:
            lines.append("-- NEARBY PLAYBOOKS IN MONITORING --")
            for mon in self.monitoring_playbooks[:3]:
                lines.append(f"  * {mon.get('name', 'Unknown')}: {mon.get('status', 'Monitoring')}")
            lines.append("")

        lines.append("-- END PLAYBOOK SCREENER --")
        return "\n".join(lines)


class PlaybookRepositoryProtocol(Protocol):
    """Protocol for empirical playbook persistence and catalog loading."""

    def get_playbooks_dir(self) -> Path: ...
    def set_playbooks_dir(self, custom_dir: Path) -> None: ...
    def load_playbooks_for_symbol(self, symbol: str) -> List[PlaybookSpec]: ...
    def load_reserve_playbooks(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def parse_playbook_file(self, path: Path, expected_symbol: str) -> Optional[PlaybookSpec]: ...


_DEFAULT_PLAYBOOK_REPO_FACTORY: Optional[Callable[[], PlaybookRepositoryProtocol]] = None


class PlaybookRegistry:
    """In-memory registry and resolver for empirical playbook specifications."""

    _cached_specs: BoundedLRUCache[str, List[PlaybookSpec]] = BoundedLRUCache(maxsize=200, default_ttl_seconds=3600.0)
    _repository: Optional[PlaybookRepositoryProtocol] = None

    @classmethod
    def register_default_repository_factory(cls, factory: Callable[[], PlaybookRepositoryProtocol]) -> None:
        """Register the default infrastructure repository factory."""
        global _DEFAULT_PLAYBOOK_REPO_FACTORY
        _DEFAULT_PLAYBOOK_REPO_FACTORY = factory

    @classmethod
    def set_repository(cls, repo: Optional[PlaybookRepositoryProtocol]) -> None:
        """Set the active playbook repository adapter."""
        cls._repository = repo
        cls._cached_specs.clear()

    @classmethod
    def get_repository(cls) -> Optional[PlaybookRepositoryProtocol]:
        """Get the active repository from instance, registered factory, or domain port."""
        global _DEFAULT_PLAYBOOK_REPO_FACTORY
        if cls._repository is None:
            if _DEFAULT_PLAYBOOK_REPO_FACTORY is not None:
                cls._repository = _DEFAULT_PLAYBOOK_REPO_FACTORY()
            else:
                from monika.domain.ports import get_default_playbook_catalog_repository

                cls._repository = get_default_playbook_catalog_repository()
        return cls._repository

    @classmethod
    def register_specs(cls, symbol: str, specs: List[PlaybookSpec]) -> None:
        """Explicitly register in-memory specs for a symbol (testing/mocking)."""
        cls._cached_specs.put(symbol.strip().upper(), list(specs))

    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached playbook specifications."""
        cls._cached_specs.clear()

    @classmethod
    def get_playbooks_dir(cls) -> Path:
        """Resolve the playbooks directory path via repository."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.get_playbooks_dir()
        raise RuntimeError("PlaybookCatalogPort repository not configured in domain port registry")

    @classmethod
    def set_playbooks_dir(cls, custom_dir: Path) -> None:
        """Explicitly override directory for testing via repository."""
        repo = cls.get_repository()
        if repo is not None:
            repo.set_playbooks_dir(custom_dir)
        cls._cached_specs.clear()

    @classmethod
    def load_playbooks_for_symbol(cls, symbol: str) -> List[PlaybookSpec]:
        """Load and cache all playbook specifications for a given symbol."""
        sym_clean = symbol.strip().upper()
        cached = cls._cached_specs.get(sym_clean)
        if cached is not None:
            return cached

        repo = cls.get_repository()
        if repo is not None:
            specs = repo.load_playbooks_for_symbol(sym_clean)
            cls._cached_specs.put(sym_clean, specs)
            return specs

        logger.warning(f"No PlaybookRepository configured; cannot load playbooks for {sym_clean}.")
        return []

    @classmethod
    def load_reserve_playbooks(cls, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Load quantitative reserve playbooks via repository."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.load_reserve_playbooks(symbol)
        return []

    @classmethod
    def _parse_playbook_file(cls, path: Path, expected_symbol: str) -> Optional[PlaybookSpec]:
        """Delegate parsing to repository if available."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.parse_playbook_file(path, expected_symbol)
        return None
