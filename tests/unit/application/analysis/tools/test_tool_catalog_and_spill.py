"""
Test suite for ProgressiveToolRegistry discovery, ToolSpillStorage, and CSV Market Data.
"""

import os
import pytest
from pathlib import Path
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry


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
