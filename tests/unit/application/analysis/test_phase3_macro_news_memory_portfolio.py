"""Comprehensive Phase 3 tests for CB negation scorer, news chunk=12+urgent_tail=0.20, memory reranker/taxonomy/chronicle, and portfolio crowding."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typesafe_sdk import ChoiceAnswer, SystemOneResponse as DecisionResponse, Usage

from monika.application.analysis.memory.chronicle_curator import ChronicleCurator
from monika.application.analysis.memory.failure_taxonomy import (
    FailureCategory,
    classify_failure_with_decision_model,
    get_negative_constraints_for_regime,
)
from monika.application.analysis.memory.layered_memory import LayeredMemoryManager
from monika.application.analysis.memory.progressive_loader import (
    ProgressivePlaybookLoader,
    rerank_candidates_with_decision_model,
)
from monika.application.graph.nodes.risk.portfolio_synthesis import (
    ai_portfolio_synthesis,
    pretriage_portfolio_crowding_with_decision_model,
)
from monika.core.primitives._decision_batch import (
    _effective_news_chunk_size,
    _evaluate_impact_confidence,
    classify_news_batch_with_decision_model,
)
from monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper import (
    CentralBankDocScraper,
    _has_cb_negation_prefix,
)


def test_cb_negation_safe_polarity_and_news_chunk_caps() -> None:
    # Negation window ignores earlier sentence and flips negated clause inside same sentence
    text = "inflation is persistent. however, the committee is no longer considering further firming and is unlikely to tighten."
    pos_elev = text.find("further firming")
    assert _has_cb_negation_prefix(text, pos_elev) is True
    assert _has_cb_negation_prefix("not elevated", 0) is False
    assert _has_cb_negation_prefix(text, text.find("committee is no longer")) is False
    assert _has_cb_negation_prefix(text, text.find("is persistent")) is False

    scraper = CentralBankDocScraper(MagicMock())
    score_neg_hawk, phrases = scraper._analyze_tone_polarity(
        ["The board is no longer seeking further firming and has ruled out rate hike moves."]
    )
    assert score_neg_hawk == -1.0
    assert any("Negated-Hawk->Dovish" in p for p in phrases)

    score_neg_dove, phrases_dove = scraper._analyze_tone_polarity(
        ["Policy will not become accommodative while upside risks remain."]
    )
    assert score_neg_dove == 1.0
    assert any("Negated-Dove->Hawkish" in p for p in phrases_dove)

    # _decision_batch urgent_tail_threshold = 0.20 catches 0.21 urgent mass
    assert (
        _evaluate_impact_confidence("MEDIUM", 0.65, {"MEDIUM": 0.65, "HIGH": 0.14, "BREAKING": 0.07}, 0.60)[0] is False
    )
    assert (
        _evaluate_impact_confidence(
            "MEDIUM", 0.65, {"MEDIUM": 0.65, "HIGH": 0.12, "BREAKING": 0.05}, 0.60, urgent_tail_threshold=0.20
        )[0]
        is True
    )

    # Chunk sizing: 12 on Gemini D1, <=3 auto-cap on Jev/OpenCode
    gem_cli = SimpleNamespace(resolved_model="gemini-decision-1", provider_name="gemini")
    jev_cli = SimpleNamespace(resolved_model="opencode/jev-1.13-free", provider_name="opencode")
    ts_cli = SimpleNamespace(model="typesafe/jev-1.14", provider_name="typesafe")
    assert _effective_news_chunk_size(gem_cli, 12) == 12
    assert _effective_news_chunk_size(gem_cli, 0) == 12
    assert _effective_news_chunk_size(jev_cli, 12) == 3
    assert _effective_news_chunk_size(ts_cli, 2) == 2


@pytest.mark.asyncio
async def test_cb_decision_scorer_and_news_12_item_chunk_and_digest_gate() -> None:
    # 1. CentralBankDocScraper Decision scorer primary, secondary overflow, disabled & exception paths
    s_dis = CentralBankDocScraper(MagicMock(), settings={"scraping": {"cb_decision_scorer_enabled": False}})
    sc_dis, _, meta_dis = await s_dis.score_central_bank_document_with_decision_model(["Inflation stays elevated."])
    assert meta_dis["source"] == "deterministic_negation_safe" and sc_dis == 1.0

    pri_cb = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "policy_stance": "dovish",
                "has_policy_reversal_or_negation": "YES",
                "_probabilities": {"policy_stance": {"hawkish": 0.08, "neutral": 0.12, "dovish": 0.80}},
            }
        ),
    )
    sc_pri, ph_pri, meta_pri = await CentralBankDocScraper(MagicMock()).score_central_bank_document_with_decision_model(
        ["Policy is no longer considering rate hike paths."], bank="FED", doc_type="STATEMENT", primary_client=pri_cb
    )
    assert meta_pri["source"] == "gemini_decision_1" and sc_pri == -0.72
    assert any("policy_negation_detected" in p for p in ph_pri)

    # Primary indeterminate/error falls over to secondary opencode/jev-1.13-free without probabilities map
    pri_indet = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"policy_stance": "indeterminate"}),
    )
    sec_cb = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"policy_stance": "hawkish", "has_policy_reversal_or_negation": False}),
    )
    sc_sec, _, meta_sec = await CentralBankDocScraper(MagicMock()).score_central_bank_document_with_decision_model(
        ["Text"], primary_client=pri_indet, secondary_client=sec_cb
    )
    assert meta_sec["source"] == "opencode_jev_1_13_free" and sc_sec == 0.75

    # Primary raises + secondary returns empty + resolved from settings["llm"] fallback cleanly
    pri_err = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("boom")))
    pri_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    s_llm = CentralBankDocScraper(MagicMock(), settings={"llm": {"default_model": "gemini"}})
    with (
        patch(
            "monika.domain.ports.runtime_ports.get_llm_client_for_task",
            side_effect=RuntimeError("no task"),
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper.create_llm_client",
            return_value=SimpleNamespace(supports_native_decisions=False),
        ),
    ):
        assert s_llm._resolve_cb_decision_client() == (None, None)
        _, _, meta_fb = await s_llm.score_central_bank_document_with_decision_model(
            ["Inflation elevated."], primary_client=pri_err, secondary_client=pri_empty
        )
        assert meta_fb["source"] == "deterministic_negation_safe"

    with (
        patch(
            "monika.domain.ports.runtime_ports.get_llm_client_for_task",
            return_value=pri_cb,
        ),
        patch(
            "monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper.create_llm_client",
            side_effect=[sec_cb, RuntimeError("no sec")],
        ),
    ):
        assert s_llm._resolve_cb_decision_client() == (pri_cb, sec_cb)
        assert s_llm._resolve_cb_decision_client()[1] is None

    # 2. 12-item news batch chunk on Gemini D1 runs in 1 single decide() call!
    now = datetime.now(timezone.utc)
    batch12 = [
        SimpleNamespace(id=i, title=f"Headline #{i} USD moves", summary="Macro update.", fetched_at=now)
        for i in range(1, 13)
    ]
    ans12 = {}
    for pos in range(1, 13):
        ans12[f"i{pos}_impact"] = ChoiceAnswer(choice="LOW", confidence=0.90, probabilities={"LOW": 0.90, "HIGH": 0.02})
        ans12[f"i{pos}_surprise_magnitude"] = ChoiceAnswer(choice="none", confidence=0.95, probabilities={"none": 0.95})

    gem_news_cli = SimpleNamespace(
        supports_native_decisions=True,
        resolved_model="gemini-decision-1",
        provider_name="gemini",
        decide=AsyncMock(
            return_value=DecisionResponse(
                model="gemini-decision-1", usage=Usage(input_tokens=250, output_tokens=0), answers=ans12
            )
        ),
    )
    res12 = await classify_news_batch_with_decision_model(
        gem_news_cli, batch12, now_utc=now, multi_item_batch=True, multi_item_chunk_size=12, urgent_tail_threshold=0.20
    )
    assert res12 is not None and len(res12) == 12
    assert gem_news_cli.decide.await_count == 1

    # 3. Digest verifier gating: works via news_classification_verifier when llm config exists & uses _noul_probs
    from monika.application.analysis.prefetch.news_digest.generation_helpers import (
        _NewsDigestGenerationHelpersComponent,
    )

    class _Host(_NewsDigestGenerationHelpersComponent):
        def __init__(self, settings: dict, verifier: object):
            self.settings = settings
            self._verifier = verifier
            self._macro_synth = verifier

    gen_verifier = SimpleNamespace(
        supports_native_decisions=False,
        classify_json=AsyncMock(return_value={"has_contradictions": True, "contradictions": []}),
    )
    dec_verifier = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "has_contradictions": "NO",
                "_noul_probs": {"has_contradictions": 0.12},
                "contradiction_severity": "none",
            }
        ),
    )
    host = _Host(
        {"llm": {"default_model": "x"}, "news_classification": {"digest_decision_gate_enabled": True}}, gen_verifier
    )
    with patch(
        "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
        return_value=dec_verifier,
    ):
        chk_clean = await host._check_digest_internal_consistency("Clean macro brief without contradictions.")
    assert chk_clean == {"has_contradictions": False, "contradictions": []}
    gen_verifier.classify_json.assert_not_awaited()

    dec_verifier.classify_json.return_value = {"has_contradictions": "YES", "_noul_probs": {"has_contradictions": 0.78}}
    with patch(
        "monika.application.analysis.prefetch.news_digest.generation_helpers.get_client_for_task",
        return_value=dec_verifier,
    ):
        chk_esc = await host._check_digest_internal_consistency("Conflicting brief text")
    assert chk_esc["has_contradictions"] is True
    gen_verifier.classify_json.assert_awaited_once()

    # Gate fallback branches: disabled gate, no gate_res, and native verifier direct
    host_dis = _Host({"news_classification": {"digest_decision_gate_enabled": False}}, gen_verifier)
    await host_dis._check_digest_internal_consistency("Text without gate")
    dec_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    host_nat = _Host({"news_classification": {"digest_decision_gate_enabled": True}}, dec_empty)
    await host_nat._check_digest_internal_consistency("Empty gate fallback")

    # Breaking second-pass exits cleanly when pass deadline (<8s remaining) leaves ver_timeout=None
    from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor

    brk_item = SimpleNamespace(
        id=99,
        title="USD Federal Reserve emergency rate cut crisis",
        summary="Unexpected emergency rate cut move.",
        published_at=now,
        fetched_at=now,
        currency_tags="USD",
        impact=None,
        sentiment=None,
        key_data_point=None,
        prefilter_flags=None,
    )
    fake_macro_port = SimpleNamespace(
        get_unclassified_news_items=AsyncMock(return_value=[brk_item]),
        count_news_items_by_impact=AsyncMock(return_value=0),
        get_recent_classified_news=AsyncMock(return_value=[]),
        get_economic_calendar=AsyncMock(return_value=[]),
    )
    fake_ana_port = SimpleNamespace(
        get_system_config=AsyncMock(return_value=None),
        set_system_config=AsyncMock(),
        get_latest_fundamental_brief=AsyncMock(return_value=None),
        update_calibration_tracking=AsyncMock(),
    )
    fake_cls_cli = SimpleNamespace(
        supports_native_decisions=False,
        classify_json=AsyncMock(
            return_value=[
                {
                    "index": 1,
                    "news_id": 99,
                    "impact": "BREAKING",
                    "confidence": 0.95,
                    "surprise_magnitude": "large",
                    "key_data_point": "Fed cuts 50bp vs 0bp consensus",
                    "currencies": ["USD"],
                    "sentiments": ["BEARISH_USD"],
                }
            ]
        ),
    )
    proc = NewsDigestProcessor({"news_classification": {"max_pass_seconds": 5.0}})
    proc._classifier = fake_cls_cli
    proc._classification_verifier = fake_cls_cli
    from tests.conftest import create_mock_async_session

    brk_session = create_mock_async_session()
    with (
        patch("monika.application.analysis.prefetch.news_digest.classification.commit_session", AsyncMock()),
        patch(
            "monika.application.analysis.prefetch.news_digest.classification.get_macro_data_port",
            return_value=fake_macro_port,
        ),
        patch(
            "monika.application.analysis.prefetch.news_digest.classification.get_analysis_data_port",
            return_value=fake_ana_port,
        ),
        patch(
            "monika.application.analysis.prefetch.news_digest.verification.get_analysis_data_port",
            return_value=fake_ana_port,
        ),
        patch.object(proc, "_get_recent_classified_titles", AsyncMock(return_value=[])),
        patch.object(proc, "_build_5day_macro_context", AsyncMock(return_value="")),
        patch.object(proc, "_get_calendar_impact_priors", AsyncMock(return_value={1: "high"})),
    ):
        processed_n = await proc.classify_unscored_news(brk_session)
    assert processed_n == 1 and brk_item.impact == "BREAKING"


@pytest.mark.asyncio
async def test_phase3_failure_taxonomy_reranker_chronicle_and_portfolio_crowding(tmp_path: Path) -> None:
    # 1. Semantic Failure Taxonomy
    dec_fail_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"failure_category": "risk_missizing", "_confidences": {"failure_category": 0.91}}
        ),
    )
    cat, conf, meta = await classify_failure_with_decision_model(
        "Kept adding excessive lot leverage despite choppy VIX spike", client=dec_fail_cli
    )
    assert cat == FailureCategory.RISK_MISSIZING and conf == 0.91 and meta["source"] == "decision_model"

    cat_fb, _, meta_fb = await classify_failure_with_decision_model(
        "Stopped out by tight stop noise",
        metrics={"pnl": -100, "atr_pips": 20.0, "sl_pips": 8.0},
        settings={"analysis": {"decision_failure_taxonomy_enabled": False}},
    )
    assert cat_fb == FailureCategory.SL_TOO_TIGHT and meta_fb["source"] == "deterministic_fallback"

    dec_bad = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(return_value={"failure_category": "unknown_slug"})
    )
    cat_unk, _, _ = await classify_failure_with_decision_model("False breakout bull trap", client=dec_bad)
    assert cat_unk == FailureCategory.FALSE_BREAKOUT

    dec_exc = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("err")))
    cat_exc, _, _ = await classify_failure_with_decision_model(
        "Wild slippage spread widening", metrics={"pnl": -50, "atr_pips": 0}, client=dec_exc
    )
    assert cat_exc == FailureCategory.EXECUTION_SLIPPAGE

    # Missing client + empty dict + indeterminate failure classification fallbacks + range regime rules
    assert get_negative_constraints_for_regime("EURUSD", "range_chop")
    assert (await classify_failure_with_decision_model("False breakout trap"))[2]["source"] == "deterministic_fallback"
    assert (
        await classify_failure_with_decision_model(
            "Choppy market",
            client=SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={})),
        )
    )[0] == FailureCategory.REGIME_MISCLASSIFICATION
    assert (
        await classify_failure_with_decision_model(
            "Overextended late chase",
            client=SimpleNamespace(
                supports_native_decisions=True,
                classify_json=AsyncMock(return_value={"failure_category": "indeterminate"}),
            ),
        )
    )[0] == FailureCategory.TIMING_LATE

    # 2. Playbook & Episodic Cross-Encoder Reranker (0% contradictory leak)
    pb_dir = tmp_path / "playbooks"
    pb_dir.mkdir(parents=True)
    (pb_dir / "eurusd_range.md").write_text(
        "---\nstatus: active\n---\nMean reversion range sell extreme.", encoding="utf-8"
    )
    (pb_dir / "eurusd_trend.md").write_text(
        "---\nstatus: active\n---\nH4 bullish pullback continuation.", encoding="utf-8"
    )
    (pb_dir / "eurusd_deprecated.md").write_text("---\nstatus: deprecated\n---\nOld rule.", encoding="utf-8")
    loader = ProgressivePlaybookLoader(base_dir=str(tmp_path))

    rerank_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "c1_relevant": 0.88,
                    "c1_contradictory_regime": 0.05,  # eurusd_trend sorted #1 -> SELECTED!
                    "c2_relevant": 0.90,
                    "c2_contradictory_regime": 0.85,  # eurusd_range sorted #2 -> DROPPED!
                }
            }
        ),
    )
    picked = await loader.get_level1_playbook_reranked("EURUSD", regime="trending_bullish", client=rerank_cli)
    assert picked is not None and "pullback continuation" in picked

    # Exact playbook match + all contradictory candidate filtering -> returns None safely
    (pb_dir / "usdjpy.md").write_text("---\nstatus: active\n---\nExact JPY rule.", encoding="utf-8")
    assert "Exact JPY rule" in (await loader.get_level1_playbook_reranked("USDJPY") or "")
    all_contra_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "c1_relevant": 0.1,
                    "c1_contradictory_regime": 0.9,
                    "c2_relevant": 0.1,
                    "c2_contradictory_regime": 0.9,
                }
            }
        ),
    )
    assert await loader.get_level1_playbook_reranked("EURUSD", regime="trending", client=all_contra_cli) is None

    assert (
        await loader.get_level1_playbook_reranked(
            "EURUSD", settings={"memory_supervisor": {"decision_reranker_enabled": False}}
        )
        is not None
    )
    # Error fallback & all-contradictory empty return
    err_rerank = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("down"))
    )
    assert (
        len(
            await rerank_candidates_with_decision_model(
                [{"label": "a", "text": "x"}], query="q", client=err_rerank, top_k=1
            )
        )
        == 1
    )
    assert await rerank_candidates_with_decision_model([], query="q") == []
    empty_rerank = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    assert (
        len(await rerank_candidates_with_decision_model([{"label": "a", "text": "x"}], query="q", client=empty_rerank))
        == 1
    )

    # Subclass override preserves legacy monkeypatches & LayeredMemoryManager precedents filtering
    class _SubLoader(ProgressivePlaybookLoader):
        def get_level1_playbook(self, symbol: str, regime: str | None = None, session_label: str | None = None):
            return "SUB_OVERRIDE"

    assert await _SubLoader(base_dir=str(tmp_path)).get_level1_playbook_reranked("EURUSD") == "SUB_OVERRIDE"

    lm = LayeredMemoryManager(settings={"llm": {"default_model": "x"}})
    lm.session_search.get_symbol_precedents_hybrid = AsyncMock(
        return_value=[
            {
                "timestamp": "2026-09-01T10:00:00",
                "stage": "exec",
                "decision": "SELL",
                "regime": "bear_chop",
                "confidence": 0.8,
                "pnl": -1.0,
                "content": "Contra precedent",
            },
            {
                "timestamp": "2026-09-02T10:00:00",
                "stage": "exec",
                "decision": "BUY",
                "regime": "bull_trend",
                "confidence": 0.9,
                "pnl": 2.0,
                "content": "Aligned precedent",
            },
        ]
    )
    prec_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "c1_relevant": 0.2,
                    "c1_contradictory_regime": 0.85,
                    "c2_relevant": 0.92,
                    "c2_contradictory_regime": 0.05,
                }
            }
        ),
    )
    with patch("monika.domain.ports.runtime_ports.get_llm_client_for_task", return_value=prec_cli):
        mem_out = await lm.get_symbol_memory(session=None, symbol="EURUSD", regime="bull_trend")
    assert "Aligned precedent" in mem_out and "Contra precedent" not in mem_out

    # Empty playbook branch (session=None) and pattern screening exception recovery branch (session present)
    with patch.object(ProgressivePlaybookLoader, "get_level1_playbook_reranked", AsyncMock(return_value=None)):
        empty_pb_mem = await lm.get_symbol_memory(session=None, symbol="ZZZXYZ", regime="bull_trend")
        assert isinstance(empty_pb_mem, str)
    fake_lm_mem_port = SimpleNamespace(get_recent_reflections=AsyncMock(return_value=[]))
    fake_lm_ana_port = SimpleNamespace(
        get_paper_trades=AsyncMock(return_value=[]),
        get_latest_pattern_screening=AsyncMock(side_effect=RuntimeError("pattern down")),
    )
    with (
        patch("monika.application.analysis.memory.layered_memory.get_memory_store_port", return_value=fake_lm_mem_port),
        patch(
            "monika.application.analysis.memory.layered_memory.get_analysis_data_port", return_value=fake_lm_ana_port
        ),
        patch.object(ProgressivePlaybookLoader, "get_level1_playbook_reranked", AsyncMock(return_value="PB_OK")),
    ):
        pat_err_mem = await lm.get_symbol_memory(session=MagicMock(), symbol="EURUSD", regime="bull_trend")
        assert "PB_OK" in pat_err_mem

    # 3. ChronicleCurator 1-Pass Retire Short-Circuit & Hints Path
    curator = ChronicleCurator(
        {"memory_supervisor": {"chronicle_decision_pretriage_enabled": True}, "llm": {"default_model": "x"}}
    )
    t_now = datetime(2026, 10, 19, 8, 0, tzinfo=timezone.utc)
    tact = [
        SimpleNamespace(
            id=501,
            event_date=t_now - timedelta(days=40),
            category="data_shock",
            severity="low",
            headline="Routine API inventory blip",
            narrative="Blah",
            currencies_affected="XTIUSD",
        ),
    ]
    perm = [
        SimpleNamespace(
            id=1,
            event_date=t_now - timedelta(days=90),
            category="policy_change",
            is_ongoing=True,
            headline="Fed Restrictive Hold",
            narrative="Hold",
            currencies_affected="USD",
        )
    ]

    retire_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"ev1_action": "retire", "ev1_is_structural": "NO", "_confidences": {"ev1_action": 0.94}}
        ),
    )
    tri_res = await curator.pretriage_tactical_events_with_decision_model(perm, tact, client=retire_cli)
    assert tri_res is not None and tri_res[501]["action"] == "retire"
    short_out = curator._build_decision_from_pretriage(tri_res, perm, tact)
    assert short_out is not None and short_out.proposals == [] and short_out.processed_tactical_ids == [501]

    fake_port = MagicMock()
    fake_port.get_chronicle_curation_inputs = AsyncMock(
        return_value={
            "tactical": [
                {
                    "id": 501,
                    "event_date": t_now - timedelta(days=40),
                    "category": "data_shock",
                    "severity": "low",
                    "headline": "Routine blip",
                    "narrative": "noise",
                    "currencies_affected": "USD",
                }
            ],
            "permanent": [
                {
                    "id": 1,
                    "event_date": t_now - timedelta(days=90),
                    "category": "policy_change",
                    "is_ongoing": True,
                    "headline": "Fed",
                    "narrative": "n",
                    "currencies_affected": "USD",
                }
            ],
        }
    )
    fake_port.apply_chronicle_curation = AsyncMock(return_value={"merged": 0, "created": 0, "retired": 1})
    with (
        patch("monika.application.analysis.memory.chronicle_curator.get_memory_store_port", return_value=fake_port),
        patch("monika.application.analysis.memory.chronicle_curator.clock.now", return_value=t_now),
        patch("monika.domain.ports.runtime_ports.get_llm_client_for_task", return_value=retire_cli),
    ):
        con_res = await curator.consolidate_matured_tactical_events(MagicMock(), force=True)
    assert con_res["stats"]["retired"] == 1

    # Hints pass through when not all retire, plus disabled/err handling
    merge_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"ev1_action": "merge", "ev1_is_structural": "YES", "_confidences": {"ev1_action": 0.90}}
        ),
    )
    assert (
        curator._build_decision_from_pretriage(
            await curator.pretriage_tactical_events_with_decision_model(perm, tact, client=merge_cli), perm, tact
        )
        is None
    )
    err_cli = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("boom")))
    assert await curator.pretriage_tactical_events_with_decision_model(perm, tact, client=err_cli) is None
    empty_tri = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    assert await curator.pretriage_tactical_events_with_decision_model(perm, tact, client=empty_tri) is None
    assert (
        await ChronicleCurator(
            {"memory_supervisor": {"chronicle_decision_pretriage_enabled": False}}
        ).pretriage_tactical_events_with_decision_model(perm, tact)
        is None
    )

    # 4. Portfolio Thematic Crowding Pre-Triage
    trades = [
        {"symbol": "EURUSD", "decision": "buy", "confidence": 0.82},
        {"symbol": "GBPUSD", "decision": "buy", "confidence": 0.78},
        {"symbol": "XAUUSD", "decision": "buy", "confidence": 0.80},
    ]
    assert (
        await pretriage_portfolio_crowding_with_decision_model(
            trades, corr_context=[], settings={"analysis": {"portfolio_crowding_pretriage_enabled": False}}
        )
        is None
    )

    crowd_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {"has_hidden_thematic_crowding": 0.89},
                "dominant_crowded_factor": "usd_beta",
                "crowding_scale_tier": 2,
            }
        ),
    )
    ct = await pretriage_portfolio_crowding_with_decision_model(
        trades, corr_context=["EURUSD & GBPUSD: +0.85"], client=crowd_cli
    )
    assert ct is not None and ct["has_hidden_thematic_crowding"] is True and ct["recommended_scale_cap"] == 0.65

    crowd_err = SimpleNamespace(
        supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("down"))
    )
    assert await pretriage_portfolio_crowding_with_decision_model(trades, corr_context=[], client=crowd_err) is None
    crowd_empty = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={}))
    assert await pretriage_portfolio_crowding_with_decision_model(trades, corr_context=[], client=crowd_empty) is None

    # ai_portfolio_synthesis wires crowding cap downward safely when Decision client active
    cro_gen = SimpleNamespace(
        supports_native_decisions=False,
        classify_json=AsyncMock(
            return_value={"recommendation": "execute_all", "keep": ["EURUSD", "GBPUSD", "XAUUSD"], "reasoning": "ok"}
        ),
    )
    fake_store = MagicMock()
    fake_store.get_latest_fundamental_brief = AsyncMock(return_value=None)
    fake_store.get_latest_vix_close = AsyncMock(return_value=18.0)
    with (
        patch("monika.application.graph.nodes.risk.portfolio_synthesis._graph_store", return_value=fake_store),
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.8, "test"))
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=cro_gen),
        patch("monika.domain.ports.runtime_ports.get_llm_client_for_task", return_value=crowd_cli),
    ):
        syn = await ai_portfolio_synthesis(
            [(t["symbol"], {"decision": t["decision"], "confidence": t["confidence"]}) for t in trades],
            session=MagicMock(),
            settings={"llm": {"default_model": "x"}},
        )
    assert syn["recommendation"] == "reduce"
    assert syn["size_adjustments"]["XAUUSD"] == 0.65

    # Uncrowded portfolio (tier 0) preserves execute_all without artificial reduction
    uncrowd_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {"has_hidden_thematic_crowding": 0.18},
                "dominant_crowded_factor": "independent_diverse",
                "crowding_scale_tier": 0,
            }
        ),
    )
    with (
        patch("monika.application.graph.nodes.risk.portfolio_synthesis._graph_store", return_value=fake_store),
        patch(
            "monika.domain.market.dynamic_correlation.get_rolling_correlation", AsyncMock(return_value=(0.1, "test"))
        ),
        patch("monika.application.graph.nodes.risk.portfolio_synthesis.get_client_for_task", return_value=cro_gen),
        patch("monika.domain.ports.runtime_ports.get_llm_client_for_task", return_value=uncrowd_cli),
    ):
        syn_ok = await ai_portfolio_synthesis(
            [(t["symbol"], {"decision": t["decision"], "confidence": t["confidence"]}) for t in trades],
            session=MagicMock(),
            settings={"llm": {"default_model": "x"}},
        )
    assert (
        syn_ok["recommendation"] == "execute_all" and syn_ok["hidden_crowding_triage"]["recommended_scale_cap"] == 1.0
    )
