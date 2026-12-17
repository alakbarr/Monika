"""Centralized LLMFactory, task client resolution, and arena routing."""

import json
import logging
import os
import sys
from typing import Any, Optional

from monika.core.models.resolver import resolve_route
from monika.core.models.store import ModelCatalogStore
from monika.core.paths import get_data_dir
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.circuit_breaker import (
    HOT_PATH_ROLES,
    _UNSUPPORTED_SCHEMA_ROUTES,
    EndpointBlackhole,
    ProviderCircuitBreaker,
)
from monika.infrastructure.providers.factory.provider_resolver import (
    ROLE_ALIASES,
    is_model_compatible_with_provider,
    is_model_paid,
    resolve_provider,
    resolve_thinking_level,
    split_provider_prefix,
)
from monika.infrastructure.providers.fallback_wrapper import FallbackClientWrapper, _safe_clone

logger = logging.getLogger("TradingAgent.LLMFactory")
_FACADE_MODULE = "monika.infrastructure.providers.llm_factory"


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


class LLMFactory:
    """
    Factory terpusat. Resolves:
    - provider detection dari model_catalog
    - thinking config per provider
    - rate limit checks
    - fallback chain orchestration
    """

    def __init__(self, settings: dict):
        self._settings = settings
        self.settings = settings
        self._llm_config = settings.get("llm", {})
        self._providers = self._llm_config.get("providers", {})
        self._catalog = self._llm_config.get("model_catalog") or settings.get("model_catalog") or {}
        raw_roles = self._llm_config.get("task_roles", {})
        if isinstance(raw_roles, dict):
            from monika.core.config.role_profiles import normalize_task_roles_dict

            normalized_roles = dict(raw_roles)
            normalize_task_roles_dict(normalized_roles, pop_legacy=False)
            self._task_roles = normalized_roles
        else:
            self._task_roles = {}
        try:
            from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

            GeminiRateLimiter.configure_from_settings(settings)
        except Exception as exc:
            logger.debug("GeminiRateLimiter settings reload skipped: %s", exc)

    def _log(self) -> logging.Logger:
        return _facade_attr("logger", logger)

    def get_client_for_task(self, task_role: str) -> "BaseLLMClient":
        """Buat client untuk task role tertentu."""
        role_config = self._task_roles.get(task_role)
        if not role_config:
            alias_role = ROLE_ALIASES.get(task_role)
            if alias_role and alias_role in self._task_roles:
                self._log().warning(
                    f"[LLMFactory] Deprecated task_role alias '{task_role}' resolved to canonical '{alias_role}'. "
                    "Update caller to use the canonical role name."
                )
                role_config = self._task_roles.get(alias_role)
                task_role = alias_role
        default_mod = (
            self._llm_config.get("default_model")
            or self._task_roles.get("chat_fast", {}).get("primary")
            or "gpt-6.1-sol-medium"
        )
        if not role_config:
            default_prov = (
                self._llm_config.get("default_provider")
                or self._task_roles.get("chat_fast", {}).get("provider")
                or "openrouter"
            )
            if not self._llm_config.get("default_model") and not self._task_roles.get("chat_fast", {}).get("primary"):
                if self._catalog:
                    default_mod = next(iter(self._catalog.keys()))
                else:
                    snap = ModelCatalogStore.get_instance().get_snapshot()
                    if snap.document.models:
                        prov_match = next(
                            (
                                mid
                                for mid, sp in snap.document.models.items()
                                if sp.status == "active"
                                and sp.provider == default_prov
                                and sp.capabilities.model_class == "generation"
                                and sp.capabilities.prompt_tier != "compact"
                            ),
                            None,
                        )
                        std_match = next(
                            (
                                mid
                                for mid, sp in snap.document.models.items()
                                if sp.status == "active"
                                and sp.capabilities.model_class == "generation"
                                and sp.capabilities.prompt_tier != "compact"
                            ),
                            None,
                        )
                        default_mod = prov_match or std_match or next(iter(snap.document.models.keys()))
            self._log().warning(
                f"Unknown task role: {task_role}, falling back to configured default '{default_mod}' ({default_prov})"
            )
            role_config = {
                "primary": default_mod,
                "provider": default_prov,
                "max_tokens": 16384,
                "max_tool_turns": 15,
                "temperature": 0.0,
                "thinking": {
                    "openrouter": "medium",
                    "gemini": "medium",
                    "anthropic": "medium",
                    "openai": "medium",
                    "deepseek": "medium",
                    "groq": "medium",
                },
            }

        primary_model = role_config.get("primary") or default_mod
        primary_prov = self._resolve_provider(primary_model, role_config=role_config, slot_name="primary")
        _, primary_clean = self._split_provider_prefix(primary_model)
        seen_routes: set[tuple[str, str]] = {(primary_prov, primary_clean)}
        fallback_chain: list[str] = []

        list_fb = role_config.get("fallback") or role_config.get("fallbacks")
        if isinstance(list_fb, list):
            for idx, m in enumerate(list_fb):
                m_str = str(m).strip()
                if m_str:
                    fb_prov = self._resolve_provider(m_str, role_config=role_config, slot_name=f"fallback_{idx + 1}")
                    _, fb_clean = self._split_provider_prefix(m_str)
                    if (fb_prov, fb_clean) not in seen_routes:
                        seen_routes.add((fb_prov, fb_clean))
                        fallback_chain.append(m_str)
        elif isinstance(list_fb, str) and list_fb.strip():
            m_str = list_fb.strip()
            fb_prov = self._resolve_provider(m_str, role_config=role_config, slot_name="fallback_1")
            _, fb_clean = self._split_provider_prefix(m_str)
            if (fb_prov, fb_clean) not in seen_routes:
                seen_routes.add((fb_prov, fb_clean))
                fallback_chain.append(m_str)

        for i in range(1, 11):
            slot_key = f"fallback_{i}"
            fb_val = role_config.get(slot_key)
            if fb_val:
                m_str = str(fb_val).strip()
                if m_str:
                    fb_prov = self._resolve_provider(m_str, role_config=role_config, slot_name=slot_key)
                    _, fb_clean = self._split_provider_prefix(m_str)
                    if (fb_prov, fb_clean) not in seen_routes:
                        seen_routes.add((fb_prov, fb_clean))
                        fallback_chain.append(m_str)

        arena_cfg = self._llm_config.get("arena_routing", {})
        if arena_cfg.get("enabled", False):
            try:
                arena_winner = self._resolve_arena_preferred_model(
                    task_role=task_role,
                    current_primary=primary_model,
                    min_matches=int(arena_cfg.get("min_matches", 10)),
                    min_elo_delta=float(arena_cfg.get("min_elo_delta", 50.0)),
                )
                if arena_winner and arena_winner != primary_model:
                    self._log().info(
                        f"[ArenaRouting] Dynamic model promotion for task '{task_role}': "
                        f"Promoting '{arena_winner}' over '{primary_model}' based on Alpha Arena Elo rating."
                    )
                    if primary_model not in fallback_chain:
                        fallback_chain.insert(0, primary_model)
                    primary_model = arena_winner
            except Exception as e_ar:
                self._log().debug(f"[ArenaRouting] Notice: {e_ar}")

        return self._create_client_with_fallback(primary_model, fallback_chain, role_config, task_role=task_role)

    def _resolve_arena_preferred_model(
        self,
        task_role: str,
        current_primary: str,
        min_matches: int = 10,
        min_elo_delta: float = 50.0,
    ) -> Optional[str]:
        """Check cached Elo leaderboard to find if another model outperforms current primary."""
        del task_role
        standings = getattr(self, "_cached_arena_standings", None)
        if standings is None:
            try:
                lb_file = get_data_dir() / "arena_leaderboard.json"
                if lb_file.exists():
                    data = json.loads(lb_file.read_text(encoding="utf-8"))
                    standings = data.get("standings", [])
                    self._cached_arena_standings = standings
            except Exception:
                self._cached_arena_standings = []
                standings = []

        if not standings:
            return None

        current_elo = 1200.0
        for s in standings:
            if s.get("name") == current_primary:
                current_elo = float(s.get("elo", 1200.0))
                break

        snap = ModelCatalogStore.get_instance().get_snapshot()
        for s in standings:
            candidate = s.get("name")
            cand_elo = float(s.get("elo", 1200.0))
            cand_matches = int(s.get("matches", 0))
            if candidate and candidate != current_primary and cand_matches >= min_matches:
                if (cand_elo - current_elo) >= min_elo_delta and (
                    candidate in self._catalog or candidate in snap.model_index or ":" in candidate
                ):
                    return candidate
        return None

    @staticmethod
    def _split_provider_prefix(model_name: str) -> tuple[Optional[str], str]:
        return split_provider_prefix(model_name)

    def _is_model_compatible_with_provider(
        self, model_name: str, provider_name: str, model_info: Optional[dict] = None
    ) -> bool:
        return is_model_compatible_with_provider(model_name, provider_name, self._catalog, model_info=model_info)

    def _resolve_provider(
        self, model_name: str, role_config: Optional[dict] = None, slot_name: Optional[str] = None
    ) -> str:
        providers_dict = getattr(self, "_providers", {}) or (getattr(self, "settings", {}) or {}).get("llm", {}).get(
            "providers", {}
        )
        return resolve_provider(model_name, self._catalog, providers_dict, role_config=role_config, slot_name=slot_name)

    def is_model_paid(
        self,
        model_name: str,
        role_config: Optional[dict] = None,
        slot_name: Optional[str] = "primary",
        provider: Optional[str] = None,
    ) -> bool:
        providers_dict = getattr(self, "_providers", {}) or {}
        return is_model_paid(
            model_name,
            self._catalog,
            providers_dict,
            role_config=role_config,
            slot_name=slot_name,
            provider=provider,
        )

    def _resolve_thinking_level(
        self, model_name: str, role_config: dict, provider_name: str, slot_name: Optional[str] = None
    ) -> str:
        return resolve_thinking_level(model_name, role_config, provider_name, self._catalog, slot_name=slot_name)

    def _create_client_instance(
        self, model_name: str, role_config: dict, slot_name: Optional[str] = None, task_role: Optional[str] = None
    ) -> Optional[BaseLLMClient]:
        from monika.core.config.antigravity_spec import (
            base_provider_name,
            is_antigravity_provider,
            parse_antigravity_provider_spec,
            resolve_configured_antigravity_profiles,
        )

        snap = ModelCatalogStore.get_instance().get_snapshot()
        provider_name = self._resolve_provider(model_name, role_config=role_config, slot_name=slot_name)
        base_prov = base_provider_name(provider_name)
        canon_lookup = "ninerouter" if base_prov in ("9router", "nine_router", "9r") else base_prov
        pspec = snap.provider_index.get(canon_lookup)
        route = resolve_route(model_name, snap, provider_hint=provider_name)

        explicit_pcfg = self._providers.get(base_prov)
        if explicit_pcfg is None and provider_name in ("9router", "ninerouter", "nine_router"):
            for alt in ("ninerouter", "9router", "nine_router"):
                if alt in self._providers:
                    explicit_pcfg = self._providers[alt]
                    break
        if explicit_pcfg is None and provider_name in ("opencode_go", "opencode-go"):
            explicit_pcfg = self._providers.get("opencode")

        provider_config: dict[str, Any] = {}
        if pspec is not None:
            provider_config = {
                "enabled": pspec.enabled,
                "timeout_seconds": pspec.timeout_seconds,
                "max_retries": pspec.max_retries,
                "streaming": pspec.streaming.model_dump(mode="python"),
                "allow_local_endpoint": pspec.allow_local_endpoint,
            }
            if route.base_url:
                provider_config["base_url"] = route.base_url
            if route.extra_headers:
                provider_config["default_headers"] = dict(route.extra_headers)
            if pspec.plan:
                provider_config["plan"] = pspec.plan
            if pspec.transport:
                provider_config["transport"] = pspec.transport
            if pspec.cli_path:
                provider_config["cli_path"] = pspec.cli_path
            provider_config["zdr_only"] = pspec.zdr_only
        if isinstance(explicit_pcfg, dict) and explicit_pcfg:
            provider_config.update(explicit_pcfg)

        if provider_config and not provider_config.get("enabled", True):
            should_enforce_disabled = (not snap.bootstrapped_from_seed) or (
                isinstance(explicit_pcfg, dict) and explicit_pcfg.get("enabled") is False
            )
            if should_enforce_disabled and not role_config.get("_benchmark_mode") and not (":" in model_name):
                self._log().warning(f"Provider {provider_name} is disabled.")
                return None

        if is_antigravity_provider(provider_name):
            _, ag_pid = parse_antigravity_provider_spec(provider_name)
            ag_profiles = resolve_configured_antigravity_profiles(
                {"providers": self._providers} if self._providers else None
            )
            prof_cfg = ag_profiles.get(ag_pid or "default")
            if prof_cfg is None or not prof_cfg.enabled:
                self._log().warning(f"Antigravity profile '{ag_pid}' is disabled or undefined.")
                return None

        thinking_level = self._resolve_thinking_level(model_name, role_config, provider_name, slot_name=slot_name)

        _SELF_ALIASING_DRIVERS = frozenset(
            {
                "openrouter",
                "anthropic",
                "gemini",
                "groq",
                "openai",
                "opencode",
                "opencode_go",
                "opencode-go",
                "9router",
                "ninerouter",
                "nine_router",
                "deepseek",
                "zai",
                "typesafe",
                "antigravity",
                "agy",
            }
        )
        _, lookup_model_name = self._split_provider_prefix(model_name)
        cat_entry = self._catalog.get(model_name) or self._catalog.get(lookup_model_name) or {}
        if base_prov in _SELF_ALIASING_DRIVERS:
            clean_model_name = lookup_model_name
        else:
            clean_model_name = route.wire_model if route.model_spec is not None else lookup_model_name
        if isinstance(cat_entry, dict) and cat_entry:
            mapped_model = cat_entry.get("model_name") or cat_entry.get("model") or cat_entry.get("remote_model")
            if mapped_model:
                mapped_str = str(mapped_model)
                if "/" in mapped_str and (
                    is_antigravity_provider(provider_name)
                    or provider_name
                    in (
                        "gemini",
                        "vertex",
                        "anthropic",
                        "claude_agent",
                        "claude-agent",
                        "ca",
                        "openai",
                        "codex",
                        "deepseek",
                        "opencode",
                        "opencode_go",
                        "opencode-go",
                        "zai",
                        "glm",
                        "z-ai",
                        "z.ai",
                    )
                ):
                    clean_model_name = mapped_str.split("/", 1)[1]
                else:
                    clean_model_name = mapped_str

        _, clean_model_name = self._split_provider_prefix(clean_model_name)

        slot_gemini_tier = (
            role_config.get(f"{slot_name}_gemini_tier")
            or role_config.get(f"{slot_name}_tier")
            or (role_config.get("gemini_tier") if slot_name in (None, "primary") else None)
        )

        try:
            from monika.infrastructure.credentials.credential_pool import get_credential_pool

            cred_pool = get_credential_pool()
            if provider_name == "openrouter" or is_antigravity_provider(provider_name):
                pooled_key = None
            elif provider_name == "gemini":
                if slot_gemini_tier == "paid" or self.is_model_paid(
                    clean_model_name, role_config=role_config, slot_name=slot_name, provider="gemini"
                ):
                    pooled_key = cred_pool.get_key("gemini", model=clean_model_name, tier="paid")
                else:
                    pooled_key = None
            else:
                cred_prov = "opencode" if provider_name in ("opencode_go", "opencode-go") else provider_name
                pooled_key = cred_pool.get_key(cred_prov, model=clean_model_name)
        except Exception:
            cred_pool = None
            pooled_key = None

        if not pooled_key and route.api_key_env:
            try:
                from monika.core.security.credential_vault import vault

                for env_cand in (route.api_key_env, *route.fallback_api_key_envs):
                    val = vault.get_secret(env_cand) or os.getenv(env_cand)
                    if val:
                        pooled_key = val
                        break
            except Exception as exc:
                logger.debug("CredentialPool key resolution skipped: %s", exc)

        if provider_name == "typesafe":
            m_lower = model_name.lower()
            is_openrouter_route = (
                model_name.startswith("openrouter/")
                or any(k in m_lower for k in ("kev", "liquid", "lfm-", "luna", "mercury"))
                or (model_name.startswith("typesafe/") and "openrouter" in m_lower)
                or provider_config.get("use_openrouter", False)
            )
            if is_openrouter_route:
                from monika.infrastructure.providers.capabilities import normalize_decision_model_alias

                if cred_pool:
                    pooled_key = cred_pool.get_key("openrouter") or pooled_key
                if not pooled_key:
                    pooled_key = os.getenv("OPENROUTER_PAID_API_KEY") or os.getenv("OPENROUTER_API_KEY")
                provider_config = dict(provider_config)
                provider_config["base_url"] = provider_config.get("base_url") or "https://openrouter.ai/api"
                provider_config["use_openrouter"] = True
                clean_model_name = normalize_decision_model_alias(clean_model_name, strip_openrouter_prefix=True)

        from monika.infrastructure.providers.capabilities import resolve_effective_role_params
        from monika.infrastructure.providers.provider_registry import ProviderRegistry

        factory_settings = getattr(self, "_settings", None) or getattr(self, "settings", None)
        params_model_name = route.wire_model if route.model_spec is not None else clean_model_name
        role_params = resolve_effective_role_params(
            task_role=task_role,
            model_name=params_model_name,
            provider_name=provider_name,
            role_config=role_config,
            thinking_level=thinking_level,
            settings=factory_settings,
        )
        role_cfg_effective = dict(role_config)
        role_cfg_effective["max_tokens"] = role_params.effective_max_tokens

        client = ProviderRegistry.create_client(
            provider_name=provider_name,
            model_name=clean_model_name,
            settings=self._settings,
            role_config=role_cfg_effective,
            task_role=task_role or "default",
            thinking_level=role_params.thinking_level,
            api_key=pooled_key,
            provider_config=provider_config,
            gemini_tier=slot_gemini_tier,
            wire_protocol=route.protocol,
            default_headers=route.extra_headers or None,
        )
        if client is None:
            return None

        try:
            client._base_max_tokens = role_params.raw_max_tokens
            if hasattr(client, "max_tokens"):
                client.max_tokens = role_params.effective_max_tokens
            if role_params.thinking_budget <= 0:
                if hasattr(client, "thinking_level"):
                    client.thinking_level = "none"
                if hasattr(client, "set_thinking_budget"):
                    client.set_thinking_budget(0)
                elif hasattr(client, "thinking_budget"):
                    client.thinking_budget = 0
            elif hasattr(client, "set_thinking_budget"):
                client.set_thinking_budget(role_params.thinking_budget)
            elif hasattr(client, "thinking_budget"):
                client.thinking_budget = role_params.thinking_budget
        except Exception as exc:
            self._log().debug("Post-creation thinking budget wiring failed for %s: %s", clean_model_name, exc)

        return client

    def _create_client_with_fallback(
        self, primary: str, fallbacks: list[str], role_config: dict, task_role: str = "default"
    ) -> "BaseLLMClient":
        """Create a wrapper client implementing fallback logic across providers."""
        return FallbackClientWrapper(self, primary, fallbacks, role_config, task_role=task_role)


