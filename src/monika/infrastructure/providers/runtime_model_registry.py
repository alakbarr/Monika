"""
Runtime Model Registry for Dynamic Zero-Downtime Hot-Swapping.
Allows changing the primary or fallback model of any task role at runtime
(e.g., via Telegram command /model or config reload) without restarting the agent.
"""

import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

from monika.core.config.role_profiles import LEGACY_BENCHMARK_TIER_ALIASES, resolve_benchmark_tier_name
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.RuntimeModelRegistry")


class RuntimeModelRegistry(metaclass=ContainerSingletonMeta):
    """Thread-safe registry for runtime dynamic model overrides per task role."""

    _singleton_key = "singleton:runtime_model_registry"
    _lock = threading.Lock()

    def __init__(self):
        self._overrides: Dict[str, Dict[str, str]] = {}  # task_role -> {"primary": model, "fallback_1": model}
        self._rw_lock = threading.Lock()

    @classmethod
    def get_instance(cls) -> "RuntimeModelRegistry":
        return resolve_container_singleton(cls._singleton_key, cls, lock=cls._lock)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key, lock=cls._lock)

    def set_role_model(self, task_role: str, model_name: str, slot: str = "primary") -> None:
        """Dynamically override the model for a specific task role and slot."""
        with self._rw_lock:
            if task_role not in self._overrides:
                self._overrides[task_role] = {}
            self._overrides[task_role][slot] = model_name
            logger.info(f"[RuntimeModelRegistry] Hot-swapped role '{task_role}' [{slot}] -> '{model_name}'")

    def get_role_model(self, task_role: str, slot: str = "primary") -> Optional[str]:
        """Get the active runtime override for a role slot, if any."""
        with self._rw_lock:
            return self._overrides.get(task_role, {}).get(slot)

    def clear_overrides(self, task_role: Optional[str] = None) -> None:
        """Reset runtime overrides to defaults defined in settings.yaml."""
        with self._rw_lock:
            if task_role:
                self._overrides.pop(task_role, None)
                logger.info(f"[RuntimeModelRegistry] Reset overrides for role '{task_role}' to config defaults")
            else:
                self._overrides.clear()
                logger.info("[RuntimeModelRegistry] Cleared all runtime model overrides")

    def get_all_overrides(self) -> Dict[str, Dict[str, str]]:
        with self._rw_lock:
            return {k: dict(v) for k, v in self._overrides.items()}


CANDIDATE_MODELS: list[str] = [
    "claude-opus-5.5",
    "claude-opus-5",
    "claude-fable-5.1",
    "claude-sonnet-5.5",
    "claude-sonnet-5",
    "claude-sonnet-4-6",
    "claude-haiku-5.5",
    "claude-haiku-4-5-20251001",
    "claude-3-7-sonnet",
    "claude-3-5-sonnet",
    "gemini-4-argon",
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-decision-1",
    "antigravity-preview-latest",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    "gpt-6-astra",
    "gpt-6.1-sol",
    "gpt-6-sol",
    "gpt-6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
    "gpt-4o",
    "gpt-4o-mini",
    "deepseek-v4-pro",
    "deepseek-v4.1-flash",
    "deepseek-v4-flash",
    "deepseek-r1",
    "deepseek-chat",
    "jev-latest",
    "jev-1.13",
    "ox-alpha",
    "z-ai/glm-5.2:free",
    "gemini:gemma-4-31b-it",
    "gemini:gemma-4-26b-a4b-it",
    "openrouter:google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-ultra:free",
    "meta-llama/north-mini-code:free",
    "cohere/laguna-xs-2.1:free",
    "openrouter/free",
    "groq-compound",
    "groq-compound-mini",
    "groq-gpt-oss-120b",
    "groq-gpt-oss-20b",
    "groq-qwen3.6-27b",
    "groq-qwen3.8-27b",
]


DEFAULT_TIER_MODELS: Dict[str, List[str]] = {
    "small_free_local": [
        "ollama:qwen3:8b",
        "ollama:qwen3:14b",
        "ollama:qwen2.5:7b",
        "ollama:llama3.1:8b",
        "ollama:deepseek-r1:8b",
        "ollama:mistral:7b",
        "openrouter/free",
        "z-ai/glm-5.2:free",
        "gemini:gemma-4-31b-it",
        "gemini:gemma-4-26b-a4b-it",
        "openrouter:google/gemma-4-31b-it:free",
        "meta-llama/north-mini-code:free",
        "cohere/laguna-xs-2.1:free",
        "groq-compound-mini",
        "groq-qwen3.6-27b",
    ],
    "decision_model": [
        "gemini-decision-1",
        "jev-latest",
        "kev-4b",
        "gemini-3.5-flash-lite",
        "gemini:gemma-4-26b-a4b-it",
        "openrouter:google/gemma-4-31b-it:free",
    ],
    "cheap_efficient": [
        "gemini-3.5-flash-lite",
        "gemini:gemma-4-31b-it",
        "openrouter:google/gemma-4-31b-it:free",
        "groq-qwen3.8-27b",
        "groq-compound-mini",
    ],
    "cheap_smart": [
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "qwen3.8-max",
        "deepseek-chat",
    ],
    "high_intelligence": [
        "claude-3-5-sonnet",
        "gemini-3.1-pro-preview",
        "gpt-5.6-sol",
    ],
}


