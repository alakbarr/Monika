"""
Unit tests for Autonomous Alpha Discovery Scheduler.
Verifies hypothesis generation, Walk-Forward validation vetting,
WFE threshold filtering (>0.60), and proposal persistence.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from monika.application.scheduler.alpha_discovery_scheduler import (
    AlphaDiscoveryScheduler,
    AlphaHypothesis,
)


@pytest.fixture(autouse=True)
def _ensure_builtin_strategies_registered():
    """Guarantee builtin strategies (e.g. btc_donchian_breakout) stay registered across xdist orderings."""
    from monika.application.analysis.strategies import load_all_strategies

    load_all_strategies()


@pytest.fixture
def mock_settings():
    return {
        "trading": {
            "asset_universe": ["XAUUSD", "EURUSD"],
            "edge_strategy": {
                "xau_trend_engine": {"ema_fast": 20, "ema_slow": 50},
                "trend_trailing": {"sl_atr_multiplier": 1.5, "tp_sl_multiplier": 2.0},
            },
        },
        "alpha_discovery": {
            "min_oos_trades": 3,
        },
    }


def test_generate_hypotheses(mock_settings):
    """Verify scheduler generates diverse parameter permutations for configured universe."""
    scheduler = AlphaDiscoveryScheduler(settings=mock_settings)
    hypotheses = scheduler.generate_hypotheses()

    assert len(hypotheses) > 0
    symbols = {h.symbol for h in hypotheses}
    assert "XAUUSD" in symbols
    assert "EURUSD" in symbols

    # Check diverse strategy types generated
    strat_types = {h.strategy_type for h in hypotheses}
    assert any("trend" in st or "donchian" in st for st in strat_types)
    assert any("sweep" in st for st in strat_types)


@pytest.mark.asyncio
async def test_evaluate_hypothesis_qualified(mock_settings):
    """Verify hypothesis with WFE > 0.60 and positive OOS Sharpe is qualified and persisted."""
    scheduler = AlphaDiscoveryScheduler(
        settings=mock_settings,
        min_wfe=0.60,
        min_oos_sharpe=0.50,
    )

    hypothesis = AlphaHypothesis(
        hypothesis_id="hyp_test_qualified",
        name="Test Donchian 20",
        strategy_type="btc_donchian_breakout",
        symbol="BTCUSD",
        parameters={"donchian_period": 20},
        description="Test breakout",
    )

    mock_harness_result = {
        "passed": True,
        "overall_wfe": 0.72,
        "aggregate_is_sharpe": 1.8,
        "aggregate_oos_sharpe": 1.2,
        "dsr": 0.75,
        "total_oos_trades": 15,
        "oos_win_rate_pct": 60.0,
        "alpha_validation": MagicMock(passed=True, details="No directional bias, passed cost stress"),
        "all_oos_trades": [
            MagicMock(pnl_pct=1.5),
            MagicMock(pnl_pct=-0.5),
            MagicMock(pnl_pct=2.0),
        ],
    }

    persisted_keys: list[str] = []

    from monika.core.container import get_container
    from monika.infrastructure.database.repositories.scheduler_research_repository import (
        SqlAlchemySchedulerResearchRepository,
    )

    class _SessionCtx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *_args):
            return False

    class _FakeResearchStore(SqlAlchemySchedulerResearchRepository):
        def open_tx(self, *, read_only: bool = False):
            return _SessionCtx()

        async def upsert_system_config(self, key: str, value: str, tx=None) -> None:
            persisted_keys.append(key)

        async def add_activity_log(self, **kwargs) -> None:
            return None

        async def commit_tx(self, tx=None) -> None:
            return None

    from monika.application.analysis.strategies.registry import StrategyRegistry

    StrategyRegistry._ensure_loaded()
    get_container().register_instance("scheduler_research_store", _FakeResearchStore())

    with (
        patch(
            "monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness"
        ) as mock_harness_cls,
    ):
        mock_instance = MagicMock()
        mock_instance.run_walk_forward = AsyncMock(return_value=mock_harness_result)
        mock_instance.generate_markdown_report = MagicMock(return_value="# Mock WFO Report")
        mock_harness_cls.return_value = mock_instance

        proposal = await scheduler.evaluate_hypothesis(hypothesis)

        assert proposal is not None
        assert mock_harness_cls.call_args.kwargs.get("strategy_params") == {"donchian_period": 20}
        assert mock_harness_cls.call_args.kwargs.get("symbol") == "BTCUSD"
        assert proposal.overall_wfe == 0.72
        assert proposal.aggregate_oos_sharpe == 1.2
        assert proposal.is_overfit is False
        assert proposal.status == "PROPOSED"
        assert len(scheduler.candidate_proposals) == 1
        assert f"candidate_alpha_{proposal.proposal_id}" in persisted_keys


@pytest.mark.asyncio
async def test_evaluate_hypothesis_rejected_low_wfe(mock_settings):
    """Verify hypothesis with WFE < 0.60 is rejected."""
    scheduler = AlphaDiscoveryScheduler(
        settings=mock_settings,
        min_wfe=0.60,
        min_oos_sharpe=0.50,
    )

    hypothesis = AlphaHypothesis(
        hypothesis_id="hyp_test_rejected",
        name="Test Degraded Strategy",
        strategy_type="trend_trailing",
        symbol="EURUSD",
        parameters={"sl_atr_multiplier": 1.0},
        description="Fails out of sample",
    )

    mock_harness_result = {
        "passed": False,
        "overall_wfe": 0.41,  # < 0.60 FAIL
        "aggregate_is_sharpe": 2.1,
        "aggregate_oos_sharpe": 0.3,
        "dsr": 0.35,
        "total_oos_trades": 10,
        "oos_win_rate_pct": 40.0,
        "alpha_validation": MagicMock(passed=False, details="Fails WFE and Sharpe threshold"),
        "all_oos_trades": [
            MagicMock(pnl_pct=-1.5),
            MagicMock(pnl_pct=-0.5),
            MagicMock(pnl_pct=0.2),
        ],
    }

    with patch(
        "monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness"
    ) as mock_harness_cls:
        mock_instance = MagicMock()
        mock_instance.run_walk_forward = AsyncMock(return_value=mock_harness_result)
        mock_harness_cls.return_value = mock_instance

        proposal = await scheduler.evaluate_hypothesis(hypothesis)

        assert proposal is None
        assert len(scheduler.candidate_proposals) == 0


@pytest.mark.asyncio
async def test_run_discovery_cycle(mock_settings):
    """Verify run_discovery_cycle processes a batch of hypotheses without duplication."""
    scheduler = AlphaDiscoveryScheduler(settings=mock_settings)

    mock_harness_result = {
        "passed": True,
        "overall_wfe": 0.68,
        "aggregate_is_sharpe": 1.5,
        "aggregate_oos_sharpe": 0.9,
        "dsr": 0.65,
        "total_oos_trades": 8,
        "oos_win_rate_pct": 58.0,
        "alpha_validation": MagicMock(passed=True, details="Passed"),
        "all_oos_trades": [
            MagicMock(pnl_pct=1.0),
            MagicMock(pnl_pct=0.5),
            MagicMock(pnl_pct=-0.2),
        ],
    }

    from monika.core.container import get_container
    from monika.infrastructure.database.repositories.scheduler_research_repository import (
        SqlAlchemySchedulerResearchRepository,
    )

    class _SessionCtx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *_args):
            return False

    class _FakeResearchStore(SqlAlchemySchedulerResearchRepository):
        def open_tx(self, *, read_only: bool = False):
            return _SessionCtx()

        async def upsert_system_config(self, key: str, value: str, tx=None) -> None:
            return None

        async def add_activity_log(self, **kwargs) -> None:
            return None

        async def commit_tx(self, tx=None) -> None:
            return None

    from monika.application.analysis.strategies.registry import StrategyRegistry

    StrategyRegistry._ensure_loaded()
    get_container().register_instance("scheduler_research_store", _FakeResearchStore())

    with patch(
        "monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness"
    ) as mock_harness_cls:
        mock_instance = MagicMock()
        mock_instance.run_walk_forward = AsyncMock(return_value=mock_harness_result)
        mock_instance.generate_markdown_report = MagicMock(return_value="# Report")
        mock_harness_cls.return_value = mock_instance

        found = await scheduler.run_discovery_cycle(max_evaluations=3)

        assert len(found) == 3
        assert len(scheduler._evaluated_hypothesis_ids) == 3


def test_alpha_discovery_config_parsing():
    """Verify AlphaDiscoveryScheduler parses settings from alpha_discovery section."""
    custom_settings = {
        "alpha_discovery": {
            "enabled": False,
            "interval_hours": 12.0,
            "lookback_days": 180,
            "is_window_days": 90,
            "oos_window_days": 30,
            "step_days": 30,
            "min_wfe": 0.70,
            "min_oos_sharpe": 0.80,
            "max_drawdown_limit": 15.0,
        }
    }
    scheduler = AlphaDiscoveryScheduler(settings=custom_settings)
    assert scheduler.enabled is False
    assert scheduler.interval_hours == 12.0
    assert scheduler.lookback_days == 180
    assert scheduler.is_window_days == 90
    assert scheduler.oos_window_days == 30
    assert scheduler.step_days == 30
    assert scheduler.min_wfe == 0.70
    assert scheduler.min_oos_sharpe == 0.80
    assert scheduler.max_drawdown_limit == 15.0


@pytest.mark.asyncio
async def test_alpha_discovery_disabled_start():
    """Verify start() exits immediately when enabled=False."""
    settings = {"alpha_discovery": {"enabled": False}}
    scheduler = AlphaDiscoveryScheduler(settings=settings)
    assert scheduler.enabled is False
    # Calling start should return immediately without blocking
    await scheduler.start()
    assert scheduler._running is False


@pytest.mark.asyncio
async def test_evaluate_hypothesis_rejected_high_drawdown(mock_settings):
    """Verify hypothesis with excellent WFE but excessive drawdown (> max_drawdown_limit) is rejected."""
    scheduler = AlphaDiscoveryScheduler(
        settings=mock_settings,
        min_wfe=0.60,
        min_oos_sharpe=0.50,
    )
    scheduler.max_drawdown_limit = 20.0

    hypothesis = AlphaHypothesis(
        hypothesis_id="hyp_test_high_dd",
        name="Test High Drawdown Strategy",
        strategy_type="btc_donchian_breakout",
        symbol="BTCUSD",
        parameters={"donchian_period": 20},
        description="High Sharpe but deep drawdown",
    )

    # Stitched trades that result in a 28.5% drawdown
    mock_harness_result = {
        "passed": True,
        "overall_wfe": 0.75,
        "aggregate_is_sharpe": 2.0,
        "aggregate_oos_sharpe": 1.5,
        "dsr": 0.70,
        "total_oos_trades": 10,
        "oos_win_rate_pct": 60.0,
        "alpha_validation": MagicMock(passed=True, details="Passed"),
        "all_oos_trades": [
            MagicMock(pnl_pct=10.0),
            MagicMock(pnl_pct=-28.5),
            MagicMock(pnl_pct=5.0),
        ],
    }

    with patch(
        "monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness"
    ) as mock_harness_cls:
        mock_instance = MagicMock()
        mock_instance.run_walk_forward = AsyncMock(return_value=mock_harness_result)
        mock_harness_cls.return_value = mock_instance

        proposal = await scheduler.evaluate_hypothesis(hypothesis)

        assert proposal is None, "Hypothesis with MaxDD 28.5% > 20.0% limit must be rejected"
        assert len(scheduler.candidate_proposals) == 0


@pytest.mark.asyncio
async def test_evaluate_hypothesis_plateau_failure_preserves_parameters(mock_settings):
    """Verify that when Plateau optimizer fails (score=0.0 / not found),
    hypothesis.parameters are NOT overwritten with fallback random parameters."""
    scheduler = AlphaDiscoveryScheduler(
        settings=mock_settings,
        min_wfe=0.60,
        min_oos_sharpe=0.50,
    )

    hypothesis = AlphaHypothesis(
        hypothesis_id="hyp_test_plateau_fail",
        name="Test Donchian Plateau Fail",
        strategy_type="btc_donchian_breakout",
        symbol="BTCUSD",
        parameters={"donchian_period": 20, "volume_zscore_min": 1.5, "size_multiplier": 0.8},
        description="Test breakout plateau preservation",
    )

    mock_harness_result = {
        "passed": False,
        "overall_wfe": 0.1,
        "aggregate_is_sharpe": -0.5,
        "aggregate_oos_sharpe": -0.5,
        "dsr": 0.0,
        "total_oos_trades": 5,
        "oos_win_rate_pct": 20.0,
        "alpha_validation": MagicMock(passed=False),
        "all_oos_trades": [],
    }

    from monika.application.analysis.calculators.quant_plateau_optimizer import PlateauOptimizationResult

    # Simulate plateau optimizer failing to find any robust plateau (score=0.0)
    failed_opt_result = PlateauOptimizationResult(
        best_params={"donchian_period": 38, "volume_zscore_min": 2.4, "size_multiplier": 0.5},
        best_plateau_score=0.0,
        center_sharpe=0.0,
        neighbor_mean_sharpe=0.0,
        neighbor_std_sharpe=0.0,
        total_evaluations=12,
        dsr_score=0.0,
        is_plateau_stable=False,
    )

    with (
        patch(
            "monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness"
        ) as mock_harness_cls,
        patch("monika.application.scheduler.alpha_discovery_scheduler.QuantPlateauOptimizer") as mock_opt_cls,
    ):
        mock_instance = MagicMock()
        mock_instance.fetch_historical_candles = AsyncMock(return_value=[{"time": 1, "close": 100}] * 200)
        mock_instance._run_simulation_on_candles = AsyncMock()
        mock_instance.run_walk_forward = AsyncMock(return_value=mock_harness_result)
        mock_harness_cls.return_value = mock_instance

        mock_optimizer_instance = MagicMock()
        mock_optimizer_instance.optimize = AsyncMock(return_value=failed_opt_result)
        mock_opt_cls.return_value = mock_optimizer_instance

        await scheduler.evaluate_hypothesis(hypothesis)

        # Hypothesis parameters must retain original values, NOT the fallback params
        assert hypothesis.parameters["donchian_period"] == 20
        assert hypothesis.parameters["volume_zscore_min"] == 1.5
        assert hypothesis.parameters["size_multiplier"] == 0.8


@pytest.mark.asyncio
async def test_alpha_discovery_skips_redundant_fold_plateau_opt_and_research_lock_reused(
    mock_settings, db_session, monkeypatch
):
    """When plateau pre-optimization ran, run_walk_forward receives param_specs=None; research lock is reused per loop."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as db_mod
    from monika.application.analysis.calculators.quant_plateau_optimizer import PlateauOptimizationResult
    from monika.application.scheduler.alpha_discovery_scheduler import get_research_compute_lock

    monkeypatch.setattr(
        db_mod,
        "AsyncSessionLocal",
        async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False),
    )

    lock1 = get_research_compute_lock()
    lock2 = get_research_compute_lock()
    assert lock1 is lock2

    scheduler = AlphaDiscoveryScheduler(settings=mock_settings, min_wfe=0.60, min_oos_sharpe=0.50)
    hypothesis = AlphaHypothesis(
        hypothesis_id="hyp_no_double_opt",
        name="Test No Double Plateau",
        strategy_type="donchian_breakout",
        symbol="BTCUSD",
        parameters={"donchian_period": 20},
        description="Avoid double plateau opt",
    )
    opt_result = PlateauOptimizationResult(
        best_params={"donchian_period": 24},
        best_plateau_score=0.9,
        center_sharpe=1.2,
        neighbor_mean_sharpe=1.1,
        neighbor_std_sharpe=0.1,
        total_evaluations=12,
        dsr_score=0.8,
        is_plateau_stable=True,
    )
    wf_kwargs_captured: list[dict] = []

    async def _capture_wf(**kwargs):
        wf_kwargs_captured.append(dict(kwargs))
        return {"passed": False, "overall_wfe": 0.1, "aggregate_is_sharpe": 0.0, "aggregate_oos_sharpe": 0.0}

    with (
        patch("monika.application.scheduler.alpha_discovery_scheduler.IsolatedStrategyBacktestHarness") as mock_h_cls,
        patch("monika.application.scheduler.alpha_discovery_scheduler.QuantPlateauOptimizer") as mock_opt_cls,
    ):
        mock_h = MagicMock()
        mock_h.fetch_historical_candles = AsyncMock(return_value=[{"time": 1, "close": 100}] * 200)
        mock_h._run_simulation_on_candles = AsyncMock()
        mock_h.run_walk_forward = AsyncMock(side_effect=_capture_wf)
        mock_h_cls.return_value = mock_h

        mock_opt = MagicMock()
        mock_opt.optimize = AsyncMock(return_value=opt_result)
        mock_opt_cls.return_value = mock_opt

        await scheduler.evaluate_hypothesis(hypothesis)

    assert len(wf_kwargs_captured) == 1
    assert wf_kwargs_captured[0]["param_specs"] is None
