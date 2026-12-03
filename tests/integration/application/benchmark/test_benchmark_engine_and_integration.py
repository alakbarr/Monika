"""
Unit and Integration Tests for LLM Benchmark System Overhaul.
Tests fixture loading, Decision Model deterministic scoring, Model Registry tiers/routers,
All 45 Task Specs creation (offline fixture fallback), and Dashboard REST Endpoints.
"""

import pytest
import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from monika.interfaces.dashboard.rbac import Role

from monika.application.benchmark.fixture_loader import (
    load_fixture_json,
    get_synthetic_market_snapshot,
    get_synthetic_stage1_bundle,
    get_synthetic_stage2_bundle,
    get_synthetic_fundamental_brief,
    get_synthetic_news_items,
    get_synthetic_risk_context,
)
from monika.application.benchmark.decision_model_scorer import (
    score_decision_model,
    _score_accuracy,
    _score_latency,
    _score_calibration,
    _score_schema,
)
from monika.infrastructure.providers.runtime_model_registry import (
    get_candidate_models,
    get_tier_models,
    get_router_matrix,
    make_role_config,
    CANDIDATE_MODELS,
)
from monika.application.benchmark.task_specs import TASKS, TaskSpec, BenchmarkCase
from monika.interfaces.dashboard.routes.benchmark import benchmark_router


# ==========================================
# 1. Fixture Loader Tests
# ==========================================


def test_fixture_loader_market_snapshot():
    # Load market snapshot
    snapshot = get_synthetic_market_snapshot()
    assert snapshot is not None
    assert "volatility" in snapshot
    assert snapshot["volatility"]["vix"] in (15.68, 16.7)
    assert "EURUSD" in snapshot["fx_prices"]
    assert snapshot["fx_prices"]["EURUSD"] == 1.1377
    assert snapshot["fx_prices"]["XAUUSD"] == 4260.00


def test_fixture_loader_smc_and_bundles():
    # Synthetic stage 1 bundle
    s1_bundle = get_synthetic_stage1_bundle()
    assert "GLOBAL MACROECONOMIC SNAPSHOT" in s1_bundle
    assert "EURUSD" in s1_bundle

    # Synthetic stage 2 bundle
    text_bundle, raw_dict = get_synthetic_stage2_bundle("EURUSD")
    assert "ASSET ANALYSIS BUNDLE: EURUSD" in text_bundle
    assert raw_dict["symbol"] == "EURUSD"
    assert "technical" in raw_dict

    # Synthetic news items
    news_items = get_synthetic_news_items()
    assert len(news_items) >= 2

    # Decision news fixture direct load
    dec_news = load_fixture_json("decision_news_breaking_iran.json")
    assert "questions" in dec_news
    assert len(dec_news["questions"]) >= 2
    assert dec_news["expected_answers"]["threatens_positions"] is True


def test_fixture_loader_fallback_on_unknown():
    fallback_data = load_fixture_json("non_existent_fixture_key_12345.json")
    assert fallback_data == {}


# ==========================================
# 2. Decision Model Deterministic Scorer Tests
# ==========================================


def test_decision_model_calibration_calculation():
    # Perfect high confidence matches True
    output_good = {"should_run": True, "confidence": 0.95}
    expected_good = {"should_run": True, "should_run_confidence_min": 0.8}
    score_good = _score_calibration(output_good, expected_good)
    assert score_good >= 9.0

    # Miscalibration
    output_bad = {"should_run": False, "confidence": 0.95}
    expected_bad = {"should_run": True, "should_run_confidence_min": 0.8}
    score_bad = _score_calibration(output_bad, expected_bad)
    assert score_bad < 2.0


def test_decision_model_latency_scoring():
    # Ultra fast: <= 100ms (0.1s) -> score 10.0
    assert _score_latency(0.045, target_ms=100.0, ceiling_ms=1000.0) == 10.0
    assert _score_latency(0.100, target_ms=100.0, ceiling_ms=1000.0) == 10.0

    # Intermediate latency: 550ms (0.55s) -> score around 5.0
    score_mid = _score_latency(0.550, target_ms=100.0, ceiling_ms=1000.0)
    assert 4.5 <= score_mid <= 5.5

    # Above 1000ms SLA ceiling -> score 0.0
    assert _score_latency(1.200, target_ms=100.0, ceiling_ms=1000.0) == 0.0


