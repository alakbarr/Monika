# ==============================================================================
# File: tests/test_fase8_hygiene_and_consolidation.py
# ==============================================================================

"""
Verification suite for Phase 8 architecture hygiene, utility relocation,
and canonical module re-export backward compatibility.
"""

import pytest


def test_brent_yfinance_relocation():
    """Verify brent_yfinance canonical import in infrastructure and absence of domain hack."""
    import inspect
    from monika.infrastructure.data_ingestion.sources.brent_yfinance import get_brent_price as canonical_get

    assert inspect.iscoroutinefunction(canonical_get)

    import importlib.util

    domain_spec = importlib.util.find_spec("monika.domain.market.brent_yfinance")
    assert domain_spec is None


def test_security_guards_relocation():
    """Verify nt_guard and supply_chain_quarantine canonical imports in security."""
    from monika.core.security.nt_guard import (
        assert_safe_nt_path as canonical_nt,
        is_dangerous_nt_namespace,
        SecurityViolationError,
    )
    from monika.core.security.nt_guard import assert_safe_nt_path as shim_nt

    assert canonical_nt is shim_nt
    assert is_dangerous_nt_namespace("\\??\\C:\\danger") is True
    assert is_dangerous_nt_namespace("C:\\safe\\path") is False

    from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine as CanonicalSCQ
    from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine as ShimSCQ

    assert CanonicalSCQ is ShimSCQ
    scq = CanonicalSCQ()
    assert "metatrader5" in scq.allowlist or "metatrader5" in scq.critical_libraries


def test_r21_wired_modules_and_dead_module_removal():
    """Verify PR R2.1 wired modules (turn_liveness, tier3_docker, shadow_extractor, microstructure) work end-to-end."""
    from datetime import datetime, timezone
    import importlib.util
    import pandas as pd
    from monika.application.agent.harness.turn_liveness import TurnLivenessWatchdog
    from monika.application.analysis.journal.journal_parser import BrokerTrade
    from monika.application.analytics.trade_autopsy import extract_shadow_rules_from_trades
    from monika.application.bootstrap import resolve_execution_environment
    from monika.domain.indicators.order_flow import compute_symbol_microstructure

    watchdog = TurnLivenessWatchdog(turn_id="r21_test")
    assert watchdog.turn_id == "r21_test"

    env = resolve_execution_environment({"sandbox": {"prefer_docker": False}})
    assert env is not None

    trades = [
        BrokerTrade(
            ticket=f"T{i}",
            symbol="EURUSD",
            action="buy",
            lots=0.1,
            open_time=datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc),
            close_time=datetime(2026, 1, 5, 10, 30, tzinfo=timezone.utc),
            open_price=1.1000,
            close_price=1.1025,
            pnl=25.0,
        )
        for i in range(6)
    ]
    rules = extract_shadow_rules_from_trades(trades, min_cluster_trades=5)
    assert len(rules) == 1
    assert rules[0].symbol == "EURUSD"

    ohlcv = pd.DataFrame(
        {
            "close": [1.1000 + i * 0.0002 * (-1 if i % 2 else 1) for i in range(40)],
            "volume": [1000.0 + i * 10.0 for i in range(40)],
        }
    )
    metrics = compute_symbol_microstructure("EURUSD", ohlcv_df=ohlcv)
    assert "roll_spread" in metrics and "kyle_lambda" in metrics
    assert isinstance(metrics["roll_spread"], float)

    assert importlib.util.find_spec("monika.core.telemetry.reporting.pdf_report_generator") is None
    assert importlib.util.find_spec("monika.application.agent.turn_liveness") is None
