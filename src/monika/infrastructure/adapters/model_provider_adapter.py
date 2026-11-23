# ==============================================================================
# File: infrastructure/adapters/model_provider_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #5 (ModelProviderGatewayPort)."""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping, Optional

from monika.domain.ports.llm import LlmPort
from monika.domain.ports.model_provider_port import (
    ModelCapabilitySpec,
    ModelProviderGatewayPort,
    StructuredGenerationResult,
)
from monika.infrastructure.providers import llm_factory as _llm_factory
from monika.infrastructure.providers.capabilities import get_model_capabilities
from monika.infrastructure.providers.runtime_model_registry import get_candidate_models
from monika.infrastructure.providers.structured_fallback import invoke_validated_json_with_repair


class InfrastructureModelProviderAdapter(ModelProviderGatewayPort):
    """Concrete typed ModelProviderGatewayPort bridging LLM factory, capabilities, and structured repair."""

    def resolve_client_for_role(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        cfg = dict(settings) if settings is not None else {}
        client = _llm_factory.get_client_for_task(task_role, cfg)
        if client is None:
            raise RuntimeError(f"No LLM client configured for task role '{task_role}'")
        return client

    def resolve_client_with_fallback(
        self,
        task_role: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        cfg = dict(settings) if settings is not None else {}
        client = _llm_factory.resolve_task_client_or_fallback(task_role, cfg)
        if client is None:
            raise RuntimeError(f"No LLM client or fallback configured for task role '{task_role}'")
        return client

    def create_client(
        self,
        provider: str,
        model: str,
        settings: Optional[Mapping[str, object]] = None,
    ) -> LlmPort:
        model_spec = model if ("/" in model or not provider) else f"{provider}/{model}"
        return _llm_factory.create_client(model_spec, dict(settings or {}))

    def get_model_capabilities(self, model: str, *, provider: str = "") -> ModelCapabilitySpec:
        caps = get_model_capabilities(model)
        return ModelCapabilitySpec(
            provider=provider,
            model=model,
            context_window=int(caps.context_window),
            max_output_tokens=int(caps.max_output_tokens),
            supports_tools=bool(caps.supports_tool_choice),
            supports_thinking=bool(caps.supports_native_thinking),
            supports_vision=False,
        )

    def list_candidate_models(
        self,
        settings: Optional[Mapping[str, object]] = None,
        *,
        tier: Optional[str] = None,
    ) -> list[str]:
        cfg = dict(settings) if settings is not None else None
        return list(get_candidate_models(settings=cfg, tier=tier))

    async def generate_structured_with_repair(
        self,
        task_role: str,
        prompt: str,
        *,
        system_prompt: str = "",
        required_fields: Optional[list[str]] = None,
        settings: Optional[Mapping[str, object]] = None,
    ) -> StructuredGenerationResult:
        try:
            client = self.resolve_client_with_fallback(task_role, settings=settings)
            result = await invoke_validated_json_with_repair(
                client,
                prompt,
                system_prompt=system_prompt,
                required_fields=required_fields,
                task_role=task_role,
            )
            parsed = {str(k): v for k, v in result.items()} if isinstance(result, dict) else None
            return StructuredGenerationResult(
                succeeded=parsed is not None,
                parsed=parsed,
                raw_text="",
                repaired=False,
            )
        except Exception as exc:
            return StructuredGenerationResult(succeeded=False, error=str(exc))

    def resolve_voice_client_and_keys(self, settings: Mapping[str, object]) -> dict[str, object]:
        settings_dict = dict(settings)
        client: Any = None
        try:
            llm_cfg = settings_dict.get("llm")
            task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
            if isinstance(task_roles, dict) and "voice_transcription" in task_roles:
                client = _llm_factory.get_client_for_task("voice_transcription", settings_dict)
            else:
                client = _llm_factory.get_client_for_task("chat_telegram", settings_dict)
        except Exception:
            client = None

        api_keys = settings_dict.get("api_keys")
        api_keys_map = api_keys if isinstance(api_keys, dict) else {}
        openrouter_key = api_keys_map.get("openrouter") or os.getenv("OPENROUTER_API_KEY")
        if not openrouter_key:
            try:
                from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import get_free_keys, get_paid_key

                openrouter_key = get_paid_key() or (get_free_keys()[0] if get_free_keys() else None)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        groq_key = api_keys_map.get("groq") or os.getenv("GROQ_API_KEY")
        if not groq_key:
            try:
                from monika.infrastructure.llm.rate_limiting.groq_rate_limiter import get_api_keys

                g_keys = get_api_keys()
                if g_keys:
                    groq_key = g_keys[0]
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return {"client": client, "openrouter_key": openrouter_key, "groq_key": groq_key}


__all__ = ["InfrastructureModelProviderAdapter"]