def test_decision_model_full_scoring_perfect():
    output = {"should_run": True, "confidence": 0.95, "bias": "BULLISH"}
    expected = {
        "should_run": True,
        "bias": "BULLISH",
        "should_run_confidence_min": 0.80,
    }

    score_result = score_decision_model(
        output=output,
        expected=expected,
        latency_s=0.075,
        questions=[{"name": "should_run"}, {"name": "bias"}],
        target_latency_ms=100.0,
    )

    assert score_result["overall_score"] >= 9.0
    assert score_result["accuracy_score"] == 10.0
    assert score_result["latency_score"] == 10.0
    assert score_result["schema_score"] == 10.0
    assert score_result["latency_ms"] == 75.0


def test_decision_model_full_scoring_mismatch():
    output = {"should_run": False, "confidence": 0.80, "bias": "BEARISH"}
    expected = {
        "should_run": True,
        "bias": "BULLISH",
    }

    score_result = score_decision_model(
        output=output,
        expected=expected,
        latency_s=0.800,
        questions=[{"name": "should_run"}, {"name": "bias"}],
    )

    assert score_result["accuracy_score"] == 0.0
    assert score_result["latency_score"] < 3.0
    assert score_result["overall_score"] < 4.0


def test_decision_model_ordinal_proximity_scoring():
    # 1. Exact match on impact
    exact_res = score_decision_model(
        output={"impact": "HIGH"},
        expected={"impact": "HIGH"},
        latency_s=0.200,
    )
    assert exact_res["is_exact_match"] is True
    assert exact_res["is_adjacent_match"] is True
    assert exact_res["ordinal_tier_distance"] == 0
    assert exact_res["accuracy_score"] == 10.0
    assert exact_res["exact_accuracy_score"] == 10.0

    # 2. Adjacent tier match: HIGH vs MEDIUM (diff = 1) -> 75% credit
    adjacent_res = score_decision_model(
        output={"impact": "MEDIUM"},
        expected={"impact": "HIGH"},
        latency_s=0.200,
    )
    assert adjacent_res["is_exact_match"] is False
    assert adjacent_res["is_adjacent_match"] is True
    assert adjacent_res["ordinal_tier_distance"] == 1
    assert adjacent_res["accuracy_score"] == 7.5
    assert adjacent_res["exact_accuracy_score"] == 0.0

    # 3. Distant tier: BREAKING vs NONE (diff = 4) -> 0% credit
    distant_res = score_decision_model(
        output={"impact": "NONE"},
        expected={"impact": "BREAKING"},
        latency_s=0.200,
    )
    assert distant_res["is_exact_match"] is False
    assert distant_res["is_adjacent_match"] is False
    assert distant_res["ordinal_tier_distance"] == 4
    assert distant_res["accuracy_score"] == 0.0
    assert distant_res["exact_accuracy_score"] == 0.0


# ==========================================
# 3. Model Registry & Tiers Tests
# ==========================================


def test_model_registry_candidates_and_tiers():
    all_models = get_candidate_models()
    assert len(all_models) >= 10
    assert "jev-latest" in all_models
    assert "gemini-3.7-flash" in all_models
    assert "claude-haiku-4-5-20251001" in all_models

    # Mock settings with tiers
    mock_settings = {
        "benchmark": {
            "tiers": {
                "decision_model": {"models": ["jev-latest", "jev-1.13"]},
                "cheap_efficient": {"models": ["gemini-3.5-flash-lite", "groq-compound-mini"]},
                "high_intelligence": {"models": ["claude-opus-5", "gemini-3.1-pro-preview"]},
            }
        }
    }

    dec_models = get_tier_models("decision_model", settings=mock_settings)
    assert dec_models == ["jev-latest", "jev-1.13"]
    assert get_tier_models("system_one", settings=mock_settings) == ["jev-latest", "jev-1.13"]

    high_models = get_tier_models("high_intelligence", settings=mock_settings)
    assert "claude-opus-5" in high_models


def test_model_registry_router_matrix():
    matrix = get_router_matrix()
    assert isinstance(matrix, dict)
    assert "gemini-flash" in matrix
    assert any("openrouter" in r for r in matrix["gemini-flash"])
    assert any("9router" in r for r in matrix["gemini-flash"])


