"""Milestone 4 tests covering Agentic Harness, Missions, Chat/Skills, Multimodal Telegram, MAST, ToolErrorClass & Evals."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_m4_unified_turnstop_whatif_slop_and_missions(tmp_path: Path) -> None:
    """Verify #6 unified EN+ID TurnStop (What-If strip + slang BUY/SELL + slop) & #7 Mission atomic wave + Evaluator pre-gate."""
    from monika.application.agent.harness.anti_slop_gate import AntiSlopVerdict
    from monika.application.agent.harness.trade_stop_gates import TradeStopGate, _strip_hypothetical_what_if
    from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
    from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
    from monika.application.agent.missions.llm_wave_executor import (
        audit_mission_wave_with_decision_model,
        build_mission_wave_questions,
    )
    from monika.application.agent.missions.mission_evaluator import MissionEvaluator
    from monika.application.agent.missions.mission_runner import WaveExecutionOutcome
    from monika.domain.ports.mission_store_port import (
        MissionAcceptanceCriteria,
        MissionArchetype,
        MissionRecord,
        MissionStatus,
    )

    verdict_note = AntiSlopVerdict(passed=True, semantic_slop_note="clean")
    assert verdict_note.semantic_slop_note == "clean"

    draft_with_whatif = (
        "Keputusan: WAIT dulu.\n\n## Alternative What-If Scenario\nRECOMMEND: BUY at 2650 SL=2640 TP=2680"
    )
    stripped = _strip_hypothetical_what_if(draft_with_whatif)
    assert "RECOMMEND: BUY" not in stripped and "WAIT" in stripped
    assert TradeStopGate.evaluate(draft_with_whatif, VerificationEvidenceLedger()).should_stop is True

    slang_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "implicit_trade_proposal": "BUY",
                "is_grounded_in_evidence": True,
                "has_unverified_fabrication_or_exec_claim": False,
                "has_ungrounded_directional_slop": False,
                "_noul_probs": {
                    "is_grounded_in_evidence": 0.9,
                    "has_unverified_fabrication_or_exec_claim": 0.05,
                    "has_ungrounded_directional_slop": 0.05,
                },
            }
        ),
    )
    harness_no_ledger = SimpleNamespace(
        domain_profile="trading",
        settings={"llm": {"default_model": "x"}},
        faithfulness_client=slang_cli,
        verification_ledger=VerificationEvidenceLedger(),
    )
    blocked = await TurnStopAuditor._evaluate_multilingual_faithfulness_async(
        harness_no_ledger, "Gas hajar kanan emas sekarang!", [], set(), 0, stage_name="chat", stage_symbol="XAUUSD"
    )
    assert blocked is not None and "Implicit" in blocked or "implicit" in (blocked or "").lower()

    ledger_ok = VerificationEvidenceLedger()
    ledger_ok.record_general_evidence("chat_advisory_grounding", "XAUUSD", "passed", {"tool_name": "get_chart"})
    slop_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "implicit_trade_proposal": "BUY",
                "is_grounded_in_evidence": True,
                "has_unverified_fabrication_or_exec_claim": False,
                "has_ungrounded_directional_slop": True,
                "_noul_probs": {
                    "is_grounded_in_evidence": 0.9,
                    "has_unverified_fabrication_or_exec_claim": 0.1,
                    "has_ungrounded_directional_slop": 0.85,
                },
            }
        ),
    )
    harness_slop = SimpleNamespace(
        domain_profile="trading",
        settings={"llm": {"default_model": "x"}},
        faithfulness_client=slop_cli,
        verification_ledger=ledger_ok,
    )
    slop_msg = await TurnStopAuditor._evaluate_multilingual_faithfulness_async(
        harness_slop, "Hajar kanan emas!", [], {"get_chart"}, 1, stage_name="tier_medium", stage_symbol="XAUUSD"
    )
    assert slop_msg is not None and "FAITHFULNESS GUARD" in slop_msg

    # Mission wave archetype atomic questions
    q_strat = build_mission_wave_questions(MissionArchetype.STRATEGY_DISCOVERY)
    q_code = build_mission_wave_questions(MissionArchetype.CODING_ENGINEERING)
    q_res = build_mission_wave_questions(MissionArchetype.DEEP_RESEARCH_DELIVERABLE)
    assert "has_lookahead_or_data_cheating" in q_strat
    assert "claimed_complete_while_failing" in q_code
    assert "has_fabrication_or_contract_violation" in q_res

    mission_code = MissionRecord(
        mission_id="m_code",
        goal="Fix gate bug",
        goal_hash="hg1",
        archetype=MissionArchetype.CODING_ENGINEERING,
        status=MissionStatus.QUEUED,
        origin_channel="cli",
        origin_chat_id="c",
        criteria=MissionAcceptanceCriteria(
            contract_items=[{"id": "c1", "description": "pytest passes"}],
            workspace_root=str(tmp_path),
        ),
    )
    outcome = WaveExecutionOutcome(summary="All tests passed cleanly.", completed=True)
    res_halt = await audit_mission_wave_with_decision_model(
        mission_code,
        outcome,
        client=SimpleNamespace(
            supports_native_decisions=True,
            classify_json=AsyncMock(
                return_value={
                    "claimed_complete_while_failing": True,
                    "is_edit_loop_stalled": False,
                    "wave_verdict": "continue_promising",
                    "_noul_probs": {"claimed_complete_while_failing": 0.88, "is_edit_loop_stalled": 0.1},
                }
            ),
        ),
    )
    assert res_halt == {"risk_prob": 0.88, "wave_verdict": "halt_or_reject"}

    res_pivot = await audit_mission_wave_with_decision_model(
        mission_code,
        outcome,
        client=SimpleNamespace(
            supports_native_decisions=True,
            classify_json=AsyncMock(
                return_value={
                    "claimed_complete_while_failing": False,
                    "is_edit_loop_stalled": True,
                    "wave_verdict": "continue_promising",
                    "_noul_probs": {"claimed_complete_while_failing": 0.1, "is_edit_loop_stalled": 0.72},
                }
            ),
        ),
    )
    assert res_pivot == {"risk_prob": 0.72, "wave_verdict": "pivot_hypothesis"}

    res_cont = await audit_mission_wave_with_decision_model(
        mission_code,
        outcome,
        client=SimpleNamespace(
            supports_native_decisions=True,
            classify_json=AsyncMock(
                return_value={
                    "claimed_complete_while_failing": False,
                    "is_edit_loop_stalled": False,
                    "wave_verdict": "weird",
                    "_noul_probs": {"claimed_complete_while_failing": 0.05, "is_edit_loop_stalled": 0.1},
                }
            ),
        ),
    )
    assert res_cont == {"risk_prob": 0.1, "wave_verdict": "continue_promising"}

    # MissionEvaluator Decision pre-gate (fast reject p_fail >= 0.80, borderline/error proceeds to Skeptic)
    pregate_fail_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"obviously_fails_contract": True, "_noul_probs": {"obviously_fails_contract": 0.91}}
        ),
    )
    ev_fast = MissionEvaluator(
        settings={"llm": {"default_model": "x"}},
        client_resolver=MagicMock(return_value=None),
        decision_client=pregate_fail_cli,
    )
    mission_eval = MissionRecord(
        mission_id="m_eval",
        goal="Deep audit trading execution quality",
        goal_hash="hg2",
        archetype=MissionArchetype.MT5_PERFORMANCE_AUDIT,
        status=MissionStatus.QUEUED,
        origin_channel="cli",
        origin_chat_id="c",
    )
    verdict_fast = await ev_fast.evaluate_mission(
        mission_eval, recent_waves=[], generator_summary="TODO left unfinished", diff_summary="stub"
    )
    assert verdict_fast.passed is False and verdict_fast.evaluator_mode == "decision_pregate_fail"

    pregate_border_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={"obviously_fails_contract": False, "_noul_probs": {"obviously_fails_contract": 0.30}}
        ),
    )
    ev_border = MissionEvaluator(
        settings={"llm": {"default_model": "x"}},
        client_resolver=MagicMock(return_value=None),
        decision_client=pregate_border_cli,
    )
    verdict_border = await ev_border.evaluate_mission(
        mission_eval, recent_waves=[], generator_summary="Legit diff ready", diff_summary="tests ok"
    )
    assert verdict_border.evaluator_mode == "default_fail"

    ev_dis = MissionEvaluator(settings={"harness": {"mission_evaluator_pregate_enabled": False}})
    assert (
        await ev_dis._run_decision_pregate(
            mission=mission_code,
            generator_summary="x",
            diff_summary="y",
            recent_waves=[],
            settings=ev_dis._load_settings(),
            deterministic_passed=True,
        )
        is None
    )
    ev_err = MissionEvaluator(
        settings={"llm": {"default_model": "x"}},
        decision_client=SimpleNamespace(
            supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("err"))
        ),
    )
    assert (
        await ev_err._run_decision_pregate(
            mission=mission_code,
            generator_summary="x",
            diff_summary="y",
            recent_waves=[],
            settings=ev_err._load_settings(),
            deterministic_passed=True,
        )
        is None
    )
    ev_cancel = MissionEvaluator(
        settings={"llm": {"default_model": "x"}},
        decision_client=SimpleNamespace(
            supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
        ),
    )
    with pytest.raises(asyncio.CancelledError):
        await ev_cancel._run_decision_pregate(
            mission=mission_code,
            generator_summary="x",
            diff_summary="y",
            recent_waves=[],
            settings=ev_cancel._load_settings(),
            deterministic_passed=True,
        )


