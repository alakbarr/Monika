# ==============================================================================
# File: application/benchmark/task_specs/registry.py
# ==============================================================================

"""
Benchmark task specification registry mapping all task roles.
"""

from __future__ import annotations

from .base import TaskSpec
from .chat_cases import (
    _case_chat_deep,
    _case_chat_fast,
    _case_chat_medium,
    _case_code_reviewer,
    _case_coding_agent,
    _case_cua_desktop_operator,
    _case_decision_chat_intent,
    _case_plan_architect,
    _case_repo_researcher,
    _case_voice_transcription,
)
from .debate_cases import (
    _case_adjudication_verifier,
    _case_debate_bear,
    _case_debate_bull,
    _case_debate_judge,
    _case_stage2_adjudicator,
)
from .general_autonomous_cases import (
    _case_autonomous_cli_workflow,
    _case_autonomous_coding_repair,
    _case_autonomous_multi_turn_research,
    _case_autonomous_workspace_recovery,
)
from .macro_cases import (
    _case_context_compaction,
    _case_deep_research,
    _case_deep_research_synthesizer,
    _case_strategy_discovery,
    _case_fundamental_verifier,
    _case_macro_chronicle_curator,
    _case_report_synthesizer,
    _case_stage1_escalation,
    _case_stage1_fundamental,
    _case_stage1_shadow_check,
    _case_stage1_delta_revision,
)
from .news_cases import (
    _case_cot_precompute,
    _case_news_classification,
    _case_news_classification_escalation,
    _case_news_classification_verifier,
    _case_news_digest,
    _case_news_digest_macro_overview,
    _case_news_digest_verifier,
)
from .reflex_cases import (
    _case_decision_calendar_canonical,
    _case_decision_cb_policy_pdf,
    _case_decision_cognitive_track1,
    _case_decision_exit_prescreen,
    _case_decision_injection_batch,
    _case_decision_mast_and_error_cls,
    _case_decision_mission_wave,
    _case_decision_news_realtime,
    _case_decision_position_guard,
    _case_decision_skill_matcher,
    _case_decision_trigger_validator,
    _case_decision_turnstop_audit,
    _case_decision_voice_safety,
    _case_decision_zoma_visual_audit,
    _case_harness_context_efficiency,
    _case_harness_hallucination_detect,
    _case_harness_self_correction,
    _case_trade_reflection,
)
from .risk_cases import (
    _case_adversarial_check,
    _case_portfolio_synthesis,
)
from .specialist_cases import (
    _case_pattern_context_verifier,
    _case_specialist_macro,
    _case_specialist_sentiment,
    _case_specialist_technical,
)
from .stage2_cases import (
    _case_stage2_prescreen,
    _case_stage2_primary,
    _case_stage2_secondary,
    _case_stage2_session_trigger,
)

