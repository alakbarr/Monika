# ==============================================================================
# File: core/models/schema.py
# ==============================================================================

"""
Strict Pydantic v2 schemas and fail-closed security validators for the
Unified Dynamic Model & Provider Catalog (UDMC).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import ipaddress
import os
import re
from typing import Literal, Optional, Union
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS
from monika.core.security._url_ip_rules import (
    BLOCKED_HOSTNAMES,
    SAFE_SCHEMES,
    canonicalize_ip_or_host,
    is_ip_private_or_reserved,
)

ProviderKind = Literal["direct", "router", "harness", "local"]
ProtocolDriver = Literal[
    "openai_chat",
    "openai_responses",
    "anthropic_messages",
    "google_gemini",
    "opencode_harness",
    "antigravity_acp",
    "claude_agent_cli",
    "typesafe_decisions",
]
AuthMode = Literal["api_key", "oauth_bridge", "oauth", "cli_subscription", "cli_harness", "none"]
OpenCodeDialect = Literal["chat-completions", "responses", "messages", "generate-content", "systemone"]
EffortSuffixMode = Literal["required_suffix", "config_option", "none"]
ModelClassType = Literal["generation", "decision", "transcription", "embedding"]
CostTierType = Literal["free", "cheap", "balanced", "premium", "subscription"]
BillingModeType = Literal["per_token", "free", "subscription", "credit_pool", "local"]
ModelStatusType = Literal["active", "deprecated", "unavailable_upstream"]
ModelSourceType = Literal["seed", "manual", "user", "discovered", "ai_grounded"]

RESERVED_MODEL_IDS: frozenset[str] = frozenset(
    {"test", "probe", "discover", "discovery", "import", "export", "sync", "ground", "discovered"}
)
VALID_MODEL_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/@-]{0,159}$")
VALID_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
VALID_API_KEY_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,127}$")
ALLOWED_KEY_ENV_SUFFIXES: tuple[str, ...] = ("_API_KEY", "_API_KEYS", "_ACCESS_TOKEN", "_AUTH_TOKEN")
ALLOWED_BASE_URL_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}_(BASE_URL|HOST|URL)$")

FORBIDDEN_ENV_PREFIXES: tuple[str, ...] = (
    "MT5_",
    "IBKR_",
    "TELEGRAM_",
    "DISCORD_",
    "DATABASE_",
    "DB_",
    "POSTGRES_",
    "MONIKA_",
    "DASHBOARD_",
    "TRADINGVIEW_",
    "NOTION_",
    "TAVILY_",
    "BRAVE_",
    "FINNHUB_",
    "FRED_",
    "POLYGON_",
    "TWITTER_",
    "SMTP_",
    "AWS_",
    "GCP_",
    "JWT_",
    "VAULT_",
    "SECRET_",
)
FORBIDDEN_KEY_ENV_NAMES: frozenset[str] = frozenset({"GOOGLE_APPLICATION_CREDENTIALS"}) | DANGEROUS_INJECTION_KEYS

FORBIDDEN_MODEL_HEADER_NAMES: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "host",
        "x-api-key",
        "x-goog-api-key",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
        "x-http-method-override",
        "x-method-override",
        "x-original-url",
        "x-rewrite-url",
        "forwarded",
    }
)

_LOCAL_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "host.docker.internal",
        "gateway.docker.internal",
    }
)
_METADATA_HOSTNAMES: frozenset[str] = frozenset({"metadata.google.internal", "metadata.goog", "instance-data"})
_DOCKER_SERVICE_HOST_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_ENV_TEMPLATE_RE = re.compile(r"\$\{[^}]*\}")
_LOCAL_LAN_IP_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)
_STATIC_MONIKA_PORTS: frozenset[int] = frozenset({8000, 8001, 8002, 8080})


def _monika_reserved_ports() -> frozenset[int]:
    ports = set(_STATIC_MONIKA_PORTS)
    for env_key in ("DASHBOARD_PORT", "MT5_BRIDGE_PORT"):
        raw = os.environ.get(env_key, "").strip()
        if raw.isdigit():
            val = int(raw)
            if 1 <= val <= 65535:
                ports.add(val)
    return frozenset(ports)


def validate_llm_api_key_env(value: Optional[str]) -> Optional[str]:
    """Enforce strict LLM-only environment variable naming to prevent secret exfiltration."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not VALID_API_KEY_ENV_RE.fullmatch(cleaned):
        raise ValueError(f"api_key_env '{cleaned}' must match ^[A-Z][A-Z0-9_]{{1,127}}$")
    if not cleaned.endswith(ALLOWED_KEY_ENV_SUFFIXES):
        raise ValueError(f"api_key_env '{cleaned}' must end with one of {ALLOWED_KEY_ENV_SUFFIXES}")
    if cleaned in FORBIDDEN_KEY_ENV_NAMES or any(cleaned.startswith(p) for p in FORBIDDEN_ENV_PREFIXES):
        raise ValueError(f"api_key_env '{cleaned}' belongs to a forbidden non-LLM secret namespace")
    return cleaned


