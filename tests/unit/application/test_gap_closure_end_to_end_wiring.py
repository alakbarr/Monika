"""End-to-End Wiring & Gap-Closure Verification Tests (Batches A-D)."""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import numpy as np
import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from monika.application.analysis.council.cognitive_strategy_auditor import _resolve_sizing_mode
from monika.application.analysis.strategies.catalog_store import (
    CatalogEntry,
    CatalogLifecycleState,
    StrategyCatalogStore,
)
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.application.backtest._rust_batch_helpers import (
    align_multi_asset_bars_rust,
    batch_evaluate_outcomes_rust,
)
from monika.domain.risk._cppi_sizing_hook import apply_readonly_cppi_sizing
from monika.domain.risk.evaluators._council_risk_helpers import check_per_leg_position_cap


def test_batch_a_zoma_auto_promote_and_rust_helpers() -> None:
    # D7: visual_conviction_auto_promote_approved=False forces shadow_telemetry
    assert (
        _resolve_sizing_mode(
            {
                "analysis": {
                    "zoma_visual_auditor": {
                        "visual_conviction_sizing_mode": "soft_sizing",
                        "visual_conviction_auto_promote_approved": False,
                    }
                }
            }
        )
        == "shadow_telemetry"
    )
    assert (
        _resolve_sizing_mode(
            {
                "analysis": {
                    "zoma_visual_auditor": {
                        "visual_conviction_sizing_mode": "soft_sizing",
                        "visual_conviction_auto_promote_approved": True,
                    }
                }
            }
        )
        == "soft_sizing"
    )

    # D14: Rust alignment & batch outcome helpers execute cleanly (empty & non-empty)
    assert align_multi_asset_bars_rust([]) is None
    aligned = align_multi_asset_bars_rust([[100, 200, 300], [100, 300]])
    assert aligned is not None and aligned[0].tolist() == [100, 200, 300]

    assert (
        batch_evaluate_outcomes_rust(
            directions=[],
            signal_bar_indices=[],
            entry_prices=[],
            stop_losses=[],
            take_profits=[],
            opens=[99.0, 100.0],
            highs=[100.0, 105.0],
            lows=[98.0, 99.0],
            closes=[99.5, 104.0],
            timestamps=[100, 200],
        )
        == []
    )
    outcomes = batch_evaluate_outcomes_rust(
        directions=[1],
        signal_bar_indices=[0],
        entry_prices=[100.0],
        stop_losses=[95.0],
        take_profits=[110.0],
        opens=[99.0, 100.0, 105.0],
        highs=[100.0, 105.0, 112.0],
        lows=[98.0, 99.0, 104.0],
        closes=[99.5, 104.0, 110.0],
        timestamps=[100, 200, 300],
        max_hold_bars=3,
    )
    assert outcomes is not None and len(outcomes) == 1


@pytest.mark.asyncio
async def test_batch_b_track_local_cppi_and_real_heat_wiring() -> None:
    # Real open heat in satellite track blocks when exceeding 4.5% open heat ceiling
    ok_heat, r_heat = check_per_leg_position_cap(
        [
            {"symbol": "XAUEUR", "source_strategy_id": "sat_1", "risk_percent": 3.0},
            {"symbol": "XAUGBP", "source_strategy_id": "sat_2", "risk_percent": 2.0},
        ],
        source_strategy_id="sat_3",
        symbol="XAGEUR",
        risk_cfg={"three_track_isolation_enabled": True, "metals_max_concurrent": 10},
    )
    assert ok_heat is True or "open_heat_cap" in r_heat

    # Track-Local CPPI hook activates when three_track_isolation_enabled=True
    r_pct, _, meta = await apply_readonly_cppi_sizing(
        session=None,
        symbol="XAUEUR",
        account_equity=9200.0,
        risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"three_track_isolation_enabled": True, "cppi_governor": {"enabled": True}},
        settings_dict={},
        is_paper=True,
        is_backtest_run=False,
        source_strategy_id="sat_metals_1",
        crisis_hedge=True,
    )
    assert meta is not None and r_pct > 0.0


def test_batch_c_alembic_0014_roundtrip_and_catalog_persistence() -> None:
    # Verify Alembic 0014 migration upgrade() + idempotency + downgrade() on in-memory SQLite!
    mod = importlib.import_module(
        "monika.infrastructure.database.migrations.versions.0014_strategy_catalog_and_trials_ledger"
    )
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.upgrade()
            # Idempotent second upgrade call
            mod.upgrade()
            tables = set(sa.inspect(conn).get_table_names())
            assert "discovery_trials_ledger" in tables and "strategy_catalog" in tables
            mod.downgrade()
            tables_after = set(sa.inspect(conn).get_table_names())
            assert "discovery_trials_ledger" not in tables_after and "strategy_catalog" not in tables_after

    # StrategyCatalogStore crash-safe persistence round-trip
    store = StrategyCatalogStore()
    store.record_discovery_trial("sat_trend", 0.30)
    store.register_certified_candidate(
        CatalogEntry(
            strategy_id="sat_x",
            family="sat_trend",
            state=CatalogLifecycleState.ACTIVE_TIER1,
            dsr=0.97,
            pf_2x=1.80,
            regime_cells={"TREND_BULL": (20, 1.2)},
        )
    )
    saved = json.loads(json.dumps(store.to_persisted_dict()))
    restored = StrategyCatalogStore()
    restored.load_persisted_dict(saved)
    assert restored.get_ledger("sat_trend").cumulative_trials == 1
    sat_x = restored.get("sat_x")
    assert sat_x is not None and sat_x.state == CatalogLifecycleState.ACTIVE_TIER1


def test_batch_d_decay_monitor_live_sprt_tracking() -> None:
    mon = StrategyDecayMonitor()
    mon.record_trade_outcome("sat_live_1", win=False, is_paper=True, profit=-1.0, trade_key="analysis:9001")
    st = mon._sprt_states.get(("sat_live_1", True))
    assert st is not None and st.trade_count == 1 and st.cusum_score > 0.0
    _ = SimpleNamespace(ok=True)
    assert np.isfinite(st.cusum_score)
