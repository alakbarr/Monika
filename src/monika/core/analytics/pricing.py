"""
Production Pricing Engine — Sumber Tunggal Kebenaran (Single Source of Truth)
untuk kalkulasi biaya token USD seluruh model AI yang didukung.

Membaca spesifikasi harga dan tier secara dinamis dari Unified Dynamic Model
Catalog (UDMC) via `ModelCatalogStore` & `monika.core.models.resolver`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
import logging
from typing import Any

from monika.core.analytics.gemini_model_families import (
    is_gemini_decision_model,
    is_gemini_interactions_agent_model,
)
from monika.core.config.antigravity_spec import (
    PAID_ANTIGRAVITY_AUTH_METHODS,
    is_antigravity_provider,
)
from monika.core.models.resolver import (
    resolve_model_entry,
    split_provider_prefix,
)
from monika.core.models.schema import ModelSpec, PricingSpec
from monika.core.models.store import ModelCatalogStore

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
    """Per-1M USD rate schedule for an LLM model."""

    input: float
    cached_input: float
    output: float
    note: str = ""
    tier: PricingTier | None = None
    cache_write: float | None = None

    @property
    def effective_cache_write(self) -> float:
        if self.cache_write is not None:
            return self.cache_write
        return round(self.input * 1.25, 4)


_FREE = Price(0.0, 0.0, 0.0)


def _normalize_prov_id(raw: str) -> str:
    clean = raw.strip().lower()
    if clean in ("9router", "nine_router", "9r"):
        return "ninerouter"
    if clean in ("opencode-go",):
        return "opencode_go"
    if clean == "google":
        return "gemini"
    if clean == "claude":
        return "anthropic"
    return clean.split("@", 1)[0]


def _price_from_spec(pspec: PricingSpec) -> Price:
    if pspec.billing_mode == "free" and pspec.input_per_1m == 0.0 and pspec.output_per_1m == 0.0:
        return _FREE
    tier_obj: PricingTier | None = None
    if pspec.tier is not None:
        tier_obj = PricingTier(
            threshold_tokens=pspec.tier.threshold_tokens,
            input_rate=pspec.tier.input_rate,
            cached_input_rate=pspec.tier.cached_input_rate,
            output_rate=pspec.tier.output_rate,
        )
    return Price(
        input=pspec.input_per_1m,
        cached_input=pspec.cached_read_per_1m,
        output=pspec.output_per_1m,
        note=pspec.note,
        tier=tier_obj,
        cache_write=pspec.cache_write_per_1m,
    )


def _extract_provider_arg(provider: str | dict[str, Any] | None) -> tuple[str, str | None]:
    plan: str | None = None
    if isinstance(provider, dict):
        raw_p = provider.get("primary") or provider.get("provider") or provider.get("name")
        if not raw_p:
            for v in provider.values():
                if isinstance(v, str) and v.strip():
                    raw_p = v
                    break
        prov_str = str(raw_p) if raw_p is not None else ""
        if isinstance(provider.get("plan"), str):
            plan = provider.get("plan")
        return prov_str.strip().lower(), plan
    if provider is not None:
        return str(provider).strip().lower(), None
    return "", None


def infer_provider_from_model(model_name: str) -> str:
    """Inferensi otomatis provider berdasarkan UDMC catalog & prefix model."""
    if not model_name:
        return "unknown"
    clean = str(model_name).strip().lower()
    if clean.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@")):
        return "antigravity"
    if clean.startswith("vertex/"):
        return "vertex"

    snap = ModelCatalogStore.get_instance().get_snapshot()
    explicit_prov, bare = split_provider_prefix(clean, snap)
    if explicit_prov:
        base_explicit = explicit_prov.split("@", 1)[0]
        if base_explicit in ("opencode", "opencode_go", "opencode-go"):
            return "opencode"
        return "9router" if base_explicit == "ninerouter" else base_explicit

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
    if clean.startswith(("ollama", "llama3.2", "local")) or bare.startswith("llama3.2"):
        return "ollama"
    if clean.startswith("openrouter/") or "openrouter" in clean:
        return "openrouter"
    if clean.startswith(
        ("opencode/", "opencode:", "opencode_go/", "opencode_go:", "opencode-go/", "opencode-go:", "oc/", "oc:")
    ) or ("contributor" in clean and not ("openrouter" in clean or clean.startswith("meta/"))):
        return "opencode"

    _, spec = resolve_model_entry(clean, snap)
    if spec is not None and spec.provider:
        prov_norm = spec.provider.split("@", 1)[0].strip().lower()
        return "9router" if prov_norm == "ninerouter" else prov_norm
    return "unknown"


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
    prov, prov_plan = _extract_provider_arg(provider)
    inferred_plan = plan if plan is not None else prov_plan
    if not prov:
        prov = infer_provider_from_model(model_name)

    # Flat-rate subscriptions & Antigravity desktop bridge ($0 marginal unless paid API auth_method)
    if (
        is_antigravity_provider(prov)
        or prov in ("antigravity_bridge", "agy_bridge")
        or clean_name.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@"))
    ):
        return auth_method in PAID_ANTIGRAVITY_AUTH_METHODS

    if prov in ("codex", "claude_agent", "claude-agent", "ca") or clean_name.startswith(
        ("codex:", "codex/", "claude_agent:", "claude_agent/")
    ):
        return False

    if is_direct_free_tier is False:
        return True
    if is_direct_free_tier is True:
        return False

    if (
        clean_name.endswith(":free")
        or ":free" in clean_name
        or clean_name == "openrouter/free"
        or clean_name.startswith("stealth/")
    ):
        return False

    snap = ModelCatalogStore.get_instance().get_snapshot()
    norm_p = _normalize_prov_id(prov) if prov and prov != "unknown" else ""
    pspec = snap.provider_index.get(norm_p) if norm_p else None
    if (pspec is not None and pspec.kind == "local") or norm_p in ("groq", "ollama", "opencode_go"):
        return False

    _, spec = resolve_model_entry(clean_name, snap, provider_hint=norm_p or None)
    if norm_p == "opencode":
        bare_model = clean_name.split(":", 1)[-1].split("/", 1)[-1]
        if bare_model.endswith("-free") or str(inferred_plan or "").strip().lower() in ("go", "free"):
            return False
        if spec is not None and (spec.pricing.is_free or spec.pricing.billing_mode == "free"):
            return False
        return True

    if norm_p == "gemini":
        if clean_name.startswith(("vertex/", "google/")) or str(inferred_plan or "").strip().lower() == "paid":
            return True
        bare_gemini = clean_name.split(":", 1)[-1].split("/", 1)[-1]
        if is_gemini_decision_model(bare_gemini) or is_gemini_interactions_agent_model(bare_gemini):
            return False
        if any(tok in bare_gemini for tok in ("flash", "gemma", "hydrogen", "helium", "learnlm")) and not any(
            paid_tok in bare_gemini for paid_tok in ("pro", "ultra", "argon")
        ):
            return False
        return True

    if spec is not None:
        if spec.pricing.is_free or spec.pricing.billing_mode in ("free", "local", "subscription"):
            return False
        if spec.pricing.input_per_1m > 0.0 or spec.pricing.output_per_1m > 0.0:
            return True

    return True


def is_free_tier(
    model_name: str,
    provider: str | dict[str, Any] | None = None,
    is_direct_free_tier: bool | None = None,
    *,
    auth_method: str | None = None,
) -> bool:
    """Evaluasi apakah pemanggilan model masuk kategori Free Tier ($0)."""
    return not is_paid_model(
        model_name, provider=provider, is_direct_free_tier=is_direct_free_tier, auth_method=auth_method
    )


def _lookup_catalog_spec(clean_name: str) -> ModelSpec | None:
    snap = ModelCatalogStore.get_instance().get_snapshot()
    _, spec = resolve_model_entry(clean_name, snap)
    if spec is not None:
        return spec

    # Strip arbitrary outer router/namespace prefixes (e.g. 'proxy/anthropic/claude-opus-5')
    candidate = clean_name
    while "/" in candidate:
        candidate = candidate.split("/", 1)[1]
        _, spec = resolve_model_entry(candidate, snap)
        if spec is not None:
            return spec

    # Longest substring match across catalog model IDs for wrapped names (e.g. 'my-wrapped-claude-opus-5-v1')
    for key_low in sorted(snap.model_index.keys(), key=len, reverse=True):
        if len(key_low) >= 6 and key_low in clean_name:
            return snap.model_index[key_low]
    return None


def get_price(model_name: str, *, auth_method: str | None = None) -> Price:
    """Mengembalikan objek Price untuk model yang diberikan dari UDMC catalog."""
    if not model_name:
        return _FREE

    clean_name = str(model_name).strip().lower()
    if clean_name.startswith(("antigravity/", "antigravity:", "antigravity@", "agy/", "agy:", "agy@")):
        if auth_method not in PAID_ANTIGRAVITY_AUTH_METHODS:
            return _FREE
        if ":" in clean_name:
            clean_name = clean_name.split(":", 1)[1].strip()
        elif "/" in clean_name:
            clean_name = clean_name.split("/", 1)[1].strip()

    if clean_name.endswith(":free") or ":free" in clean_name or clean_name == "openrouter/free":
        return _FREE

    spec = _lookup_catalog_spec(clean_name)
    if spec is not None:
        return _price_from_spec(spec.pricing)

    if not (clean_name in ("local", "ollama") or clean_name.startswith(("ollama/", "local/"))):
        logger.warning(
            f"[Pricing] Model '{model_name}' not found in UDMC catalog. "
            "Defaulting to $0.00 rate. Register pricing in config/models.yaml if billed."
        )
    return _FREE


@dataclass(frozen=True)
class CanonicalUsage:
    """Normalized multi-provider token usage snapshot."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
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
        """Normalize Anthropic official API usage (input_tokens is already uncached)."""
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
        """Normalize OpenAI API usage (prompt_tokens includes cached_tokens)."""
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
        """Normalize Gemini usageMetadata (prompt_token_count includes cached_content_token_count)."""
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