def test_make_role_config():
    cfg = make_role_config(max_tokens=4096, temperature=0.1)
    assert cfg["max_tokens"] == 4096
    assert cfg["temperature"] == 0.1
    assert "thinking" in cfg
    assert "openrouter" in cfg["thinking"]
    assert "9router" in cfg["thinking"]


# ==========================================
# 4. Task Specs: Full 45 Tasks Coverage Test
# ==========================================


@pytest.mark.asyncio
async def test_all_task_specs_and_fixture_cases():
    assert len(TASKS) >= 45, f"Expected at least 45 tasks, found {len(TASKS)}"

    settings = {"_use_fixtures": True, "trading": {"asset_universe": ["EURUSD"]}}

    # Test key categories
    # 1. Decision Model tasks
    assert "decision_news_realtime" in TASKS
    assert "decision_trigger_validator" in TASKS
    assert "decision_position_guard" in TASKS
    assert "decision_exit_prescreen" in TASKS

    case_dec = await TASKS["decision_news_realtime"].build_case(session=None, settings=settings, ex=None)
    assert isinstance(case_dec, BenchmarkCase)
    assert case_dec.expected_answers is not None
    assert case_dec.questions is not None

    # 2. Stage 1 Macro task
    case_s1 = await TASKS["stage1_fundamental"].build_case(session=None, settings=settings, ex=None)
    assert isinstance(case_s1, BenchmarkCase)
    assert "PRE-FETCHED DATA" in case_s1.user_prompt
    assert "EURUSD" in case_s1.user_prompt

    # 3. Stage 2 Per Asset task
    case_s2 = await TASKS["stage2_per_asset_primary"].build_case(session=None, settings=settings, ex=None)
    assert isinstance(case_s2, BenchmarkCase)
    assert "EURUSD" in case_s2.user_prompt

    # 4. Debate tasks
    case_bull = await TASKS["debate_bull"].build_case(session=None, settings=settings, ex=None)
    assert isinstance(case_bull, BenchmarkCase)
    assert case_bull.custom_fn is not None

    # 5. Risk / Portfolio Synthesis tasks
    case_risk = await TASKS["portfolio_synthesis"].build_case(session=None, settings=settings, ex=None)
    assert isinstance(case_risk, BenchmarkCase)
    assert case_risk.user_prompt


# ==========================================
# 5. Dashboard Routes REST API Tests
# ==========================================


@pytest.fixture
def benchmark_api_client():
    app = FastAPI()

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        request.state.role = Role.ADMIN
        request.state.is_localhost = True
        return await call_next(request)

    app.include_router(benchmark_router)
    return TestClient(app)


def test_api_get_tasks(benchmark_api_client):
    response = benchmark_api_client.get("/api/v1/benchmark/tasks")
    assert response.status_code == 200
    data = response.json()
    assert "tasks" in data
    assert len(data["tasks"]) >= 45
    assert data["total"] >= 45


def test_api_get_models(benchmark_api_client):
    response = benchmark_api_client.get("/api/v1/benchmark/models")
    assert response.status_code == 200
    data = response.json()
    assert "candidates" in data
    assert "tiers" in data
    assert len(data["candidates"]) >= 4
    assert "decision_model" in data["tiers"]
    assert "cheap_efficient" in data["tiers"]


def test_api_get_runs_and_leaderboard_empty_or_mocked(benchmark_api_client):
    class MockAsyncSessionCM:
        async def __aenter__(self):
            m = MagicMock()
            m.execute = AsyncMock(
                return_value=MagicMock(
                    scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))),
                    scalar_one_or_none=MagicMock(return_value=None),
                )
            )
            return m

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    with patch("monika.infrastructure.database.db.get_session", return_value=MockAsyncSessionCM()):
        # Test runs list
        response = benchmark_api_client.get("/api/v1/benchmark/runs")
        assert response.status_code == 200
        data = response.json()
        assert "runs" in data

        # Test leaderboard
        response_lb = benchmark_api_client.get("/api/v1/benchmark/leaderboard")
        assert response_lb.status_code == 200
        lb_data = response_lb.json()
        assert "leaderboard" in lb_data


