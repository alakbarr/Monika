"""
Instruction File Byte-Budgeting & UTF-8 Slicing Engine.
Prevents context window saturation from unbounded workspace guidelines, AGENTS.md,
or system prompts by enforcing deterministic byte budgets with multibyte-safe UTF-8 slicing
and hierarchical ancestor pruning.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.LLM.InstructionBudgeter")

DEFAULT_INSTRUCTION_BYTE_BUDGET = 24_576  # ~6,000 tokens max for full instruction scaffold


@dataclass
class BudgetedInstructionFile:
    path: str
    content: str
    original_bytes: int
    retained_bytes: int
    is_truncated: bool = False
    is_omitted: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


class InstructionBudgeter:
    """
    Enforces deterministic byte budgets on instruction and context files.
    Applies hierarchical prioritization (specific child directory rules take precedence over broader ancestors)
    and binary-search UTF-8 truncation.
    """

    @staticmethod
    def truncate_to_byte_budget_utf8(text: str, max_bytes: int) -> Tuple[str, bool]:
        """
        Safely truncates string to fit strictly within max_bytes (including omission notice)
        without splitting UTF-8 multibyte characters.
        Returns: (truncated_text, was_truncated)
        """
        if not text:
            return "", False
        if max_bytes <= 0:
            return "", True

        encoded = text.encode("utf-8")
        if len(encoded) <= max_bytes:
            return text, False

        # Reserve worst-case omission notice bytes BEFORE slicing content so total <= max_bytes
        worst_notice = f"\n\n[... Remaining {len(encoded)} bytes omitted by instruction budget ...]"
        notice_reserve = len(worst_notice.encode("utf-8"))
        if max_bytes <= notice_reserve:
            # Tiny budget cannot even fit the full notice; emit a strict bounded marker or empty
            short_notice = "[... omitted ...]"
            short_bytes = short_notice.encode("utf-8")
            if max_bytes >= len(short_bytes):
                return short_notice, True
            return "", True

        content_budget = max_bytes - notice_reserve
        truncated_bytes = encoded[:content_budget]
        safe_text = truncated_bytes.decode("utf-8", errors="ignore")

        # Trim trailing incomplete line if practical to avoid dangling tokens
        last_nl = safe_text.rfind("\n")
        if last_nl > int(len(safe_text) * 0.75):
            safe_text = safe_text[:last_nl]

        omitted = max(1, len(encoded) - len(safe_text.encode("utf-8")))
        notice = f"\n\n[... Remaining {omitted} bytes omitted by instruction budget ...]"
        result = safe_text + notice
        if len(result.encode("utf-8")) > max_bytes:
            excess = len(result.encode("utf-8")) - max_bytes
            trimmed_budget = max(0, len(safe_text.encode("utf-8")) - excess)
            safe_text = safe_text.encode("utf-8")[:trimmed_budget].decode("utf-8", errors="ignore")
            result = safe_text + notice
        return result, True

    @classmethod
    def budget_instruction_files(
        cls,
        files: List[Dict[str, str]],
        max_bytes: int = DEFAULT_INSTRUCTION_BYTE_BUDGET,
    ) -> List[BudgetedInstructionFile]:
        """
        Budgets a list of instruction files (ordered from broadest ancestor to most specific child).
        Prioritizes the most specific files (tail), pruning or omitting broader ancestors (head) if budget is tight.
        """
        if not files:
            return []

        # Analyze initial sizes
        parsed: List[BudgetedInstructionFile] = []
        for f in files:
            p = f.get("path", "instruction.md")
            c = f.get("content", "")
            b = len(c.encode("utf-8"))
            parsed.append(
                BudgetedInstructionFile(
                    path=p,
                    content=c,
                    original_bytes=b,
                    retained_bytes=b,
                )
            )

        total_bytes = sum(item.original_bytes for item in parsed)
        if total_bytes <= max_bytes:
            return parsed

        logger.info(
            f"[InstructionBudgeter] Instruction set ({total_bytes} bytes) exceeds budget ({max_bytes} bytes). "
            f"Applying hierarchical budgeting..."
        )

        # Reverse walk: allocate budget starting from the most specific file (last) backwards
        allocated: List[BudgetedInstructionFile] = []
        remaining_budget = max_bytes

        for item in reversed(parsed):
            if remaining_budget <= 0:
                # Budget exhausted: omit broader ancestor completely
                allocated.append(
                    BudgetedInstructionFile(
                        path=item.path,
                        content="",
                        original_bytes=item.original_bytes,
                        retained_bytes=0,
                        is_truncated=False,
                        is_omitted=True,
                    )
                )
                continue

            if item.original_bytes <= remaining_budget:
                allocated.append(item)
                remaining_budget -= item.original_bytes
            else:
                # Partially allocate remaining budget to this file
                trunc_text, was_trunc = cls.truncate_to_byte_budget_utf8(item.content, remaining_budget)
                allocated_bytes = len(trunc_text.encode("utf-8"))
                allocated.append(
                    BudgetedInstructionFile(
                        path=item.path,
                        content=trunc_text,
                        original_bytes=item.original_bytes,
                        retained_bytes=allocated_bytes,
                        is_truncated=was_trunc,
                        is_omitted=False,
                    )
                )
                remaining_budget = 0

        # Restore original order (broadest to specific)
        allocated.reverse()
        return allocated

    @classmethod
    def render_budgeted_instructions(
        cls,
        files: List[Dict[str, str]],
        max_bytes: int = DEFAULT_INSTRUCTION_BYTE_BUDGET,
    ) -> str:
        """Renders budgeted instruction files into structured XML blocks."""
        budgeted = cls.budget_instruction_files(files, max_bytes=max_bytes)
        sections = []
        for b in budgeted:
            if b.is_omitted:
                sections.append(
                    f'<project_instructions path="{b.path}" status="omitted_for_budget">\n'
                    f"[Ancestor instructions omitted to preserve context budget for specific project instructions]\n"
                    f"</project_instructions>"
                )
            elif b.content:
                status_attr = ' status="truncated"' if b.is_truncated else ""
                sections.append(
                    f'<project_instructions path="{b.path}"{status_attr}>\n{b.content}\n</project_instructions>'
                )

        return "\n\n".join(sections)
