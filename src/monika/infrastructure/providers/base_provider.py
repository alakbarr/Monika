"""
Base LLM Client — interface abstrak yang WAJIB diimplementasikan oleh setiap provider.
"""

import asyncio
import inspect
import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Optional
from weakref import WeakKeyDictionary

from monika.core.config.role_profiles import get_role_capability_profile, resolve_canonical_task_role
from monika.domain.ports import LlmPort
from monika.infrastructure.llm.adaptive_thinking import (
    PerSymbolAdaptiveThinkingAllocator,
    QuantizedThinkingAllocator,
    clamp_thinking_budget_to_answer_room,
)
from monika.infrastructure.providers.capabilities import (
    budget_to_thinking_level,
    resolve_effective_max_tokens,
)

logger = logging.getLogger("TradingAgent.LLMClient")


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """Immutable per-turn provider call configuration resolved before dispatch."""

    provider_name: str
    model_name: str
    task_role: str
    domain_profile: str
    thinking_budget: int
    thinking_enabled: bool
    temperature: float
    max_tokens: int
    cache_breakpoint_budget: int = 4
    preserve_tool_prefix: bool = True
    allowed_tool_categories: tuple[str, ...] = ("CORE",)
    allow_broker_write: bool = False
    allow_filesystem_write: bool = False
    allow_cua: bool = False
    max_turns: int = 15
    max_turn_cost_usd: float = 0.35


def prepare_provider_call(
    provider_name: str,
    model_name: str,
    task_role: str = "default",
    requested_budget: Optional[int] = None,
    temperature: float = 0.0,
    max_tokens: int = 4096,
    cache_breakpoint_budget: int = 4,
    settings: Optional[dict] = None,
    max_tokens_includes_thinking: bool = False,
) -> PreparedCall:
    """Build an immutable PreparedCall aligning RoleCapabilityProfile and headroom-safe thinking budget."""
    canonical_role = resolve_canonical_task_role(task_role, warn=False)
    profile = get_role_capability_profile(canonical_role)
    if (
        profile.default_thinking_budget <= 0
        or canonical_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
    ):
        quantized_budget = 0
    else:
        raw_budget = profile.default_thinking_budget if requested_budget is None else max(0, int(requested_budget))
        quantized_budget = 0 if raw_budget <= 0 else QuantizedThinkingAllocator.quantize(raw_budget)

    min_answer_reserve = (
        2048
        if profile.domain_profile in ("coding", "research", "cua")
        or any(h in profile.role_name for h in ("stage", "specialist", "judge", "adjudicat"))
        else 1024
    )
    eff_max_tokens = resolve_effective_max_tokens(
        model_name=model_name,
        provider_name=provider_name,
        requested_max_tokens=max_tokens,
        thinking_budget=quantized_budget,
        thinking_level=budget_to_thinking_level(quantized_budget),
        settings=settings,
        min_answer_headroom=min_answer_reserve,
        max_tokens_includes_thinking=max_tokens_includes_thinking,
    )
    if quantized_budget > 0:
        quantized_budget = clamp_thinking_budget_to_answer_room(
            quantized_budget,
            max_tokens=eff_max_tokens,
            min_answer_tokens=min_answer_reserve,
        )

    thinking_enabled = quantized_budget > 0
    clamped_bp = max(0, min(4, int(cache_breakpoint_budget)))
    eff_temp = 1.0 if (thinking_enabled and provider_name.lower() == "anthropic") else float(temperature)
    return PreparedCall(
        provider_name=provider_name,
        model_name=model_name,
        task_role=profile.role_name,
        domain_profile=profile.domain_profile,
        thinking_budget=quantized_budget,
        thinking_enabled=thinking_enabled,
        temperature=eff_temp,
        max_tokens=eff_max_tokens,
        cache_breakpoint_budget=clamped_bp,
        preserve_tool_prefix=True,
        allowed_tool_categories=profile.allowed_tool_categories,
        allow_broker_write=False,
        allow_filesystem_write=profile.allow_filesystem_write,
        allow_cua=profile.allow_cua,
        max_turns=profile.max_turns,
        max_turn_cost_usd=profile.max_turn_cost_usd,
    )


import re