def get_candidate_models(settings: Optional[dict[str, Any]] = None, tier: Optional[str] = None) -> list[str]:
    """Return active candidate models for benchmark by tier or settings.yaml."""
    canonical_tier = resolve_benchmark_tier_name(tier)
    if settings:
        bench_cfg = settings.get("benchmark", {})
        tiers_cfg = bench_cfg.get("tiers")
        if canonical_tier and isinstance(tiers_cfg, dict):
            tier_cfg = tiers_cfg.get(canonical_tier)
            if not isinstance(tier_cfg, dict) and tier != canonical_tier:
                tier_cfg = tiers_cfg.get(tier)
            if isinstance(tier_cfg, dict) and "models" in tier_cfg:
                return list(tier_cfg["models"])

    if canonical_tier and canonical_tier in DEFAULT_TIER_MODELS:
        return list(DEFAULT_TIER_MODELS[canonical_tier])

    if not settings:
        return CANDIDATE_MODELS

    bench_cfg = settings.get("benchmark", {})
    catalog = settings.get("llm", {}).get("model_catalog", {})
    catalog_ids: list[str] = []
    if isinstance(catalog, dict):
        for model_id, entry in catalog.items():
            if isinstance(entry, dict) and not entry.get("deprecated", False):
                catalog_ids.append(str(model_id))

    if "candidates" in bench_cfg and bench_cfg["candidates"]:
        models: list[str] = []
        for cand in bench_cfg["candidates"]:
            if isinstance(cand, dict) and cand.get("enabled", True):
                name = cand.get("id") or cand.get("name") or cand.get("model_id")
                if name:
                    models.append(name)
        if models:
            return list(dict.fromkeys([*models, *catalog_ids]))

    return list(dict.fromkeys([*CANDIDATE_MODELS, *catalog_ids]))


def get_tier_models(tier_name: str, settings: Optional[dict[str, Any]] = None) -> list[str]:
    """Return candidate models for a specific benchmark tier."""
    return get_candidate_models(settings, tier=tier_name)


def get_router_matrix(settings: Optional[dict[str, Any]] = None) -> dict[str, list[str]]:
    """Return router matrix comparing the same model across direct/openrouter/9router."""
    if settings:
        matrix = settings.get("benchmark", {}).get("router_matrix")
        if matrix and isinstance(matrix, dict):
            return matrix
    return {
        "claude-3.5-sonnet": [
            "anthropic:claude-3-5-sonnet-20241022",
            "openrouter:anthropic/claude-3.5-sonnet",
            "9router:anthropic/claude-3.5-sonnet",
        ],
        "gemini-flash": [
            "gemini:gemini-3.5-flash",
            "gemini:gemini-3.5-flash-lite",
            "openrouter:google/gemini-3.5-flash",
            "9router:google/gemini-3.5-flash",
        ],
        "qwen-27b": [
            "groq:groq-qwen3.8-27b",
            "openrouter:qwen/qwen-2.5-72b-instruct",
            "9router:qwen/qwen-2.5-72b-instruct",
        ],
    }


def make_role_config(
    max_tokens: int = 8192,
    max_tool_turns: int = 10,
    temperature: float = 0.0,
    thinking: str = "medium",
    seed: int = 42,
    task_role: str = "",
) -> dict[str, Any]:
    """Generic benchmark role_config accepted by create_client()."""
    providers = (
        "anthropic",
        "gemini",
        "openai",
        "deepseek",
        "groq",
        "ollama",
        "openai_compatible",
        "openrouter",
        "typesafe",
        "9router",
        "ninerouter",
        "nine_router",
        "vertex",
    )
    return {
        "max_tokens": max_tokens,
        "max_tool_turns": max_tool_turns,
        "temperature": temperature,
        "seed": seed,
        "thinking": {p: thinking for p in providers},
        "task_role": task_role,
        "_benchmark_mode": True,
    }