def _compute_tiered_cost(tokens: int, base_rate: Decimal, threshold: int | None, tier_rate: Decimal | None) -> Decimal:
    one_million = Decimal("1000000.0")
    if threshold is not None and tier_rate is not None and tokens > threshold:
        base_tokens = Decimal(str(threshold))
        excess_tokens = Decimal(str(tokens - threshold))
        return (base_tokens / one_million) * base_rate + (excess_tokens / one_million) * tier_rate
    return (Decimal(str(tokens)) / one_million) * base_rate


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
    """Menghitung estimasi biaya USD menggunakan decimal.Decimal (presisi 6 desimal)."""
    if is_free_tier(model_name, provider=provider, is_direct_free_tier=is_direct_free_tier, auth_method=auth_method):
        return Decimal("0.000000")

    p = get_price(model_name, auth_method=auth_method)
    if p.input == 0.0 and p.output == 0.0:
        return Decimal("0.000000")

    uncached_input = (
        max(0, input_tokens) if is_already_uncached else max(0, input_tokens - cached_tokens - cache_creation_tokens)
    )
    threshold = p.tier.threshold_tokens if p.tier else None
    cost_in = _compute_tiered_cost(
        uncached_input, Decimal(str(p.input)), threshold, Decimal(str(p.tier.input_rate)) if p.tier else None
    )
    cost_cache = _compute_tiered_cost(
        cached_tokens,
        Decimal(str(p.cached_input)),
        threshold,
        Decimal(str(p.tier.cached_input_rate)) if p.tier else None,
    )
    cost_cache_write = (Decimal(str(cache_creation_tokens)) / Decimal("1000000.0")) * Decimal(
        str(p.effective_cache_write)
    )
    cost_out = _compute_tiered_cost(
        output_tokens, Decimal(str(p.output)), threshold, Decimal(str(p.tier.output_rate)) if p.tier else None
    )
    return (cost_in + cost_cache + cost_cache_write + cost_out).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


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
    """Menghitung estimasi biaya pemanggilan API dalam USD (float)."""
    return float(
        cost_usd_decimal(
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            provider=provider,
            is_direct_free_tier=is_direct_free_tier,
            is_already_uncached=is_already_uncached,
            cache_creation_tokens=cache_creation_tokens,
        )
    )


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


estimate_cost = cost_usd
