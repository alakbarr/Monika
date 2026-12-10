"""Phase 2 tests: role primary resolution, SSoT ADR/Equilibrium alignment, Stage 1 core skills, and caveman exclusion."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prompt.prompt_agentic_builders import (
    build_stage1_agentic_prompt,
    build_stage2_agentic_prompt,
)
from monika.application.analysis.prompt.prompt_assembler import PromptAssembler
from monika.application.analysis.prompt.prompt_sections import (
    _COMPACT_STAGE1_SKILLS,
    _resolve_stage_skill_config,
)
from monika.application.analysis.stages.per_asset.context_builder import ContextBuilder
from monika.application.analysis.tools.executor import ToolExecutor
from monika.core.config.risk_defaults import (
    DEFAULT_INTRADAY_TP_MAX_ADR_PCT,
    DEFAULT_INTRADAY_TP_MIN_ADR_PCT,
)


def test_resolve_stage_skill_config_reads_primary_slot_and_strips_caveman_for_trading_roles() -> None:
    settings = {
        "llm": {
            "task_roles": {
                "stage1_fundamental": {"primary": "meta/llama-3.1-8b-instruct:free"},
            }
        }
    }
    skills, prog, max_tok = _resolve_stage_skill_config(
        settings,
        "stage1_fundamental",
        ["macro_analysis_framework", "central_banks_framework", "caveman_mode"],
        _COMPACT_STAGE1_SKILLS,
    )
    assert prog is True
    assert max_tok == 4500
    assert "caveman_mode" not in skills
    assert "risk_management_principles" not in _COMPACT_STAGE1_SKILLS


def test_stage1_and_stage2_never_inject_caveman_and_harmonize_ssot() -> None:
    settings = {
        "trading": {
            "caveman_mode": True,
            "auto_execute_min_confluence": 13,
            "risk": {"min_rr_ratio": 1.65},
        }
    }
    sys1, _ = build_stage1_agentic_prompt(settings=settings)
    assert "CAVEMAN MODE" not in sys1
    assert "Macro Analysis Framework" in sys1 or "MACRO" in sys1.upper()

    sys2, usr2 = build_stage2_agentic_prompt(
        settings=settings,
        symbol="XAUUSD",
        effective_threshold=13,
        min_rr_ratio=1.65,
    )
    assert "[40%, 90%]" in sys2
    assert "[50%, 80%]" not in sys2
    assert "Discount <= 0.38" in usr2 and "Premium >= 0.62" in usr2
    assert "Effective Confluence Threshold: 13/20" in usr2
    assert "Minimum R:R Ratio: 1.65" in usr2

    assembler = PromptAssembler(settings)
    t1, t2, t3 = assembler.assemble_stage1_tiers()
    assert DEFAULT_INTRADAY_TP_MIN_ADR_PCT == 0.40
    assert DEFAULT_INTRADAY_TP_MAX_ADR_PCT == 0.90
    assert "RISK MANAGEMENT" not in t3.upper()

    cb = ContextBuilder(settings)
    sys_tup, err = cb._compose_stage2_system_prompt("US100", "", 13, "guide")
    assert err is None
    assert isinstance(sys_tup, tuple)
    assert "0.38 < pos < 0.62" in sys_tup[0]


@pytest.mark.asyncio
async def test_executor_skips_caveman_compression_on_trading_reasoning() -> None:
    payload = {"symbol": "XAUUSD", "price": 2650.1234, "detailed_notes": "Keep exact precision and full context"}
    ex_trade = ToolExecutor(
        session=SimpleNamespace(rollback=AsyncMock()),
        settings={"trading": {"caveman_mode": True}},
        symbol="XAUUSD",
    )
    ex_trade._tool_custom_trade = AsyncMock(return_value=dict(payload))
    res_trade = await ex_trade.execute("custom_trade", {})
    assert res_trade["detailed_notes"] == payload["detailed_notes"]
