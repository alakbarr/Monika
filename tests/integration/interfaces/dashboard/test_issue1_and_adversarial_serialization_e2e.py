# ==============================================================================
# File: tests/integration/interfaces/dashboard/test_issue1_and_adversarial_serialization_e2e.py
# ==============================================================================

"""End-to-end DB -> Producer/Service -> FastAPI HTTP serialization tests for issue#1 and siblings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.schemas import SubmitFundamentalBriefSchema
import monika.application.analysis.stages.fundamental_fallback as fb_mod
import monika.application.analysis.stages.fundamental_stage as fs_mod
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.graph.nodes import fundamental_node as fn_mod
from monika.application.services.intelligence_query_service import IntelligenceQueryService
from monika.domain.ports.runtime_ports import register_db_session_scope_factory
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BenchmarkResult,
    BenchmarkRun,
    CentralBankRateExpectation,
    CustomIndicator,
    FedWatchProbability,
    FundamentalBrief,
    SystemConfig,
    TreasuryYield,
)
from monika.interfaces.dashboard.api import app, set_dashboard_dependencies
import monika.interfaces.dashboard.routes.intelligence as intel_route_mod


@pytest.mark.asyncio
async def test_brief_producers_fallback_and_node_resilience(
    db_session: AsyncSession,
    real_db_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove ToolExecutor, fallback brief generator, patch_brief, and graph node handle null/omitted risks cleanly."""
    ensure_infra_ports_registered()
    register_db_session_scope_factory(real_db_factory)

    # Deterministic monotonic clock so inserted briefs and clock.now() queries stay strictly ordered
    t0 = datetime.now(timezone.utc)
    tick = [0]

    def _tick_now() -> datetime:
        tick[0] += 5
        return t0 + timedelta(seconds=tick[0])

    monkeypatch.setattr("monika.core.primitives.clock.now", _tick_now)

    # Seed legacy malformed brief for streak/flip-flop checks inside brief_submission
    legacy = FundamentalBrief(
        generated_at=t0 - timedelta(hours=2),
        valid_until=t0 + timedelta(hours=6),
        content_markdown="Legacy malformed brief",
        structured_json=json.dumps({"currency_bias": None, "key_upcoming_risks": None, "macro_regime": None}),
        confidence=0.6,
        risk_sentiment="mixed",
    )
    db_session.add(legacy)
    await db_session.commit()

    # Validate SubmitFundamentalBriefSchema coerces None -> []
    assert SubmitFundamentalBriefSchema.validate_upcoming_risks(None) == []
    assert SubmitFundamentalBriefSchema.validate_upcoming_risks(123) == []

    # Submit brief via ToolExecutor with key_upcoming_risks omitted and bias_change_justification=None
    ex = ToolExecutor(db_session, {"trading": {"asset_universe": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "XAUUSD"]}})
    ex.called_tools.update({"get_dxy", "get_vix"})
    raw_inp = {
        "macro_narrative": "DXY steady near 104.2 and VIX at 16.5 across USD and EUR.",
        "currency_bias": {
            "USD": "bullish",
            "EUR": "bearish",
            "GBP": "neutral",
            "JPY": "neutral",
            "AUD": "neutral",
            "XAU": "neutral",
        },
        "invalidation_conditions": {
            "USD": "DXY breaks below 102.50 on D1 close or NFP misses consensus sharply",
            "EUR": "EURUSD closes above 1.1050 on daily timeframe invalidating bearish bias",
        },
        "currency_confidence": {"USD": 0.75, "EUR": 0.7, "GBP": 0.5, "JPY": 0.5, "AUD": 0.5, "XAU": 0.5},
        "macro_regime": "mixed",
        "risk_sentiment": "mixed",
        "confidence": 0.7,
        "priced_in_assessment": {
            "dominant_driver": "Fed wait-and-see stance",
            "priced_in_score": 5,
            "sell_the_news_risk": "low",
            "cot_positioning_percentile": 50.0,
        },
        "strongest_counter_thesis": "Hotter CPI > 3.5% or NFP > 280k would force rapid hawkish USD repricing.",
        "key_data_points_used": {"dxy_trend_5d": "neutral", "vix_close": 16.5},
        "bias_change_justification": None,
    }
    # Also hit schema error branch in brief_submission when a non-priced_in field fails
    bad_schema_res = await ex._tool_submit_fundamental_brief(
        {
            "macro_narrative": "Short thesis check",
            "currency_bias": {"USD": "neutral"},
            "priced_in_assessment": {"dominant_driver": "Fed", "priced_in_score": 5, "sell_the_news_risk": "low"},
            "strongest_counter_thesis": "too short",
            "confidence": 0.7,
        }
    )
    assert bad_schema_res["status"] == "validation_failed"

    submit_res = await ex._tool_submit_fundamental_brief(raw_inp)
    assert submit_res["status"] == "saved"
    saved_row = await db_session.get(FundamentalBrief, submit_res["brief_id"])
    assert saved_row is not None and saved_row.structured_json is not None
    saved_struct = json.loads(saved_row.structured_json)
    assert saved_struct["key_upcoming_risks"] == []

    # Deterministic fallback must also emit key_upcoming_risks=[]
    fb_row = await fb_mod.generate_deterministic_fallback_brief(
        SimpleNamespace(), db_session, {"vix": {"close": 21.0}, "dxy": {"trend_5d": "neutral"}}
    )
    assert fb_row is not None
    assert json.loads(fb_row.structured_json)["key_upcoming_risks"] == []

    # patch_brief against poisoned latest brief {"currency_bias": None, "key_upcoming_risks": None} must create valid delta row
    poisoned = FundamentalBrief(
        generated_at=_tick_now(),
        valid_until=t0 + timedelta(hours=12),
        content_markdown="Poisoned baseline",
        structured_json=json.dumps({"currency_bias": None, "key_upcoming_risks": None, "macro_regime": "mixed"}),
        confidence=0.7,
        risk_sentiment="mixed",
    )
    db_session.add(poisoned)
    await db_session.commit()

    stage_stub = SimpleNamespace(settings={}, _log=AsyncMock())
    monkeypatch.setattr(fs_mod, "get_client_for_task", lambda *_a, **_kw: object(), raising=False)
    monkeypatch.setattr(
        fb_mod,
        "invoke_validated_json_with_repair",
        AsyncMock(
            return_value={
                "has_thesis_changed": False,
                "catalyst_impact": "REINFORCES_EXISTING_BIAS",
                "revision_summary": "Reinforces baseline thesis.",
                "currency_bias_adjustments": {"USD": "bullish"},
                "confidence_delta": 0.05,
            }
        ),
    )
    patched = await fb_mod.patch_brief(stage_stub, db_session, "CPI inline")
    assert patched is not None and patched.id != poisoned.id
    patched_struct = json.loads(patched.structured_json)
    assert patched_struct["key_upcoming_risks"] == []
    assert patched_struct["currency_bias"]["USD"] == "bullish"

    # Verify ORM properties on poisoned brief never return None or crash
    assert legacy.currency_bias == {}
    assert legacy.macro_regime == ""
    assert legacy.macro_narrative == ""

    # patch_brief branches: confidence=None, confidence_delta=None, regime/sentiment overrides, plus invalid LLM dict fallback
    null_conf_brief = FundamentalBrief(
        generated_at=_tick_now(),
        valid_until=t0 + timedelta(hours=12),
        content_markdown="Null confidence brief",
        structured_json=json.dumps({"currency_bias": None, "key_upcoming_risks": None}),
        confidence=None,
        risk_sentiment="mixed",
    )
    db_session.add(null_conf_brief)
    await db_session.commit()
    monkeypatch.setattr(
        fb_mod,
        "invoke_validated_json_with_repair",
        AsyncMock(
            return_value={
                "has_thesis_changed": True,
                "catalyst_impact": "INVALIDATES_BIAS",
                "revision_summary": "Shock shifts regime.",
                "currency_bias_adjustments": {"USD": "bearish"},
                "macro_regime_adjustment": "RISK_OFF",
                "risk_sentiment_adjustment": "RISK-OFF",
                "confidence_delta": None,
            }
        ),
    )
    patched2 = await fb_mod.patch_brief(stage_stub, db_session, "Shock catalyst")
    assert patched2 is not None and patched2.id != null_conf_brief.id
    p2_struct = json.loads(patched2.structured_json)
    assert p2_struct["macro_regime"] == "risk_off" and p2_struct["risk_sentiment"] == "risk-off"
    assert patched2.confidence == 0.7

    monkeypatch.setattr(
        fb_mod,
        "invoke_validated_json_with_repair",
        AsyncMock(return_value={"error": "timeout"}),
    )
    kept_same = await fb_mod.patch_brief(stage_stub, db_session, "No-op catalyst")
    assert kept_same is not None and kept_same.id == patched2.id

    # Graph node execution when previous/new briefs have null currency_bias / null or array structured_json
    sched_stub = SimpleNamespace(
        settings={"trading": {"asset_universe": ["EURUSD"]}},
        asset_universe=["EURUSD"],
        reset_stage1_failures=lambda: None,
        fundamental_stage=SimpleNamespace(run=AsyncMock(return_value={"success": True, "brief_id": poisoned.id})),
    )
    out = await fn_mod.fundamental_analysis_node(
        {"cycle_summary": {}, "fundamental_retry_count": 0, "ssvp_retry_count": 0},
        config={"configurable": {"scheduler": sched_stub}},
    )
    assert out["ssvp_cds_score"] is not None or "summary" in out

    # Also test graph node when latest brief has non-dict JSON array ("[]")
    arr_brief = FundamentalBrief(
        generated_at=_tick_now(),
        valid_until=t0 + timedelta(hours=13),
        content_markdown="Array JSON brief",
        structured_json="[]",
        confidence=0.5,
        risk_sentiment="mixed",
    )
    db_session.add(arr_brief)
    await db_session.commit()
    out_arr = await fn_mod.fundamental_analysis_node(
        {"cycle_summary": {}, "fundamental_retry_count": 0, "ssvp_retry_count": 0},
        config={"configurable": {"scheduler": sched_stub}},
    )
    assert out_arr["ssvp_cds_score"] == 1.0

    # Fail-closed guard & context_coherence/CDS with non-dict/null brief inputs
    from monika.application.protocol.brief_contamination_guard import BriefContaminationGuard
    from monika.application.protocol.enhanced_cds import compute_composite_cds

    bad_payload = json.loads("[]")
    safe_flag, issues_bad, score_bad = await BriefContaminationGuard.validate_brief_integrity(db_session, bad_payload)
    assert safe_flag is False and score_bad == 1.0 and issues_bad
    cds_score, _ = await compute_composite_cds(db_session, "EURUSD", bad_payload)
    assert isinstance(cds_score, float)


