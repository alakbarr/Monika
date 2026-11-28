"""
Production Pricing Engine — Sumber Tunggal Kebenaran (Single Source of Truth)
untuk kalkulasi biaya token USD seluruh model AI yang didukung.

Mendukung model dari Anthropic, Google Gemini, OpenAI, DeepSeek, Groq, OpenRouter, dan Ollama.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass as dataclass
from typing import Any, Dict, Optional

from monika.core.analytics._pricing_catalog import (
    FREE_TIER_MODELS as FREE_TIER_MODELS,
    OPENROUTER_PRICING_MAP as OPENROUTER_PRICING_MAP,
    PRICING as PRICING,
    Price as Price,
    PricingTier as PricingTier,
    _FREE as _FREE,
)

from monika.core.analytics.gemini_model_families import (
    is_gemini_decision_model,
    is_gemini_interactions_agent_model,
)
from monika.core.config.antigravity_spec import (
    PAID_ANTIGRAVITY_AUTH_METHODS,
    is_antigravity_provider,
)

logger = logging.getLogger("TradingAgent.Pricing")


def infer_provider_from_model(model_name: str) -> str:
    """Inferensi otomatis provider berdasarkan nama model jika provider tidak diberikan."""
    if not model_name:
        return "unknown"
    clean = str(model_name).strip().lower()
    if clean.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@")):
        return "antigravity"
    if clean.startswith(("9router/", "9r/", "kr/", "if/", "oc/", "ocz/", "mmf/", "gc/", "af/", "combo/")):
        return "9router"
    if clean.startswith("vertex/"):
        return "vertex"
    if (
        clean.startswith(("gemini:", "gemini-", "models/gemini", "google/gemini-"))
        or is_gemini_decision_model(clean)
        or is_gemini_interactions_agent_model(clean)
    ):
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
    if clean.startswith(
        ("opencode/", "opencode:", "opencode_go/", "opencode_go:", "opencode-go/", "opencode-go:", "oc/", "oc:")
    ) or ("contributor" in clean and not ("openrouter" in clean or clean.startswith("meta/"))):
        return "opencode"
    return "unknown"


_OPENCODE_FREE_MODELS = frozenset(
    {
        "deepseek-v4.1-flash-free",
        "hy4-flash-free",
        "beam-free",
        "big-pickle",
        "flint-40b-free",
        "iceman-free",
        "iceman-contributor-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
        "nemotron-3.5-super-vl-free",
        "seaglass-alpha-free",
        "tidepool-alpha-free",
        "hungerg-free",
        "longcat-2.5-free",
        "jev-1.13-free",
    }
)


def is_paid_model(
    model_name: str,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    *,
    plan: str | None = None,
    auth_method: str | None = None,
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

    # Flat-rate subscriptions & Antigravity desktop bridge ($0 marginal per-token cost unless paid API auth_method)
    if (
        is_antigravity_provider(prov)
        or prov in ("antigravity_bridge", "agy_bridge")
        or clean_name.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@"))
    ):
        return auth_method in PAID_ANTIGRAVITY_AUTH_METHODS

    if prov in (
        "codex",
        "claude_agent",
        "claude-agent",
        "ca",
    ) or clean_name.startswith(("codex:", "codex/", "claude_agent:", "claude_agent/")):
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
        if bare_model in _OPENCODE_FREE_MODELS or clean_name in _OPENCODE_FREE_MODELS or bare_model.endswith("-free"):
            return False
        plan_norm = str(inferred_plan or "").strip().lower()
        if plan_norm in ("go", "free"):
            return False
        # Zen / auto / unknown plan fails closed as paid unless explicitly a free model
        return True

    if prov == "gemini":
        if clean_name.startswith(("vertex/", "google/")):
            return True
        if str(inferred_plan or "").strip().lower() == "paid":
            return True
        bare_gemini = clean_name.split(":", 1)[-1].split("/", 1)[-1]
        if is_gemini_decision_model(bare_gemini) or is_gemini_interactions_agent_model(bare_gemini):
            return False
        # Only direct Gemini AI Studio Flash/Gemma/Hydrogen tiers have a free tier; Pro/Argon/Ultra/unknown fail closed as paid
        if any(tok in bare_gemini for tok in ("flash", "gemma", "hydrogen", "learnlm")) and not any(
            paid_tok in bare_gemini for paid_tok in ("pro", "ultra", "argon")
        ):
            return False
        return True

    # 4. Standard Paid Models check via price catalog
    p = get_price(clean_name)
    if p.input > 0.0 or p.output > 0.0:
        return True

    # Fail closed as paid when model/provider cannot be proven free-tier
    return True


def is_free_tier(
    model_name: str,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    *,
    auth_method: str | None = None,
) -> bool:
    """
    Evaluasi apakah pemanggilan model masuk kategori Free Tier ($0).
    Mendukung Antigravity Bridge/OAuth, Gemini (GEMINI_API_KEYS), Groq Developer Tier, OpenRouter :free & openrouter/free, Ollama, OpenCode, dan 9Router Free Tier.
    """
    return not is_paid_model(
        model_name, provider=provider, is_direct_free_tier=is_direct_free_tier, auth_method=auth_method
    )


def get_price(model_name: str, *, auth_method: str | None = None) -> Price:
    """Mengembalikan objek Price untuk model yang diberikan."""
    if not model_name:
        return _FREE

    clean_name = str(model_name).strip().lower()

    # Antigravity desktop bridge & OAuth models ($0 marginal per-token cost unless paid API auth_method)
    if clean_name.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@")):
        if auth_method not in PAID_ANTIGRAVITY_AUTH_METHODS:
            return _FREE
        if ":" in clean_name:
            clean_name = clean_name.split(":", 1)[1].strip()
        elif "/" in clean_name:
            clean_name = clean_name.split("/", 1)[1].strip()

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

    # 4. Cek stripping provider prefix (e.g. 'anthropic/claude-sonnet-5' or 'gemini:gemini-decision-1')
    if clean_name.startswith("gemini:"):
        g_suffix = clean_name.split(":", 1)[1]
        if g_suffix in PRICING:
            return PRICING[g_suffix]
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
        if k in clean_name:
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
    input_is_uncached: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_creation_tokens

    @classmethod
    def from_counts(
        cls,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        input_is_uncached: bool = False,
    ) -> CanonicalUsage:
        """Normalize raw provider counts explicitly without heuristic overlap guessing."""
        raw_in = max(0, int(input_tokens or 0))
        c_read = max(0, int(cache_read_tokens or 0))
        c_write = max(0, int(cache_creation_tokens or 0))
        uncached = raw_in if input_is_uncached else max(0, raw_in - c_read - c_write)
        return cls(
            input_tokens=uncached,
            output_tokens=max(0, int(output_tokens or 0)),
            cache_read_tokens=c_read,
            cache_creation_tokens=c_write,
            input_is_uncached=True,
        )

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
        return cls.from_counts(
            input_tokens=int(inp),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=int(c_write),
            input_is_uncached=True,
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
        return cls.from_counts(
            input_tokens=int(p_tokens),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=0,
            input_is_uncached=False,
        )

    @classmethod
    def from_gemini(cls, usage_metadata: Any) -> CanonicalUsage:
        p_tokens = getattr(usage_metadata, "prompt_token_count", 0) or 0
        out = getattr(usage_metadata, "candidates_token_count", 0) or 0
        c_read = getattr(usage_metadata, "cached_content_token_count", 0) or 0
        return cls.from_counts(
            input_tokens=int(p_tokens),
            output_tokens=int(out),
            cache_read_tokens=int(c_read),
            cache_creation_tokens=0,
            input_is_uncached=False,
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
    *,
    auth_method: str | None = None,
) -> Decimal:
    """
    Menghitung estimasi biaya pemanggilan API dalam USD menggunakan decimal.Decimal
    dengan presisi institusional (6 desimal) tanpa konversi ke float.
    """
    if is_free_tier(model_name, provider=provider, is_direct_free_tier=is_direct_free_tier, auth_method=auth_method):
        return Decimal("0.000000")

    p = get_price(model_name, auth_method=auth_method)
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
    *,
    auth_method: str | None = None,
) -> Decimal:
    """Calculate Decimal USD cost directly from CanonicalUsage."""
    extra_kwargs: dict[str, Any] = {"auth_method": auth_method} if auth_method is not None else {}
    return cost_usd_decimal(
        model_name=model_name,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cache_read_tokens,
        cache_creation_tokens=usage.cache_creation_tokens,
        provider=provider,
        is_already_uncached=usage.input_is_uncached,
        **extra_kwargs,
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
        is_already_uncached=usage.input_is_uncached,
        cache_creation_tokens=usage.cache_creation_tokens,
    )


# Alias for backward compatibility
estimate_cost = cost_usd