@pytest.mark.asyncio
async def test_m4_routing_fallbacks_single_choice_skills_and_runtime_service(tmp_path: Path) -> None:
    """Verify D9 Stage-1/2 failover + SQL criteria, _client_intent_fallbacks, and #10 64-option Single-Choice skills."""
    from monika.application.agent.chat._interactive_prompt_blocks import (
        resolve_dm_complexity_override,
        resolve_matched_skill_hints_block,
    )
    from monika.application.agent.chat.coordinator import _resolve_decision_fallbacks
    from monika.application.agent.routing.decision_tool_router import (
        build_stage2_tool_rerank_questions,
        invoke_chat_decision_intent_classifier,
        invoke_stage2_rerank,
    )
    from monika.application.skills.unified_runtime import UnifiedSkillsRuntime

    q2 = build_stage2_tool_rerank_questions(
        "berapa harga emas", [{"name": "execute_readonly_sql", "description": "run raw sql"}]
    )
    assert "execute_readonly_sql" in (q2["tool_0__execute_readonly_sql"].criteria or {}).get("false", "")

    # Stage-1 & Stage-2 failover across failing primary -> healthy fallback
    bad_cli = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("429")))
    good_s1 = SimpleNamespace(
        classify_json=AsyncMock(return_value={"intent": "opportunity_analysis", "model_tier": "medium"})
    )
    host = SimpleNamespace(_client_intent=bad_cli, _client_intent_fallbacks=[good_s1], interface="telegram")
    s1_res = await invoke_chat_decision_intent_classifier(host, "analisa xauusd")
    assert s1_res is not None and s1_res["intent"] == "opportunity_analysis"

    cancel_host = SimpleNamespace(
        _client_intent=SimpleNamespace(classify_json=AsyncMock(side_effect=asyncio.CancelledError()))
    )
    with pytest.raises(asyncio.CancelledError):
        await invoke_chat_decision_intent_classifier(cancel_host, "hi")

    good_s2 = SimpleNamespace(
        classify_json=AsyncMock(return_value={"_probabilities": {"tool_0__get_price": {"true": 0.9}}})
    )
    reranked = await invoke_stage2_rerank(
        "harga gold",
        [{"name": "get_price", "description": "price"}, {"name": "execute_readonly_sql", "description": "sql"}],
        decision_clients=[bad_cli, good_s2],
        target_cap=1,
    )
    assert reranked[0]["name"] == "get_price"

    with patch(
        "monika.domain.ports.runtime_ports.create_llm_client",
        side_effect=[SimpleNamespace(id="fb1"), RuntimeError("bad")],
    ):
        fbs = _resolve_decision_fallbacks(
            {"llm": {"task_roles": {"decision_chat_intent": {"fallbacks": ["m1", "m2"]}}}}
        )
    assert len(fbs) == 1
    assert _resolve_decision_fallbacks(None) == []

    # DM complexity override
    assert resolve_dm_complexity_override({"execution_mode": "deep_research"}) == "deep_research"
    assert resolve_dm_complexity_override({"model_tier": "none"}, has_multistep=False) == "simple"
    assert resolve_dm_complexity_override({"model_tier": "medium"}) == "medium"
    assert resolve_dm_complexity_override({"model_tier": "heavy"}) == "complex"
    assert resolve_dm_complexity_override(None) is None

    # Full-catalog Single-Choice amatch_skills_for_prompt (#10)
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    for idx, (sname, sdesc) in enumerate(
        [("strategy-lab-auditor", "WFA & Monte Carlo overfitting checks"), ("news-digest", "Macro news summaries")]
    ):
        d = skills_dir / sname
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {sname}\ndescription: {sdesc}\ncategory: GENERAL\n---\nBody {idx}\n",
            encoding="utf-8",
        )
    rt = UnifiedSkillsRuntime(search_directories=[str(skills_dir)])
    skill_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "best_skill": "strategy-lab-auditor",
                "_probabilities": {"best_skill": {"strategy-lab-auditor": 0.86, "news-digest": 0.11}},
            }
        ),
    )
    matched = await rt.amatch_skills_for_prompt("audit wfa", decision_client=skill_cli, top_k=2)
    assert matched == ["strategy-lab-auditor", "news-digest"]
    assert await rt.amatch_skills_for_prompt("") == []

    with patch("monika.application.skills.unified_runtime.get_skills_runtime", return_value=rt):
        hint_blk = await resolve_matched_skill_hints_block("audit wfa", decision_client=skill_cli)
    assert "strategy-lab-auditor" in hint_blk
    assert await resolve_matched_skill_hints_block("") == ""


