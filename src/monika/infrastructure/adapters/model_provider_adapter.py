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
from monika.core.models.candidates import get_candidate_models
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
            supports_vision=bool(getattr(caps, "supports_vision", False)),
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
                client = _llm_factory.get_client_for_task("chat_fast", settings_dict)
        except Exception:
            client = None

        api_keys = settings_dict.get("api_keys")
        api_keys_map = api_keys if isinstance(api_keys, dict) else {}
        openrouter_key = api_keys_map.get("openrouter") or os.getenv("OPENROUTER_API_KEY")
        if not openrouter_key:
            try:
                from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import get_free_keys, get_paid_key

                openrouter_key = get_paid_key() or (get_free_keys()[0] if get_free_keys() else None)
            except Exception as exc:
                logging.getLogger(__name__).debug("OpenRouter key discovery skipped: %s", exc)

        groq_key = api_keys_map.get("groq") or os.getenv("GROQ_API_KEY")
        if not groq_key:
            try:
                from monika.infrastructure.llm.rate_limiting.groq_rate_limiter import get_api_keys

                g_keys = get_api_keys()
                if g_keys:
                    groq_key = g_keys[0]
            except Exception as exc:
                logging.getLogger(__name__).debug("Groq key discovery skipped: %s", exc)

        async def _gemini_audio_leased(
            http_session: Any,
            clean_gemini_model: str,
            prompt: str,
            audio: bytes,
            mime_type: str,
        ) -> str:
            import asyncio
            import base64
            from monika.core.security.credential_vault import vault
            from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
                GeminiQuotaExhaustedError,
                estimate_gemini_payload_tokens,
            )
            from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
            from monika.infrastructure.providers.gemini.auth_cooldown import execute_with_gemini_lease

            explicit_key = api_keys_map.get("gemini")
            cand_keys: list[str] = []
            tier = "free"
            if explicit_key and str(explicit_key).strip():
                cand_keys = [str(explicit_key).strip()]
            else:
                raw_free = vault.get_secret("GEMINI_API_KEYS") or os.getenv("GEMINI_API_KEYS", "")
                cand_keys = [k.strip() for k in raw_free.split(",") if k.strip()]
                if not cand_keys:
                    single = vault.get_secret("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", "")
                    if single and str(single).strip():
                        cand_keys = [str(single).strip()]
            if not cand_keys:
                try:
                    from monika.infrastructure.database.cost_tracker import CostTracker

                    budget_paused = bool(CostTracker.is_budget_paused_cached())
                except Exception:
                    budget_paused = True
                if not budget_paused:
                    paid = vault.get_secret("GEMINI_PAID_API_KEY") or os.getenv("GEMINI_PAID_API_KEY", "")
                    if paid and paid.strip():
                        cand_keys = [paid.strip()]
                        tier = "paid"

            if not cand_keys:
                return ""

            b64_audio = base64.b64encode(audio).decode("utf-8") if isinstance(audio, (bytes, bytearray)) else audio
            payload = {
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inlineData": {"mimeType": mime_type, "data": b64_audio}},
                        ],
                    }
                ]
            }
            est_tokens = estimate_gemini_payload_tokens(payload)
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_gemini_model}:generateContent"

            async def _attempt_audio(k: str, _lease: Any) -> tuple[str, int, int, int, int]:
                headers = {"x-goog-api-key": k, "Content-Type": "application/json"}
                async with asyncio.timeout(35.0):
                    async with http_session.post(url, json=payload, headers=headers) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            candidates = data.get("candidates", [])
                            usage = data.get("usageMetadata", {}) or {}
                            text = ""
                            if candidates:
                                parts = candidates[0].get("content", {}).get("parts", [])
                                text = "".join(p.get("text", "") for p in parts).strip()
                            return (
                                text,
                                int(usage.get("promptTokenCount", 0) or 0),
                                int(usage.get("candidatesTokenCount", 0) or 0),
                                int(usage.get("cachedContentTokenCount", 0) or 0),
                                int(usage.get("thoughtsTokenCount", 0) or 0),
                            )
                        err_body = await resp.text()
                        raw_ra = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                        parsed_ra: Optional[float] = None
                        if raw_ra:
                            try:
                                parsed_ra = float(raw_ra)
                            except ValueError, TypeError:
                                parsed_ra = None
                        raise APIStatusError(
                            status=resp.status,
                            message=f"Direct Gemini transcription ({clean_gemini_model}) status {resp.status}",
                            body=err_body,
                            retry_after=parsed_ra,
                        )

            try:
                text, _used_k = await execute_with_gemini_lease(
                    provider_obj=None,
                    model=clean_gemini_model,
                    candidate_keys=cand_keys,
                    tier=tier,
                    estimated_tokens=est_tokens,
                    task_role="voice_transcription",
                    method_name="voice_transcribe",
                    attempt_fn=_attempt_audio,
                    timeout_seconds=35.0,
                )
                return str(text or "")
            except GeminiQuotaExhaustedError, RateLimitError, APIStatusError:
                return ""

        return {
            "client": client,
            "openrouter_key": openrouter_key,
            "groq_key": groq_key,
            "gemini_audio_fn": _gemini_audio_leased,
        }


__all__ = ["InfrastructureModelProviderAdapter"]
