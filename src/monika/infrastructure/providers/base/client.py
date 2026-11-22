"""Abstract BaseLLMClient interface defining the canonical provider contract."""

from abc import ABC, abstractmethod
import inspect
import json
import logging
from typing import Any, Dict, Optional

from monika.domain.ports import LlmPort
from monika.infrastructure.providers.base.telemetry import (
    build_session_affinity_headers,
    infer_subsystem,
    infer_task_role,
    log_tool_call_record,
    preserve_reasoning_signatures,
    save_token_usage_record,
)

logger = logging.getLogger("TradingAgent.LLMClient")


class BaseLLMClient(LlmPort, ABC):
    """Abstract base — setiap provider WAJIB implement SEMUA method ini."""

    def __init__(
        self,
        model: str,
        max_tokens: int = 8192,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        self.model = model
        self.max_tokens = max_tokens
        base_mt = kwargs.get("base_max_tokens")
        self._base_max_tokens: Optional[int] = (
            int(base_mt) if isinstance(base_mt, (int, float)) and not isinstance(base_mt, bool) else None
        )
        self.max_tool_turns = max_tool_turns
        self.thinking_level = thinking_level
        self.settings = settings or {}
        self.default_temperature = temperature
        self.role = kwargs.get("role", kwargs.get("task_role", model))
        self.task_role = self.role
        self.subsystem = kwargs.get("subsystem", None)
        self.symbol = kwargs.get("symbol", None)
        self.cycle_id = kwargs.get("cycle_id", None)
        self.thinking_budget: Optional[int] = kwargs.get("thinking_budget", None)
        from monika.infrastructure.providers.capabilities import get_model_capabilities

        self.capabilities = get_model_capabilities(model)
        self._provider_name = kwargs.get("provider_name", "")

    @property
    def provider_name(self) -> str:
        """Name of the underlying LLM provider (e.g. gemini, anthropic, openai)."""
        return getattr(self, "_provider_name", "") or ""

    @provider_name.setter
    def provider_name(self, value: str) -> None:
        self._provider_name = value

    def set_thinking_budget(self, budget: int) -> None:
        """Set dynamic reasoning/thinking token budget for this client instance."""
        self.thinking_budget = budget

    def set_active_watchdog(self, watchdog: Any) -> None:
        """Set or clear the active turn liveness watchdog for generation heartbeat tracking."""
        self._active_watchdog = watchdog

    def set_api_key(self, api_key: str) -> None:
        """Update active API key on this client instance and underlying SDK client."""
        self.api_key = api_key
        self._api_key = api_key
        underlying = getattr(self, "client", None)
        if underlying is not None:
            for attr in ("api_key", "_api_key"):
                if hasattr(underlying, attr):
                    try:
                        setattr(underlying, attr, api_key)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

    @staticmethod
    def _infer_subsystem(task_role: Optional[str], task_name: Optional[str]) -> str:
        return infer_subsystem(task_role, task_name)

    @staticmethod
    def _infer_task_role(task_role: Optional[str], task_name: Optional[str], subsystem: Optional[str]) -> str:
        return infer_task_role(task_role, task_name, subsystem)

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Single-turn text generation. Returns plain text or None."""

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Generate content with optional JSON schema enforcement."""
        if response_schema:
            result = await self.classify_json(
                user_message,
                system_prompt=system_prompt,
                schema=response_schema,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
            return json.dumps(result) if result else None
        return await self.generate(
            user_message, system=system_prompt, temperature=temperature, max_tokens=max_tokens, **kwargs
        )

    async def generate_content_stream(
        self,
        system_prompt: str = "",
        user_message: str = "",
        conversation_history: Optional[list] = None,
        **kwargs: Any,
    ):
        """Stream content generation token-by-token or chunk-by-chunk."""
        prompt = user_message
        if conversation_history:
            history_lines = []
            for m in conversation_history:
                role = m.get("role", "user").capitalize()
                content = m.get("content", "")
                if content:
                    history_lines.append(f"{role}: {content}")
            if history_lines:
                prompt = "Konversasi Sebelumnya:\n" + "\n".join(history_lines) + f"\n\nUser: {user_message}"
        full_text = await self.generate_content(system_prompt=system_prompt, user_message=prompt, **kwargs)
        if full_text:
            chunk_size = 20
            for i in range(0, len(full_text), chunk_size):
                yield full_text[i : i + chunk_size]

    @abstractmethod
    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        """Generate + parse JSON response."""

    async def generate_json(
        self,
        prompt: str,
        system: str = "",
        schema: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """Generate validated structured JSON output (delegates to classify_json)."""
        return await self.classify_json(prompt=prompt, system_prompt=system, schema=schema, **kwargs)

    async def classify_json_with_diagnostic_retry(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        max_retries: int = 1,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """Execute classify_json with a diagnostic self-correction retry if output is missing required schema keys."""
        current_prompt = prompt
        result: Optional[Dict[str, Any]] = None
        is_array_schema = isinstance(schema, dict) and str(schema.get("type", "")).lower() == "array"

        for attempt in range(max_retries + 1):
            result = await self.classify_json(
                current_prompt,
                system_prompt=system_prompt,
                schema=schema,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
            if isinstance(result, list):
                if is_array_schema or not isinstance(schema, dict):
                    return result
                err_reason = "Output was a JSON array, but expected a JSON object with properties."
            elif isinstance(result, dict):
                if is_array_schema:
                    for array_key in ("items", "data", "results", "proposals", "list"):
                        if isinstance(result.get(array_key), list):
                            return result[array_key]
                    err_reason = "Output was a JSON object, but expected a JSON array."
                else:
                    req_keys = (
                        [str(r) for r in schema.get("required", [])]
                        if isinstance(schema, dict) and isinstance(schema.get("required"), list)
                        else []
                    )
                    missing = [k for k in req_keys if k not in result or result.get(k) is None]
                    if not missing:
                        return result
                    err_reason = f"Missing required schema keys: {missing}. Provided keys: {sorted(result.keys())}"
            else:
                err_reason = "Output was None or could not be parsed as valid JSON."

            if attempt < max_retries:
                if is_array_schema:
                    req_summary = "Must return a valid JSON array ([...])."
                elif isinstance(schema, dict) and schema.get("required"):
                    req_summary = f"Required keys: {schema.get('required', [])}"
                else:
                    req_summary = "Must return a valid JSON object."
                current_prompt = (
                    f"{prompt}\n\n"
                    f"[TURN FAILURE DIAGNOSTIC — ATTEMPT {attempt + 1} SELF-CORRECTION REQUIRED]\n"
                    f"• What Failed: Structured JSON validation failed.\n"
                    f"• Root Cause: {err_reason}\n"
                    f"• Expected Schema Contract: {req_summary}\n"
                    f"• Required Remediation: Return ONLY valid JSON adhering to the expected schema contract."
                )
        if is_array_schema and isinstance(result, list):
            return result
        return result if isinstance(result, (dict, list)) else None

    async def generate_text(
        self,
        user_prompt: str,
        system_prompt: str = "",
        max_tokens: Optional[int] = 1024,
        temperature: Optional[float] = 0.0,
        is_chat: bool = False,
        task_role: Optional[str] = None,
        **kwargs: Any,
    ) -> str:
        """Single-turn text generation (ClaudeClient compatibility)."""
        del is_chat
        if task_role is not None:
            kwargs["task_role"] = task_role
        result = await self.generate(
            user_prompt,
            system=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        if not result:
            raise RuntimeError(f"LLM generation returned empty/None for model '{self.model}'")
        return result

    async def ask(self, prompt: str, system: str = "") -> str:
        """Alias for generate_text (ClaudeClient compatibility)."""
        return await self.generate_text(user_prompt=prompt, system_prompt=system)

    @abstractmethod
    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        """Low-level multi-turn tool-calling. Returns MockResponse or native Message."""

    _agent_harness_factory: Optional[Any] = None

    @classmethod
    def register_agent_harness_factory(cls, factory: Any) -> None:
        """Register the AgentHarness factory to avoid infrastructure -> application cyclic imports."""
        cls._agent_harness_factory = factory

    def _build_harness_instance(
        self,
        factory: Any,
        *,
        max_tool_turns: int,
        tool_executor: Any,
        task_role: Optional[str] = None,
        domain_profile: str = "trading",
    ) -> Any:
        init_kwargs: Dict[str, Any] = {
            "llm_client": self,
            "settings": self.settings,
            "max_tool_turns": max_tool_turns,
            "tool_executor": tool_executor,
        }
        try:
            sig_params = inspect.signature(factory).parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            if has_varkw or "domain_profile" in sig_params:
                init_kwargs["domain_profile"] = domain_profile
            if has_varkw or "task_role" in sig_params:
                init_kwargs["task_role"] = task_role
        except TypeError, ValueError:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return factory(**init_kwargs)

    async def run_agent(
        self,
        session,
        system_prompt: str | tuple[str, str] | Any,
        user_message: str,
        tools: list,
        stage_name: str = "unknown",
        extra_context: Optional[str] = None,
        prefetch_satisfied_tools: Optional[set] = None,
        **kwargs,
    ) -> dict:
        factory = self._agent_harness_factory
        if factory is None:
            raise RuntimeError(
                "Agent harness factory not registered; call application bootstrap or BaseLLMClient.register_agent_harness_factory()."
            )
        task_role = kwargs.pop("task_role", None) or getattr(self, "task_role", None) or getattr(self, "role", None)
        domain_profile = kwargs.pop("domain_profile", None) or "trading"
        harness = self._build_harness_instance(
            factory,
            max_tool_turns=kwargs.get("max_tool_turns", self.max_tool_turns),
            tool_executor=kwargs.get("tool_executor"),
            task_role=task_role,
            domain_profile=domain_profile,
        )
        res = await harness.run_agent(
            session=session,
            system_prompt=system_prompt,
            user_message=user_message,
            tools=tools,
            stage_name=stage_name,
            extra_context=extra_context,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            **kwargs,
        )
        return res.to_dict() if hasattr(res, "to_dict") else res

    async def run_agent_from_messages(
        self,
        session,
        system_prompt: str | tuple[str, str] | Any,
        messages: list,
        tools: list,
        max_tool_turns: int = 15,
        stage_name: str = "unknown",
        prefetch_satisfied_tools: Optional[set] = None,
        **kwargs,
    ) -> dict:
        factory = self._agent_harness_factory
        if factory is None:
            raise RuntimeError(
                "Agent harness factory not registered; call application bootstrap or BaseLLMClient.register_agent_harness_factory()."
            )
        task_role = kwargs.pop("task_role", None) or getattr(self, "task_role", None) or getattr(self, "role", None)
        domain_profile = kwargs.pop("domain_profile", None) or "trading"
        harness = self._build_harness_instance(
            factory,
            max_tool_turns=max_tool_turns or self.max_tool_turns,
            tool_executor=kwargs.get("tool_executor"),
            task_role=task_role,
            domain_profile=domain_profile,
        )
        res = await harness.run_agent_from_messages(
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            max_tool_turns=max_tool_turns,
            stage_name=stage_name,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            **kwargs,
        )
        return res.to_dict() if hasattr(res, "to_dict") else res

    def _get_session_affinity_headers(self) -> Dict[str, str]:
        return build_session_affinity_headers(self)

    def _preserve_reasoning_signatures(self, messages: list, target_provider: str) -> list:
        return preserve_reasoning_signatures(messages, target_provider)

    async def _log_tool_call(self, session, stage_name: str, tool_name: str, tool_input: dict, result: dict) -> None:
        await log_tool_call_record(self, session, stage_name, tool_name, tool_input, result)

    async def _save_token_usage(
        self,
        model_name: str,
        task_name: str,
        input_tokens: int,
        output_tokens: int,
        session=None,
        task_role: Optional[str] = None,
        subsystem: Optional[str] = None,
        symbol: Optional[str] = None,
        cycle_id: Optional[str] = None,
        cached_tokens: int = 0,
        cache_creation_tokens: int = 0,
        thinking_tokens: int = 0,
        execution_time_ms: Optional[int] = None,
        status: str = "success",
        slot_name: str = "primary",
        exact_cost: Optional[float] = None,
        is_direct_free_tier: Optional[bool] = None,
        is_paid: Optional[bool] = None,
        cost_source: Optional[str] = None,
        input_is_uncached: bool = False,
        **kwargs: Any,
    ) -> None:
        await save_token_usage_record(
            self,
            model_name,
            task_name,
            input_tokens,
            output_tokens,
            session=session,
            task_role=task_role,
            subsystem=subsystem,
            symbol=symbol,
            cycle_id=cycle_id,
            cached_tokens=cached_tokens,
            cache_creation_tokens=cache_creation_tokens,
            thinking_tokens=thinking_tokens,
            execution_time_ms=execution_time_ms,
            status=status,
            slot_name=slot_name,
            exact_cost=exact_cost,
            is_direct_free_tier=is_direct_free_tier,
            is_paid=is_paid,
            cost_source=cost_source,
            input_is_uncached=input_is_uncached,
            **kwargs,
        )


__all__ = ["BaseLLMClient"]