@pytest.mark.asyncio
async def test_m4_voice_safety_media_vision_mast_tool_error_and_benchmark(tmp_path: Path) -> None:
    """Verify #8 VoiceSafetyGate, #9 MediaVisualGuard, #13 MAST batch, #14 ToolErrorClass triage, and D13 scorer/registry."""
    from monika.application.agent.harness._remediation_playbook import (
        ToolErrorClass,
        classify_tool_error_async,
        enrich_unknown_tool_errors_async,
    )
    from monika.application.benchmark import decision_model_scorer
    from monika.application.benchmark.invoker import invoke_decision_model
    from monika.application.benchmark.task_specs.registry import TASKS
    from monika.application.evals.mast_telemetry import (
        MastFailureMode,
        MastTelemetryCollector,
        classify_harness_signals_batch_async,
    )
    from monika.interfaces.telegram.controllers.media_vision import handle_document_message, handle_photo_message
    from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate

    # #8 VoiceSafetyGate: CONTROL_BLOCKED immutable even with native Decision client
    close_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(
            return_value={
                "voice_intent": "TRADE_ORDER",
                "active_action": "CLOSE",
                "is_negated_or_hypothetical": False,
                "_noul_probs": {"is_negated_or_hypothetical": 0.10},
            }
        ),
    )
    ctrl_res = await VoiceSafetyGate.aextract_trade_intent("emergency kill switch now", decision_client=close_cli)
    assert ctrl_res.action == "CONTROL_BLOCKED"
    close_cli.classify_json.assert_not_awaited()

    mixed_res = await VoiceSafetyGate.aextract_trade_intent(
        "jangan buy gold, close eurusd sekarang",
        audio_bytes=b"OggS",
        decision_client=close_cli,
        settings={"telegram": {"voice_native_audio_triage_enabled": True}},
    )
    assert (
        mixed_res.is_trade_command is True
        and mixed_res.action == "CLOSE"
        and mixed_res.symbol == "EURUSD"
        and mixed_res.error is None
    )

    neg_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "voice_intent": "ANALYTICAL_OR_NON_ORDER",
                "active_action": "NONE",
                "is_negated_or_hypothetical": True,
                "_noul_probs": {"is_negated_or_hypothetical": 0.89},
            }
        ),
    )
    neg_res = await VoiceSafetyGate.aextract_trade_intent("jangan close posisi gold", decision_client=neg_cli)
    assert neg_res.is_trade_command is False

    # #9 MediaVisualGuard blocks photo & PDF prompt injection BEFORE agent.handle
    fake_agent = SimpleNamespace(handle=AsyncMock(return_value=("ok", None)))
    inj_vis_cli = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(
            return_value={
                "media_category": "chart_setup",
                "contains_visual_prompt_injection": True,
                "_noul_probs": {"contains_visual_prompt_injection": 0.94},
            }
        ),
    )
    bot_inj = SimpleNamespace(
        _is_authorized=MagicMock(return_value=True),
        settings={"telegram": {"media_visual_guard_enabled": True}},
        media_decision_client=inj_vis_cli,
    )
    media_ctrl = SimpleNamespace(
        get_isolated_chat_agent=MagicMock(return_value=fake_agent),
        send_agent_outputs=AsyncMock(),
    )
    photo_obj = SimpleNamespace(
        get_file=AsyncMock(
            return_value=SimpleNamespace(
                download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"\x89PNG\r\n\x1a\n123"))
            )
        )
    )
    upd_photo = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        message=SimpleNamespace(photo=[photo_obj], caption="Cek chart ini", reply_text=AsyncMock(), chat=None),
    )
    with patch(
        "monika.interfaces.telegram.controllers.media_vision.resolve_telegram_chat_scope",
        AsyncMock(return_value=("s1", "db1", "u1", "c1", True)),
    ):
        await handle_photo_message(bot_inj, upd_photo, SimpleNamespace(), media_ctrl)
    fake_agent.handle.assert_not_awaited()
    upd_photo.message.reply_text.assert_awaited_once()

    doc_obj = SimpleNamespace(
        file_name="trap.pdf",
        mime_type="application/pdf",
        file_size=100,
        get_file=AsyncMock(
            return_value=SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"%PDF-1.4\nbody")))
        ),
    )
    upd_doc = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        message=SimpleNamespace(document=doc_obj, caption="Check", reply_text=AsyncMock(), chat=None),
    )
    await handle_document_message(bot_inj, upd_doc, SimpleNamespace(), media_ctrl)
    fake_agent.handle.assert_not_awaited()

    # #13 MAST batch paraphrases & arecord_signal
    mast_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"sig_0": "FM-2.5"}),
    )
    col = MastTelemetryCollector(max_events=8)
    evt = await col.arecord_signal("agent left untracked edits inside repo worktree", source="harness", client=mast_cli)
    assert evt.mode == MastFailureMode.FM_2_5
    assert await classify_harness_signals_batch_async([]) == []

    # #14 ToolErrorClass async classification & enrichment
    triage_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"error_class": "BROKER_MT5_EA_OR_DATA_STALE"}),
    )
    cls_res, _rc, _rem = await classify_tool_error_async("custom_probe", "glitched bridge state 999", client=triage_cli)
    assert cls_res == ToolErrorClass.BROKER_MT5_EA_OR_DATA_STALE

    out_item = SimpleNamespace(is_error=True, name="custom_probe", content="glitched bridge state 999")
    await enrich_unknown_tool_errors_async(
        [out_item], SimpleNamespace(settings={}, faithfulness_client=triage_cli, llm_client=None)
    )
    assert out_item.content.startswith("[SELF-DIAGNOSIS | Class=BROKER_MT5_EA_OR_DATA_STALE]")

    # D13: real calibration scoring without *_confidence_min + polymorphic native invoker + >=14 Decision TASKS
    cal_wrong = decision_model_scorer._score_calibration(
        {"policy_stance": "dovish", "_probabilities": {"policy_stance": {"dovish": 0.95, "hawkish": 0.05}}},
        {"policy_stance": "hawkish"},
    )
    assert cal_wrong < 2.0
    decision_tasks = [k for k, v in TASKS.items() if v.mode == "decision_model"]
    assert len(decision_tasks) >= 14 and "decision_chat_intent" in decision_tasks

    native_cli = SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={"x": 1}))
    with patch("monika.application.benchmark.invoker.make_client", return_value=native_cli):
        inv_out = await invoke_decision_model("custom_dec_mod", {}, state={"k": 1}, questions=[], prompt="eval")
    assert inv_out.raw_output == {"x": 1}


