# ==============================================================================
# Package: monika.application.analysis.prompt
# File: prompt_section_registry.py
# ==============================================================================

"""
Order-Indexed Prompt Section Registry & Dynamic Runtime Context Engine.
Provides deterministic prompt section assembly and dynamic runtime context delta tracking:
  - Surface Node 0 (Static System Prompt): Assembled in deterministic slot order (-1000 to 10200)
    for 100% KV-cache hit across provider backends.
  - Dynamic Runtime Context Delta: Evaluates volatile environment facts (cwd, sandbox, approval, goal)
    and emits user-role context updates only when facts change (delta hash tracking).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from monika.core.container import (
    ContainerSingletonMeta,
    get_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("TradingAgent.Prompt.SectionRegistry")


class PromptSectionOrder:
    """Canonical slot orders for static system prompt sections."""

    HARNESS_IDENTITY = -1000
    CORE_PERSONA = 0
    MECHANICAL_FORTRESS = 500
    CODING_DISCIPLINE = 600
    PLAN_MODE_POLICY = 700
    PTC_RUNTIME = 800
    TOOL_DEFINITIONS = 1000
    SKILL_INDEX = 2000
    STRUCTURED_OUTPUTS = 9000
    PERSONA_EPILOGUE = 10200


class DynamicContextOrder:
    """Canonical slot orders for dynamic runtime context items."""

    WORKING_DIRECTORY = 100
    SANDBOX_POLICY = 110
    APPROVAL_POLICY = 120
    ACTIVE_GOAL = 130
    PORTFOLIO_RISK_LIMITS = 140
    TARGET_ASSET_PARAMS = 150
    VOLATILE_TIME_EQUITY = 160
    ACTIVE_TODOS = 170


_VALID_LEGACY_POSITIONS = frozenset({"before_instructions", "after_memory", "system_append"})
_LEGACY_DEFAULT_MAX_CHARS = 4000


@dataclass(frozen=True)
class RegisteredSection:
    name: str
    order: int
    provider: Callable[..., str]
    position: str = "after_memory"
    max_chars: int = _LEGACY_DEFAULT_MAX_CHARS
    plugin_id: str = ""
    accepts_context: bool = False


class PromptSectionRegistry(metaclass=ContainerSingletonMeta):
    """
    Coordinates static prompt section compilation, dynamic context delta emission,
    and legacy plugin prompt section compatibility.
    """

    _singleton_key = "singleton:prompt_section_registry"
    _singleton_catalog = True

    def __init__(self):
        self._static_sections: Dict[str, RegisteredSection] = {}
        self._dynamic_contexts: Dict[str, RegisteredSection] = {}
        self._sections: Dict[str, RegisteredSection] = {}

    @classmethod
    def get_instance(cls) -> "PromptSectionRegistry":
        return resolve_container_singleton(cls._singleton_key, cls, catalog=True)

    @classmethod
    def reset(cls) -> None:
        existing = get_container_singleton(cls._singleton_key, catalog=True)
        if existing is not None:
            existing._static_sections.clear()
            existing._dynamic_contexts.clear()
            existing._sections.clear()

    def register(
        self,
        section_id: str,
        content: Union[str, Callable[..., str]],
        position: str = "after_memory",
        max_chars: int = _LEGACY_DEFAULT_MAX_CHARS,
        plugin_id: str = "",
    ) -> bool:
        """Legacy-compatible plugin registration API mapped cleanly into PromptSectionRegistry."""
        clean_id = section_id.strip().lower()
        if not clean_id:
            logger.warning("Rejected prompt section with empty ID.")
            return False
        if position not in _VALID_LEGACY_POSITIONS:
            logger.warning(f"Invalid position '{position}' for section '{clean_id}'. Defaulting to 'after_memory'.")
            position = "after_memory"

        accepts_context = False
        if callable(content):
            import inspect

            accepts_context = len(inspect.signature(content).parameters) > 0
            provider: Callable[..., str] = content
        else:
            text_val = str(content)
            provider = lambda _ctx=None, _t=text_val: _t

        order_map = {
            "before_instructions": PromptSectionOrder.HARNESS_IDENTITY + 100,
            "after_memory": PromptSectionOrder.SKILL_INDEX + 100,
            "system_append": PromptSectionOrder.PERSONA_EPILOGUE + 100,
        }
        sec = RegisteredSection(
            name=clean_id,
            order=order_map[position],
            provider=provider,
            position=position,
            max_chars=max_chars,
            plugin_id=plugin_id,
            accepts_context=accepts_context,
        )
        self._sections[clean_id] = sec
        return True

    def unregister(self, section_id: str) -> bool:
        clean_id = section_id.strip().lower()
        return self._sections.pop(clean_id, None) is not None

    def get_rendered_sections(
        self,
        position: Optional[str] = None,
        context: Optional[Mapping[str, Any]] = None,
    ) -> List[str]:
        ctx = context or {}
        rendered: List[str] = []
        for s in self._sections.values():
            if position and s.position != position:
                continue
            try:
                text = str(s.provider(ctx) if s.accepts_context else s.provider())
                if len(text) > s.max_chars:
                    text = text[: s.max_chars] + "… [section truncated]"
                cleaned = text.strip()
                if cleaned:
                    rendered.append(cleaned)
            except Exception as e:
                logger.error(f"[PromptSectionRegistry] Failed rendering section '{s.name}': {e}")
        return rendered

    def get_sections(self, position: Optional[str] = None) -> List[str]:
        return self.get_rendered_sections(position=position)

    def render_prefix(self, context: Optional[Mapping[str, Any]] = None) -> str:
        return "\n\n".join(self.get_rendered_sections("before_instructions", context))

    def format_full_prompt(
        self,
        base_prompt: str,
        context: Optional[Mapping[str, Any]] = None,
    ) -> str:
        before = self.get_rendered_sections("before_instructions", context)
        after_mem = self.get_rendered_sections("after_memory", context)
        append = self.get_rendered_sections("system_append", context)
        parts: List[str] = []
        if before:
            parts.append("\n\n".join(before))
        if base_prompt:
            parts.append(base_prompt)
        if after_mem:
            parts.append("\n\n".join(after_mem))
        if append:
            parts.append("\n\n".join(append))
        return "\n\n".join(parts)

    def register_static_section(self, name: str, order: int, provider: Callable[[], str]) -> None:
        """Registers a static prompt section associated with a deterministic slot order."""
        self._static_sections[name] = RegisteredSection(name=name, order=order, provider=provider)

    def unregister_static_section(self, name: str) -> bool:
        """Removes a static prompt section by name."""
        return self._static_sections.pop(name, None) is not None

    def register_dynamic_context(self, name: str, order: int, provider: Callable[[], str]) -> None:
        """Registers a dynamic runtime context provider."""
        self._dynamic_contexts[name] = RegisteredSection(name=name, order=order, provider=provider)

    def unregister_dynamic_context(self, name: str) -> bool:
        """Removes a dynamic context provider by name."""
        return self._dynamic_contexts.pop(name, None) is not None

    def assemble_static_prompt(self) -> str:
        """
        Compiles Surface Node 0 (static system prompt) by sorting sections by order.
        Output is deterministic and invariant across turns to maximize KV-cache reuse.
        """
        sorted_sections = sorted(self._static_sections.values(), key=lambda s: s.order)
        rendered_blocks: List[str] = []
        for s in sorted_sections:
            try:
                content = s.provider()
                if content and content.strip():
                    rendered_blocks.append(content.strip())
            except Exception as e:
                logger.warning(f"[PromptSectionRegistry] Failed to render section '{s.name}': {e}")
        return "\n\n".join(rendered_blocks)

    def assemble_dynamic_context_delta(self, last_emitted_hash: Optional[str] = None) -> Tuple[Optional[str], str]:
        """
        Compiles dynamic runtime context.
        Returns (content, current_hash). If content matches last_emitted_hash, returns (None, current_hash).
        """
        sorted_contexts = sorted(self._dynamic_contexts.values(), key=lambda c: c.order)
        rendered_lines: List[str] = []
        for c in sorted_contexts:
            try:
                content = c.provider()
                if content and content.strip():
                    rendered_lines.append(content.strip())
            except Exception as e:
                logger.warning(f"[PromptSectionRegistry] Failed to render context '{c.name}': {e}")

        combined_text = "\n".join(rendered_lines)
        current_hash = hashlib.sha256(combined_text.encode("utf-8")).hexdigest()

        if current_hash == last_emitted_hash:
            return None, current_hash

        wrapper = f'<runtime_context_delta hash="{current_hash[:8]}">\n{combined_text}\n</runtime_context_delta>'
        return wrapper, current_hash


def get_prompt_section_registry() -> PromptSectionRegistry:
    """Return process singleton PromptSectionRegistry."""
    return PromptSectionRegistry.get_instance()


prompt_section_registry: PromptSectionRegistry = PromptSectionRegistry.get_instance()
