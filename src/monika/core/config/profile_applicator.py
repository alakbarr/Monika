# ==============================================================================
# File: config/profile_applicator.py
# ==============================================================================

"""
Profile Applicator for Monika LLM Task Roles.
Deterministic, multi-provider mapping for all 61 canonical task roles across 6 operational profiles:
  1. high_analysis_high_freq: Analisis Tinggi — Frekuensi Tinggi
  2. high_analysis_low_freq:  Analisis Tinggi — Frekuensi Rendah
  3. simple_task_high_freq:   Tugas Sederhana — Frekuensi Tinggi
  4. simple_task_low_freq:    Tugas Sederhana — Frekuensi Rendah
  5. low_latency_smart:       Latensi Rendah — Cerdas
  6. low_latency_cheap:       Latensi Rendah — Murah / Hemat
"""

import logging
import os
from collections.abc import Callable
from typing import Any, Dict, List, Optional

logger = logging.getLogger("TradingAgent.ProfileApplicator")

ALL_TASK_ROLES = [
    "stage1_shadow_check",
    "stage1_fundamental",
    "stage1_escalation",
    "stage1_delta_revision",
    "stage2_per_asset_primary",
    "stage2_per_asset_secondary",
    "stage2_session_trigger",
    "stage2_prescreen",
    "debate_bear",
    "debate_bull",
    "debate_judge",
    "risk_gate_conservative",
    "risk_gate_aggressive",
    "risk_gate_neutral",
    "risk_gate",
    "macro_analyst",
    "sentiment_analyst",
    "portfolio_manager_per_trade",
    "adversarial_check",
    "news_classification",
    "decision_news_realtime",
    "decision_trigger_validator",
    "decision_position_guard",
    "decision_telegram_intent",
    "decision_exit_prescreen",
    "news_classification_escalation",
    "news_classification_verifier",
    "news_digest",
    "news_digest_macro_overview",
    "news_digest_verifier",
    "fundamental_verifier",
    "adjudication_verifier",
    "cot_precompute",
    "specialist_technical",
    "specialist_sentiment",
    "specialist_macro",
    "portfolio_synthesis",
    "stage2_adjudicator",
    "trade_reflection",
    "macro_chronicle_curator",
    "chat_telegram",
    "chat_telegram_medium",
    "chat_telegram_complex",
    "chat_interactive_fast",
    "chat_interactive_balanced",
    "chat_interactive_reasoning",
    "chat_interactive_pro",
    "deep_research",
    "context_compaction",
    "summarizer",
    "report_synthesizer",
    "pattern_context_verifier",
    "decision_debate_evaluator",
    "strategy_discovery",
    "voice_transcription",
    "coding_agent",
    "code_reviewer",
    "repo_researcher",
    "plan_architect",
    "cua_desktop_operator",
    "deep_research_synthesizer",
]
ALL_CANONICAL_ROLES = ALL_TASK_ROLES
# Deprecated compatibility alias retained only for external callers/tests expecting ALL_49_ROLES.
ALL_49_ROLES = ALL_TASK_ROLES


PROFILE_METADATA = {
    "high_analysis_high_freq": {
        "title": "High Analysis — High Frequency",
        "description": "Active scalping and intraday trading. Deep multi-step reasoning with rapid turnover. Suitable for volatile markets.",
        "recommended_keys": ["gemini", "openrouter", "anthropic", "9router"],
    },
    "high_analysis_low_freq": {
        "title": "High Analysis — Low Frequency",
        "description": "Swing trading and macro overview. Rigorous reasoning at wider evaluation intervals (4-8h) to conserve rate limits.",
        "recommended_keys": ["gemini", "openrouter", "anthropic"],
    },
    "simple_task_high_freq": {
        "title": "Simple Tasks — High Frequency",
        "description": "Rapid technical screening and continuous indicator polling. Minimal token and rate-limit overhead.",
        "recommended_keys": ["gemini", "groq", "9router"],
    },
    "simple_task_low_freq": {
        "title": "Simple Tasks — Low Frequency",
        "description": "Passive market monitoring with 1-2 periodic evaluations per day. Fully sustainable on a single free Gemini API key.",
        "recommended_keys": ["gemini"],
    },
    "low_latency_smart": {
        "title": "Low Latency — Smart",
        "description": "Rapid execution against price spikes (flash crash, trailing stops) with high-fidelity validation logic.",
        "recommended_keys": ["gemini", "groq", "anthropic"],
    },
    "low_latency_cheap": {
        "title": "Low Latency — Cost-Optimized",
        "description": "Maximum cost efficiency (free-tier friendly), high execution throughput. Ideal for testing and educational use.",
        "recommended_keys": ["gemini", "9router"],
    },
}


