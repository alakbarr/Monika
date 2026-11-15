"""Daftar model kandidat dan konfigurasi tier benchmark.
Mendukung pemuatan dinamis dari settings.yaml (benchmark.tiers, benchmark.candidates, benchmark.router_matrix).
"""

from typing import Any, Dict, List, Optional

CANDIDATE_MODELS: list[str] = [
    # Anthropic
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
    # Google
    "gemini-4-argon",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    # OpenAI
    "gpt-6-astra",
    "gpt-6.1-sol",
    "gpt-6-sol",
    "gpt-6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
    "gpt-4o",
    "gpt-4o-mini",
    # DeepSeek
    "deepseek-v4-pro",
    "deepseek-v4.1-flash",
    "deepseek-v4-flash",
    "deepseek-r1",
    "deepseek-chat",
    # TypeSafe System One
    "jev-latest",
    "jev-1.13",
    # Stealth & OpenRouter Free Tier
    "ox-alpha",
    "z-ai/glm-5.2:free",
    "google/gemma-4-31b:free",
    "nvidia/nemotron-3-ultra:free",
    "meta-llama/north-mini-code:free",
    "cohere/laguna-xs-2.1:free",
    "openrouter/free",
    # Groq (gratis)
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
        "google/gemma-4-31b:free",
        "meta-llama/north-mini-code:free",
        "cohere/laguna-xs-2.1:free",
        "groq-compound-mini",
        "groq-qwen3.6-27b",
    ],
    "system_one": [
        "jev-latest",
        "kev-4b",
        "gemini-3.5-flash-lite",
        "google/gemma-4-31b:free",
    ],
    "cheap_efficient": [
        "gemini-3.5-flash-lite",
        "google/gemma-4-31b:free",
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


def get_candidate_models(settings: Optional[dict] = None, tier: Optional[str] = None) -> list[str]:
    """Mengambil daftar model kandidat aktif berdasarkan tier atau config settings.yaml."""
    if settings:
        bench_cfg = settings.get("benchmark", {})
        if tier and "tiers" in bench_cfg and tier in bench_cfg["tiers"]:
            tier_cfg = bench_cfg["tiers"][tier]
            if isinstance(tier_cfg, dict) and "models" in tier_cfg:
                return list(tier_cfg["models"])

    if tier and tier in DEFAULT_TIER_MODELS:
        return list(DEFAULT_TIER_MODELS[tier])

    if not settings:
        return CANDIDATE_MODELS

    bench_cfg = settings.get("benchmark", {})

    if "candidates" in bench_cfg and bench_cfg["candidates"]:
        models = []
        for cand in bench_cfg["candidates"]:
            if isinstance(cand, dict) and cand.get("enabled", True):
                name = cand.get("id") or cand.get("name") or cand.get("model_id")
                if name:
                    models.append(name)
        if models:
            return models

    return CANDIDATE_MODELS


def get_tier_models(tier_name: str, settings: Optional[dict] = None) -> list[str]:
    """Mengambil daftar model untuk tier spesifik (small_free_local, system_one, cheap_smart, cheap_efficient, high_intelligence)."""
    return get_candidate_models(settings, tier=tier_name)


def get_router_matrix(settings: Optional[dict] = None) -> dict[str, list[str]]:
    """Mengambil matriks perbandingan model yang sama lewat berbagai router (mis. direct vs openrouter vs 9router)."""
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
    max_tokens: int = 8192, max_tool_turns: int = 10, temperature: float = 0.0, thinking: str = "medium", seed: int = 42
) -> dict:
    """role_config generik yang diterima create_client() -> _create_client_instance()."""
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
        "_benchmark_mode": True,
    }