def get_client_for_task(task_role: str, settings: Optional[dict] = None) -> BaseLLMClient:
    resolved_settings: dict
    if not settings:
        try:
            from monika.core.config.settings import load_settings

            loaded = load_settings()
            resolved_settings = dict(loaded) if isinstance(loaded, dict) else loaded.model_dump()
        except Exception:
            resolved_settings = {}
    else:
        resolved_settings = settings
    factory = LLMFactory(resolved_settings)
    return factory.get_client_for_task(task_role)


def resolve_task_client_or_fallback(
    task_role: str,
    settings: Optional[dict] = None,
    fallback: Any = None,
) -> Any:
    """Resolve dedicated client for `task_role` when `llm.task_roles` is configured, else return `fallback`."""
    task_roles = settings.get("llm", {}).get("task_roles", {}) if isinstance(settings, dict) else {}
    if isinstance(task_roles, dict) and task_roles:
        try:
            fn = _facade_attr("get_client_for_task", get_client_for_task)
            return fn(task_role, settings)
        except Exception as exc:
            _facade_attr("logger", logger).debug(f"[LLMFactory] Task client fallback for '{task_role}': {exc}")
    return fallback


def create_client(model_name: str, settings: dict, role_config: Optional[dict] = None) -> BaseLLMClient:
    factory = LLMFactory(settings)
    if not role_config:
        role_config = {"primary": model_name}
    client = factory._create_client_instance(model_name, role_config)
    if not client:
        raise ValueError(f"Could not create client for {model_name}")
    return client


__all__ = [
    "EndpointBlackhole",
    "FallbackClientWrapper",
    "HOT_PATH_ROLES",
    "LLMFactory",
    "ProviderCircuitBreaker",
    "_UNSUPPORTED_SCHEMA_ROUTES",
    "_safe_clone",
    "create_client",
    "get_client_for_task",
    "logger",
    "resolve_task_client_or_fallback",
]