@pytest.mark.asyncio
async def test_m4_remaining_branch_coverage(tmp_path: Path) -> None:
    """Close remaining new branches in reflex_cases, scorer, unified_runtime, blocks, voice, media, mast, remediation, and agent_runtime_service."""
    from monika.application.agent.chat._interactive_prompt_blocks import (
        resolve_dm_complexity_override,
        resolve_matched_skill_hints_block,
    )
    from monika.application.agent.harness._remediation_playbook import (
        ToolErrorClass,
        classify_tool_error_async,
        enrich_unknown_tool_errors_async,
    )
    from monika.application.benchmark import decision_model_scorer
    from monika.application.benchmark.task_specs.registry import TASKS
    from monika.application.evals.mast_telemetry import MastFailureMode, classify_harness_signals_batch_async
    from monika.application.skills.unified_runtime import UnifiedSkillsRuntime
    from monika.interfaces.telegram.controllers.media_vision import (
        _audit_inbound_media_with_decision_model,
        _detect_media_mime,
        handle_photo_message,
    )
    from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate

    # 1. All 10 new Decision benchmark specs instantiate cleanly + _noul_probs calibration confidence
    for tid in (
        "decision_cognitive_track1",
        "decision_zoma_visual_audit",
        "decision_cb_policy_pdf",
        "decision_injection_batch",
        "decision_calendar_canonical",
        "decision_turnstop_audit",
        "decision_mission_wave",
        "decision_voice_safety",
        "decision_skill_matcher",
        "decision_mast_and_error_cls",
    ):
        bc = await TASKS[tid].build_case(None, {}, None)
        assert bc.context_key == tid and TASKS[tid].mode == "decision_model" and bc.questions
    assert decision_model_scorer._resolve_output_confidence(
        {"flag": True, "_noul_probs": {"flag": 0.9}}, "flag"
    ) == pytest.approx(0.9)
    assert (
        decision_model_scorer._resolve_output_confidence({"c": "a", "_probabilities": {"c": {"a": "bad"}}}, "c") == 1.0
    )

    # 2. UnifiedSkillsRuntime & _interactive_prompt_blocks fallbacks/errors/CancelledError
    empty_dir = tmp_path / "empty_skills"
    empty_dir.mkdir()
    rt_empty = UnifiedSkillsRuntime(search_directories=[str(empty_dir)])
    assert await rt_empty.amatch_skills_for_prompt("x", domain_profile="cua") == []

    one_dir = tmp_path / "one_skills"
    (one_dir / "s1").mkdir(parents=True)
    (one_dir / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: D1\ncategory: GENERAL\n---\nB\n", encoding="utf-8"
    )
    rt_one = UnifiedSkillsRuntime(search_directories=[str(one_dir)])
    assert isinstance(await rt_one.amatch_skills_for_prompt("s1", decision_client=None), list)
    assert isinstance(
        await rt_one.amatch_skills_for_prompt(
            "s1",
            decision_client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("e"))
            ),
        ),
        list,
    )
    assert isinstance(
        await rt_one.amatch_skills_for_prompt(
            "s1",
            decision_client=SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={})),
        ),
        list,
    )
    with pytest.raises(asyncio.CancelledError):
        await rt_one.amatch_skills_for_prompt(
            "s1",
            decision_client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
            ),
        )

    assert resolve_dm_complexity_override({"model_tier": "other"}) is None
    with patch(
        "monika.application.skills.unified_runtime.get_skills_runtime",
        return_value=SimpleNamespace(match_skills_for_prompt=lambda _p: ["legacy_sk"]),
    ):
        assert "legacy_sk" in await resolve_matched_skill_hints_block("hello")
    with patch(
        "monika.application.skills.unified_runtime.get_skills_runtime",
        side_effect=RuntimeError("rt down"),
    ):
        assert await resolve_matched_skill_hints_block("hello") == ""

    # 3. VoiceSafetyGate missing symbol/lots, error/empty/CancelledError & ambiguous fallback
    buy_nolot_cli = SimpleNamespace(
        supports_native_decisions=True,
        classify_json=AsyncMock(return_value={"voice_intent": "TRADE_ORDER", "active_action": "BUY"}),
    )
    r_nolot = await VoiceSafetyGate.aextract_trade_intent("tolong masuk gold", decision_client=buy_nolot_cli)
    assert r_nolot.is_trade_command is True and r_nolot.error is not None and "lot" in r_nolot.error.lower()
    r_nosym = await VoiceSafetyGate.aextract_trade_intent("tolong masuk", decision_client=buy_nolot_cli)
    assert r_nosym.is_trade_command is True and r_nosym.error is not None and "Simbol" in r_nosym.error
    assert (
        await VoiceSafetyGate.aextract_trade_intent(
            "buy gold 0.1 lot",
            decision_client=SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={})),
        )
    ).symbol == "XAUUSD"
    assert (
        await VoiceSafetyGate.aextract_trade_intent(
            "buy gold 0.1 lot",
            decision_client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("net"))
            ),
        )
    ).symbol == "XAUUSD"
    with pytest.raises(asyncio.CancelledError):
        await VoiceSafetyGate.aextract_trade_intent(
            "buy gold 0.1 lot",
            decision_client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
            ),
        )

    # 4. MediaVisualGuard MIME variants, clean caption tag, disabled/oversize/error/CancelledError
    assert _detect_media_mime(b"RIFF1234WEBP") == "image/webp"
    assert _detect_media_mime(b"GIF89a123") == "image/gif"
    assert _detect_media_mime(b"\xff\xd8\xff") == "image/jpeg"
    assert (
        await _audit_inbound_media_with_decision_model(
            b"\xff\xd8\xff", caption="hi", settings={"telegram": {"media_visual_guard_enabled": False}}
        )
    ) == (True, None)
    assert (await _audit_inbound_media_with_decision_model(b"", caption="hi")) == (True, None)
    assert (
        await _audit_inbound_media_with_decision_model(
            b"\xff\xd8\xff",
            caption="hi",
            decision_client=SimpleNamespace(
                supports_native_decisions=True, supports_vision=True, classify_json=AsyncMock(return_value={})
            ),
        )
    ) == (True, None)
    assert (
        await _audit_inbound_media_with_decision_model(
            b"\xff\xd8\xff",
            caption="hi",
            decision_client=SimpleNamespace(
                supports_native_decisions=True,
                supports_vision=True,
                classify_json=AsyncMock(side_effect=RuntimeError("e")),
            ),
        )
    ) == (True, None)
    with pytest.raises(asyncio.CancelledError):
        await _audit_inbound_media_with_decision_model(
            b"\xff\xd8\xff",
            caption="hi",
            decision_client=SimpleNamespace(
                supports_native_decisions=True,
                supports_vision=True,
                classify_json=AsyncMock(side_effect=asyncio.CancelledError()),
            ),
        )
    clean_agent = SimpleNamespace(handle=AsyncMock(return_value=("analyzed", None)))
    bot_clean = SimpleNamespace(
        _is_authorized=MagicMock(return_value=True),
        settings={"telegram": {"media_visual_guard_enabled": True}},
        media_decision_client=SimpleNamespace(
            supports_native_decisions=True,
            supports_vision=True,
            classify_json=AsyncMock(
                return_value={"media_category": "chart_setup", "contains_visual_prompt_injection": False}
            ),
        ),
    )
    media_ctrl_clean = SimpleNamespace(
        get_isolated_chat_agent=MagicMock(return_value=clean_agent),
        send_agent_outputs=AsyncMock(),
    )
    photo_clean = SimpleNamespace(
        get_file=AsyncMock(
            return_value=SimpleNamespace(
                download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"\xff\xd8\xff123"))
            )
        )
    )
    upd_clean = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        message=SimpleNamespace(photo=[photo_clean], caption="Cek chart ini", reply_text=AsyncMock(), chat=None),
    )
    with patch(
        "monika.interfaces.telegram.controllers.media_vision.resolve_telegram_chat_scope",
        AsyncMock(return_value=("s1", "db1", "u1", "c1", True)),
    ):
        await handle_photo_message(bot_clean, upd_clean, SimpleNamespace(), media_ctrl_clean)
    assert "[MEDIA_CATEGORY: chart_setup]" in clean_agent.handle.call_args.args[0]

    # 5. MAST & ToolErrorClass error/CancelledError/invalid fallback
    assert await classify_harness_signals_batch_async(["repeat loop detected"]) == [MastFailureMode.FM_1_3]
    assert await classify_harness_signals_batch_async(
        ["paraphrased unknown problem"],
        client=SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("e"))),
    ) == [MastFailureMode.FM_1_1]
    assert await classify_harness_signals_batch_async(
        ["paraphrased unknown problem"],
        client=SimpleNamespace(supports_native_decisions=True, classify_json=AsyncMock(return_value={})),
    ) == [MastFailureMode.FM_1_1]
    with pytest.raises(asyncio.CancelledError):
        await classify_harness_signals_batch_async(
            ["paraphrased unknown problem"],
            client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
            ),
        )

    assert (await classify_tool_error_async("foo", "unknown tool foo"))[0] == ToolErrorClass.UNKNOWN_OR_UNMOUNTED_TOOL
    assert (
        await classify_tool_error_async(
            "foo",
            "weird err",
            client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(return_value={"error_class": "BAD"})
            ),
        )
    )[0] == ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR
    assert (
        await classify_tool_error_async(
            "foo",
            "weird err",
            client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=RuntimeError("e"))
            ),
        )
    )[0] == ToolErrorClass.SCHEMA_OR_PARAMETER_ERROR
    with pytest.raises(asyncio.CancelledError):
        await classify_tool_error_async(
            "foo",
            "weird err",
            client=SimpleNamespace(
                supports_native_decisions=True, classify_json=AsyncMock(side_effect=asyncio.CancelledError())
            ),
        )
    assert await enrich_unknown_tool_errors_async([], None) == []
