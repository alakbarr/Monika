"""
Production Pricing Engine — Sumber Tunggal Kebenaran (Single Source of Truth)
untuk kalkulasi biaya token USD seluruh model AI yang didukung.

Mendukung model dari Anthropic, Google Gemini, OpenAI, DeepSeek, Groq, OpenRouter, dan Ollama.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger("TradingAgent.Pricing")


@dataclass(frozen=True)
class PricingTier:
    """Tiered pricing definition for models with threshold-based rates."""

    threshold_tokens: int  # Threshold token count (e.g. 200_000 tokens)
    input_rate: float  # $ / 1M input token beyond threshold
    cached_input_rate: float  # $ / 1M cached input token beyond threshold
    output_rate: float  # $ / 1M output token beyond threshold


@dataclass(frozen=True)
class Price:
    input: float  # $ / 1M input token
    cached_input: float  # $ / 1M cached input token (prompt caching)
    output: float  # $ / 1M output token
    note: str = ""
    tier: PricingTier | None = None
    cache_write: float | None = None  # $ / 1M cache creation tokens

    @property
    def effective_cache_write(self) -> float:
        if self.cache_write is not None:
            return self.cache_write
        return round(self.input * 1.25, 4)


# Harga resmi USD per 1.000.000 token
PRICING: dict[str, Price] = {
    # --- Anthropic Claude Models ---
    "claude-opus-5.5": Price(5.00, 0.50, 25.00),
    "opus-5.5": Price(5.00, 0.50, 25.00),
    "claude-opus-5": Price(5.00, 0.50, 25.00),
    "opus-5": Price(5.00, 0.50, 25.00),
    "claude-opus-4.8": Price(5.00, 0.50, 25.00),
    "opus-4.8": Price(5.00, 0.50, 25.00),
    "claude-opus-4.7": Price(5.00, 0.50, 25.00),
    "opus-4.7": Price(5.00, 0.50, 25.00),
    "claude-opus-4.6": Price(5.00, 0.50, 25.00),
    "opus-4.6": Price(5.00, 0.50, 25.00),
    "claude-opus-4.5": Price(5.00, 0.50, 25.00),
    "opus-4.5": Price(5.00, 0.50, 25.00),
    "claude-sonnet-5.5": Price(2.00, 0.20, 10.00),
    "sonnet-5.5": Price(2.00, 0.20, 10.00),
    "claude-sonnet-5": Price(2.00, 0.20, 10.00),
    "sonnet-5": Price(2.00, 0.20, 10.00),
    "claude-sonnet-4.6": Price(3.00, 0.30, 15.00),
    "claude-sonnet-4-6": Price(3.00, 0.30, 15.00),
    "sonnet-4.6": Price(3.00, 0.30, 15.00),
    "claude-sonnet-4.5": Price(3.00, 0.30, 15.00),
    "sonnet-4.5": Price(3.00, 0.30, 15.00),
    "claude-haiku-5.5": Price(1.00, 0.10, 5.00),
    "haiku-5.5": Price(1.00, 0.10, 5.00),
    "claude-haiku-4.5": Price(1.00, 0.10, 5.00),
    "haiku-4.5": Price(1.00, 0.10, 5.00),
    "claude-haiku-4-5-20251001": Price(1.00, 0.10, 5.00),
    "claude-fable-5.1": Price(10.00, 1.00, 50.00),
    "fable-5.1": Price(10.00, 1.00, 50.00),
    "claude-fable-5": Price(10.00, 1.00, 50.00),
    "claude-3-7-sonnet": Price(3.00, 0.30, 15.00),
    "claude-3-7-sonnet-20250219": Price(3.00, 0.30, 15.00),
    "claude-3-5-sonnet": Price(3.00, 0.30, 15.00),
    "claude-3-5-sonnet-20241022": Price(3.00, 0.30, 15.00),
    "claude-3-5-haiku": Price(0.80, 0.08, 4.00),
    "claude-3-opus": Price(15.00, 3.75, 75.00),
    "claude-3-opus-20240229": Price(15.00, 3.75, 75.00),
    "claude-opus-3": Price(15.00, 3.75, 75.00),
    # --- Google Gemini Models ---
    "gemini-4-hydrogen": Price(2.00, 0.10, 10.00, "Google Gemini 4 Hydrogen frontier reasoning rate"),
    "gemini-pro-orchestrator-g1-pro": Price(2.00, 0.10, 10.00, "Google Gemini Pro Orchestrator G1 Pro rate"),
    "gemini-4-argon": Price(2.00, 0.10, 10.00, "Google Gemini 4 Argon frontier reasoning rate"),
    "gemini-3.8-flash": Price(1.50, 0.15, 7.50),
    "gemini-3.7-flash": Price(1.50, 0.15, 7.50, "Free tier direct / Paid tier rate"),
    "gemini-3.6-flash": Price(1.50, 0.15, 7.50),
    "gemini-3.5-flash": Price(1.50, 0.15, 9.00),
    "gemini-3.5-flash-lite": Price(0.30, 0.03, 2.50),
    "gemini-3.1-flash-lite": Price(0.25, 0.025, 1.50),
    "gemini-3.0-flash-preview": Price(0.50, 0.05, 3.00),
    "gemini-3.1-pro-preview": Price(2.00, 0.20, 12.00, "tier <=200K ctx; >200K = 4.00/0.40/18.00"),
    "gemini-3.1-pro": Price(2.00, 0.20, 12.00),
    "gemini-3.8-live": Price(1.50, 0.15, 7.50),
    "gemini-3.8-live-extended-thinking": Price(2.00, 0.20, 10.00),
    "gemini-3.5-transcribe-live": Price(0.30, 0.03, 2.50),
    "gemini-3-flash-live": Price(1.50, 0.15, 7.50),
    "gemini-2.5-pro": Price(1.25, 0.125, 10.00),
    "gemini-2.5-flash": Price(0.15, 0.0375, 0.60),
    "gemini-2.5-flash-lite": Price(0.10, 0.025, 0.40),
    "gemini-2.0-flash": Price(0.10, 0.025, 0.40),
    "gemini-1.5-pro": Price(1.25, 0.3125, 5.00),
    "gemini-1.5-flash": Price(0.075, 0.01875, 0.30),
    # --- OpenAI Models ---
    "gpt-6": Price(2.00, 0.10, 10.00),
    "gpt-6-astra": Price(2.00, 0.10, 10.00),
    "gpt-6.1-sol": Price(2.00, 0.10, 10.00),
    "gpt-sol-6.1": Price(2.00, 0.10, 10.00),
    "gpt-6-sol": Price(2.00, 0.10, 10.00),
    "gpt-6-luna": Price(0.10, 0.01, 0.50),
    "gpt-6-luna-xhigh": Price(0.10, 0.01, 0.50),
    "gpt-6-luna-max": Price(0.10, 0.01, 0.50),
    "gpt-5.6-luna-xhigh": Price(0.20, 0.02, 1.20),
    "gpt-5.6-luna-max": Price(0.20, 0.02, 1.20),
    "gpt-5.6-sol-high": Price(5.00, 0.50, 30.00),
    "gpt-5.6-sol-medium": Price(5.00, 0.50, 30.00),
    "gpt-5.6-sol": Price(5.00, 0.50, 30.00),
    "gpt-sol-5.6": Price(5.00, 0.50, 30.00),
    "gpt-5.6-terra": Price(2.00, 0.20, 12.00),
    "gpt-5.6-luna": Price(0.20, 0.02, 1.20),
    "gpt-5.5": Price(5.00, 0.50, 30.00),
    "gpt-5.4": Price(2.50, 0.25, 15.00),
    "gpt-5.4-mini": Price(0.75, 0.075, 4.50),
    "gpt-5.4-nano": Price(0.20, 0.02, 1.25),
    "gpt-5.1": Price(1.25, 0.125, 10.00),
    "gpt-4o": Price(2.50, 1.25, 10.00),
    "gpt-4o-mini": Price(0.15, 0.075, 0.60),
    "o1": Price(15.00, 7.50, 60.00),
    "o3-mini": Price(1.10, 0.55, 4.40),
    # --- DeepSeek Models ---
    "deepseek-r1": Price(0.55, 0.14, 2.19, "DeepSeek R1 official API rate"),
    "deepseek/deepseek-r1": Price(0.55, 0.14, 2.19),
    "deepseek-reasoner": Price(0.55, 0.14, 2.19),
    "deepseek-v4": Price(0.66, 0.022, 1.98),
    "deepseek-v4-pro": Price(0.66, 0.022, 1.98, "off-peak; peak=1.32/0.044/3.96"),
    "deepseek-v4-pro-0813": Price(0.66, 0.022, 1.98),
    "deepseek-v4.1-flash": Price(0.30, 0.006, 1.20),
    "deepseek-v4-flash": Price(0.22, 0.007, 0.66, "off-peak; peak=0.44/0.014/1.32"),
    "deepseek-v4-flash-0731": Price(0.22, 0.007, 0.66),
    "deepseek-chat": Price(0.14, 0.014, 0.28),
    # --- TypeSafe Models ---
    "jev-latest": Price(0.042, 0.042, 0.0, "TypeSafe Jev System One - output free"),
    "jev-1.13.0": Price(0.042, 0.042, 0.0, "TypeSafe Jev 1.13 - output free"),
    "jev-1.13": Price(0.042, 0.042, 0.0, "TypeSafe Jev 1.13 - output free"),
    "jev-preview": Price(0.042, 0.042, 0.0, "TypeSafe Jev Preview - output free"),
    "typesafe/jev-router": Price(0.042, 0.042, 0.0, "TypeSafe Jev System One - output free"),
    "mercury-decide": Price(0.10, 0.01, 0.50),
    "inception/mercury-2.5": Price(0.10, 0.01, 0.50),
    "liquid-d1": Price(0.0, 0.0, 0.0, "Liquid LFM Free"),
    "luna-decision": Price(0.10, 0.01, 0.50),
    "openai/gpt-6-luna-decisions": Price(0.10, 0.01, 0.50),
    "gpt-6-luna-decisions": Price(0.10, 0.01, 0.50),
    # --- OpenRouter Third-Party Paid Models ---
    "kimi-k3": Price(3.00, 0.30, 15.00),
    "qwen3.8-max": Price(1.60, 0.16, 6.40),
    "qwen3.8-2.4t-a95b": Price(0.60, 0.06, 2.40),
    "qwen3.8-27b": Price(0.35, 0.035, 2.75),
    "grok-4.6": Price(3.00, 0.30, 15.00),
    "grok-4.5": Price(3.00, 0.30, 15.00),
    "grok-4.3": Price(0.50, 0.05, 2.50),
    "step-5-preview": Price(1.00, 0.10, 4.00),
    "mimo-v2.6-pro": Price(0.80, 0.08, 3.20),
    "mimo-v2.6-flash": Price(0.15, 0.015, 0.60),
    "mimo-v2.5-pro": Price(0.50, 0.05, 2.00),
    "mimo-v2.5": Price(0.20, 0.02, 1.00),
    "glm-5.3-flash": Price(0.15, 0.030, 0.50),
    "glm-5.3": Price(0.10, 0.048, 4.20),
    "glm-5.2": Price(0.20, 0.02, 1.00),
    "glm-5.1": Price(0.20, 0.02, 1.00),
    "minimax-m3": Price(0.20, 0.02, 1.00),
    "muse-spark-1.3": Price(1.50, 0.15, 7.50),
    "muse-spark-1.2": Price(0.20, 0.02, 1.00),
    "muse-spark-1.3-contributor": Price(
        0.10, 0.01, 0.20, "Meta Muse Spark 1.3 Contributor data-sharing rate on OpenRouter"
    ),
    "muse-spark-1.2-contributor": Price(
        0.10, 0.01, 0.20, "Meta Muse Spark 1.2 Contributor data-sharing rate on OpenRouter"
    ),
}

_FREE = Price(0.0, 0.0, 0.0, "Free tier / Local execution ($0)")

# Pemetaan alias dan format OpenRouter (e.g. org/model -> model_key)
OPENROUTER_PRICING_MAP: dict[str, str] = {
    # Anthropic
    "anthropic/claude-opus-5": "claude-opus-5",
    "anthropic/claude-sonnet-5": "claude-sonnet-5",
    "anthropic/claude-sonnet-4.6": "claude-sonnet-4-6",
    "anthropic/claude-sonnet-4-6": "claude-sonnet-4-6",
    "anthropic/claude-sonnet-4.5": "claude-sonnet-4.5",
    "anthropic/claude-haiku-4.5-20251001": "claude-haiku-4-5-20251001",
    "anthropic/claude-haiku-4.5": "claude-haiku-4.5",
    "anthropic/claude-fable-5": "claude-fable-5",
    "anthropic/claude-3.7-sonnet": "claude-3-7-sonnet",
    "anthropic/claude-3-7-sonnet": "claude-3-7-sonnet",
    "anthropic/claude-3.5-sonnet": "claude-3-5-sonnet",
    # DeepSeek
    "deepseek/deepseek-v4": "deepseek-v4",
    "deepseek/deepseek-v4-pro": "deepseek-v4-pro",
    "deepseek/deepseek-v4-pro-0813": "deepseek-v4-pro-0813",
    "deepseek/deepseek-v4.1-flash": "deepseek-v4.1-flash",
    "deepseek/deepseek-v4-flash": "deepseek-v4-flash",
    "deepseek/deepseek-v4-flash-0731": "deepseek-v4-flash-0731",
    "deepseek/deepseek-chat": "deepseek-chat",
    "deepseek/deepseek-r1": "deepseek-reasoner",
    "deepseek/deepseek-reasoner": "deepseek-reasoner",
    # OpenAI
    "openai/gpt-6": "gpt-6",
    "openai/gpt-6-astra": "gpt-6-astra",
    "openai/gpt-6.1-sol": "gpt-6.1-sol",
    "openai/gpt-sol-6.1": "gpt-6.1-sol",
    "openai/gpt-sol-5.6": "gpt-5.6-sol",
    "openai/gpt-5.6-sol": "gpt-5.6-sol",
    "openai/gpt-5.6-terra": "gpt-5.6-terra",
    "openai/gpt-5.6-luna": "gpt-5.6-luna",
    "openai/gpt-5.4-nano": "gpt-5.4-nano",
    "openai/gpt-5.4-mini": "gpt-5.4-mini",
    "openai/gpt-5.4": "gpt-5.4",
    "openai/gpt-5.5": "gpt-5.5",
    "openai/gpt-5.1": "gpt-5.1",
    "openai/gpt-5-mini": "gpt-5.6-luna",
    "openai/gpt-4o": "gpt-4o",
    "openai/gpt-4o-mini": "gpt-4o-mini",
    "openai/o1": "o1",
    "openai/o3-mini": "o3-mini",
    # Google
    "google/gemini-4-argon": "gemini-4-argon",
    "google/gemini-3.8-flash": "gemini-3.8-flash",
    "google/gemini-3.7-flash": "gemini-3.7-flash",
    "google/gemini-3.6-flash": "gemini-3.6-flash",
    "google/gemini-3.5-flash": "gemini-3.5-flash",
    "google/gemini-3.5-flash-lite": "gemini-3.5-flash-lite",
    "google/gemini-3.1-flash-lite": "gemini-3.1-flash-lite",
    "google/gemini-3.0-flash-preview": "gemini-3.0-flash-preview",
    "google/gemini-3.1-pro-preview": "gemini-3.1-pro-preview",
    "google/gemini-2.5-pro": "gemini-2.5-pro",
    "google/gemini-2.5-flash": "gemini-2.5-flash",
    "google/gemini-2.0-flash": "gemini-2.0-flash",
    # Moonshot Kimi
    "moonshotai/kimi-k3": "kimi-k3",
    "moonshot/kimi-k3": "kimi-k3",
    # Qwen
    "qwen/qwen3.8-max": "qwen3.8-max",
    "qwen/qwen3.8-2.4t-a95b": "qwen3.8-2.4t-a95b",
    "qwen/qwen3.8-27b": "qwen3.8-27b",
    "qwen/qwen3.6-27b": "qwen3.8-27b",
    # X-AI Grok
    "x-ai/grok-4.6": "grok-4.6",
    "x-ai/grok-4.5": "grok-4.5",
    "x-ai/grok-4.3": "grok-4.3",
    # Xiaomi MiMo
    "xiaomi/mimo-v2.5-pro": "mimo-v2.5-pro",
    "xiaomi/mimo-v2.5": "mimo-v2.5",
    # Zhipu GLM
    "z-ai/glm-5.3-flash": "glm-5.3-flash",
    "z-ai/glm-5.3": "glm-5.3",
    "z-ai/glm-5.2": "glm-5.2",
    "z-ai/glm-5.1": "glm-5.1",
    # MiniMax
    "minimax/minimax-m3": "minimax-m3",
    # Meta
    "meta-llama/muse-spark-1.2": "muse-spark-1.2",
    "meta/muse-spark-1.3": "muse-spark-1.3",
    "meta-llama/muse-spark-1.3": "muse-spark-1.3",
    "meta/muse-spark-1.2-contributor": "muse-spark-1.2-contributor",
    "meta/muse-spark-1.3-contributor": "muse-spark-1.3-contributor",
    "muse-spark-1.2-contributor-openrouter": "muse-spark-1.2-contributor",
    "muse-spark-1.3-contributor-openrouter": "muse-spark-1.3-contributor",
    "muse-spark-1.2-openrouter": "muse-spark-1.2",
    "muse-spark-1.3-openrouter": "muse-spark-1.3",
    # System One Models on OpenRouter
    "typesafe/jev-router": "typesafe/jev-router",
    "inception/mercury-2.5": "mercury-decide",
    "inception/mercury-2": "mercury-decide",
    "liquid/lfm-2.5-2.6b:free": "liquid-d1",
}

# Daftar eksplisit model Free Tier ($0)
FREE_TIER_MODELS = {
    # System One Free Models
    "liquid-d1",
    # Stealth
    "ox-alpha",
    "stealth/ox-alpha",
    "openrouter/free",
    "openrouter-free",
    # OpenRouter Free Tier
    "glm-5.2:free",
    "z-ai/glm-5.2:free",
    "minimax-m3:free",
    "minimax/minimax-m3:free",
    "gemma-4-31b:free",
    "google/gemma-4-31b-it:free",
    "gemma-4-26b:free",
    "google/gemma-4-26b-a4b-it:free",
    "nemotron-3-ultra:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nemotron-3-super:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "nemotron-3-nano:free",
    "nvidia/nemotron-3-nano-30b-a3b:free",
    "nemotron-3-nano-omni:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nemotron-nano-12b-vl:free",
    "nvidia/nemotron-nano-12b-v2-vl:free",
    "nemotron-nano-9b:free",
    "nvidia/nemotron-nano-9b-v2:free",
    "nemotron-3.5-safety:free",
    "nvidia/nemotron-3.5-content-safety:free",
    "north-mini-code:free",
    "cohere/north-mini-code:free",
    "laguna-s-2.1:free",
    "poolside/laguna-s-2.1:free",
    "laguna-xs-2.1:free",
    "poolside/laguna-xs-2.1:free",
    "inkling:free",
    "thinkingmachines/inkling:free",
    "inkling-small:free",
    "thinkingmachines/inkling-small:free",
    "dots-3-note:free",
    "dots-studio/dots-3-note-preview:free",
    "lfm-2.5-2.6b:free",
    "liquid/lfm-2.5-2.6b:free",
    # Groq Developer Free Tier
    "groq-compound",
    "groq-compound-mini",
    "groq-gpt-oss-120b",
    "groq-gpt-oss-20b",
    "qwen3.6-27b",
    "groq-qwen3.6-27b",
    "groq-qwen3.8-27b",
    # Ollama Local
    "llama3.2",
    "ollama",
    "local",
    # 9Router Free Tier Models
    "kr/claude-sonnet-4.5",
    "kr/claude-sonnet-4.5-thinking",
    "kr/claude-sonnet-4.5-agentic",
    "kr/claude-sonnet-5",
    "kr/claude-sonnet-5-thinking",
    "kr/claude-opus-5",
    "kr/claude-opus-5-thinking",
    "kr/claude-opus-5-agentic",
    "kr/claude-opus-4.8",
    "kr/claude-opus-4.7",
    "kr/claude-opus-4.5",
    "kr/claude-haiku-4.5",
    "kr/claude-haiku-4.5-thinking",
    "kr/glm-5",
    "kr/minimax-m2.5",
    "kr/deepseek-3.2",
    "kr/qwen3-coder-next",
    "kr/gpt-5.6-sol",
    "kr/gpt-5.6-terra",
    "kr/gpt-5.6-luna",
    "oc/muse-spark-1.2-contributor-free",
    "oc/muse-spark-1.3-contributor-free",
    "muse-spark-1.2-opencode",
    "muse-spark-1.3-opencode",
    "oc/union-alpha",
    "oc/jev-1.13-free",
    "ocz/deepseek-v4-flash-free",
    "ocz/mimo-v2.6-flash-free",
    "ocz/mimo-v2.5-free",
    "ocz/ling-3.0-flash-fin-free",
    "ocz/nemotron-3-ultra-free",
    "ocz/nemotron-3.5-lightning-free",
    "ocz/muse-spark-1.3-contributor-free",
    "ocz/muse-spark-1.2-contributor-free",
    "ocz/jev-1.13-free",
    "if/kimi-k2",
    "if/qwen3-coder-plus",
    "if/qwen3-max",
    "if/qwen3-235b",
    "if/deepseek-v3.2",
    "if/deepseek-v3",
    "if/deepseek-r1",
    "if/glm-4.7",
    "if/iflow-rome-30ba3b",
    "mmf/mimo-auto",
    "gc/gemini-3.5-flash",
    "gc/gemini-3.6-flash",
    "gc/gemini-3.7-flash",
    "gc/gemini-3.8-flash",
    "gc/gemini-3.1-flash-lite",
    "gc/gemini-3.5-flash-lite",
    "gc/gemini-2.5-flash",
    "gc/gemini-2.5-pro",
    "gc/gemini-3-flash-preview",
    "gc/gemini-3.1-pro-preview",
    "af/gpt-oss-120b",
    "af/gpt-oss-20b",
    "af/kimi-k2.7-code",
    "combo/free-fallback",
}


def infer_provider_from_model(model_name: str) -> str:
    """Inferensi otomatis provider berdasarkan nama model jika provider tidak diberikan."""
    if not model_name:
        return "unknown"
    clean = str(model_name).strip().lower()
    if clean.startswith(("antigravity/", "antigravity:", "agy/", "agy:")):
        return "antigravity"
    if clean.startswith(("9router/", "9r/", "kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "combo/")):
        return "9router"
    if clean.startswith("vertex/"):
        return "vertex"
    if clean.startswith(("gemini-", "models/gemini", "google/gemini-")):
        return "gemini"
    if clean.startswith(("groq-", "groq/")):
        return "groq"
    if clean.startswith(("anthropic/", "claude-", "opus-", "sonnet-", "haiku-")):
        return "anthropic"
    if clean.startswith(("deepseek/", "deepseek-")):
        return "deepseek"
    if clean.startswith(("typesafe/", "typesafe-", "jev-", "jev")):
        return "typesafe"
    if clean.startswith(("openai/", "gpt-", "o1", "o3")):
        return "openai"
    if clean.startswith(("ollama", "llama3.2", "local")):
        return "ollama"
    if clean.startswith("openrouter/") or "openrouter" in clean:
        return "openrouter"
    if clean.startswith(("opencode/", "opencode:", "opencode_go:", "opencode-go:")) or (
        "contributor" in clean and not ("openrouter" in clean or clean.startswith("meta/"))
    ):
        return "opencode"
    return "unknown"


_OPENCODE_FREE_MODELS = frozenset({"beam-free", "longcat-2.5-free", "iceman-contributor-free"})


def is_paid_model(
    model_name: str,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    *,
    plan: str | None = None,
) -> bool:
    """
    Evaluasi apakah pemanggilan model masuk kategori Berbayar (Paid Tier).
    Kembalikan True jika berbayar, False jika gratis ($0 / free tier).
    """
    clean_name = str(model_name).strip().lower()
    prov_str: str | None = None
    inferred_plan = plan
    if isinstance(provider, dict):
        raw_p = provider.get("primary") or provider.get("provider") or provider.get("name")
        if not raw_p:
            for v in provider.values():
                if isinstance(v, str) and v.strip():
                    raw_p = v
                    break
        prov_str = str(raw_p) if raw_p is not None else ""
        if inferred_plan is None and isinstance(provider.get("plan"), str):
            inferred_plan = provider.get("plan")
    elif isinstance(provider, str):
        prov_str = provider
    elif provider is not None:
        prov_str = str(provider)
    else:
        prov_str = ""

    prov = prov_str.strip().lower()
    if not prov:
        prov = infer_provider_from_model(model_name)

    # Flat-rate subscriptions & Antigravity desktop bridge ($0 marginal per-token cost)
    if prov in (
        "antigravity",
        "agy",
        "antigravity_bridge",
        "agy_bridge",
        "codex",
        "claude_agent",
        "claude-agent",
        "ca",
    ) or clean_name.startswith(
        ("antigravity/", "antigravity:", "agy/", "agy:", "codex:", "codex/", "claude_agent:", "claude_agent/")
    ):
        return False

    if is_direct_free_tier is False:
        return True
    if is_direct_free_tier is True:
        return False

    # 1. OpenRouter & 9Router free models & endpoint suffix :free
    if clean_name.endswith(":free") or ":free" in clean_name or clean_name == "openrouter/free":
        return False
    if clean_name in FREE_TIER_MODELS or clean_name.startswith("stealth/"):
        return False

    # 2. 9Router Free Tier Models (with or without 9r/ or 9router/ prefix)
    for pfx in ("9router/", "9r/"):
        if clean_name.startswith(pfx) and clean_name[len(pfx) :] in FREE_TIER_MODELS:
            return False

    # 3. Provider Free Tiers & Subscription Plans
    if prov in (
        "groq",
        "ollama",
        "opencode_go",
        "opencode-go",
        "antigravity",
        "agy",
        "antigravity_bridge",
        "agy_bridge",
    ):
        return False

    if prov == "opencode":
        bare_model = clean_name.split(":", 1)[-1].split("/", 1)[-1]
        if bare_model in _OPENCODE_FREE_MODELS or clean_name in _OPENCODE_FREE_MODELS:
            return False
        plan_norm = str(inferred_plan or "").strip().lower()
        if plan_norm in ("go", "free"):
            return False
        # Zen / auto / unknown plan fails closed as paid unless explicitly a free model
        return True

    if prov == "gemini":
        if clean_name.startswith(("vertex/", "google/")):
            return True
        # Direct Gemini AI Studio defaults to free tier unless is_direct_free_tier is explicitly False
        return False

    # 4. Standard Paid Models check via price catalog
    p = get_price(clean_name)
    if p.input > 0.0 or p.output > 0.0:
        return True

    return False


def is_free_tier(
    model_name: str,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
) -> bool:
    """
    Evaluasi apakah pemanggilan model masuk kategori Free Tier ($0).
    Mendukung Antigravity Bridge/OAuth, Gemini (GEMINI_API_KEYS), Groq Developer Tier, OpenRouter :free & openrouter/free, Ollama, OpenCode, dan 9Router Free Tier.
    """
    return not is_paid_model(model_name, provider=provider, is_direct_free_tier=is_direct_free_tier)


def get_price(model_name: str) -> Price:
    """Mengembalikan objek Price untuk model yang diberikan."""
    if not model_name:
        return _FREE

    clean_name = str(model_name).strip().lower()

    # Antigravity desktop bridge & OAuth models ($0 marginal per-token cost)
    if clean_name.startswith(("antigravity/", "antigravity:", "agy/", "agy:")):
        return _FREE

    # 1. Cek langsung model Free Tier
    if clean_name in FREE_TIER_MODELS or clean_name.endswith(":free") or ":free" in clean_name:
        return _FREE

    # 2. Cek tabel PRICING langsung
    if clean_name in PRICING:
        return PRICING[clean_name]

    # 3. Cek OPENROUTER_PRICING_MAP
    if clean_name in OPENROUTER_PRICING_MAP:
        mapped = OPENROUTER_PRICING_MAP[clean_name]
        return PRICING.get(mapped, _FREE)

    # 4. Cek stripping provider prefix (e.g. 'anthropic/claude-sonnet-5' -> 'claude-sonnet-5')
    if "/" in clean_name:
        suffix = clean_name.split("/", 1)[1]
        if suffix in FREE_TIER_MODELS or suffix.endswith(":free") or ":free" in suffix:
            return _FREE
        if suffix in PRICING:
            return PRICING[suffix]
        if suffix in OPENROUTER_PRICING_MAP:
            mapped = OPENROUTER_PRICING_MAP[suffix]
            return PRICING.get(mapped, _FREE)

    # 5. Fuzzy match prefix/substring (sorted by descending length to prevent prefix hijacking)
    for k in sorted(PRICING.keys(), key=len, reverse=True):
        if k in clean_name or (len(clean_name) >= 4 and clean_name in k):
            return PRICING[k]

    # Warn if unpriced model is encountered
    if not (clean_name in ("local", "ollama") or clean_name.startswith(("ollama/", "local/"))):
        logger.warning(
            f"[Pricing] Model '{model_name}' not found in PRICING table or FREE_TIER_MODELS. "
            "Defaulting to $0.00 rate. Please verify model pricing in pricing.py."
        )

    return _FREE


from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class CanonicalUsage:
    """Normalized multi-provider token usage snapshot."""

    input_tokens: int = 0  # Uncached input prompt tokens
    output_tokens: int = 0  # Generated completion tokens
    cache_read_tokens: int = 0  # Cached prompt tokens read
    cache_creation_tokens: int = 0  # Tokens written to cache

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_creation_tokens

    @classmethod
    def from_anthropic(cls, usage: Any) -> CanonicalUsage:
        """
        Anthropic official API returns input_tokens as ALREADY UNCACHED tokens.
        cache_read_input_tokens represents cache hits.
        cache_creation_input_tokens represents 1.25x cache write overhead.
        """
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        c_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        c_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        return cls(
            input_tokens=int(inp),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=int(c_write),
        )

    @classmethod
    def from_openai(cls, usage: Any) -> CanonicalUsage:
        """
        OpenAI API prompt_tokens includes cached_tokens in prompt_tokens_details.
        """
        p_tokens = getattr(usage, "prompt_tokens", 0) or 0
        out = getattr(usage, "completion_tokens", 0) or 0
        details = getattr(usage, "prompt_tokens_details", None)
        c_read = getattr(details, "cached_tokens", 0) if details else 0
        c_read = c_read or 0
        uncached = max(0, p_tokens - c_read)
        return cls(
            input_tokens=int(uncached),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=0,
        )

    @classmethod
    def from_gemini(cls, usage_metadata: Any) -> CanonicalUsage:
        p_tokens = getattr(usage_metadata, "prompt_token_count", 0) or 0
        out = getattr(usage_metadata, "candidates_token_count", 0) or 0
        c_read = getattr(usage_metadata, "cached_content_token_count", 0) or 0
        uncached = max(0, p_tokens - c_read)
        return cls(
            input_tokens=int(uncached),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=0,
        )


def cost_usd_decimal(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    is_already_uncached: bool | None = None,
    cache_creation_tokens: int = 0,
) -> Decimal:
    """
    Menghitung estimasi biaya pemanggilan API dalam USD menggunakan decimal.Decimal
    dengan presisi institusional (6 desimal) tanpa konversi ke float.
    """
    if is_free_tier(model_name, provider=provider, is_direct_free_tier=is_direct_free_tier):
        return Decimal("0.000000")

    p = get_price(model_name)
    if p.input == 0.0 and p.output == 0.0:
        return Decimal("0.000000")

    # Tentukan apakah input_tokens sudah berstatus uncached
    if is_already_uncached:
        uncached_input = max(0, input_tokens)
    else:
        # Standard: subtract both cached_read and cache_creation tokens if input_tokens was total prompt tokens
        uncached_input = max(0, input_tokens - cached_tokens - cache_creation_tokens)

    # Use Decimal for high-precision institutional accounting
    rate_in = Decimal(str(p.input))
    rate_cache = Decimal(str(p.cached_input))
    rate_cache_write = Decimal(str(p.effective_cache_write))
    rate_out = Decimal(str(p.output))
    one_million = Decimal("1000000.0")

    # Input cost
    if p.tier and uncached_input > p.tier.threshold_tokens:
        base_tokens = Decimal(str(p.tier.threshold_tokens))
        tier_tokens = Decimal(str(uncached_input - p.tier.threshold_tokens))
        tier_in_rate = Decimal(str(p.tier.input_rate))
        cost_in = (base_tokens / one_million) * rate_in + (tier_tokens / one_million) * tier_in_rate
    else:
        cost_in = (Decimal(str(uncached_input)) / one_million) * rate_in

    # Cache read cost
    if p.tier and cached_tokens > p.tier.threshold_tokens:
        base_cached = Decimal(str(p.tier.threshold_tokens))
        tier_cached = Decimal(str(cached_tokens - p.tier.threshold_tokens))
        tier_cache_rate = Decimal(str(p.tier.cached_input_rate))
        cost_cache = (base_cached / one_million) * rate_cache + (tier_cached / one_million) * tier_cache_rate
    else:
        cost_cache = (Decimal(str(cached_tokens)) / one_million) * rate_cache

    # Cache creation / write cost
    cost_cache_write = (Decimal(str(cache_creation_tokens)) / one_million) * rate_cache_write

    # Output cost
    if p.tier and output_tokens > p.tier.threshold_tokens:
        base_out = Decimal(str(p.tier.threshold_tokens))
        tier_out = Decimal(str(output_tokens - p.tier.threshold_tokens))
        tier_out_rate = Decimal(str(p.tier.output_rate))
        cost_out = (base_out / one_million) * rate_out + (tier_out / one_million) * tier_out_rate
    else:
        cost_out = (Decimal(str(output_tokens)) / one_million) * rate_out

    total_cost = cost_in + cost_cache + cost_cache_write + cost_out
    return total_cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def cost_usd(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    is_already_uncached: bool | None = None,
    cache_creation_tokens: int = 0,
) -> float:
    """
    Menghitung estimasi biaya pemanggilan API dalam USD (kembalian float).
    """
    dec = cost_usd_decimal(
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        provider=provider,
        is_direct_free_tier=is_direct_free_tier,
        is_already_uncached=is_already_uncached,
        cache_creation_tokens=cache_creation_tokens,
    )
    return float(dec)


def cost_decimal_from_canonical(
    model_name: str,
    usage: CanonicalUsage,
    provider: str | dict[str, Any] | None = None,
) -> Decimal:
    """Calculate Decimal USD cost directly from CanonicalUsage."""
    return cost_usd_decimal(
        model_name=model_name,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cache_read_tokens,
        cache_creation_tokens=usage.cache_creation_tokens,
        provider=provider,
        is_already_uncached=True,
    )


def cost_from_canonical(
    model_name: str,
    usage: CanonicalUsage,
    provider: str | dict[str, Any] | None = None,
) -> float:
    """Calculate USD cost directly from CanonicalUsage."""
    return cost_usd(
        model_name=model_name,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cache_read_tokens,
        provider=provider,
        is_already_uncached=True,
        cache_creation_tokens=usage.cache_creation_tokens,
    )


async def fetch_openrouter_pricing_async(cache_path: str | None = None) -> dict[str, Price]:
    """
    Fetches live model pricing from OpenRouter API (/api/v1/models) with local disk caching.
    Provides instant fallback to static PRICING dictionary on network failure or rate limit.
    """
    import json
    import os
    from pathlib import Path

    import aiohttp

    from monika.core.paths import DATA_DIR

    cache_file = Path(cache_path) if cache_path else (DATA_DIR / "openrouter_pricing.json")
    # Check fresh cache (less than 24 hours)
    if cache_file.exists():
        try:
            if time.time() - cache_file.stat().st_mtime < 86400:
                with open(cache_file, encoding="utf-8") as f:
                    data = json.load(f)
                    res = {}
                    for m_id, p in data.items():
                        res[m_id] = Price(
                            input=float(p.get("input", 0.0)),
                            cached_input=float(p.get("cached_input", 0.0)),
                            output=float(p.get("output", 0.0)),
                            cache_write=float(p.get("cache_write", 0.0)) if "cache_write" in p else None,
                        )
                    return res
        except Exception:
            pass

    url = "https://openrouter.ai/api/v1/models"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8.0)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    body = await resp.json()
                    models_data = body.get("data", [])
                    extracted: dict[str, dict[str, float]] = {}
                    for item in models_data:
                        mid = item.get("id")
                        pricing = item.get("pricing", {})
                        if mid and pricing:
                            in_rate = float(pricing.get("prompt", 0.0)) * 1000000.0
                            out_rate = float(pricing.get("completion", 0.0)) * 1000000.0
                            extracted[mid] = {
                                "input": in_rate,
                                "cached_input": in_rate * 0.5,
                                "output": out_rate,
                            }
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    with open(cache_file, "w", encoding="utf-8") as f:
                        json.dump(extracted, f, indent=2)
                    return {
                        k: Price(input=v["input"], cached_input=v["cached_input"], output=v["output"])
                        for k, v in extracted.items()
                    }
    except Exception as e:
        logger.debug(f"[Pricing] OpenRouter live pricing fetch fallback to static: {e}")

    return PRICING


# Alias for backward compatibility
estimate_cost = cost_usd