class ProfileApplicator:
    """Generates complete canonical task-role LLM configuration dictionary based on profile and available keys."""

    _CREDENTIAL_PROBE: Callable[[dict[str, str]], dict[str, bool]] | None = None

    @classmethod
    def register_credential_probe(cls, probe: Callable[[dict[str, str]], dict[str, bool]] | None) -> None:
        """Register an optional outer-layer credential probe for OAuth/CLI subscription providers."""
        cls._CREDENTIAL_PROBE = probe

    @classmethod
    def detect_available_providers(
        cls,
        env_dict: dict[str, str] | None = None,
        credential_probe: Callable[[dict[str, str]], dict[str, bool]] | None = None,
    ) -> dict[str, bool]:
        """Detect which providers have valid API keys or subscription credentials (zero subprocesses)."""
        import shutil

        env = dict(env_dict) if env_dict is not None else dict(os.environ)
        has_vault_opencode = False
        has_opencode_cli = bool(shutil.which("opencode") or env.get("OPENCODE_CLI_PATH"))
        has_codex = bool(env.get("CODEX_ACCESS_TOKEN"))
        has_claude_agent = bool(shutil.which("claude") or env.get("CLAUDE_CLI_PATH") or env.get("OPENCODE_CLAUDE_PATH"))
        if env_dict is None:
            try:
                from monika.core.security.credential_vault import vault

                has_vault_opencode = bool(vault.get_secret("OPENCODE_API_KEY"))
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            probe_fn = credential_probe or cls._CREDENTIAL_PROBE
            if probe_fn is not None:
                try:
                    probed = probe_fn(env) or {}
                    has_vault_opencode = has_vault_opencode or bool(probed.get("opencode", False))
                    has_codex = has_codex or bool(probed.get("codex", False))
                    has_claude_agent = has_claude_agent or bool(probed.get("claude_agent", False))
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        return {
            "gemini": bool(env.get("GEMINI_API_KEY") or env.get("GEMINI_API_KEYS")),
            "openrouter": bool(env.get("OPENROUTER_API_KEY") or env.get("OPENROUTER_API_KEYS")),
            "anthropic": bool(env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_API_KEYS")),
            "openai": bool(env.get("OPENAI_API_KEY")),
            "groq": bool(env.get("GROQ_API_KEY") or env.get("GROQ_API_KEYS")),
            "deepseek": bool(env.get("DEEPSEEK_API_KEY")),
            "opencode": bool(env.get("OPENCODE_API_KEY")) or has_vault_opencode or has_opencode_cli,
            "ollama": bool(
                env.get("OLLAMA_HOST")
                or env.get("OLLAMA_BASE_URL")
                or env.get("ENABLE_OLLAMA", "").lower() in ("1", "true", "yes")
            ),
            "zai": bool(env.get("ZAI_API_KEY") or env.get("ZAI_API_KEYS") or env.get("GLM_API_KEY")),
            "openai_compatible": bool(env.get("OPENAI_COMPATIBLE_BASE_URL") or env.get("OPENAI_COMPATIBLE_API_KEY")),
            "codex": has_codex,
            "claude_agent": has_claude_agent,
            "9router": bool(env.get("ENABLE_9ROUTER", "true").lower() in ("1", "true", "yes")),
        }

    @staticmethod
    def _first_enabled_fallback(
        primary_model: str,
        candidates: list[tuple[bool, str]],
    ) -> str:
        for enabled, model_id in candidates:
            if enabled and model_id and model_id != primary_model:
                return model_id
        return primary_model

    @classmethod
    def build_task_roles_config(
        cls,
        profile_key: str = "low_latency_cheap",
        available_providers: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        """
        Build complete task_roles dictionary for all 61 canonical roles deterministically.
        Ensures NO orphan role falls back to an unconfigured provider.
        """
        if profile_key not in PROFILE_METADATA:
            profile_key = "low_latency_cheap"

        provs = available_providers if available_providers is not None else cls.detect_available_providers()
        has_gemini = bool(provs.get("gemini", False))
        has_anthropic = bool(provs.get("anthropic", False))
        has_openai = bool(provs.get("openai", False))
        has_deepseek = bool(provs.get("deepseek", False))
        has_zai = bool(provs.get("zai", False))
        has_openrouter = bool(provs.get("openrouter", False))
        has_groq = bool(provs.get("groq", False))
        has_ollama = bool(provs.get("ollama", False))
        has_openai_compatible = bool(provs.get("openai_compatible", False))
        has_9router = bool(provs.get("9router", False))

        # ── Model Selection Strategy ──────────────────────────────────────────
        # Heavy reasoning models (Judges, Reflections, Macro Synthesis)
        if has_anthropic and profile_key in ("high_analysis_high_freq", "high_analysis_low_freq"):
            heavy_primary = "claude-3-5-sonnet"
            heavy_fallback = cls._first_enabled_fallback(
                heavy_primary,
                [
                    (has_gemini, "gemini-3.8-flash"),
                    (has_openrouter, "openrouter/free"),
                    (has_openai, "gpt-5.4"),
                    (has_deepseek, "deepseek-reasoner"),
                    (has_anthropic, "claude-3-5-haiku-20241022"),
                ],
            )
        elif has_gemini:
            heavy_primary = "gemini-3.8-flash" if profile_key != "high_analysis_low_freq" else "gemini-3.7-flash"
            heavy_fallback = "gemini-3.5-flash-lite"
        elif has_anthropic:
            heavy_primary = "claude-3-5-sonnet"
            heavy_fallback = "claude-3-5-haiku-20241022"
        elif has_openai:
            heavy_primary = "gpt-5.4"
            heavy_fallback = "gpt-4o-mini"
        elif has_deepseek:
            heavy_primary = "deepseek-reasoner"
            heavy_fallback = "deepseek-chat"
        elif has_zai:
            heavy_primary = "zai:glm-5"
            heavy_fallback = "zai:glm-5.3-flash"
        elif has_openrouter:
            heavy_primary = "openrouter/anthropic/claude-3.5-sonnet"
            heavy_fallback = "openrouter/google/gemini-3.5-flash"
        elif has_ollama:
            heavy_primary = "ollama:qwen3:14b"
            heavy_fallback = "ollama:llama3.2"
        elif has_openai_compatible:
            heavy_primary = "openai_compatible:default"
            heavy_fallback = "openai_compatible:default"
        elif has_9router:
            heavy_primary = "kr/claude-sonnet-4.5"
            heavy_fallback = "kr/claude-sonnet-4.5-thinking"
        elif has_groq:
            heavy_primary = "groq-qwen3.8-27b"
            heavy_fallback = "groq-gpt-oss-20b"
        else:
            heavy_primary = "gemini-3.5-flash-lite"
            heavy_fallback = "gemini-3.1-flash-lite"

        # Debater models (Bull, Bear, Specialists)
        if has_gemini:
            debater_primary = (
                "gemini-3.8-flash"
                if "high_analysis" in profile_key or profile_key == "low_latency_smart"
                else "gemini-3.5-flash-lite"
            )
            debater_fallback = "gemini-3.5-flash-lite"
        elif has_anthropic:
            debater_primary = "claude-3-5-sonnet" if "high_analysis" in profile_key else "claude-3-5-haiku-20241022"
            debater_fallback = (
                "claude-3-5-haiku-20241022" if debater_primary != "claude-3-5-haiku-20241022" else "claude-3-5-sonnet"
            )
        elif has_openai:
            debater_primary = "gpt-4o"
            debater_fallback = "gpt-4o-mini"
        elif has_deepseek:
            debater_primary = "deepseek-chat"
            debater_fallback = "deepseek-reasoner"
        elif has_zai:
            debater_primary = "zai:glm-5.3"
            debater_fallback = "zai:glm-5.3-flash"
        elif has_groq and profile_key in ("simple_task_high_freq", "low_latency_smart"):
            debater_primary = "groq-qwen3.8-27b"
            debater_fallback = "groq-gpt-oss-20b"
        elif has_openrouter:
            debater_primary = "openrouter/google/gemini-3.5-flash"
            debater_fallback = "openrouter/free"
        elif has_ollama:
            debater_primary = "ollama:qwen3:8b"
            debater_fallback = "ollama:llama3.2"
        elif has_openai_compatible:
            debater_primary = "openai_compatible:default"
            debater_fallback = "openai_compatible:default"
        elif has_9router:
            debater_primary = "kr/claude-sonnet-4.5"
            debater_fallback = "kr/claude-sonnet-4.5-thinking"
        elif has_groq:
            debater_primary = "groq-qwen3.8-27b"
            debater_fallback = "groq-gpt-oss-20b"
        else:
            debater_primary = "gemini-3.5-flash-lite"
            debater_fallback = "gemini-3.1-flash-lite"

        # Fast screening / classification / micro-gates models (High rate-limit tolerance: 500 RPD)
        if has_groq and profile_key in ("simple_task_high_freq", "low_latency_smart", "low_latency_cheap"):
            fast_primary = "groq-gpt-oss-20b"
            fast_fallback = cls._first_enabled_fallback(
                fast_primary,
                [
                    (has_gemini, "gemini-3.1-flash-lite"),
                    (has_groq, "groq-qwen3.8-27b"),
                ],
            )
        elif has_gemini:
            fast_primary = "gemini-3.5-flash-lite"
            fast_fallback = "gemini-3.1-flash-lite"
        elif has_anthropic:
            fast_primary = "claude-3-5-haiku-20241022"
            fast_fallback = "claude-3-5-sonnet"
        elif has_openai:
            fast_primary = "gpt-4o-mini"
            fast_fallback = "gpt-5.4-nano"
        elif has_deepseek:
            fast_primary = "deepseek-chat"
            fast_fallback = "deepseek-chat"
        elif has_zai:
            fast_primary = "zai:glm-5.3-flash"
            fast_fallback = "zai:glm-4.7"
        elif has_groq:
            fast_primary = "groq-gpt-oss-20b"
            fast_fallback = "groq-qwen3.8-27b"
        elif has_openrouter:
            fast_primary = "openrouter/free"
            fast_fallback = "openrouter/google/gemini-3.5-flash"
        elif has_ollama:
            fast_primary = "ollama:llama3.2"
            fast_fallback = "ollama:qwen3:8b"
        elif has_openai_compatible:
            fast_primary = "openai_compatible:default"
            fast_fallback = "openai_compatible:default"
        elif has_9router:
            fast_primary = "kr/claude-sonnet-4.5"
            fast_fallback = "kr/claude-sonnet-4.5-thinking"
        else:
            fast_primary = "gemini-3.1-flash-lite"
            fast_fallback = "gemini-3.5-flash-lite"

        # Decision Model Micro-Gates
        decision_primary = "gemini-3.1-flash-lite" if has_gemini else fast_primary
        decision_fallback = fast_fallback

        # Group classification of canonical task roles
        heavy_roles = {
            "stage1_fundamental",
            "stage1_escalation",
            "stage2_per_asset_primary",
            "stage2_per_asset_secondary",
            "stage2_adjudicator",
            "debate_judge",
            "trade_reflection",
            "portfolio_synthesis",
            "deep_research",
            "deep_research_synthesizer",
            "coding_agent",
            "code_reviewer",
            "plan_architect",
            "report_synthesizer",
            "chat_telegram_complex",
            "macro_analyst",
        }
        ultra_heavy_roles = {
            "deep_research",
            "deep_research_synthesizer",
            "coding_agent",
            "plan_architect",
        }

        debater_roles = {
            "debate_bull",
            "debate_bear",
            "sentiment_analyst",
            "specialist_technical",
            "specialist_sentiment",
            "specialist_macro",
            "adversarial_check",
            "portfolio_manager_per_trade",
            "fundamental_verifier",
            "adjudication_verifier",
            "pattern_context_verifier",
            "repo_researcher",
            "cua_desktop_operator",
            "risk_gate",
            "risk_gate_conservative",
            "risk_gate_aggressive",
            "risk_gate_neutral",
        }

        decision_micro_roles = {
            "decision_news_realtime",
            "decision_trigger_validator",
            "decision_position_guard",
            "decision_telegram_intent",
            "decision_exit_prescreen",
            "decision_debate_evaluator",
        }

        task_roles_config: dict[str, Any] = {}

        for role in ALL_TASK_ROLES:
            if role == "chat_interactive_fast":
                p_mod = "gemini-3.5-flash-lite" if has_gemini else fast_primary
                fb_mod = "gemini-3.1-flash-lite" if has_gemini else fast_fallback
                tokens = 4096
                temp = 0.2
            elif role == "chat_interactive_balanced":
                p_mod = "gemini-3.7-flash" if has_gemini else debater_primary
                fb_mod = "gemini-3.6-flash" if has_gemini else debater_fallback
                tokens = 4096
                temp = 0.1
            elif role == "chat_interactive_reasoning":
                p_mod = "gemini-3.8-flash" if has_gemini else heavy_primary
                fb_mod = "gemini-3.7-flash" if has_gemini else heavy_fallback
                tokens = 8192
                temp = 0.0
            elif role == "chat_interactive_pro":
                p_mod = "gemini-3.1-pro-preview" if has_gemini else heavy_primary
                fb_mod = "gemini-3.8-flash" if has_gemini else heavy_fallback
                tokens = 8192
                temp = 0.0
            elif role == "voice_transcription":
                if has_gemini or not any(provs.values()):
                    p_mod = "gemini-3.8-live" if has_gemini else "gemini-3.5-transcribe-live"
                    fb_mod = "gemini-3.8-live-extended-thinking" if has_gemini else "gemini-3-flash-live"
                elif has_openai:
                    p_mod = "gpt-4o-transcribe"
                    fb_mod = "whisper-1"
                elif has_groq:
                    p_mod = "whisper-large-v3-turbo"
                    fb_mod = fast_fallback
                else:
                    p_mod = fast_primary
                    fb_mod = fast_fallback
                tokens = 2048
                temp = 0.0
            elif role in heavy_roles:
                p_mod = heavy_primary
                fb_mod = heavy_fallback
                tokens = 16384 if role in ultra_heavy_roles else 8192
                temp = 0.0
            elif role in debater_roles:
                p_mod = debater_primary
                fb_mod = debater_fallback
                tokens = (
                    8192
                    if role
                    in {
                        "repo_researcher",
                        "cua_desktop_operator",
                        "risk_gate",
                        "risk_gate_conservative",
                        "risk_gate_aggressive",
                        "risk_gate_neutral",
                    }
                    else 4096
                )
                temp = 0.1 if "debate" in role else 0.0
            elif role in decision_micro_roles:
                p_mod = decision_primary
                fb_mod = decision_fallback
                tokens = 1024
                temp = 0.0
            else:
                # Fast / screening / chat roles (summarizer preserved at 2048)
                p_mod = fast_primary
                fb_mod = fast_fallback
                tokens = (
                    8192
                    if role == "strategy_discovery"
                    else (
                        4096
                        if role
                        in {
                            "stage1_delta_revision",
                            "stage2_session_trigger",
                            "cot_precompute",
                            "macro_chronicle_curator",
                            "chat_telegram",
                            "chat_telegram_medium",
                        }
                        else 2048
                    )
                )
                temp = 0.0

            task_roles_config[role] = {
                "primary": p_mod,
                "fallback_1": fb_mod,
                "max_tokens": tokens,
                "temperature": temp,
            }

        return task_roles_config

    @classmethod
    def apply_profile_to_settings(
        cls,
        settings_path: str,
        profile_key: str,
        available_providers: dict[str, bool] | None = None,
    ) -> bool:
        """
        Atomically applies profile to settings.yaml, fully replacing task_roles
        with guaranteed full canonical role coverage.
        """
        from monika.core.config.atomic_writer import AtomicConfigWriter

        new_roles = cls.build_task_roles_config(profile_key, available_providers)
        payload = {
            "llm": {
                "active_profile": profile_key,
                "task_roles": new_roles,
            }
        }
        try:
            AtomicConfigWriter.update_in_place(settings_path, payload)
            logger.info(
                f"[ProfileApplicator] Successfully mapped all {len(ALL_TASK_ROLES)} task roles for profile '{profile_key}' into {settings_path}"
            )
            return True
        except Exception as e:
            logger.error(f"[ProfileApplicator] Failed to apply profile to {settings_path}: {e}")
            return False