def validate_base_url_env(value: Optional[str]) -> Optional[str]:
    """Validate optional environment variable name overriding a provider base_url."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not ALLOWED_BASE_URL_ENV_RE.fullmatch(cleaned):
        raise ValueError(f"base_url_env '{cleaned}' must match ^[A-Z][A-Z0-9_]{{2,63}}_(BASE_URL|HOST|URL)$")
    if cleaned in FORBIDDEN_KEY_ENV_NAMES or any(cleaned.startswith(p) for p in FORBIDDEN_ENV_PREFIXES):
        raise ValueError(f"base_url_env '{cleaned}' belongs to a forbidden non-LLM namespace")
    return cleaned


def validate_provider_url_syntax(
    url: str,
    *,
    allow_local_endpoint: bool = False,
    caller_is_llm: bool = False,
) -> str:
    """Offline SSRF URL syntax guard supporting dual-mode Admin local endpoints and strict LLM lockdown."""
    effective_local = bool(allow_local_endpoint) and not caller_is_llm
    cleaned = url.strip() if isinstance(url, str) else ""
    if not cleaned:
        raise ValueError("URL must not be empty")
    if _ENV_TEMPLATE_RE.search(cleaned):
        raise ValueError("Environment variable template interpolation '${...}' is forbidden in URLs")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in SAFE_SCHEMES:
        raise ValueError(f"Unsupported URI scheme '{parsed.scheme}'; only http/https allowed")
    if parsed.username or parsed.password:
        raise ValueError("URL userinfo credentials are forbidden")
    if parsed.query or parsed.fragment:
        raise ValueError("URL query parameters and fragments are forbidden in provider endpoints")

    raw_host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not raw_host:
        raise ValueError("Missing hostname in URL")
    if raw_host in _METADATA_HOSTNAMES:
        raise ValueError(f"Cloud metadata hostname '{raw_host}' is unconditionally blocked")

    try:
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL: {exc}") from exc
    if port <= 0 or port > 65535:
        raise ValueError(f"Invalid TCP port {port}")

    reserved_ports = _monika_reserved_ports()
    canon_host = canonicalize_ip_or_host(raw_host)

    # Parse literal IPs BEFORE hostname rules so decimal/hex/octal/IPv6-mapped metadata IPs are always caught.
    ip_obj: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address] = None
    try:
        ip_obj = ipaddress.ip_address(canon_host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        inner_ip = ip_obj.ipv4_mapped if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped else ip_obj
        if inner_ip.is_link_local or inner_ip.is_unspecified or inner_ip.is_multicast:
            raise ValueError(f"Unconditionally blocked IP address: {inner_ip}")
        if str(inner_ip) == "fd00:ec2::254":
            raise ValueError("AWS IPv6 metadata address is unconditionally blocked")
        if is_ip_private_or_reserved(str(inner_ip)):
            if not any(inner_ip in net for net in _LOCAL_LAN_IP_NETWORKS):
                raise ValueError(f"Reserved IP address blocked: {inner_ip}")
            if not effective_local:
                raise ValueError(f"Local/private IP '{inner_ip}' requires Admin allow_local_endpoint=True")
            if inner_ip.is_loopback and port in reserved_ports:
                raise ValueError(f"Monika reserved internal port {port} cannot be registered as an LLM endpoint")
            return cleaned
        if scheme != "https":
            raise ValueError("Public literal IP endpoints require https://")
        return cleaned

    if raw_host in _LOCAL_HOSTNAMES or raw_host.endswith(".localhost"):
        if not effective_local:
            raise ValueError(f"Local hostname '{raw_host}' requires Admin allow_local_endpoint=True")
        if port in reserved_ports:
            raise ValueError(f"Monika reserved internal port {port} cannot be registered as an LLM endpoint")
        return cleaned

    if "." not in raw_host:
        if not effective_local:
            raise ValueError(f"Single-label internal host '{raw_host}' requires Admin allow_local_endpoint=True")
        if not _DOCKER_SERVICE_HOST_RE.fullmatch(raw_host):
            raise ValueError(f"Invalid single-label hostname '{raw_host}'")
        if port in reserved_ports:
            raise ValueError(f"Monika reserved internal port {port} cannot be registered as an LLM endpoint")
        return cleaned

    if scheme != "https":
        if effective_local and raw_host.endswith((".local", ".lan", ".internal")):
            return cleaned
        raise ValueError(f"Public endpoint '{raw_host}' requires https://")
    return cleaned


def _reject_templates_recursive(obj: object, *, path: str) -> None:
    if isinstance(obj, str):
        if _ENV_TEMPLATE_RE.search(obj):
            raise ValueError(f"Environment template '${{...}}' forbidden in {path}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if _ENV_TEMPLATE_RE.search(str(k)):
                raise ValueError(f"Environment template '${{...}}' forbidden in key '{k}' of {path}")
            _reject_templates_recursive(v, path=path)
    elif isinstance(obj, list):
        for item in obj:
            _reject_templates_recursive(item, path=path)


def validate_safe_headers_and_body(headers: dict[str, str], body: dict[str, object]) -> None:
    """Block header/auth smuggling and `${VAR}` secret template injection."""
    for raw_key, raw_val in headers.items():
        clean_key = str(raw_key).strip().lower()
        if clean_key in FORBIDDEN_MODEL_HEADER_NAMES or clean_key.startswith("x-forwarded-"):
            raise ValueError(f"Forbidden HTTP header '{raw_key}' rejected")
        if _ENV_TEMPLATE_RE.search(str(raw_key)) or _ENV_TEMPLATE_RE.search(str(raw_val)):
            raise ValueError(f"Environment template '${{...}}' forbidden in header '{raw_key}'")
    _reject_templates_recursive(body, path="extra_body")


def normalize_rate_per_1m(value: Union[float, int, str, Decimal]) -> float:
    """Validate and round a per-1M USD rate cleanly using Decimal (rejecting NaN/Inf/negative)."""
    if isinstance(value, bool):
        raise ValueError("Pricing rate must be numeric, not bool")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid pricing value: {value!r}") from exc
    if not dec.is_finite() or dec < Decimal("0") or dec > Decimal("1000000000"):
        raise ValueError(f"Pricing rate must be finite and in [0, 1e9], got {value!r}")
    return float(round(dec, 6))


class StreamingConfigSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    idle_timeout_seconds: Optional[float] = Field(default=None, ge=1.0, le=3600.0)
    first_chunk_timeout_seconds: Optional[float] = Field(default=None, ge=1.0, le=3600.0)
    safety_timeout_seconds: Optional[float] = Field(default=None, ge=1.0, le=7200.0)


class ProviderTransportRateLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hot_path_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=600.0)
    interactive_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=600.0)
    normal_max_wait_seconds: Optional[float] = Field(default=None, ge=0.0, le=600.0)
    max_concurrent_per_key: Optional[int] = Field(default=None, ge=1, le=256)
    tpm_safety_factor: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    window_seconds: Optional[float] = Field(default=None, ge=1.0, le=3600.0)
    rpd_alert_threshold_pct: Optional[float] = Field(default=None, ge=1.0, le=100.0)


class DiscoveryConfigSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    auto_sync: bool = False
    sync_interval_hours: float = Field(default=6.0, ge=0.25, le=168.0)
    models_endpoint: Optional[str] = None
    auto_import_filter: Optional[str] = None


class AntigravityProfileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auth_method: Literal["oauth-personal", "oauth-business", "gemini-api-key", "agent-platform"] = "oauth-personal"
    storage_mode: Literal["isolated_file"] = "isolated_file"
    api_key_env: Optional[str] = None
    gcp_project: Optional[str] = None
    gcp_location: Optional[str] = None
    enabled: bool = True

    @field_validator("api_key_env")
    @classmethod
    def _validate_ag_key_env(cls, v: Optional[str]) -> Optional[str]:
        return validate_llm_api_key_env(v)


class ProviderSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str = Field(min_length=1, max_length=120)
    kind: ProviderKind = "direct"
    protocol: ProtocolDriver = "openai_chat"
    api_style: str = "openai_compatible"
    enabled: bool = True
    base_url: Optional[str] = None
    base_url_env: Optional[str] = None
    allow_local_endpoint: bool = False
    auth_mode: AuthMode = "api_key"
    api_key_env: Optional[str] = None
    fallback_api_key_envs: list[str] = Field(default_factory=list)
    api_key_rotation: bool = False
    prefixes: list[str] = Field(default_factory=list)
    probe_model: Optional[str] = None
    model_aliases: dict[str, str] = Field(default_factory=dict)
    default_headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=180.0, ge=1.0, le=3600.0)
    max_retries: int = Field(default=0, ge=0, le=10)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=256)
    default_context_window: int = Field(default=32768, ge=1024, le=10_000_000)
    default_max_output_tokens: int = Field(default=4096, ge=64, le=2_000_000)
    streaming: StreamingConfigSpec = Field(default_factory=StreamingConfigSpec)
    rate_limits: Optional[ProviderTransportRateLimits] = None
    features: dict[str, bool] = Field(default_factory=dict)
    discovery: DiscoveryConfigSpec = Field(default_factory=DiscoveryConfigSpec)
    plan: Optional[Literal["free", "go", "zen"]] = None
    transport: Optional[Literal["auto", "acp", "http"]] = None
    cli_path: Optional[str] = None
    zdr_only: Optional[bool] = None
    profiles: dict[str, AntigravityProfileSpec] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        clean = v.strip().lower()
        if not VALID_PROVIDER_ID_RE.fullmatch(clean):
            raise ValueError(f"Invalid provider_id '{v}'")
        return clean

    @field_validator("api_key_env")
    @classmethod
    def _validate_key_env(cls, v: Optional[str]) -> Optional[str]:
        return validate_llm_api_key_env(v)

    @field_validator("fallback_api_key_envs")
    @classmethod
    def _validate_fallback_envs(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for val in values:
            cleaned = validate_llm_api_key_env(val)
            if cleaned is not None:
                out.append(cleaned)
        return out

    @field_validator("prefixes")
    @classmethod
    def _validate_prefixes(cls, values: list[str]) -> list[str]:
        return [p.strip().lower() for p in values if p.strip()]

    @field_validator("base_url_env")
    @classmethod
    def _validate_base_env(cls, v: Optional[str]) -> Optional[str]:
        return validate_base_url_env(v)

    @model_validator(mode="after")
    def _validate_urls_headers_and_aliases(self) -> ProviderSpec:
        validate_safe_headers_and_body(self.default_headers, {})
        if self.base_url:
            self.base_url = validate_provider_url_syntax(self.base_url, allow_local_endpoint=self.allow_local_endpoint)
        if self.discovery.models_endpoint:
            self.discovery.models_endpoint = validate_provider_url_syntax(
                self.discovery.models_endpoint, allow_local_endpoint=self.allow_local_endpoint
            )
        # Reject self-alias and circular alias chains within provider
        for src, dst in self.model_aliases.items():
            if src == dst:
                raise ValueError(f"Self-alias forbidden on provider '{self.id}': '{src}'")
            visited = {src}
            cur = dst
            while cur in self.model_aliases:
                if cur in visited:
                    raise ValueError(f"Circular alias cycle on provider '{self.id}': '{src}' -> '{cur}'")
                visited.add(cur)
                cur = self.model_aliases[cur]
        return self


class CapabilitiesSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_class: ModelClassType = "generation"
    context_window: int = Field(default=32768, ge=1024, le=10_000_000)
    max_output_tokens: int = Field(default=4096, ge=64, le=2_000_000)
    supports_tool_calling: bool = True
    supported_tool_choices: tuple[str, ...] = ("auto",)
    supports_structured_output: bool = True
    supports_json_mode: bool = True
    supports_streaming: bool = True
    supports_vision: bool = False
    supports_audio: bool = False
    supports_caching: bool = False
    prompt_cache_strategy: str = "none"
    min_cache_tokens: Optional[int] = Field(default=None, ge=0)
    supports_temperature: bool = True
    supports_top_p: bool = True
    supports_native_decisions: bool = False
    normalize_content: bool = False
    prompt_tier: Literal["compact", "standard", "full_frontier"] = "compact"
    embedding_dimensions: Optional[int] = Field(default=None, ge=64, le=8192)
    zdr: bool = False
    effort_suffix_mode: Optional[EffortSuffixMode] = None
    wire_dialect: Optional[OpenCodeDialect] = None


class ReasoningSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supported: bool = False
    style: Literal["none", "effort", "budget", "toggle"] = "none"
    supported_efforts: tuple[str, ...] = ()
    default_effort: str = "none"
    reasoning_field: str = ""
    requires_roundtrip: bool = False
    requires_split: bool = False


class PricingTierSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    threshold_tokens: int = Field(gt=0)
    input_rate: float = 0.0
    cached_input_rate: float = 0.0
    output_rate: float = 0.0

    @field_validator("input_rate", "cached_input_rate", "output_rate", mode="before")
    @classmethod
    def _norm_rate(cls, v: Union[float, int, str, Decimal]) -> float:
        return normalize_rate_per_1m(v)


class PricingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_free: bool = False
    free_tier_eligible: bool = False
    billing_mode: BillingModeType = "per_token"
    input_per_1m: float = 0.0
    output_per_1m: float = 0.0
    cached_read_per_1m: float = 0.0
    cache_write_per_1m: Optional[float] = None
    tier: Optional[PricingTierSpec] = None
    note: str = ""

    @field_validator("input_per_1m", "output_per_1m", "cached_read_per_1m", mode="before")
    @classmethod
    def _norm_required_rate(cls, v: Union[float, int, str, Decimal]) -> float:
        return normalize_rate_per_1m(v)

    @field_validator("cache_write_per_1m", mode="before")
    @classmethod
    def _norm_optional_rate(cls, v: Optional[Union[float, int, str, Decimal]]) -> Optional[float]:
        if v is None:
            return None
        return normalize_rate_per_1m(v)


class RateLimitSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rpm: Optional[int] = Field(default=None, ge=1)
    tpm: Optional[int] = Field(default=None, ge=1)
    rpd: Optional[int] = Field(default=None, ge=1)
    tpd: Optional[int] = Field(default=None, ge=1)
    max_concurrent_per_key: Optional[int] = Field(default=None, ge=1)
    min_dispatch_interval_seconds: Optional[float] = Field(default=None, ge=0.0)


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    provider: str
    wire_model: str
    provider_wire_models: dict[str, str] = Field(default_factory=dict)
    display_name: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)
    base_url: Optional[str] = None
    api_key_env: Optional[str] = None
    protocol: Optional[ProtocolDriver] = None
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, object] = Field(default_factory=dict)
    cost_tier: CostTierType = "balanced"
    capabilities: CapabilitiesSpec = Field(default_factory=CapabilitiesSpec)
    reasoning: ReasoningSpec = Field(default_factory=ReasoningSpec)
    pricing: PricingSpec = Field(default_factory=PricingSpec)
    rate_limits: RateLimitSpec = Field(default_factory=RateLimitSpec)
    status: ModelStatusType = "active"
    source: ModelSourceType = "seed"
    tier1_corroborated: bool = False
    tags: list[str] = Field(default_factory=list)
    replacement_model_id: Optional[str] = None
    grounding_urls: list[str] = Field(default_factory=list)
    last_verified_at: Optional[str] = None

    @field_validator("id")
    @classmethod
    def _validate_model_id(cls, v: str) -> str:
        clean = v.strip()
        if clean.lower() in RESERVED_MODEL_IDS:
            raise ValueError(f"Reserved model_id '{clean}' is forbidden")
        if ".." in clean or "//" in clean or clean.endswith("/") or not VALID_MODEL_ID_RE.fullmatch(clean):
            raise ValueError(f"Invalid model_id '{clean}'")
        return clean

    @field_validator("api_key_env")
    @classmethod
    def _validate_model_key_env(cls, v: Optional[str]) -> Optional[str]:
        return validate_llm_api_key_env(v)

    @model_validator(mode="after")
    def _validate_model_invariants(self) -> ModelSpec:
        validate_safe_headers_and_body(self.extra_headers, self.extra_body)
        if self.id in self.aliases:
            raise ValueError(f"Model '{self.id}' must not list itself in aliases")
        if self.source == "ai_grounded" and not self.tier1_corroborated:
            self.pricing.is_free = False
            self.pricing.free_tier_eligible = False
            if self.pricing.billing_mode in ("free", "local", "subscription"):
                self.pricing.billing_mode = "per_token"
            if self.cost_tier == "free":
                self.cost_tier = "balanced"
        return self


class ModelCatalogDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    providers: dict[str, ProviderSpec] = Field(default_factory=dict)
    models: dict[str, ModelSpec] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_catalog_graph(self) -> ModelCatalogDocument:
        key_env_hosts: dict[str, str] = {}
        for p_key, p_spec in self.providers.items():
            if p_key != p_spec.id:
                raise ValueError(f"Provider map key '{p_key}' must match spec.id '{p_spec.id}'")
            host = (urlsplit(p_spec.base_url).hostname or "").lower() if p_spec.base_url else f"local:{p_spec.id}"
            for env_name in [p_spec.api_key_env, *p_spec.fallback_api_key_envs]:
                if not env_name:
                    continue
                prior_host = key_env_hosts.get(env_name)
                if prior_host is not None and prior_host != host:
                    raise ValueError(
                        f"Credential binding violation: api_key_env '{env_name}' bound to both '{prior_host}' and '{host}'"
                    )
                key_env_hosts[env_name] = host

        for m_key, m_spec in self.models.items():
            if m_key != m_spec.id:
                raise ValueError(f"Model map key '{m_key}' must match spec.id '{m_spec.id}'")
            base_prov = m_spec.provider.split("@", 1)[0].strip().lower()
            prov_spec = self.providers.get(base_prov)
            if prov_spec is None:
                raise ValueError(f"Model '{m_key}' references unknown provider '{m_spec.provider}'")
            if m_spec.base_url:
                m_spec.base_url = validate_provider_url_syntax(
                    m_spec.base_url, allow_local_endpoint=prov_spec.allow_local_endpoint
                )
                m_host = (urlsplit(m_spec.base_url).hostname or "").lower()
                if (
                    m_spec.api_key_env
                    and m_spec.api_key_env in key_env_hosts
                    and key_env_hosts[m_spec.api_key_env] != m_host
                ):
                    raise ValueError(
                        f"Model '{m_key}' attempts to send '{m_spec.api_key_env}' to unowned host '{m_host}'"
                    )
        return self


class DiscoveredModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    provider: str
    wire_model: str
    display_name: Optional[str] = None
    capabilities: CapabilitiesSpec = Field(default_factory=CapabilitiesSpec)
    reasoning: ReasoningSpec = Field(default_factory=ReasoningSpec)
    pricing: PricingSpec = Field(default_factory=PricingSpec)
    rate_limits: RateLimitSpec = Field(default_factory=RateLimitSpec)
    zdr: bool = False
    deprecated: bool = False
    source_kind: str = "http_probe"


class ProviderDiscoveryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "offline", "error", "skipped"] = "ok"
    error: Optional[str] = None
    fetched_at: Optional[str] = None
    models: list[DiscoveredModelEntry] = Field(default_factory=list)


class DiscoveredCatalogDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    providers: dict[str, ProviderDiscoveryRecord] = Field(default_factory=dict)


def validate_provider_for_caller(spec: ProviderSpec, *, caller_is_llm: bool) -> ProviderSpec:
    """Enforce caller privilege boundary (AI tools cannot enable or register local/LAN endpoints)."""
    if caller_is_llm and spec.allow_local_endpoint:
        raise ValueError("AI chat tools are forbidden from setting allow_local_endpoint=True")
    if spec.base_url:
        validate_provider_url_syntax(
            spec.base_url, allow_local_endpoint=spec.allow_local_endpoint, caller_is_llm=caller_is_llm
        )
    if spec.discovery.models_endpoint:
        validate_provider_url_syntax(
            spec.discovery.models_endpoint, allow_local_endpoint=spec.allow_local_endpoint, caller_is_llm=caller_is_llm
        )
    return spec


def validate_model_for_caller(
    spec: ModelSpec,
    provider_spec: ProviderSpec,
    *,
    caller_is_llm: bool,
) -> ModelSpec:
    """Enforce caller privilege boundary on model overrides before persisting."""
    if spec.base_url:
        validate_provider_url_syntax(
            spec.base_url,
            allow_local_endpoint=provider_spec.allow_local_endpoint,
            caller_is_llm=caller_is_llm,
        )
    return spec


__all__ = [
    "AuthMode",
    "BillingModeType",
    "CapabilitiesSpec",
    "CostTierType",
    "DiscoveredCatalogDocument",
    "DiscoveredModelEntry",
    "DiscoveryConfigSpec",
    "EffortSuffixMode",
    "ModelCatalogDocument",
    "ModelClassType",
    "ModelSourceType",
    "ModelSpec",
    "ModelStatusType",
    "OpenCodeDialect",
    "PricingSpec",
    "PricingTierSpec",
    "ProtocolDriver",
    "ProviderDiscoveryRecord",
    "ProviderKind",
    "ProviderSpec",
    "ProviderTransportRateLimits",
    "RateLimitSpec",
    "ReasoningSpec",
    "RESERVED_MODEL_IDS",
    "StreamingConfigSpec",
    "AntigravityProfileSpec",
    "normalize_rate_per_1m",
    "validate_base_url_env",
    "validate_llm_api_key_env",
    "validate_model_for_caller",
    "validate_provider_for_caller",
    "validate_provider_url_syntax",
    "validate_safe_headers_and_body",
]
