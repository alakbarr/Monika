# ==============================================================================
# File: config/profile_applicator.py
# ==============================================================================

"""
Profile Applicator for Monika LLM Task Roles.
Deterministic, UDMC catalog-driven mapping for all 47 canonical task roles across 6 operational profiles:
  1. high_analysis_high_freq: Analisis Tinggi — Frekuensi Tinggi
  2. high_analysis_low_freq:  Analisis Tinggi — Frekuensi Rendah
  3. simple_task_high_freq:   Tugas Sederhana — Frekuensi Tinggi
  4. simple_task_low_freq:    Tugas Sederhana — Frekuensi Rendah
  5. low_latency_smart:       Latensi Rendah — Cerdas
  6. low_latency_cheap:       Latensi Rendah — Murah / Hemat
"""

from collections.abc import Callable
import logging
import os
import shutil
from typing import Any

from monika.core.models.schema import ModelSpec, ProviderSpec
from monika.core.models.store import ModelCatalogSnapshot, ModelCatalogStore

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
    "adversarial_check",
    "news_classification",
    "decision_news_realtime",
    "decision_trigger_validator",
    "decision_position_guard",
    "decision_chat_intent",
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
    "trade_reflection",
    "macro_chronicle_curator",
    "chat_fast",
    "chat_medium",
    "chat_deep",
    "deep_research",
    "context_compaction",
    "report_synthesizer",
    "pattern_context_verifier",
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

_HEAVY_ROLES = frozenset(
    {
        "stage1_fundamental",
        "stage1_escalation",
        "stage2_per_asset_primary",
        "stage2_per_asset_secondary",
        "debate_judge",
        "trade_reflection",
        "portfolio_synthesis",
        "deep_research",
        "deep_research_synthesizer",
        "coding_agent",
        "code_reviewer",
        "plan_architect",
        "report_synthesizer",
    }
)
_ULTRA_HEAVY_ROLES = frozenset({"deep_research", "deep_research_synthesizer", "coding_agent", "plan_architect"})
_DEBATER_ROLES = frozenset(
    {
        "debate_bull",
        "debate_bear",
        "specialist_technical",
        "specialist_sentiment",
        "specialist_macro",
        "adversarial_check",
        "fundamental_verifier",
        "adjudication_verifier",
        "pattern_context_verifier",
        "repo_researcher",
        "cua_desktop_operator",
    }
)
_DECISION_MICRO_ROLES = frozenset(
    {
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_chat_intent",
        "decision_exit_prescreen",
        "adjudication_verifier",
        "adversarial_check",
        "fundamental_verifier",
        "news_classification",
        "news_classification_verifier",
        "pattern_context_verifier",
        "stage1_shadow_check",
        "stage2_prescreen",
    }
)
NATIVE_DECISION_MODEL_CHAIN: tuple[str, ...] = (
    "gemini-decision-2",
    "gemini-decision-1",
    "opencode/jev-1.13-free",
)


def _is_native_decision_model(model_id: Any) -> bool:
    if not isinstance(model_id, str):
        return False
    lower = model_id.strip().lower()
    if not lower:
        return False
    return (
        lower.startswith("gemini-decision-")
        or lower.startswith("google/gemini-decision-")
        or lower.startswith("opencode/jev-")
        or lower.startswith("typesafe/jev-")
        or lower.startswith("jev-")
    )


