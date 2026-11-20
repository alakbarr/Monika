"""Domain-level hook ports decoupling infrastructure/llm and providers from application implementations."""

from __future__ import annotations

import threading
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

PseudoToolParserFn = Callable[[str, Optional[Set[str]], Optional[str]], List[Dict[str, Any]]]
PluginHookEmitterFn = Callable[..., Awaitable[None]]
PromptSectionFormatterFn = Callable[[Any, Dict[str, Any]], Any]
ContextFactExtractorFn = Callable[[List[Dict[str, Any]], str], List[str]]
PromptRoleCompilerFn = Callable[..., str]


class LlmHooksRegistry:
    """Process-wide registry for application-level LLM hooks injected at bootstrap."""

    _lock: threading.RLock = threading.RLock()
    pseudo_tool_parser: Optional[PseudoToolParserFn] = None
    plugin_hook_emitter: Optional[PluginHookEmitterFn] = None
    prompt_section_formatter: Optional[PromptSectionFormatterFn] = None
    context_fact_extractor: Optional[ContextFactExtractorFn] = None
    prompt_role_compiler: Optional[PromptRoleCompilerFn] = None


def register_pseudo_tool_parser(fn: Optional[PseudoToolParserFn]) -> None:
    with LlmHooksRegistry._lock:
        LlmHooksRegistry.pseudo_tool_parser = fn


def get_pseudo_tool_parser() -> Optional[PseudoToolParserFn]:
    with LlmHooksRegistry._lock:
        return LlmHooksRegistry.pseudo_tool_parser


def register_llm_plugin_hook_emitter(fn: Optional[PluginHookEmitterFn]) -> None:
    with LlmHooksRegistry._lock:
        LlmHooksRegistry.plugin_hook_emitter = fn


def get_llm_plugin_hook_emitter() -> Optional[PluginHookEmitterFn]:
    with LlmHooksRegistry._lock:
        return LlmHooksRegistry.plugin_hook_emitter


def register_prompt_section_formatter(fn: Optional[PromptSectionFormatterFn]) -> None:
    with LlmHooksRegistry._lock:
        LlmHooksRegistry.prompt_section_formatter = fn


def get_prompt_section_formatter() -> Optional[PromptSectionFormatterFn]:
    with LlmHooksRegistry._lock:
        return LlmHooksRegistry.prompt_section_formatter


def register_context_fact_extractor(fn: Optional[ContextFactExtractorFn]) -> None:
    with LlmHooksRegistry._lock:
        LlmHooksRegistry.context_fact_extractor = fn


def get_context_fact_extractor() -> Optional[ContextFactExtractorFn]:
    with LlmHooksRegistry._lock:
        return LlmHooksRegistry.context_fact_extractor


def register_prompt_role_compiler(fn: Optional[PromptRoleCompilerFn]) -> None:
    with LlmHooksRegistry._lock:
        LlmHooksRegistry.prompt_role_compiler = fn


def get_prompt_role_compiler() -> Optional[PromptRoleCompilerFn]:
    with LlmHooksRegistry._lock:
        return LlmHooksRegistry.prompt_role_compiler


__all__ = [
    "ContextFactExtractorFn",
    "LlmHooksRegistry",
    "PluginHookEmitterFn",
    "PromptRoleCompilerFn",
    "PromptSectionFormatterFn",
    "PseudoToolParserFn",
    "get_context_fact_extractor",
    "get_llm_plugin_hook_emitter",
    "get_prompt_role_compiler",
    "get_prompt_section_formatter",
    "get_pseudo_tool_parser",
    "register_context_fact_extractor",
    "register_llm_plugin_hook_emitter",
    "register_prompt_role_compiler",
    "register_prompt_section_formatter",
    "register_pseudo_tool_parser",
]
