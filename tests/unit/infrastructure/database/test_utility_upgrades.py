import pytest
from monika.infrastructure.database.models import CycleEventRecord
from monika.application.analysis.tools.base_handler import DisaggregatedToolResult


def test_cycle_event_model():
    event = CycleEventRecord(
        cycle_id="cycle_20260921_1900",
        sequence=1,
        event_type="macro_bias_assessed",
        payload={"bias": "BULLISH", "confidence": 0.85, "reason": "DXY weakening"},
    )
    assert event.cycle_id == "cycle_20260921_1900"
    assert event.sequence == 1
    assert event.event_type == "macro_bias_assessed"
    assert event.payload["bias"] == "BULLISH"


def test_disaggregated_tool_result():
    res = DisaggregatedToolResult(
        content="ATR14 is 0.0045, Trend is Bullish",
        details={"atr_14": 0.0045, "raw_candles": [{"c": 1.085}, {"c": 1.086}]},
    )
    assert "ATR14 is 0.0045" in res.content
    assert res.details["atr_14"] == 0.0045
    assert len(res.details["raw_candles"]) == 2