def extract_and_parse_json(text: str) -> Optional[dict]:
    """
    Robust extraction and parsing of JSON from LLM responses.
    Handles:
    - Raw JSON dict/array
    - Markdown code blocks (```json ... ```, ``` ... ```)
    - Thought blocks (<think>...</think>, <thought>...</thought>)
    - Preamble/postamble conversational text
    """
    if not text or not isinstance(text, str):
        return None

    clean = text.strip()
    # Strip <think>...</think> and <thought>...</thought> blocks from reasoning models
    clean = re.sub(r"<(?:think|thought)>[\s\S]*?</(?:think|thought)>", "", clean, flags=re.IGNORECASE).strip()

    # 1. Try direct parse first
    try:
        res = json.loads(clean, strict=False)
        if isinstance(res, dict):
            return res
        if isinstance(res, list):
            return {"items": res}
    except json.JSONDecodeError, ValueError:
        pass

    # 2. Try markdown code block extraction
    md_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", clean, flags=re.IGNORECASE)
    for block in md_matches:
        try:
            res = json.loads(block.strip(), strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            # Try raw_decode on the block content
            b_clean = block.strip()
            sb = b_clean.find("{")
            if sb != -1:
                try:
                    obj, _ = json.JSONDecoder(strict=False).raw_decode(b_clean[sb:])
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    pass
            continue

    # 3. Try progressive raw_decode from first '{' or '['
    decoder = json.JSONDecoder(strict=False)

    start_brace = clean.find("{")
    if start_brace != -1:
        try:
            obj, _ = decoder.raw_decode(clean[start_brace:])
            if isinstance(obj, dict):
                return obj
            if isinstance(obj, list):
                return {"items": obj}
        except Exception:
            pass

    start_bracket = clean.find("[")
    if start_bracket != -1:
        try:
            obj, _ = decoder.raw_decode(clean[start_bracket:])
            if isinstance(obj, list):
                return {"items": obj}
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

    # 3b. Python-literal repair: True/False/None + trailing commas (common LLM output)
    def _py_literal_safe(s: str) -> str:
        # Strip trailing commas before } or ] (incl. whitespace/newlines)
        s = re.sub(r",\s*(?=[\}\]])", "", s)
        # Quote bare Python literals outside of strings
        out, in_str, escape = [], False, False
        i = 0
        while i < len(s):
            ch = s[i]
            if in_str:
                out.append(ch)
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
                out.append(ch)
                i += 1
                continue
            for lit, repl in (("True", "true"), ("False", "false"), ("None", "null")):
                if s.startswith(lit, i):
                    before = s[i - 1] if i > 0 else ""
                    after = s[i + len(lit)] if i + len(lit) < len(s) else ""
                    if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                        out.append(repl)
                        i += len(lit)
                        break
            else:
                out.append(ch)
                i += 1
        return "".join(out)

    for candidate in (clean, _py_literal_safe(clean)):
        try:
            res = json.loads(candidate, strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            pass
        # Preamble before JSON: raw_decode from first '{' or '['
        for opener, wrap in (("{", "dict"), ("[", "list")):
            idx = candidate.find(opener)
            if idx == -1:
                continue
            try:
                obj, _ = decoder.raw_decode(candidate[idx:])
                if wrap == "dict" and isinstance(obj, dict):
                    return obj
                if wrap == "list" and isinstance(obj, list):
                    return {"items": obj}
                if isinstance(obj, dict):
                    return obj
                if isinstance(obj, list):
                    return {"items": obj}
            except Exception:
                continue

    # 4. Fallback to regex outermost slice (for non-standard edge cases)
    end_brace = clean.rfind("}")
    if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
        try:
            res = json.loads(clean[start_brace : end_brace + 1], strict=False)
            if isinstance(res, dict):
                return res
        except json.JSONDecodeError, ValueError:
            pass
    end_bracket = clean.rfind("]")
    if start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
        try:
            res = json.loads(clean[start_bracket : end_bracket + 1], strict=False)
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            pass

    # 5. Fallback with JSON quote repair / sanitization (e.g. unescaped nested quotes "")
    try:
        repaired = re.sub(r':\s*""', r': "', clean)
        repaired = re.sub(r'""(\s*[,\]\}])', r'"\1', repaired)
        repaired = re.sub(r'""+', r"\"", repaired)

        try:
            res = json.loads(repaired, strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except Exception:
            pass

        sb = repaired.find("{")
        if sb != -1:
            try:
                obj, _ = decoder.raw_decode(repaired[sb:])
                if isinstance(obj, dict):
                    return obj
                if isinstance(obj, list):
                    return {"items": obj}
            except Exception:
                pass
    except Exception:
        pass

    # 6. Fallback auto-repair for truncated streaming / token limit cutoff (unclosed strings, braces, brackets)
    try:
        # Strip unclosed markdown fence if present
        clean_stripped = re.sub(r"^```(?:json)?\s*", "", clean, flags=re.IGNORECASE).strip()
        clean_stripped = re.sub(r"\s*```$", "", clean_stripped, flags=re.IGNORECASE).strip()

        sb = clean_stripped.find("{")
        sbr = clean_stripped.find("[")
        start_idx = -1
        if sb != -1 and sbr != -1:
            start_idx = min(sb, sbr)
        elif sb != -1:
            start_idx = sb
        elif sbr != -1:
            start_idx = sbr

        if start_idx != -1:
            candidate = clean_stripped[start_idx:]

            def _repair_containers(s: str) -> Optional[dict]:
                stack = []
                in_str = False
                esc = False
                for ch in s:
                    if esc:
                        esc = False
                        continue
                    if ch == "\\" and in_str:
                        esc = True
                        continue
                    if ch == '"':
                        in_str = not in_str
                        continue
                    if not in_str:
                        if ch in ("{", "["):
                            stack.append(ch)
                        elif ch in ("}", "]"):
                            if stack:
                                top = stack[-1]
                                if (ch == "}" and top == "{") or (ch == "]" and top == "["):
                                    stack.pop()

                rep = s.rstrip()
                if in_str:
                    rep += '"'
                rep = re.sub(r",\s*$", "", rep)
                if re.search(r":\s*$", rep):
                    rep += "null"
                for d in reversed(stack):
                    rep += "}" if d == "{" else "]"
                try:
                    r = json.loads(rep, strict=False)
                    if isinstance(r, dict):
                        if not r and len(s) > 100:
                            return None
                        return r
                    if isinstance(r, list):
                        return {"items": r}
                except Exception:
                    return None
                return None

            repaired_candidate = _repair_containers(candidate)
            if repaired_candidate is not None:
                return repaired_candidate

            # Progressive line-trimming recovery for truncated inner objects (capped to at most 15 lines from tail)
            lines = candidate.splitlines()
            if len(lines) > 1:
                trim_limit = min(15, len(lines) - 1)
                for _ in range(trim_limit):
                    lines.pop()
                    trimmed = "\n".join(lines)
                    r = _repair_containers(trimmed)
                    if r is not None:
                        return r
    except Exception:
        pass

    return None


from monika.core.primitives import _flatten_system_prompt


class MockBlock(dict):
    """
    Blok konten respons yang kompatibel dengan format Anthropic.
    DIPINDAHKAN dari gemini_client.py
    """

    def __init__(
        self,
        type: str,
        text: Optional[str] = None,
        name: Optional[str] = None,
        input: Optional[Any] = None,
        id: Optional[str] = None,
        thought: Optional[bool] = None,
        thought_signature: Optional[str] = None,
        thoughtSignature: Optional[str] = None,
        **kwargs: Any,
    ):
        super().__init__()
        self["type"] = type
        if text is not None:
            self["text"] = text
        if name is not None:
            self["name"] = name
        if input is not None:
            self["input"] = input
        if id is not None:
            self["id"] = id
        if thought is not None:
            self["thought"] = thought
        if thought_signature is not None:
            self["thought_signature"] = thought_signature
        if thoughtSignature is not None:
            self["thoughtSignature"] = thoughtSignature
        for k, v in kwargs.items():
            if v is not None:
                self[k] = v

    @property
    def type(self):
        return self.get("type")

    @property
    def text(self):
        return self.get("text")

    @property
    def name(self):
        return self.get("name")

    @property
    def input(self):
        return self.get("input")

    @property
    def id(self):
        return self.get("id")


class MockResponse:
    """
    Response wrapper yang kompatibel dengan format Anthropic.
    DIPINDAHKAN dari gemini_client.py
    """

    is_paid: bool = False

    def __init__(
        self,
        content=None,
        stop_reason="end_turn",
        input_tokens: int = 0,
        output_tokens: int = 0,
        thinking_tokens: int = 0,
        cached_tokens: int = 0,
        cache_creation_tokens: int = 0,
        reasoning_items: Optional[list[dict[str, Any]]] = None,
    ):
        self.content = content if content is not None else []
        self.stop_reason = stop_reason
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.thinking_tokens = thinking_tokens
        self.cached_tokens = cached_tokens
        self.cache_creation_tokens = cache_creation_tokens
        self.is_paid = False
        self.reasoning_items: list[dict[str, Any]] = list(reasoning_items) if reasoning_items else []

        class Usage:
            input_tokens: int = 0
            output_tokens: int = 0
            thinking_tokens: int = 0
            cache_creation_input_tokens: int = 0
            cache_read_input_tokens: int = 0

        self.usage = Usage()
        self.usage.input_tokens = input_tokens
        self.usage.output_tokens = output_tokens
        self.usage.thinking_tokens = thinking_tokens
        self.usage.cache_creation_input_tokens = cache_creation_tokens
        self.usage.cache_read_input_tokens = cached_tokens


def extract_retry_after(error_or_headers: Any) -> Optional[float]:
    """
    Extract upstream Retry-After delay (in seconds) from HTTP headers or exception payloads.
    Honors provider-requested rate-limit backoff intervals instead of synthetic guesses.
    """
    if error_or_headers is None:
        return None

    # 1. Inspect dict-like headers or response/exception attributes
    headers = getattr(error_or_headers, "headers", None)
    if headers is None and isinstance(error_or_headers, dict):
        if "headers" in error_or_headers and isinstance(error_or_headers["headers"], dict):
            headers = error_or_headers["headers"]
        else:
            headers = error_or_headers
    elif headers is not None and hasattr(headers, "get"):
        pass
    elif hasattr(error_or_headers, "response") and hasattr(error_or_headers.response, "headers"):
        headers = error_or_headers.response.headers

    if headers:
        for key in ("retry-after", "Retry-After", "RETRY-AFTER"):
            val = headers.get(key)
            if val is not None:
                try:
                    return float(val)
                except ValueError, TypeError:
                    pass
        for key in ("retry-after-ms", "Retry-After-Ms", "x-retry-after-ms"):
            val = headers.get(key)
            if val is not None:
                try:
                    return float(val) / 1000.0
                except ValueError, TypeError:
                    pass

    # 2. Inspect dict body or exception attributes for Codex resets_in_seconds / resets_at
    if isinstance(error_or_headers, dict):
        resets_in = error_or_headers.get("resets_in_seconds")
        if isinstance(resets_in, (int, float)) and resets_in > 0:
            return float(resets_in)
        resets_at = error_or_headers.get("resets_at")
        if isinstance(resets_at, (int, float)) and resets_at > 0:
            return max(1.0, float(resets_at) - time.time())

    # 3. Inspect exception message for explicit retry backoff patterns
    msg = str(error_or_headers).lower()
    m_resets_in = re.search(r"resets_in_seconds[\"']?\s*[:=]\s*(\d+(?:\.\d+)?)", msg)
    if m_resets_in:
        try:
            return max(1.0, float(m_resets_in.group(1)))
        except ValueError, TypeError:
            pass

    m_resets_at = re.search(r"resets_at[\"']?\s*[:=]\s*(\d+(?:\.\d+)?)", msg)
    if m_resets_at:
        try:
            return max(1.0, float(m_resets_at.group(1)) - time.time())
        except ValueError, TypeError:
            pass

    m_sec = re.search(r"retry\s*(?:after|in)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*s(?:ec|econds)?\b", msg)
    if m_sec:
        try:
            return float(m_sec.group(1))
        except ValueError, TypeError:
            pass

    m_ms = re.search(r"retry\s*(?:after|in)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*ms\b", msg)
    if m_ms:
        try:
            return float(m_ms.group(1)) / 1000.0
        except ValueError, TypeError:
            pass

    return None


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
            if hasattr(underlying, "api_key"):
                try:
                    setattr(underlying, "api_key", api_key)
                except Exception:
                    pass
            if hasattr(underlying, "_api_key"):
                try:
                    setattr(underlying, "_api_key", api_key)
                except Exception:
                    pass

    @staticmethod
    def _infer_subsystem(task_role: Optional[str], task_name: Optional[str]) -> str:
        """Infers high-level subsystem category from role or task name."""
        txt = f"{task_role or ''} {task_name or ''}".lower()
        if "stage1" in txt or "fundamental" in txt:
            return "stage1"
        if "stage2" in txt or "per_asset" in txt or "session_trigger" in txt:
            return "stage2"
        if "debate" in txt:
            return "debate"
        if "news" in txt or "digest" in txt:
            return "news"
        if "risk" in txt or "adversarial" in txt or "adjudicat" in txt:
            return "risk_gate"
        if "specialist" in txt:
            return "specialist"
        if "telegram" in txt or "chat" in txt:
            return "telegram"
        if "reflection" in txt or "memory" in txt or "chronicle" in txt or "lesson" in txt:
            return "memory"
        return "system"

    @staticmethod
    def _infer_task_role(task_role: Optional[str], task_name: Optional[str], subsystem: Optional[str]) -> str:
        """Infers a valid task_role from available task identifiers to eliminate unlabelled UNKNOWN calls."""
        if task_role and str(task_role).strip() and str(task_role).strip().lower() != "unknown":
            return str(task_role).strip()
        txt = f"{task_name or ''} {subsystem or ''}".lower()
        if "fundamental" in txt or "stage1" in txt:
            return "stage1_fundamental"
        if "per_asset" in txt or "stage2" in txt:
            return "stage2_per_asset_primary"
        if "session_trigger" in txt:
            return "stage2_session_trigger"
        if "debate_bear" in txt or "bear" in txt:
            return "debate_bear"
        if "debate_bull" in txt or "bull" in txt:
            return "debate_bull"
        if "judge" in txt:
            return "debate_judge"
        if "news_class" in txt:
            return "news_classification"
        if "digest_macro" in txt or "macro_overview" in txt:
            return "news_digest_macro_overview"
        if "digest" in txt:
            return "news_digest"
        if "specialist_tech" in txt:
            return "specialist_technical"
        if "specialist_sent" in txt:
            return "specialist_sentiment"
        if "specialist_macro" in txt:
            return "specialist_macro"
        if "telegram" in txt or "chat" in txt:
            return "chat_telegram"
        if "reflection" in txt:
            return "trade_reflection"
        if "risk" in txt:
            return "risk_gate"
        if "discovery" in txt or "strategy" in txt:
            return "strategy_discovery"
        return "default"

    # --- Core generation methods ---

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
        pass

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """
        Generate content with optional JSON schema enforcement.
        DEFAULT implementation delegates ke generate() + classify_json().
        Providers boleh override untuk native schema support.
        """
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
        """
        Stream content generation token-by-token or chunk-by-chunk.
        Default implementation delegates to generate_content and yields chunks.
        """
        prompt = user_message
        if conversation_history:
            history_lines = []
            for m in conversation_history:
                role = m.get("role", "user").capitalize()
                content = m.get("content", "")
                if content:
                    history_lines.append(f"{role}: {content}")
            if history_lines:
                prompt = f"Konversasi Sebelumnya:\n" + "\n".join(history_lines) + f"\n\nUser: {user_message}"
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
        pass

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

    # --- Compatibility wrappers (generasi lama) ---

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

    # --- Agent/Tool methods ---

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
        pass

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
        """Instantiate an agent loop factory while safely forwarding role/domain metadata."""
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
            pass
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
        """
        Full agent loop with tool execution + logging via AgentHarness.
        Returns: {"success": bool, "final_text": str, "tool_calls_made": int,
                  "turns": int, "input_tokens": int, "output_tokens": int,
                  "error": str|None, "context_messages": list|None,
                  "is_billing_error": bool|None}
        """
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
        """Continue agent from existing messages via AgentHarness."""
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
        """Generate session affinity headers to pin requests to the same GPU replica.
        Increases prompt cache hit rate across consecutive calls.
        """
        session_id = getattr(self, "session_id", None) or getattr(self, "_session_affinity_id", None)
        if not session_id:
            import hashlib

            role = getattr(self, "role", None) or getattr(self, "task_role", "default")
            session_id = hashlib.sha256(f"tradeagent_{role}".encode("utf-8")).hexdigest()[:32]
            self._session_affinity_id = session_id

        provider = str(getattr(self, "provider_name", "")).lower()
        base_url = str(getattr(self, "base_url", "") or getattr(getattr(self, "client", None), "base_url", "")).lower()
        if "openrouter" in provider or "openrouter" in base_url:
            return {"X-Session-ID": session_id}
        elif "deepseek" in provider or "deepseek" in base_url:
            return {"X-Session-ID": session_id, "x-session-id": session_id}
        elif "openai" in provider or "openai" in base_url:
            return {"X-Client-Request-ID": session_id}
        return {}

    def _preserve_reasoning_signatures(self, messages: list, target_provider: str) -> list:
        """Preserve opaque reasoning signatures for multi-turn replay.

        Models emit encrypted/opaque signatures (Anthropic redacted_thinking,
        Gemini thoughtSignature) that must be preserved when replaying the same model,
        but stripped when switching models to avoid schema errors.
        """
        if not messages or not isinstance(messages, list):
            return messages

        target_prov = (target_provider or "").lower()
        sanitized = []
        for msg in messages:
            if not isinstance(msg, dict):
                sanitized.append(msg)
                continue

            msg_copy = dict(msg)
            content = msg_copy.get("content")

            if msg_copy.get("role") == "assistant" and isinstance(content, list):
                filtered_content = []
                for block in content:
                    if not isinstance(block, dict):
                        filtered_content.append(block)
                        continue

                    block_type = block.get("type", "")
                    # Anthropic redacted_thinking: preserve only for Anthropic replay
                    if block_type == "redacted_thinking":
                        if "anthropic" in target_prov:
                            filtered_content.append(block)
                        continue  # Strip for other providers

                    # Gemini thoughtSignature
                    if "thoughtSignature" in block and "gemini" not in target_prov:
                        block_clean = {k: v for k, v in block.items() if k != "thoughtSignature"}
                        filtered_content.append(block_clean)
                        continue

                    # Codex encrypted reasoning items: preserve only for Codex replay
                    if (block_type == "reasoning" or "encrypted_content" in block) and "codex" not in target_prov:
                        if block_type == "reasoning":
                            continue
                        block_clean = {k: v for k, v in block.items() if k != "encrypted_content"}
                        filtered_content.append(block_clean)
                        continue

                    filtered_content.append(block)
                msg_copy["content"] = filtered_content

            sanitized.append(msg_copy)
        return sanitized

    # --- Tool Call logging (shared) ---

    async def _log_tool_call(self, session, stage_name: str, tool_name: str, tool_input: dict, result: dict) -> None:
        """Save tool call audit trail to ActivityLog using isolated session."""
        try:
            from datetime import datetime, timezone

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import ActivityLog

            actor_name = getattr(self, "role", getattr(self, "model", "llm"))
            entry = ActivityLog(
                timestamp=datetime.now(timezone.utc),
                category="analysis",
                description=f"[{stage_name}] {tool_name}({json.dumps(tool_input, ensure_ascii=False, default=str)[:200]}) → {json.dumps(result, ensure_ascii=False, default=str)[:300]}",
                actor=actor_name,
            )
            async with get_session() as log_session:
                log_session.add(entry)
                await log_session.commit()
        except Exception as e:
            logger.debug(f"Failed to log tool call: {e}")

    # --- Token logging (shared) ---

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
        """Save comprehensive token usage to DB. Shared implementation for all providers."""
        if input_tokens == 0 and output_tokens == 0 and cached_tokens == 0 and cache_creation_tokens == 0:
            return

        from monika.core.analytics.pricing import CanonicalUsage, cost_decimal_from_canonical, is_paid_model

        canon_usage = CanonicalUsage.from_counts(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cached_tokens,
            cache_creation_tokens=cache_creation_tokens,
            input_is_uncached=input_is_uncached,
        )
        normalized_total_input = (
            canon_usage.input_tokens + canon_usage.cache_read_tokens + canon_usage.cache_creation_tokens
        )
        normalized_output = canon_usage.output_tokens
        try:
            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.models import TokenUsageLog

            raw_role = (
                task_role or getattr(self, "role", None) or getattr(self, "task_role", None) or kwargs.get("task_role")
            )
            resolved_role = self._infer_task_role(raw_role, task_name, subsystem)
            resolved_subsystem = (
                subsystem
                or getattr(self, "subsystem", None)
                or kwargs.get("subsystem")
                or self._infer_subsystem(resolved_role, task_name)
            )
            resolved_symbol = symbol or getattr(self, "symbol", None) or kwargs.get("symbol")
            if not resolved_symbol and task_name and task_name.startswith("per_asset_"):
                resolved_symbol = task_name[len("per_asset_") :]
            resolved_cycle_id = cycle_id or getattr(self, "cycle_id", None)
            if not resolved_cycle_id:
                try:
                    from monika.core.telemetry.tracing.context import get_current_cycle_id

                    resolved_cycle_id = get_current_cycle_id()
                except Exception:
                    pass

            provider_name = getattr(self, "provider_name", None)
            if not provider_name:
                cls_name = (
                    self.__class__.__name__.replace("Provider", "").replace("Client", "").replace("Wrapper", "").lower()
                )
                provider_name = cls_name or "llm"

            resolved_is_paid = is_paid
            if resolved_is_paid is None:
                if provider_name in ("antigravity", "agy", "antigravity_bridge", "agy_bridge") or (
                    model_name and str(model_name).lower().startswith(("antigravity:", "antigravity/", "agy:", "agy/"))
                ):
                    resolved_is_paid = False
                elif is_direct_free_tier is True:
                    resolved_is_paid = False
                elif is_direct_free_tier is False:
                    resolved_is_paid = True
                else:
                    resolved_is_paid = is_paid_model(
                        model_name,
                        provider=provider_name,
                        is_direct_free_tier=is_direct_free_tier,
                    )

            cost_estimate = None
            if exact_cost is not None and isinstance(exact_cost, (int, float)) and exact_cost >= 0:
                cost_estimate = round(float(exact_cost), 6)
            else:
                try:
                    if resolved_is_paid is False:
                        cost_estimate = 0.0
                    else:
                        dec_cost = cost_decimal_from_canonical(
                            model_name,
                            canon_usage,
                            provider=provider_name,
                        )
                        cost_estimate = float(dec_cost)
                except Exception:
                    pass

            # Track cache miss diagnostics
            try:
                from monika.infrastructure.llm.cache_miss_detector import global_cache_miss_detector

                c_key = f"{resolved_subsystem or 'subsystem'}:{resolved_role or task_name or 'role'}:{model_name or 'model'}:{resolved_symbol or 'global'}"
                eff_prefix_hash = kwargs.get("prefix_hash")
                global_cache_miss_detector.check(
                    cached_tokens=canon_usage.cache_read_tokens,
                    cache_creation_tokens=canon_usage.cache_creation_tokens,
                    model=model_name,
                    input_tokens=normalized_total_input,
                    context_key=c_key,
                    prefix_hash=eff_prefix_hash,
                )
            except Exception:
                pass

            try:
                from monika.infrastructure.llm.cycle_budget_guard import get_cycle_budget_guard

                guard = get_cycle_budget_guard(self.settings)
                guard.record(
                    input_tokens=normalized_total_input,
                    output_tokens=normalized_output,
                    thinking_tokens=thinking_tokens,
                    cached_tokens=canon_usage.cache_read_tokens,
                    cost_usd=cost_estimate or 0.0,
                )
            except Exception:
                pass

            try:
                from monika.infrastructure.llm.context_tracker import get_context_tracker

                tracker = get_context_tracker()
                tracker.record_usage(
                    input_tokens=normalized_total_input,
                    output_tokens=normalized_output,
                    cached_tokens=canon_usage.cache_read_tokens,
                    model=model_name,
                    step=task_name or resolved_role or "general",
                )
            except Exception as exc:
                logger.debug("ContextTracker record_usage failed: %s", exc)

            try:
                from monika.core.telemetry.token_budgeter import TokenBudgetManager

                budgeter = TokenBudgetManager.get_instance(getattr(self, "settings", None) or None)
                budgeter.record_usage(
                    subsystem=str(resolved_subsystem or "general"),
                    prompt_tokens=normalized_total_input,
                    completion_tokens=normalized_output,
                    model=model_name,
                    cached_tokens=canon_usage.cache_read_tokens,
                )
            except Exception as exc:
                logger.debug("TokenBudgetManager record_usage failed: %s", exc)

            # Tracing Integration: Record an 'llm' span in the active distributed trace
            if not kwargs.get("from_agent_harness", False):
                try:
                    from monika.core.telemetry.tracing.context import get_current_span_id, get_current_trace_id
                    from monika.core.telemetry.tracing.tracer import get_tracer

                    current_trace = get_current_trace_id()
                    current_parent_span = get_current_span_id()
                    if current_trace:
                        tracer = get_tracer()
                        role_label = resolved_role or task_name or model_name
                        llm_span_inst = tracer.start_span(
                            name=f"llm:{role_label}",
                            kind="llm",
                            attributes={
                                "llm.provider": provider_name,
                                "llm.model": model_name,
                                "llm.task_role": resolved_role or "unknown",
                                "input_tokens": normalized_total_input,
                                "output_tokens": normalized_output,
                                "cached_tokens": canon_usage.cache_read_tokens,
                                "thinking_tokens": thinking_tokens,
                                "cost_usd": cost_estimate or 0.0,
                                "cycle_id": resolved_cycle_id,
                                "symbol": resolved_symbol,
                            },
                            trace_id=current_trace,
                            parent_span_id=current_parent_span,
                        )
                        llm_span_inst.end()
                except Exception as tr_err:
                    logger.debug(f"Direct LLM span trace recording non-fatal: {tr_err}")

            resolved_cost_source = cost_source
            if not resolved_cost_source:
                if exact_cost is not None and provider_name in ("openrouter", "openai"):
                    resolved_cost_source = "openrouter_exact"
                elif provider_name in ("antigravity", "agy", "antigravity_bridge", "agy_bridge"):
                    resolved_cost_source = "antigravity_free_tier"
                elif provider_name == "gemini":
                    resolved_cost_source = "gemini_paid_exact" if resolved_is_paid else "gemini_free_tier"
                elif not resolved_is_paid:
                    resolved_cost_source = f"{provider_name}_free_tier"
                else:
                    resolved_cost_source = f"{provider_name}_rate_card"

            log_entry = TokenUsageLog(
                provider=str(provider_name)[:20],
                model_name=str(model_name)[:50],
                task_name=task_name,
                task_role=resolved_role,
                subsystem=resolved_subsystem,
                symbol=resolved_symbol,
                cycle_id=resolved_cycle_id,
                input_tokens=normalized_total_input,
                output_tokens=normalized_output,
                thinking_tokens=thinking_tokens,
                total_tokens=normalized_total_input + normalized_output,
                cached_tokens=canon_usage.cache_read_tokens,
                cache_creation_tokens=canon_usage.cache_creation_tokens,
                cost_estimate=cost_estimate,
                is_paid=resolved_is_paid,
                cost_source=str(resolved_cost_source)[:32],
                execution_time_ms=execution_time_ms,
                status=status,
                slot_name=slot_name,
            )

            # Coalesced Asynchronous Token Logging:
            # If caller explicitly provided a session, add directly (caller commits).
            # When session is None, queue to background worker for coalesced batch writes (every 5s or 20 items),
            # eliminating DB lock contention and connection pool exhaustion during concurrent asset analysis.
            if session is not None:
                session.add(log_entry)
            else:
                try:
                    q = _get_token_usage_queue()
                    q.put_nowait(log_entry)
                except Exception:
                    async with get_session() as s:
                        s.add(log_entry)
                        await s.commit()
        except Exception as e:
            logger.debug(f"Failed to log token usage: {e}")


class TokenFlushWorkerRuntime:
    """Manages per-event-loop background token usage queues and flush tasks."""

    _queues: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Queue[Any]] = WeakKeyDictionary()
    _flush_tasks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Task[Any]] = WeakKeyDictionary()
    _queue: Optional[asyncio.Queue[Any]] = None
    _flush_task: Optional[asyncio.Task[Any]] = None

    @classmethod
    def get_queue(cls) -> asyncio.Queue[Any]:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if cls._queue is None:
                cls._queue = asyncio.Queue(maxsize=5000)
            return cls._queue

        q = cls._queues.get(loop)
        if q is None:
            q = asyncio.Queue(maxsize=5000)
            cls._queues[loop] = q
        task = cls._flush_tasks.get(loop)
        if task is None or task.done():
            task = loop.create_task(_flush_token_usage_worker(q))
            cls._flush_tasks[loop] = task
        cls._queue = q
        cls._flush_task = task
        return q

    @classmethod
    async def flush_and_stop(cls, timeout: float = 5.0) -> int:
        """Drain queued token logs for the active loop and cleanly stop the worker."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            cls.reset()
            return 0

        task = cls._flush_tasks.pop(loop, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                async with asyncio.timeout(timeout):
                    await task
            except asyncio.CancelledError, TimeoutError:
                pass

        q = cls._queues.pop(loop, None)
        if cls._queue is q:
            cls._queue = None
        if cls._flush_task is task:
            cls._flush_task = None
        if q is None:
            return 0
        return await _drain_queue_to_db(q)

    @classmethod
    def reset(cls) -> None:
        for task in list(cls._flush_tasks.values()):
            if not task.done():
                task.cancel()
        cls._flush_tasks.clear()
        cls._queues.clear()
        if cls._flush_task and not cls._flush_task.done():
            cls._flush_task.cancel()
        cls._flush_task = None
        cls._queue = None


def _get_token_usage_queue() -> asyncio.Queue[Any]:
    return TokenFlushWorkerRuntime.get_queue()


async def _drain_queue_to_db(q: asyncio.Queue[Any]) -> int:
    batch: list[Any] = []
    while not q.empty():
        try:
            batch.append(q.get_nowait())
            q.task_done()
        except asyncio.QueueEmpty:
            break
    if not batch:
        return 0
    try:
        from monika.infrastructure.database.db import get_session

        async with get_session() as s:
            s.add_all(batch)
            await s.commit()
    except Exception as exc:
        logger.debug(f"[TokenFlushWorker] Shutdown drain non-fatal error: {exc}")
    return len(batch)


async def _flush_token_usage_worker(q: Optional[asyncio.Queue[Any]] = None) -> None:
    """Background worker coalescing token usage records and flushing every 5s or 20 items."""
    target_q = q or _get_token_usage_queue()
    try:
        while True:
            try:
                batch = []
                try:
                    item = await asyncio.wait_for(target_q.get(), timeout=5.0)
                    batch.append(item)
                    target_q.task_done()
                except asyncio.TimeoutError:
                    continue

                while len(batch) < 20 and not target_q.empty():
                    try:
                        item = target_q.get_nowait()
                        batch.append(item)
                        target_q.task_done()
                    except asyncio.QueueEmpty:
                        break

                if batch:
                    from monika.infrastructure.database.db import get_session

                    async with get_session() as s:
                        s.add_all(batch)
                        await s.commit()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[TokenFlushWorker] Coalesced write non-fatal error: {e}")
                await asyncio.sleep(1.0)
    finally:
        if not target_q.empty():
            await _drain_queue_to_db(target_q)
