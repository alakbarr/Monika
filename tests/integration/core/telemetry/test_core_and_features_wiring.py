"""
Comprehensive Wave 4 verification tests:
- Unit tests for all 6 F1-LOW-03 modules (agent_performance_monitor, paper_analytics,
  config/protocols, prompt_primitives, indicator_sanitizer, tool_response_validator)
- Behavioral regression fixes (confidence_calibrator, performance_reviewer, paper_tracker,
  trade_autopsy pruning, event_log tamper fail-closed, container cycles, paths traversal,
  pricing fail-closed, tearsheet weekday resampling, metrics_exporter zero-baseline,
  data_temporal_validator savepoint, run_card dynamic predicates, safe_subprocess_run env)
- End-to-end wiring checks for Active Features #1-#4 (StreamWriterLeaseCoordinator,
  OperatorFeedback REST API, TurnMarkerManager recovery/lifecycle, OTLPSpanExporter + Span)
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import pytest

from monika.application.analytics.agent_performance_monitor import (
    compute_agent_accuracy_report,
    compute_dynamic_escalation_threshold,
)
from monika.core.analytics.paper_analytics import aggregate_trade_statistics, calculate_equity_curve
from monika.application.analytics.paper_tracker import PaperTracker, _SL_UPDATED_AT
from monika.core.analytics.pricing import is_paid_model
from monika.application.analytics.trade_autopsy import MAX_AUTOPSY_ROWS, run_trade_autopsy
from monika.application.calibration.confidence_calibrator import apply_calibration_correction
from monika.core.config.protocols import (
    CredentialResolver,
    notify_config_listeners,
    register_config_listener,
    unregister_config_listener,
)
from monika.core.config.schemas import TradingAgentConfig
from monika.core.container import ServiceContainer
from monika.core.paths import resolve_config_path, resolve_data_path
from monika.core.platform import safe_subprocess_run
from monika.core.primitives.prompt_primitives import _flatten_system_prompt, estimate_tokens
from monika.core.primitives.turn_marker import TurnMarker, TurnMarkerManager
from monika.core.security.ssrf_guard import SSRFViolationError
from monika.core.streaming.streaming_lease import StreamWriterLeaseCoordinator
from monika.core.telemetry.metrics_exporter import MetricsCollector
from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator
from monika.core.telemetry.run_card import RunCardGenerator
from monika.core.telemetry.tracing.otlp_exporter import OTLPSpanExporter, global_otlp_exporter
from monika.core.telemetry.tracing.tracer import get_tracer
from monika.core.telemetry.trading_cycle_event_log import CycleEventType, TradingCycleEventLog, verify_chain_integrity
from monika.application.validation.data_temporal_validator import DataTemporalValidator
from monika.core.validation.indicator_sanitizer import safe_float
from monika.core.validation.tool_response_validator import ToolResponseValidator
from tests.conftest import create_mock_async_session


# ---------------------------------------------------------------------------
# F1-LOW-03 Unit Coverage for 6 core modules
# ---------------------------------------------------------------------------


def test_prompt_primitives_and_indicator_sanitizer_and_protocols():
    assert _flatten_system_prompt(None) == ""
    assert _flatten_system_prompt("hello") == "hello"
    assert _flatten_system_prompt({"text": "  block  "}) == "block"
    assert _flatten_system_prompt(["one", {"text": "two"}, ""]) == "one\n\ntwo"
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd" * 5) == 5

    assert safe_float(3.14) == pytest.approx(3.14)
    assert safe_float({"val": "2.5"}, default=0.0) == pytest.approx(2.5)
    assert safe_float(float("nan"), default=-1.0) == -1.0
    assert safe_float(float("inf"), default=-1.0) == -1.0
    assert safe_float("bad", default=0.5) == 0.5

    class _DummyResolver:
        base_cooldown_seconds = 10.0
        max_cooldown_seconds = 60.0

    assert isinstance(_DummyResolver(), CredentialResolver)
    seen: list[dict] = []

    def _listener(cfg: dict) -> None:
        seen.append(cfg)

    def _bad_listener(_cfg: dict) -> None:
        raise RuntimeError("boom")

    register_config_listener(_listener)
    register_config_listener(_bad_listener)
    try:
        notify_config_listeners({"k": 1})
        assert seen == [{"k": 1}]
    finally:
        unregister_config_listener(_listener)
        unregister_config_listener(_bad_listener)


def test_tool_response_validator_fail_closed_cases():
    ok_res, ok, err = ToolResponseValidator.validate_and_sanitize("get_vix", {"latest": {"close": 18.5}})
    assert ok is True and err == "" and ok_res["_validated"] is True

    _, nan_ok, nan_err = ToolResponseValidator.validate_and_sanitize("get_vix", {"latest": {"close": float("nan")}})
    assert nan_ok is False and "non-finite" in nan_err

    _, bool_ok, bool_err = ToolResponseValidator.validate_and_sanitize("get_vix", {"latest": {"close": True}})
    assert bool_ok is False and "invalid or missing" in bool_err

    _, missing_ok, miss_err = ToolResponseValidator.validate_and_sanitize("get_vix", {"latest": {}})
    assert missing_ok is False and "invalid or missing" in miss_err

    warn = ToolResponseValidator.build_error_context("get_vix", "out of range")
    assert "DATA QUALITY WARNING" in warn and "WAIT" in warn


def test_paper_analytics_aggregation_and_equity_curve():
    assert aggregate_trade_statistics([])["total_trades"] == 0
    assert calculate_equity_curve([]) == {}

    t0 = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
    rec1 = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        exit_reason="partial_tp",
        pnl_pct=2.0,
        opened_at=t0,
        closed_at=t0 + timedelta(hours=4),
    )
    # Naive closed_at to test ensure_utc protection
    rec2 = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        exit_reason="sl_hit",
        pnl_pct=-1.0,
        opened_at=t0 + timedelta(hours=5),
        closed_at=datetime(2026, 10, 1, 18, 0),
    )
    a1 = SimpleNamespace(confluence_score=8, priced_in_score=2)
    stats = aggregate_trade_statistics([(rec1, a1), (rec2, None)])
    assert stats["total_trades"] == 2
    assert stats["wins"] == 1
    assert stats["losses"] == 1
    assert stats["win_rate_market_pct"] == 50.0
    assert stats["total_pnl_pct"] == pytest.approx(1.0)
    assert stats["session_buckets"]["london_08_13"]["total"] >= 1

    curve = calculate_equity_curve([rec1, rec2], starting_equity=10000.0)
    assert curve["final_equity"] == pytest.approx(10098.0)
    assert curve["max_drawdown_pct"] > 0.0


@pytest.mark.asyncio
async def test_agent_performance_monitor_accuracy_and_escalation():
    now = datetime.now(UTC)
    brief = SimpleNamespace(
        id=1,
        generated_at=now - timedelta(hours=10),
        structured_json=json.dumps({"currency_bias": {"EUR": "bullish", "USD": "bearish"}, "confidence": 0.8}),
    )
    candles = [
        ("EURUSD", now - timedelta(hours=10), 1.0800),
        ("EURUSD", now - timedelta(hours=4), 1.0900),
    ]
    mock_session = create_mock_async_session()
    briefs_exec = MagicMock()
    briefs_exec.scalars.return_value.all.return_value = [brief]
    candles_exec = MagicMock()
    candles_exec.all.return_value = candles
    vix_exec = MagicMock()
    vix_exec.scalar_one_or_none.return_value = SimpleNamespace(close=32.0)

    mock_session.execute.side_effect = [briefs_exec, candles_exec]
    report = await compute_agent_accuracy_report(mock_session, days_back=7)
    assert report["stage1_bias_accuracy"]["total_checked"] == 2
    assert report["stage1_bias_accuracy"]["overall"] == 100.0

    mock_session.execute.side_effect = [vix_exec, briefs_exec, candles_exec]
    limit = await compute_dynamic_escalation_threshold(mock_session, base_limit=1)
    assert limit >= 3


# ---------------------------------------------------------------------------
# Wave 4 Bug & Security Hardening Verification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confidence_calibrator_raises_threshold_when_uncalibrated():
    mock_session = create_mock_async_session()
    mock_session.add = MagicMock()
    cfg_exec = MagicMock()
    cfg_exec.scalar_one_or_none.return_value = None
    override_exec = MagicMock()
    override_exec.scalar_one_or_none.return_value = None
    mock_session.execute.side_effect = [cfg_exec, override_exec]

    fake_res = {
        "status": "uncalibrated",
        "recommendation": "RAISE_THRESHOLD",
        "total_analyzed": 80,
        "ece": 0.18,
        "brier_score": 0.29,
        "platt_scaling": {"a": 1.0, "b": 0.0},
        "isotonic_pav_bins": [],
        "regime_models": {},
    }
    with patch(
        "monika.application.calibration.confidence_calibrator.compute_confidence_calibration", return_value=fake_res
    ):
        await apply_calibration_correction(mock_session, {"trading": {"auto_execute_min_confidence": 0.6}})

    added_keys = [call.args[0].key for call in mock_session.add.call_args_list]
    assert "calibration_model_params" in added_keys
    assert "auto_execute_min_confidence_override" in added_keys


@pytest.mark.asyncio
async def test_performance_reviewer_no_3_trade_fast_path_promotion():
    from monika.application.analytics.performance_reviewer import evaluate_candidate_lessons

    mock_session = create_mock_async_session()
    proposed = datetime.now(UTC) - timedelta(days=5)
    cand = MagicMock()
    cand.symbol = "EURUSD"
    cand.status = "shadow"
    cand.proposed_at = proposed
    cand.condition_tags = None
    cand.trigger_condition = None

    post_trades = [
        SimpleNamespace(
            symbol="EURUSD",
            status="closed",
            exit_reason="tp_hit",
            pnl_pct=1.2,
            closed_at=proposed + timedelta(hours=i + 1),
        )
        for i in range(3)
    ]
    cands_exec = MagicMock()
    cands_exec.scalars.return_value.all.return_value = [cand]
    post_exec = MagicMock()
    post_exec.scalars.return_value.all.return_value = post_trades
    mock_session.execute.side_effect = [cands_exec, post_exec]

    summary = await evaluate_candidate_lessons(mock_session)
    assert summary["promoted"] == 0
    assert summary["pending"] == 1
    assert cand.status == "shadow"


@pytest.mark.asyncio
async def test_paper_tracker_sl_namespace_isolation_and_autopsy_cap():
    tracker = PaperTracker(settings={"trading": {"paper_trading": {"enabled": True}}})
    mock_session = create_mock_async_session()
    pos_exec = MagicMock()
    pos_exec.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = pos_exec

    t1 = SimpleNamespace(id=5, analysis_id=6, stop_loss=1.08, trailing_override_json=None)
    t2 = SimpleNamespace(id=6, analysis_id=99, stop_loss=1.09, trailing_override_json=None)
    ts1 = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    ts2 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)

    await tracker._apply_trailing_sl_update(mock_session, t1, 1.082, ts1)
    await tracker._apply_trailing_sl_update(mock_session, t2, 1.092, ts2)
    assert _SL_UPDATED_AT[("trade", 5)] == ts1
    assert _SL_UPDATED_AT[("analysis", 6)] == ts1
    assert _SL_UPDATED_AT[("trade", 6)] == ts2

    # Verify trade_autopsy triggers bounded pruning query when patterns exist
    autopsy_session = create_mock_async_session()
    autopsy_session.add = MagicMock()
    trade = SimpleNamespace(
        id=42,
        symbol="EURUSD",
        analysis_id=10,
        pnl_pct=-1.0,
        exit_reason="sl_hit",
        holding_hours=0.5,
        opened_at=datetime(2026, 10, 1, 22, 0),  # naive datetime
    )
    analysis = SimpleNamespace(id=10, symbol="EURUSD", brief_id=None, confluence_factors_json=None)
    a_exec = MagicMock()
    a_exec.scalar_one_or_none.return_value = analysis
    vix_exec = MagicMock()
    vix_exec.scalar_one_or_none.return_value = SimpleNamespace(close=25.0)
    prune_exec = MagicMock()
    prune_exec.scalars.return_value.all.return_value = [
        f"autopsy_EURUSD_{i}" for i in range(MAX_AUTOPSY_ROWS, MAX_AUTOPSY_ROWS + 5)
    ]
    del_exec = MagicMock()
    default_exec = MagicMock()
    default_exec.scalar_one_or_none.return_value = None

    def _autopsy_exec(stmt, *args, **kwargs):
        sql = str(stmt)
        if "DELETE FROM system_config" in sql:
            return del_exec
        if "OFFSET" in sql:
            return prune_exec
        if "asset_analysis" in sql.lower():
            return a_exec
        if "vix_data" in sql.lower():
            return vix_exec
        return default_exec

    autopsy_session.execute.side_effect = _autopsy_exec

    res = await run_trade_autopsy(autopsy_session, trade)
    assert len(res["patterns"]) >= 2
    assert any("DELETE FROM system_config" in str(c.args[0]) for c in autopsy_session.execute.call_args_list)


def test_event_log_fail_closed_and_container_cycles_and_paths_and_pricing_and_runcard(tmp_path, monkeypatch):
    log = TradingCycleEventLog(storage_dir=tmp_path)
    ev1 = log.record_event("c1", CycleEventType.CYCLE_START, {"a": 1})
    assert verify_chain_integrity([ev1]) == (True, None)

    ev1.chain_hash = None
    ok_missing_hash, reason_hash = verify_chain_integrity([ev1])
    assert ok_missing_hash is False and "Missing chain_hash" in str(reason_hash)

    c = ServiceContainer()
    c.register_factory("a", lambda cont: cont.get("b"))
    c.register_factory("b", lambda cont: cont.get("a"))
    with pytest.raises(RuntimeError, match="Circular service factory dependency"):
        c.get("a")

    bad_parent = ServiceContainer()
    bad_parent._parent = c
    c._parent = bad_parent
    with pytest.raises(ValueError, match="Circular ServiceContainer parent"):
        ServiceContainer(parent=c)
    c._parent = None

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(tmp_path / "cfg"))
    assert resolve_data_path("notes.txt").parent == (tmp_path / "data").resolve()
    assert resolve_config_path("custom.yaml").parent == (tmp_path / "cfg").resolve()
    with pytest.raises(ValueError, match="Path traversal"):
        resolve_data_path("../../secrets.txt")
    with pytest.raises(ValueError, match="Path traversal"):
        resolve_config_path("../.env")

    # Unknown unlisted model/provider must fail closed as paid
    assert is_paid_model("brand-new-proprietary-x1", provider="mystery_vendor") is True

    MetricsCollector.reset()
    prom = MetricsCollector().generate_prometheus_metrics()
    assert "trading_agent_account_equity_usd 0.0" in prom
    assert "trading_agent_mt5_primary_connected 0.0" in prom

    card = RunCardGenerator.generate(
        settings={"execution": {"mt5": {"strict_login_pinning": False}}, "trading": {"risk": {"fail_closed": False}}},
        base_dir=str(tmp_path),
    )
    assert card["invariant_checklist"]["hard_login_pinning"] is False
    assert card["invariant_checklist"]["fail_closed_risk_fortress"] is False

    # Sparse dates vs full weekday resampling reduces inflated daily mean
    ts_res = QuantTearsheetGenerator.generate_from_trades(
        [
            {"pnl": 100.0, "pnl_pct": 1.0, "symbol": "EURUSD", "closed_at": "2026-10-01T10:00:00Z"},
            {"pnl": 100.0, "pnl_pct": 1.0, "symbol": "EURUSD", "closed_at": "2026-10-15T10:00:00Z"},
        ],
        initial_equity=10000.0,
    )
    # Oct 1 to Oct 15 has 11 weekdays -> daily_mean must be (2.0 / 11) < 1.0
    assert ts_res.daily_mean_pct < 0.25


@pytest.mark.asyncio
async def test_temporal_validator_no_outer_rollback_and_subprocess_sanitizes_env(monkeypatch):
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(side_effect=RuntimeError("db read timeout"))
    mock_session.rollback = AsyncMock()
    mock_session.begin_nested = None

    res = await DataTemporalValidator.check_data_freshness_chain(mock_session, "EURUSD")
    assert res["coherent"] is False
    assert not mock_session.rollback.called

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret-do-not-leak")
    import sys

    code, out, _ = await safe_subprocess_run(
        [sys.executable, "-c", "import os; print('LEAK' if 'OPENROUTER_API_KEY' in os.environ else 'CLEAN')"]
    )
    assert code == 0 and "CLEAN" in out


# ---------------------------------------------------------------------------
# Active Feature Wiring (#1-#4)
# ---------------------------------------------------------------------------


def test_feature1_cross_loop_and_eviction_ownership_safety(monkeypatch):
    from types import SimpleNamespace
    import monika.core.streaming.streaming_lease as lease_mod

    now = [100.0]
    monkeypatch.setattr(lease_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    coord = StreamWriterLeaseCoordinator(default_duration_sec=0.05)

    async def _run_short():
        async with coord.acquire_lease("ws:test_loop", owner="w1", timeout_sec=1.0, duration_sec=0.05) as h:
            assert h.is_valid
            now[0] += 0.08
            # Evict expired lease while acquiring new one
            async with coord.acquire_lease("ws:test_loop", owner="w2", timeout_sec=1.0, duration_sec=1.0) as h2:
                assert h2.is_valid
                assert not h.is_valid
                await h._release_internal()
                # Late release from evicted holder MUST NOT pop new holder h2
                assert h2.is_valid

    asyncio.run(_run_short())
    # Second separate event loop must succeed cleanly without 'bound to different event loop'
    asyncio.run(_run_short())


def test_feature2_operator_feedback_api_endpoints(monkeypatch, tmp_path):
    from monika.core.telemetry.operator_feedback import OperatorFeedbackManager
    from monika.interfaces.dashboard.api import app

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_API_KEYS", "operator:ops-secret,viewer:view-secret")
    OperatorFeedbackManager.reset()
    TradingCycleEventLog.reset()

    client = TestClient(app)
    payload = {
        "rating": 4,
        "category": "accurate_thesis",
        "note": "Clean liquidity sweep call",
        "operator_id": "qa_op",
        "symbol": "XAUUSD",
    }
    resp_viewer = client.post(
        "/api/v1/observability/cycles/cyc_api_1/feedback",
        json=payload,
        headers={"X-API-Key": "view-secret"},
    )
    assert resp_viewer.status_code == 403

    resp_op = client.post(
        "/api/v1/observability/cycles/cyc_api_1/feedback",
        json=payload,
        headers={"X-API-Key": "ops-secret"},
    )
    assert resp_op.status_code == 200
    assert resp_op.json()["status"] == "recorded"

    resp_get = client.get(
        "/api/v1/observability/cycles/cyc_api_1/feedback",
        headers={"X-API-Key": "view-secret"},
    )
    assert resp_get.status_code == 200
    body = resp_get.json()
    assert body["total"] == 1
    assert body["feedback"][0]["category"] == "accurate_thesis"


def test_feature3_turn_marker_dynamic_data_dir_and_crash_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    mgr = TurnMarkerManager()
    assert mgr.marker_dir == (tmp_path / "markers").resolve()

    mgr.record_start(
        TurnMarker(session_id="cyc_1", task_type="recurring_cycle", symbol="EURUSD", stage="graph", started_at=10**12)
    )
    assert mgr.marker_file.exists()
    m1 = mgr.check_interrupted(max_age_seconds=10**13)
    assert m1 is not None and m1.attempts == 2
    m2 = mgr.check_interrupted(max_age_seconds=10**13)
    assert m2 is not None and m2.attempts == 3
    m3 = mgr.check_interrupted(max_age_seconds=10**13)
    assert m3 is None and not mgr.marker_file.exists()


def test_feature4_otlp_config_ssrf_and_tracer_forward():
    cfg = TradingAgentConfig.model_validate(
        {"observability": {"otlp": {"enabled": False, "endpoint": "http://localhost:4318/v1/traces", "batch_size": 10}}}
    )
    assert cfg.observability is not None and cfg.observability.otlp is not None

    with pytest.raises(SSRFViolationError):
        OTLPSpanExporter(endpoint="http://169.254.169.254/latest/meta-data", enabled=True)

    exported: list[dict] = []
    try:
        global_otlp_exporter.configure(
            enabled=True, endpoint="http://127.0.0.1:4318/v1/traces", batch_size=50, flush_interval_s=30.0
        )
        with patch.object(global_otlp_exporter, "export_span", side_effect=lambda d: exported.append(d)):
            with get_tracer().start_span("test.span", attributes={"cycle_id": "c_otlp"}):
                pass
        assert len(exported) == 1
        assert exported[0]["name"] == "test.span"
    finally:
        global_otlp_exporter.shutdown()