def test_api_get_compare_task_benchmarks(benchmark_api_client):
    class MockResult:
        id = 1
        run_id = 10
        task_id = "stage1_fundamental"
        category = "macro"
        model_name = "gemini-3.8-flash"
        provider = "gemini"
        provider_route = "direct"
        overall_score = 0.88
        deterministic_score = 0.90
        judge_overall = 8.5
        latency_s = 2.45
        cost_usd = 0.0012
        cost_usd_no_cache = 0.0015
        cost_usd_with_cache = 0.0003
        input_tokens = 50000
        output_tokens = 1200
        cached_tokens = 42500
        thinking_tokens = 0
        schema_valid = True
        error = None
        created_at = None

    class MockAsyncSessionCM:
        async def __aenter__(self):
            m = MagicMock()
            m.execute = AsyncMock(
                return_value=MagicMock(
                    scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[MockResult()]))),
                )
            )
            return m

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    with patch("monika.infrastructure.database.db.get_session", return_value=MockAsyncSessionCM()):
        response = benchmark_api_client.get("/api/v1/benchmark/compare?task_id=stage1_fundamental")
        assert response.status_code == 200
        data = response.json()
        assert data["task_id"] == "stage1_fundamental"
        assert data["total_evaluations"] == 1
        comp = data["comparisons"][0]
        assert comp["model_name"] == "gemini-3.8-flash"
        assert comp["provider_route"] == "direct"
        assert comp["cost_usd_no_cache"] == 0.0015
        assert comp["cost_usd_with_cache"] == 0.0003
        assert comp["cached_tokens"] == 42500


def test_benchmark_result_columns():
    from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult

    cols = [c.name for c in BenchmarkResult.__table__.columns]
    assert "cached_tokens" in cols
    assert "cost_usd_no_cache" in cols
    assert "cost_usd_with_cache" in cols
    assert "thinking_tokens" in cols
    assert "provider_route" in cols


@pytest.mark.asyncio
async def test_all_64_roles_case_builder_with_fixtures():
    """Verify that every task_role defined in settings.yaml builds an accurate realistic case."""
    import yaml
    from monika.application.benchmark.task_specs import TASKS

    from pathlib import Path

    cfg_path = Path("config/settings.example.yaml")
    if not cfg_path.exists():
        cfg_path = Path("config/settings.yaml")
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    expected_roles = list(cfg.get("llm", {}).get("task_roles", {}).keys())

    assert len(expected_roles) == 47
    for role in expected_roles:
        assert role in TASKS, f"Role {role} missing from TASKS registry"
        spec = TASKS[role]
        case = await spec.build_case(None, {"_use_fixtures": True}, None)
        assert case is not None, f"Failed building case for {role}"
        # Either prompt or custom_fn or state must be provided
        has_content = bool(case.user_prompt or case.custom_fn or case.state or case.system_prompt)
        assert has_content, f"Role {role} has no content"

    # Also verify all 51 tasks in registry (47 canonical roles + 3 harness probes + probe_stage2_adjudication)
    assert len(TASKS) == 51, f"Expected 51 tasks, got {len(TASKS)}"
    for task_name, spec in TASKS.items():
        case = await spec.build_case(None, {"_use_fixtures": True}, None)
        assert case is not None, f"Failed building case for {task_name}"
        assert bool(case.user_prompt or case.custom_fn or case.state or case.system_prompt), f"Task {task_name} empty"


def test_rich_payload_generators():
    from monika.application.benchmark.fixture_loader import (
        get_synthetic_compaction_payload,
        get_synthetic_session_reports_payload,
        get_synthetic_fomc_transcript_payload,
        get_synthetic_macro_anomaly_payload,
        get_synthetic_sentiment_feed_payload,
    )

    comp = get_synthetic_compaction_payload()
    assert len(comp) > 5000
    assert "SOVEREIGN BOND YIELD CURVE" in comp

    reports = get_synthetic_session_reports_payload()
    assert len(reports) > 3000
    assert "EXECUTIVE PORTFOLIO SESSION REPORTS" in reports
    assert "EURUSD" in reports and "XAUUSD" in reports

    fomc = get_synthetic_fomc_transcript_payload()
    assert len(fomc) > 2000
    assert "CHAIR POWELL" in fomc

    macro = get_synthetic_macro_anomaly_payload()
    assert len(macro) > 2000
    assert "US TIPS vs. DE Bund" in macro

    sentiment = get_synthetic_sentiment_feed_payload()
    assert len(sentiment) > 2000
    assert "GOLDMAN SACHS" in sentiment
