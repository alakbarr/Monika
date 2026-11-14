"""
Test suite for ProgressiveToolRegistry discovery, ToolSpillStorage, and CSV Market Data.
"""

import os
import pytest
from pathlib import Path
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.tool_spill import ToolSpillStorage, truncate_head_tail


def test_progressive_tool_registry_discovery_and_describe():
    registry = ProgressiveToolRegistry()

    core = registry.get_core_schemas(stage="stage2")
    core_names = {t["name"] for t in core}
    assert "submit_asset_analysis" in core_names
    assert "calculate_position_size" in core_names

    results = registry.search_tools("institutional commitments of traders")
    assert len(results) > 0
    assert any(r["name"] == "get_cot_report" for r in results)

    crypto_results = registry.search_tools("funding rate")
    assert len(crypto_results) > 0

    desc = registry.describe_tool("get_cot_report")
    assert desc is not None
    assert desc["name"] == "get_cot_report"
    assert "input_schema" in desc


def test_tool_spill_storage(tmp_path):
    storage = ToolSpillStorage(spill_dir=tmp_path)

    # Short output: no spill
    short_text = "Price at 1.0850, RSI 55."
    spilled, res = storage.maybe_spill("test_tool", "call_1", short_text, threshold_chars=100)
    assert spilled is False
    assert res == short_text

    # Long output: should spill
    long_text = "A" * 500
    spilled2, res2 = storage.maybe_spill("test_tool", "call_2", long_text, threshold_chars=100, preview_chars=50)
    assert spilled2 is True
    assert "<persisted-output>" in res2
    assert "Full output saved to:" in res2

    # Truncate head tail
    head_tail = truncate_head_tail("START" + ("X" * 100) + "END", max_chars=20, head_pct=0.4)
    assert "OUTPUT TRUNCATED" in head_tail
    assert head_tail.startswith("START")