TASKS: dict[str, TaskSpec] = {
    # 1. Macro Analysis & Verification
    "stage1_fundamental": TaskSpec("stage1_fundamental", "macro", "agent", _case_stage1_fundamental),
    "stage1_escalation": TaskSpec("stage1_escalation", "macro", "agent", _case_stage1_escalation),
    "stage1_shadow_check": TaskSpec("stage1_shadow_check", "macro", "json", _case_stage1_shadow_check),
    "stage1_delta_revision": TaskSpec("stage1_delta_revision", "macro", "json", _case_stage1_delta_revision),
    "fundamental_verifier": TaskSpec("fundamental_verifier", "macro", "json", _case_fundamental_verifier),
    "deep_research": TaskSpec("deep_research", "macro", "agent", _case_deep_research),
    "strategy_discovery": TaskSpec("strategy_discovery", "macro", "agent", _case_strategy_discovery),
    "report_synthesizer": TaskSpec("report_synthesizer", "macro", "text", _case_report_synthesizer),
    "context_compaction": TaskSpec("context_compaction", "macro", "text", _case_context_compaction),
    "macro_chronicle_curator": TaskSpec("macro_chronicle_curator", "macro", "json", _case_macro_chronicle_curator),
    # 2. Stage 2 Per-Asset Decisions
    "stage2_per_asset_primary": TaskSpec("stage2_per_asset_primary", "trade_decision", "agent", _case_stage2_primary),
    "stage2_per_asset_secondary": TaskSpec(
        "stage2_per_asset_secondary", "trade_decision", "agent", _case_stage2_secondary
    ),
    "stage2_session_trigger": TaskSpec(
        "stage2_session_trigger", "trade_decision", "agent", _case_stage2_session_trigger
    ),
    "stage2_prescreen": TaskSpec("stage2_prescreen", "trade_decision", "json", _case_stage2_prescreen),
    # 3. Domain Specialists
    "specialist_technical": TaskSpec("specialist_technical", "specialist", "json", _case_specialist_technical),
    "specialist_sentiment": TaskSpec("specialist_sentiment", "specialist", "json", _case_specialist_sentiment),
    "specialist_macro": TaskSpec("specialist_macro", "specialist", "json", _case_specialist_macro),
    "pattern_context_verifier": TaskSpec(
        "pattern_context_verifier", "specialist", "json", _case_pattern_context_verifier
    ),
    # 4. Dialectical Debate & Arbitration
    "debate_bull": TaskSpec("debate_bull", "debate", "custom", _case_debate_bull),
    "debate_bear": TaskSpec("debate_bear", "debate", "custom", _case_debate_bear),
    "debate_judge": TaskSpec("debate_judge", "debate", "custom", _case_debate_judge),
    "adjudication_verifier": TaskSpec("adjudication_verifier", "debate", "json", _case_adjudication_verifier),
    # 5. Risk Fortress & Portfolio Management
    "portfolio_synthesis": TaskSpec("portfolio_synthesis", "risk", "json", _case_portfolio_synthesis),
    "adversarial_check": TaskSpec("adversarial_check", "risk", "json", _case_adversarial_check),
    "trade_reflection": TaskSpec("trade_reflection", "reflection", "json", _case_trade_reflection),
    # 6. News Ingestion & Processing
    "news_classification": TaskSpec("news_classification", "news", "json", _case_news_classification),
    "news_classification_escalation": TaskSpec(
        "news_classification_escalation", "news", "json", _case_news_classification_escalation
    ),
    "news_classification_verifier": TaskSpec(
        "news_classification_verifier", "news", "json", _case_news_classification_verifier
    ),
    "news_digest": TaskSpec("news_digest", "news", "text", _case_news_digest),
    "news_digest_macro_overview": TaskSpec(
        "news_digest_macro_overview", "news", "text", _case_news_digest_macro_overview
    ),
    "news_digest_verifier": TaskSpec("news_digest_verifier", "news", "json", _case_news_digest_verifier),
    "cot_precompute": TaskSpec("cot_precompute", "news", "text", _case_cot_precompute),
    # 7. Decision Model High-Speed Reflexes
    "decision_news_realtime": TaskSpec(
        "decision_news_realtime", "news", "decision_model", _case_decision_news_realtime
    ),
    "decision_trigger_validator": TaskSpec(
        "decision_trigger_validator", "trade_decision", "decision_model", _case_decision_trigger_validator
    ),
    "decision_position_guard": TaskSpec(
        "decision_position_guard", "risk", "decision_model", _case_decision_position_guard
    ),
    "decision_exit_prescreen": TaskSpec(
        "decision_exit_prescreen", "risk", "decision_model", _case_decision_exit_prescreen
    ),
    "decision_chat_intent": TaskSpec("decision_chat_intent", "chat", "decision_model", _case_decision_chat_intent),
    "decision_cognitive_track1": TaskSpec(
        "decision_cognitive_track1", "trade_decision", "decision_model", _case_decision_cognitive_track1
    ),
    "decision_zoma_visual_audit": TaskSpec(
        "decision_zoma_visual_audit", "risk", "decision_model", _case_decision_zoma_visual_audit
    ),
    "decision_cb_policy_pdf": TaskSpec(
        "decision_cb_policy_pdf", "macro", "decision_model", _case_decision_cb_policy_pdf
    ),
    "decision_injection_batch": TaskSpec(
        "decision_injection_batch", "news", "decision_model", _case_decision_injection_batch
    ),
    "decision_calendar_canonical": TaskSpec(
        "decision_calendar_canonical", "macro", "decision_model", _case_decision_calendar_canonical
    ),
    "decision_turnstop_audit": TaskSpec(
        "decision_turnstop_audit", "trade_decision", "decision_model", _case_decision_turnstop_audit
    ),
    "decision_mission_wave": TaskSpec("decision_mission_wave", "coding", "decision_model", _case_decision_mission_wave),
    "decision_voice_safety": TaskSpec("decision_voice_safety", "chat", "decision_model", _case_decision_voice_safety),
    "decision_skill_matcher": TaskSpec(
        "decision_skill_matcher", "chat", "decision_model", _case_decision_skill_matcher
    ),
    "decision_mast_and_error_cls": TaskSpec(
        "decision_mast_and_error_cls", "coding", "decision_model", _case_decision_mast_and_error_cls
    ),
    # 8. Interactive Assistants & Omnichannel (Unified 4-tier)
    "chat_fast": TaskSpec("chat_fast", "chat", "chat", _case_chat_fast),
    "chat_medium": TaskSpec("chat_medium", "chat", "chat", _case_chat_medium),
    "chat_deep": TaskSpec("chat_deep", "chat", "chat", _case_chat_deep),
    "voice_transcription": TaskSpec("voice_transcription", "chat", "json", _case_voice_transcription),
    # 9. General Engineering, Research, Planning & CUA (G9 Roles)
    "coding_agent": TaskSpec("coding_agent", "coding", "text", _case_coding_agent),
    "code_reviewer": TaskSpec("code_reviewer", "coding", "text", _case_code_reviewer),
    "repo_researcher": TaskSpec("repo_researcher", "coding", "text", _case_repo_researcher),
    "plan_architect": TaskSpec("plan_architect", "coding", "text", _case_plan_architect),
    "cua_desktop_operator": TaskSpec("cua_desktop_operator", "coding", "text", _case_cua_desktop_operator),
    "deep_research_synthesizer": TaskSpec(
        "deep_research_synthesizer", "macro", "text", _case_deep_research_synthesizer
    ),
    # 10. Harness Auditing & Specialist Adjudication Probes
    "probe_stage2_adjudication": TaskSpec("probe_stage2_adjudication", "debate", "json", _case_stage2_adjudicator),
    "harness_hallucination_detect": TaskSpec(
        "harness_hallucination_detect", "macro", "json", _case_harness_hallucination_detect
    ),
    "harness_context_efficiency": TaskSpec(
        "harness_context_efficiency", "macro", "text", _case_harness_context_efficiency
    ),
    "harness_self_correction": TaskSpec(
        "harness_self_correction", "trade_decision", "json", _case_harness_self_correction
    ),
    # 11. General Autonomous Agent Workflows (Coding, Research, CLI, Workspace Recovery)
    "autonomous_coding_repair": TaskSpec("autonomous_coding_repair", "coding", "text", _case_autonomous_coding_repair),
    "autonomous_multi_turn_research": TaskSpec(
        "autonomous_multi_turn_research", "coding", "text", _case_autonomous_multi_turn_research
    ),
    "autonomous_cli_workflow": TaskSpec("autonomous_cli_workflow", "coding", "text", _case_autonomous_cli_workflow),
    "autonomous_workspace_recovery": TaskSpec(
        "autonomous_workspace_recovery", "coding", "text", _case_autonomous_workspace_recovery
    ),
}
