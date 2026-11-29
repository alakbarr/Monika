"""Model pricing catalog entries and tier definitions for the Monika pricing engine."""

from __future__ import annotations

from dataclasses import dataclass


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
    "gemini-decision-1": Price(0.10, 0.01, 0.0, "Google Gemini Decision 1 - $0.10/1M input, $0 output"),
    "antigravity-preview-latest": Price(
        2.00, 0.20, 10.00, "Google Antigravity Agent Preview Latest (Interactions API)"
    ),
    "antigravity-preview-09-2026": Price(
        2.00, 0.20, 10.00, "Google Antigravity Agent Preview 09-2026 (Interactions API)"
    ),
    "antigravity-preview-05-2026": Price(
        2.00, 0.20, 10.00, "Google Antigravity Agent Preview 05-2026 (Interactions API)"
    ),
    "gemini-4-hydrogen": Price(1.50, 0.075, 7.50, "Google Gemini 4 Hydrogen standard rate"),
    "gemini-4-neon": Price(3.00, 0.15, 15.00, "Google Gemini 4 Neon standard rate"),
    "gemini-4-carbon": Price(
        4.00, 0.20, 20.00, "Google Gemini 4 Carbon standard rate (eff. Dec 1, 2026; intro $2/$10)"
    ),
    "gemini-pro-orchestrator-g1-pro": Price(2.00, 0.10, 10.00, "Google Gemini Pro Orchestrator G1 Pro rate"),
    "gemini-4-argon": Price(4.00, 0.20, 20.00, "Google Gemini 4 Argon standard rate (eff. Dec 1, 2026; intro $2/$10)"),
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
    "jev-latest": Price(0.042, 0.042, 0.0, "TypeSafe Jev Decision Model - output free"),
    "jev-1.13.0": Price(0.042, 0.042, 0.0, "TypeSafe Jev 1.13 - output free"),
    "jev-1.13": Price(0.042, 0.042, 0.0, "TypeSafe Jev 1.13 - output free"),
    "jev-preview": Price(0.042, 0.042, 0.0, "TypeSafe Jev Preview - output free"),
    "typesafe/jev-router": Price(0.042, 0.042, 0.0, "TypeSafe Jev Decision Model - output free"),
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
    "google/gemini-4-hydrogen": "gemini-4-hydrogen",
    "gemini-4-hydrogen-openrouter": "gemini-4-hydrogen",
    "google/gemini-4-neon": "gemini-4-neon",
    "gemini-4-neon-openrouter": "gemini-4-neon",
    "google/gemini-4-carbon": "gemini-4-carbon",
    "gemini-4-carbon-openrouter": "gemini-4-carbon",
    "google/gemini-4-argon": "gemini-4-argon",
    "gemini-4-argon-openrouter": "gemini-4-argon",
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
    # Decision Models on OpenRouter
    "typesafe/jev-router": "typesafe/jev-router",
    "inception/mercury-2.5": "mercury-decide",
    "inception/mercury-2": "mercury-decide",
    "liquid/lfm-2.5-2.6b:free": "liquid-d1",
}

# Daftar eksplisit model Free Tier ($0)
FREE_TIER_MODELS = {
    # Free Decision Models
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
    "gemma-4-31b",
    "gemma-4-31b-it",
    "google/gemma-4-31b-it:free",
    "gemma-4-26b:free",
    "gemma-4-26b",
    "gemma-4-26b-a4b-it",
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