# Built-in provider name heuristics ONLY for cross-router/direct prefix matching when a provider has no custom models
_PROVIDER_PREFIX_HINTS: dict[str, tuple[str, ...]] = {
    "anthropic": ("claude-", "opus-", "sonnet-", "haiku-"),
    "openai": ("gpt-", "o1", "o3"),
    "deepseek": ("deepseek-",),
    "zai": ("zai:", "glm-"),
    "gemini": ("gemini-", "gemma-"),
    "groq": ("groq-", "whisper-"),
    "ninerouter": ("kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "ag/", "cx/", "cc/", "gh/", "combo/"),
}


def _env_has_any(env: dict[str, str], keys: tuple[str | None, ...]) -> bool:
    return any(bool(k and env.get(k)) for k in keys)


def _format_provider_model_id(pid: str, mid: str) -> str:
    if pid == "ollama" and not mid.startswith("ollama:"):
        return f"ollama:{mid}"
    if pid == "zai" and not mid.startswith("zai:"):
        return f"zai:{mid}"
    return mid


def _model_matches_provider(spec: ModelSpec, pid: str, pspec: ProviderSpec | None) -> bool:
    base_owner = spec.provider.split("@", 1)[0].strip().lower()
    if base_owner == "9router":
        base_owner = "ninerouter"
    if base_owner == pid or pid in spec.provider_wire_models:
        return True
    low_id = spec.id.lower()
    if pspec is not None:
        if any(low_id.startswith(pfx) for pfx in pspec.prefixes):
            return True
        if spec.id in pspec.model_aliases or low_id in pspec.model_aliases:
            return True
    hints = _PROVIDER_PREFIX_HINTS.get(pid, ())
    if (
        hints
        and base_owner == "openrouter"
        and "/" not in low_id
        and not low_id.endswith(("-low", "-medium", "-high"))
        and any(low_id.startswith(h) for h in hints)
    ):
        return True
    return False


def _score_model_for_tier(spec: ModelSpec, pid: str, tier: str) -> tuple[int, int, str]:
    low = spec.id.lower()
    mclass = spec.capabilities.model_class
    if tier == "transcription":
        is_trans = 2 if mclass == "transcription" else (1 if "gemini" in low else 0)
        pref_prefix = (
            1
            if ((pid != "groq" or low.startswith("groq-")) and (pid != "anthropic" or low.startswith("claude-")))
            else 0
        )
        return (is_trans * 10 + pref_prefix * 5, 1 if "turbo" in low or "live" in low else 0, spec.id)

    if mclass in ("transcription", "embedding"):
        return (-1000, 0, spec.id)

    pref_prefix = (
        1 if ((pid != "groq" or low.startswith("groq-")) and (pid != "anthropic" or low.startswith("claude-"))) else 0
    )
    tool_bonus = 50 if spec.capabilities.supports_tool_calling else 0
    ctx = spec.capabilities.context_window
    if tier == "heavy":
        reason_score = 3 if spec.reasoning.supported else 0
        light_penalty = -15 if any(t in low for t in ("nano", "mini", "lite", "flash", ":free", "-free")) else 0
        heavy_bonus = (
            5 if any(t in low for t in ("opus", "sonnet", "pro", "qwen", "r1", "reasoner", "gpt-5.4", "120b")) else 0
        )
        return (tool_bonus + pref_prefix * 10 + reason_score + heavy_bonus + light_penalty, ctx, spec.id)
    if tier == "debater":
        light_penalty = -5 if any(t in low for t in ("nano", ":free")) else 0
        return (tool_bonus + pref_prefix * 10 + light_penalty, ctx, spec.id)
    # fast / decision
    is_fast_tok = (
        3 if any(t in low for t in ("lite", "20b", "mini", "nano", "haiku", "flash", "chat", "free", "llama3.2")) else 0
    )
    return (pref_prefix * 10 + is_fast_tok, -spec.capabilities.max_output_tokens, spec.id)


def _select_provider_pair(
    snap: ModelCatalogSnapshot,
    enabled_pids: list[str],
    tier: str,
) -> tuple[str, str]:
    active_models = [m for m in snap.document.models.values() if m.status == "active"]
    for pid in enabled_pids:
        pspec = snap.provider_index.get(pid)
        matched = [m for m in active_models if _model_matches_provider(m, pid, pspec)]
        if not matched and pid == "openai_compatible":
            return "openai_compatible:default", "openai_compatible:default"
        if not matched and pspec is not None and pspec.model_aliases:
            alias_keys = sorted(pspec.model_aliases.keys())
            first = _format_provider_model_id(pid, alias_keys[0])
            second = _format_provider_model_id(pid, alias_keys[min(1, len(alias_keys) - 1)])
            return first, second
        if not matched:
            continue
        ranked = sorted(matched, key=lambda m: _score_model_for_tier(m, pid, tier), reverse=True)
        # Filter out clearly incompatible classes when viable generation/transcription models exist
        viable = [m for m in ranked if _score_model_for_tier(m, pid, tier)[0] > -500] or ranked
        primary = _format_provider_model_id(pid, viable[0].id)
        fallback = primary
        for cand in viable[1:]:
            formatted = _format_provider_model_id(pid, cand.id)
            if formatted != primary:
                fallback = formatted
                break
        return primary, fallback

    return "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"


class ProfileApplicator:
    """Generates complete canonical task-role LLM configuration dictionary based on profile and UDMC catalog."""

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
        """Detect enabled UDMC providers (direct, routers, harnesses, custom) with configured credentials/endpoints."""
        env = dict(env_dict) if env_dict is not None else dict(os.environ)
        has_vault_opencode = False
        has_opencode_cli = bool(shutil.which("opencode") or env.get("OPENCODE_CLI_PATH"))
        has_codex = bool(env.get("CODEX_ACCESS_TOKEN"))
        has_claude_agent = bool(shutil.which("claude") or env.get("CLAUDE_CLI_PATH") or env.get("OPENCODE_CLAUDE_PATH"))

        if env_dict is None:
            try:
                from monika.core.security.credential_vault import vault

                has_vault_opencode = bool(vault.get_secret("OPENCODE_API_KEY"))
            except Exception as exc:
                logger.debug("Vault OpenCode key probe skipped: %s", exc)
            probe_fn = credential_probe or cls._CREDENTIAL_PROBE
            if probe_fn is not None:
                try:
                    probed = probe_fn(env) or {}
                    has_vault_opencode = has_vault_opencode or bool(probed.get("opencode", False))
                    has_codex = has_codex or bool(probed.get("codex", False))
                    has_claude_agent = has_claude_agent or bool(probed.get("claude_agent", False))
                except Exception as exc:
                    logger.debug("Optional credential probe failed in profile applicability check: %s", exc)

        snap = ModelCatalogStore.get_instance().get_snapshot()
        detected: dict[str, bool] = {}

        for pid, pspec in sorted(snap.provider_index.items()):
            env_keys: tuple[str | None, ...] = (pspec.api_key_env, *pspec.fallback_api_key_envs)
            if pid == "gemini":
                env_keys = (*env_keys, "GEMINI_API_KEY", "GEMINI_API_KEYS")
            elif pid == "zai":
                env_keys = (*env_keys, "ZAI_API_KEY", "ZAI_API_KEYS", "GLM_API_KEY")
            elif pid == "groq":
                env_keys = (*env_keys, "GROQ_API_KEY", "GROQ_API_KEYS")
            elif pid == "openrouter":
                env_keys = (*env_keys, "OPENROUTER_API_KEY", "OPENROUTER_API_KEYS")
            elif pid == "anthropic":
                env_keys = (*env_keys, "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEYS")

            if pid == "opencode":
                is_up = bool(env.get("OPENCODE_API_KEY")) or has_vault_opencode or has_opencode_cli
            elif pid == "codex":
                is_up = has_codex
            elif pid == "claude_agent":
                is_up = has_claude_agent
            elif pid == "ollama":
                is_up = bool(
                    env.get("OLLAMA_HOST")
                    or env.get("OLLAMA_BASE_URL")
                    or env.get("ENABLE_OLLAMA", "").lower() in ("1", "true", "yes")
                )
            elif pid == "openai_compatible":
                is_up = bool(env.get("OPENAI_COMPATIBLE_BASE_URL") or env.get("OPENAI_COMPATIBLE_API_KEY"))
            elif pid == "ninerouter":
                is_up = env.get("ENABLE_9ROUTER", "true").lower() in ("1", "true", "yes")
            elif pspec.enabled and pspec.auth_mode == "none" and bool(pspec.base_url):
                is_up = True
            else:
                is_up = _env_has_any(env, env_keys) or (bool(pspec.base_url_env and env.get(pspec.base_url_env)))
            detected[pid] = is_up

        detected["9router"] = detected.get("ninerouter", False)
        return detected

    @classmethod
    def build_task_roles_config(
        cls,
        profile_key: str = "low_latency_cheap",
        available_providers: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        """Build complete canonical task_roles dictionary dynamically from active UDMC models & providers."""
        if profile_key not in PROFILE_METADATA:
            profile_key = "low_latency_cheap"

        provs = available_providers if available_providers is not None else cls.detect_available_providers()
        normalized_provs: dict[str, bool] = {}
        for k, v in provs.items():
            norm_k = "ninerouter" if k in ("9router", "nine_router", "9r") else k.strip().lower()
            normalized_provs[norm_k] = bool(v)

        snap = ModelCatalogStore.get_instance().get_snapshot()
        enabled_all = [p for p, ok in normalized_provs.items() if ok]
        custom_provs = [
            p
            for p in enabled_all
            if p
            not in (
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "groq",
                "ollama",
                "openai_compatible",
                "ninerouter",
                "opencode",
                "opencode_go",
                "antigravity",
                "codex",
                "claude_agent",
                "typesafe",
            )
        ]

        if profile_key in ("high_analysis_high_freq", "high_analysis_low_freq"):
            heavy_order = [
                "anthropic",
                "gemini",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "ollama",
                "openai_compatible",
                "ninerouter",
                "groq",
                "opencode",
                "antigravity",
                *custom_provs,
            ]
        else:
            heavy_order = [
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "ollama",
                "openai_compatible",
                "ninerouter",
                "groq",
                "opencode",
                "antigravity",
                *custom_provs,
            ]

        debater_order = (
            [
                "groq",
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "ollama",
                "openai_compatible",
                "ninerouter",
                *custom_provs,
            ]
            if profile_key in ("simple_task_high_freq", "low_latency_smart")
            else [
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "groq",
                "ollama",
                "openai_compatible",
                "ninerouter",
                *custom_provs,
            ]
        )
        fast_order = (
            [
                "groq",
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "openrouter",
                "ollama",
                "openai_compatible",
                "ninerouter",
                *custom_provs,
            ]
            if profile_key in ("simple_task_high_freq", "low_latency_smart", "low_latency_cheap")
            else [
                "gemini",
                "anthropic",
                "openai",
                "deepseek",
                "zai",
                "groq",
                "openrouter",
                "ollama",
                "openai_compatible",
                "ninerouter",
                *custom_provs,
            ]
        )

        heavy_primary, heavy_fallback = _select_provider_pair(
            snap, [p for p in heavy_order if normalized_provs.get(p)], "heavy"
        )
        debater_primary, debater_fallback = _select_provider_pair(
            snap, [p for p in debater_order if normalized_provs.get(p)], "debater"
        )
        fast_primary, fast_fallback = _select_provider_pair(
            snap, [p for p in fast_order if normalized_provs.get(p)], "fast"
        )
        voice_primary, voice_fallback = _select_provider_pair(
            snap, [p for p in ("gemini", "openai", "groq", *fast_order) if normalized_provs.get(p)], "transcription"
        )

        task_roles_config: dict[str, Any] = {}
        for role in ALL_TASK_ROLES:
            if role == "chat_fast":
                p_mod, fb_mod, tokens, temp = (
                    (
                        "gemini-3.5-flash-lite"
                        if normalized_provs.get("gemini") and "gemini-3.5-flash-lite" in snap.model_index
                        else fast_primary
                    ),
                    (
                        "gemini-3.1-flash-lite"
                        if normalized_provs.get("gemini") and "gemini-3.1-flash-lite" in snap.model_index
                        else fast_fallback
                    ),
                    4096,
                    0.2,
                )
            elif role == "chat_medium":
                p_mod, fb_mod, tokens, temp = debater_primary, debater_fallback, 4096, 0.1
            elif role == "chat_deep":
                p_mod, fb_mod, tokens, temp = heavy_primary, heavy_fallback, 8192, 0.0
            elif role == "voice_transcription":
                p_mod, fb_mod, tokens, temp = (
                    voice_primary if any(normalized_provs.values()) else "gemini-3.5-transcribe-live",
                    voice_fallback if any(normalized_provs.values()) else "gemini-3-flash-live",
                    2048,
                    0.0,
                )
            elif role in _DECISION_MICRO_ROLES:
                if normalized_provs.get("gemini"):
                    role_entry: dict[str, Any] = {
                        "primary": NATIVE_DECISION_MODEL_CHAIN[0],
                        "fallback_1": NATIVE_DECISION_MODEL_CHAIN[1],
                        "max_tokens": 1024,
                        "temperature": 0.0,
                    }
                    if normalized_provs.get("opencode"):
                        role_entry["fallback_2"] = NATIVE_DECISION_MODEL_CHAIN[2]
                    task_roles_config[role] = role_entry
                    continue
                if normalized_provs.get("opencode"):
                    task_roles_config[role] = {
                        "primary": NATIVE_DECISION_MODEL_CHAIN[2],
                        "fallback_1": fast_fallback,
                        "max_tokens": 1024,
                        "temperature": 0.0,
                    }
                    continue
                p_mod, fb_mod, tokens, temp = fast_primary, fast_fallback, 1024, 0.0
            elif role in _HEAVY_ROLES:
                p_mod, fb_mod = heavy_primary, heavy_fallback
                tokens = 16384 if role in _ULTRA_HEAVY_ROLES else 8192
                temp = 0.0
            elif role in _DEBATER_ROLES:
                p_mod, fb_mod = debater_primary, debater_fallback
                tokens = 8192 if role in {"repo_researcher", "cua_desktop_operator"} else 4096
                temp = 0.1 if "debate" in role else 0.0
            else:
                p_mod, fb_mod = fast_primary, fast_fallback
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
        """Atomically applies profile to settings.yaml, fully replacing task_roles across all canonical roles."""
        from monika.core.config.atomic_writer import AtomicConfigWriter

        new_roles = cls.build_task_roles_config(profile_key, available_providers)
        # Preserve any existing native Decision Model role chain in settings.yaml
        # so applying profiles never overwrites decision roles with generative chat models.
        try:
            if os.path.exists(settings_path):
                import yaml

                with open(settings_path, encoding="utf-8") as fh:
                    existing = yaml.safe_load(fh)
                existing_roles = (
                    existing.get("llm", {}).get("task_roles", {})
                    if isinstance(existing, dict) and isinstance(existing.get("llm"), dict)
                    else {}
                )
                if isinstance(existing_roles, dict):
                    provs_map = (
                        available_providers if available_providers is not None else cls.detect_available_providers()
                    )
                    norm_provs = {
                        ("ninerouter" if k in ("9router", "nine_router", "9r") else k.strip().lower()): bool(v)
                        for k, v in provs_map.items()
                    }
                    for d_role in _DECISION_MICRO_ROLES:
                        prev = existing_roles.get(d_role)
                        if isinstance(prev, dict) and _is_native_decision_model(prev.get("primary")):
                            p_low = str(prev.get("primary") or "").strip().lower()
                            needs_gemini = p_low.startswith(("gemini-decision-", "google/gemini-decision-"))
                            needs_opencode = p_low.startswith(("opencode/jev-", "typesafe/jev-", "jev-"))
                            if (needs_gemini and norm_provs.get("gemini")) or (
                                needs_opencode and norm_provs.get("opencode")
                            ):
                                new_roles[d_role] = dict(prev)
        except Exception as exc:
            logger.debug("Skipping existing decision-role preservation on %s: %s", settings_path, exc)
        payload = {"llm": {"active_profile": profile_key, "task_roles": new_roles}}
        try:
            AtomicConfigWriter.update_in_place(settings_path, payload, create_backup=True)
            return True
        except Exception as exc:
            logger.error("Failed applying profile '%s' to %s: %s", profile_key, settings_path, exc)
            return False
