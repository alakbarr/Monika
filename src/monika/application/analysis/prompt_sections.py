"""Compatibility adapter re-exporting unified PromptSectionRegistry from prompt.prompt_section_registry."""

from __future__ import annotations

from monika.application.analysis.prompt.prompt_section_registry import (
    PromptSectionRegistry,
    get_prompt_section_registry,
    prompt_section_registry,
)

__all__ = [
    "PromptSectionRegistry",
    "get_prompt_section_registry",
    "prompt_section_registry",
]
