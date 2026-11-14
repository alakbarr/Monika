"""Prompt Assembly and Engineering Engine."""

from .prompt_assembler import (
    CANONICAL_GENERAL_CONSTITUTION,
    CANONICAL_TRADING_CONSTITUTION,
    MANDATORY_RULES,
    STAGE1_TIER1,
    STAGE2_TIER1,
    STAGE2_TIER1_TEMPLATE,
    STAGE2_TOOL_STUBS,
    TIER2_TOOL_STUBS,
    PromptAssembler,
    _flatten_system_prompt,
    _split_memory,
    get_canonical_constitution,
)
from .prompt_compiler import (
    FourBlockCompiledPrompt,
    PromptCompiler,
    PromptSSoTParameters,
    compile_four_block_prompt,
    quarantine_volatile_context,
    render_ssot_parameter_block,
    resolve_prompt_ssot_params,
)
from .risk_contract import RiskContract, build_risk_contract

__all__ = [
    "CANONICAL_GENERAL_CONSTITUTION",
    "CANONICAL_TRADING_CONSTITUTION",
    "FourBlockCompiledPrompt",
    "PromptAssembler",
    "PromptCompiler",
    "PromptSSoTParameters",
    "STAGE1_TIER1",
    "STAGE2_TIER1",
    "STAGE2_TIER1_TEMPLATE",
    "STAGE2_TOOL_STUBS",
    "MANDATORY_RULES",
    "TIER2_TOOL_STUBS",
    "RiskContract",
    "build_risk_contract",
    "compile_four_block_prompt",
    "get_canonical_constitution",
    "quarantine_volatile_context",
    "render_ssot_parameter_block",
    "resolve_prompt_ssot_params",
    "_flatten_system_prompt",
    "_split_memory",
]
