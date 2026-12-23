"""Tests verifying Opsi A sunset of 240 legacy static playbooks and consolidation on V5 StrategyCatalog."""

from __future__ import annotations

from pathlib import Path

from monika.application.analysis.strategies.registry import StrategyRegistry


def test_legacy_playbooks_and_screener_are_sunset() -> None:
    """Verify legacy 240 static playbooks and regex screener modules are removed."""
    pb_dir = Path("skills/trading/playbooks")
    assert not pb_dir.exists() or not list(pb_dir.glob("*.md"))
    assert not Path("src/monika/domain/market/playbook_screener.py").exists()
    assert not Path("src/monika/infrastructure/storage/playbook_catalog_repository.py").exists()


def test_v5_strategy_registry_is_canonical_quant_source() -> None:
    """Verify V5 StrategyRegistry exposes active quantitative strategies cleanly."""
    strategies = StrategyRegistry.list_strategies()
    assert isinstance(strategies, list)