@pytest.mark.asyncio
async def test_adversarial_dashboard_endpoints_end_to_end(
    db_session: AsyncSession,
    real_db_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify /api/v1/briefs and all 7 sibling endpoints return 200 JSON on poisoned DB records."""
    ensure_infra_ports_registered()
    register_db_session_scope_factory(real_db_factory)
    monkeypatch.setenv("DASHBOARD_API_KEY", "adm_test_key")
    set_dashboard_dependencies(settings={"trading": {"paper_trading": {"enabled": True}}})

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    headers = {"X-API-Key": "adm_test_key"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        empty_brief_resp = await client.get("/api/v1/brief", headers=headers)
        assert empty_brief_resp.status_code == 200 and empty_brief_resp.json()["brief"] is None

    base_t = datetime.now(timezone.utc)
    b1 = FundamentalBrief(
        generated_at=base_t,
        valid_until=base_t + timedelta(hours=12),
        content_markdown=None,
        structured_json=json.dumps({"currency_bias": None, "key_upcoming_risks": None, "key_data_points_used": []}),
        confidence=0.7,
        risk_sentiment="mixed",
    )
    b2 = FundamentalBrief(
        generated_at=base_t - timedelta(minutes=10),
        valid_until=base_t + timedelta(hours=11),
        content_markdown="Legacy list + dict bias + nonfinite",
        structured_json=json.dumps(
            {
                "currency_bias": {"USD": {"directional_bias": "bullish"}, "EUR": None, "JPY": "neutral"},
                "key_upcoming_risks": [None, "CPI release", {"event": "NFP"}],
                "key_data_points_used": None,
                "confidence": float("nan"),
            }
        ),
        confidence=float("nan"),
        risk_sentiment=None,
    )
    b3 = FundamentalBrief(
        generated_at=base_t - timedelta(minutes=20),
        valid_until=base_t + timedelta(hours=10),
        content_markdown="Non-dict JSON array brief",
        structured_json="[]",
        confidence=0.5,
        risk_sentiment="risk-off",
    )
    b4 = FundamentalBrief(
        generated_at=base_t - timedelta(minutes=30),
        valid_until=base_t + timedelta(hours=9),
        content_markdown="Malformed raw JSON brief",
        structured_json="{bad-json",
        confidence=0.4,
        risk_sentiment="mixed",
    )
    db_session.add_all([b1, b2, b3, b4])
    await db_session.flush()

    db_session.add(
        AssetAnalysis(
            symbol="EURUSD",
            decision="buy",
            confidence=0.8,
            generated_at=base_t,
            brief_id=b1.id,
            reevaluation_trigger="null",
            confluence_factors_json="null",
            specialist_biases_json="null",
            rationale="Dossier test",
            invalidation="Test",
        )
    )
    db_session.add_all(
        [
            SystemConfig(
                key="fear_greed_latest",
                value=json.dumps(
                    {
                        "current_value": None,
                        "classification": None,
                        "history_7d": None,
                        "wow_change": float("nan"),
                    }
                ),
            ),
            SystemConfig(key="cds_threshold_calibration", value="null"),
            SystemConfig(key="score_inflation_report", value="[]"),
            SystemConfig(key="skill_attribution_cryst_eurusd", value="null"),
            SystemConfig(
                key="skill_attribution_valid_skill",
                value=json.dumps({"skill_name": "valid_skill", "win_rate": float("nan")}),
            ),
            CentralBankRateExpectation(
                bank="ECB", meeting_date=(base_t + timedelta(days=30)).strftime("%Y-%m-%d"), current_rate=3.25
            ),
            CentralBankRateExpectation(
                bank="FED", meeting_date=(base_t + timedelta(days=30)).strftime("%Y-%m-%d"), current_rate=0.0
            ),
            FedWatchProbability(
                meeting_date=(base_t + timedelta(days=30)).strftime("%Y-%m-%d"),
                probabilities_json=json.dumps({"current_rate_ref": "4.25", "hold": 0.9}),
                fetched_at=base_t,
            ),
            FedWatchProbability(
                meeting_date=(base_t + timedelta(days=60)).strftime("%Y-%m-%d"),
                probabilities_json=json.dumps({"current_rate_ref": "bad", "hold": 0.8}),
                fetched_at=base_t,
            ),
            TreasuryYield(tenor="10Y", yield_percent=4.5, date=base_t),
            TreasuryYield(tenor="2Y", yield_percent=4.1, date=base_t),
            CustomIndicator(
                id="ind_null_test",
                slug="ind-null-test",
                name="Null Test",
                render_mode="oscillator",
                default_params_json="null",
                validation_report_json="null",
                python_code="def compute(bars, params): return []",
            ),
        ]
    )
    br = BenchmarkRun(
        started_at=base_t,
        judge_model="claude-sonnet",
        reference_model="claude-sonnet",
        tasks_json="null",
        models_json="null",
    )
    db_session.add(br)
    await db_session.flush()
    db_session.add(
        BenchmarkResult(
            run_id=br.id,
            task_id="stage1_fundamental",
            category="macro",
            model_name="test-model",
            provider="test",
            context_key="default",
            latency_s=1.0,
            cost_usd=0.0,
            input_tokens=10,
            output_tokens=10,
            overall_score=0.8,
            judge_scores_json="null",
        )
    )
    await db_session.commit()

    # Prepare isolated crystallized skill markdown files in tmp_path (including non-dict YAML list)
    skills_tmp = tmp_path / "crystallized"
    skills_tmp.mkdir(parents=True, exist_ok=True)
    (skills_tmp / "cryst_eurusd.md").write_text(
        "---\nname: cryst_eurusd\ndescription: null\n---\n# Skill", encoding="utf-8"
    )
    (skills_tmp / "list_yaml_skill.md").write_text("---\n- invalid_yaml_list\n---\n# Body", encoding="utf-8")

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    headers = {"X-API-Key": "adm_test_key"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for ep in (
            "/api/v1/brief",
            "/api/v1/briefs?limit=50",
            "/api/v1/analysis",
            "/api/v1/analysis/decision-dossier/EURUSD",
            "/api/v1/ssvp-health",
            "/api/v1/market/fear-greed",
            "/api/v1/market/fedwatch",
            "/api/v1/market/yields",
            "/api/v1/market/custom-indicators",
            f"/api/v1/benchmark/runs/{br.id}",
        ):
            resp = await client.get(ep, headers=headers)
            assert resp.status_code == 200, f"GET {ep} returned {resp.status_code}: {resp.text}"
            assert "NaN" not in resp.text and "Infinity" not in resp.text

        briefs_data = (await client.get("/api/v1/briefs?limit=50", headers=headers)).json()
        assert briefs_data["total"] == 4
        assert briefs_data["items"][0]["structured"]["key_upcoming_risks"] == []
        assert briefs_data["items"][0]["structured"]["currency_bias"] == {}
        assert briefs_data["items"][1]["structured"]["currency_bias"]["USD"] == "bullish"
        assert briefs_data["items"][1]["confidence"] is None
        assert briefs_data["items"][2]["structured"] is None
        assert briefs_data["items"][3]["structured"] is None

        dossier = (await client.get("/api/v1/analysis/decision-dossier/EURUSD", headers=headers)).json()
        assert dossier["stage1_macro"]["dxy_bias"] == "neutral"

        fg = (await client.get("/api/v1/market/fear-greed", headers=headers)).json()
        assert fg["current_value"] == 50 and fg["wow_change"] is None and fg["history_7d"] == []

        fw = (await client.get("/api/v1/market/fedwatch", headers=headers)).json()
        assert fw["fedwatch"][0]["probabilities"]["current_rate_ref"] == 4.25

        inds = (await client.get("/api/v1/market/custom-indicators", headers=headers)).json()
        assert inds["indicators"][0]["default_params"] == {}

        # /api/v1/skills with poisoned YAML metadata
        with (
            patch.object(intel_route_mod, "list_skills", return_value=["broken_yaml_skill"]),
            patch.object(
                intel_route_mod,
                "get_skill_metadata",
                return_value={
                    "description": None,
                    "tags": ["macro", None, "vix"],
                    "markets": None,
                    "requires_tools": "get_vix",
                    "fallback_for_tools": [None, "get_dxy"],
                },
            ),
        ):
            r_sk = await client.get("/api/v1/skills", headers=headers)
            assert r_sk.status_code == 200
            sk0 = r_sk.json()["skills"][0]
            assert sk0["description"] == ""
            assert sk0["tags"] == ["macro", "vix"]
            assert sk0["markets"] == []
            assert sk0["requires_tools"] == ["get_vix"]
            assert sk0["fallback_for_tools"] == ["get_dxy"]

        # /api/v1/skills/crystallized with "null" skill attribution in SystemConfig
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        with patch.object(SkillCrystallizer, "SKILLS_DIR", skills_tmp):
            r_cr = await client.get("/api/v1/skills/crystallized", headers=headers)
            assert r_cr.status_code == 200
            assert len(r_cr.json()["skills"]) == 2
            stats_null = await client.get("/api/v1/skills/cryst_eurusd/stats", headers=headers)
            assert stats_null.status_code == 200 and stats_null.json()["status"] == "active"
            stats_nan = await client.get("/api/v1/skills/valid_skill/stats", headers=headers)
            assert stats_nan.status_code == 200 and stats_nan.json()["win_rate"] == 0.0

        # Strict 422 preserved on Request schemas
        for ep_req, body in (
            ("/api/v1/actions/steer", {"message": 123, "mode": "invalid_mode"}),
            ("/api/v1/market/custom-indicators", {"name": None, "python_code": "def compute(): pass"}),
            ("/api/v1/backtest/strategies", {"name": None}),
        ):
            r_req = await client.post(ep_req, headers=headers, json=body)
            assert r_req.status_code == 422

    # Service yields check with None/NaN yields directly
    with patch.object(
        IntelligenceQueryService,
        "get_market_yields",
        wraps=IntelligenceQueryService.get_market_yields,
    ):
        from monika.application.services import intelligence_query_service as iqs_mod

        with patch.object(
            iqs_mod._intel_store(),
            "fetch_yields_and_bonds_rows",
            AsyncMock(
                return_value=(
                    [
                        {"tenor": "10Y", "yield_percent": float("nan"), "date": "2026-12-09"},
                        {"tenor": "2Y", "yield_percent": None, "date": "2026-12-09"},
                    ],
                    [{"country": "UK", "yield": float("nan")}],
                )
            ),
        ):
            y_res = await IntelligenceQueryService.get_market_yields(session_factory=real_db_factory)
            assert y_res["spread_2s10s"] is None
            assert y_res["global_bonds"][0]["yield"] is None
