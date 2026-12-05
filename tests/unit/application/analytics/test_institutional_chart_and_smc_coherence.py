"""Regression tests for Pillar 4: OB Mitigation Retention, Chart v2 Institutional Coherence & Vision Gate."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.harness.tool_scheduler import (
    _VISUAL_FILE_TOOL_NAMES,
    ToolCallOutcome,
    extract_media_blocks_from_tool_result,
)
from monika.application.analysis.tools.handlers.market_data_handlers import charts as md_charts
from monika.application.analytics._institutional_chart_renderer import (
    AnnotatedChartBuffer,
    _GutterLabel,
    _place_non_overlapping_labels,
)
from monika.application.analytics.chart_generator import generate_candlestick_chart, generate_smc_candlestick_chart
from monika.domain.indicators.classic import compute_moving_averages
from monika.domain.indicators.smc.order_blocks import OrderBlockData, find_order_blocks


def _make_ohlcv(n: int = 300, *, base_price: float = 3800.0, drop_tail: bool = False) -> list[dict]:
    t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    rows: list[dict] = []
    px = base_price
    for i in range(n):
        step = -4.2 if (drop_tail and i >= n - 25) else (0.9 if i % 3 != 0 else -0.6)
        o = px
        c = px + step
        hi = max(o, c) + 1.5
        lo = min(o, c) - 1.4
        rows.append(
            {
                "timestamp": t0 + timedelta(hours=i),
                "open": round(o, 2),
                "high": round(hi, 2),
                "low": round(lo, 2),
                "close": round(c, 2),
                "volume": 1000.0 + (i % 7) * 150.0,
            }
        )
        px = c
    return rows


def test_find_order_blocks_retains_newly_mitigated_existing_obs_beyond_slice_4() -> None:
    rows = _make_ohlcv(80, base_price=3910.0, drop_tail=True)
    df = pd.DataFrame(rows).set_index("timestamp")
    df.index = pd.DatetimeIndex(df.index)
    t_old = rows[0]["timestamp"]

    # Create 6 ALREADY-mitigated OBs + 1 old UNMITIGATED Bull OB at 3870-3887 (midpoint 3878.5)
    # Tail drops cleanly below 3878.5, so this existing OB becomes mitigated!
    existing = [
        OrderBlockData(
            symbol="XAUUSD",
            timeframe="H1",
            direction="bearish",
            price_high=3950.0 + i,
            price_low=3945.0 + i,
            formed_at=t_old - timedelta(hours=10 + i),
            mitigated_at=t_old - timedelta(hours=5 + i),
        )
        for i in range(6)
    ]
    target_ob = OrderBlockData(
        symbol="XAUUSD",
        timeframe="H1",
        direction="bullish",
        price_high=3887.0,
        price_low=3870.0,
        formed_at=t_old - timedelta(hours=20),
        mitigated_at=None,
    )
    existing.append(target_ob)

    res = find_order_blocks(df, "XAUUSD", "H1", existing_obs=existing)
    matched = [ob for ob in res if abs(ob.price_high - 3887.0) < 0.01 and abs(ob.price_low - 3870.0) < 0.01]
    assert len(matched) == 1
    assert matched[0].mitigated_at is not None  # Never stranded as zombie unmitigated Bull OB!


def test_two_pass_gutter_label_placement_prevents_vertical_overlap() -> None:
    # Clustered zone labels exceeding max_slots + top overflow pull-down + bottom clamp
    cands = [
        _GutterLabel(target_y=3799.8, text="Bear OB 1", color="#EF5350"),
        _GutterLabel(target_y=3800.0, text="Bear FVG 1", color="#FF9100"),
        _GutterLabel(target_y=3800.1, text="Bull OB 1", color="#26A69A"),
        _GutterLabel(target_y=3800.2, text="Bull FVG 1", color="#00BFA5"),
        _GutterLabel(target_y=3809.5, text="Bear OB 2", color="#EF5350"),
        _GutterLabel(target_y=3809.9, text="Bear OB 3", color="#EF5350"),
    ]
    min_gap = 2.0
    placed = _place_non_overlapping_labels(cands, y_bot=3790.0, y_top=3810.0, min_gap=min_gap)
    ys = [y for _, y in placed]
    assert all(ys[i] - ys[i - 1] >= min_gap - 1e-6 for i in range(1, len(ys)))
    assert all(3790.0 - 1e-6 <= y <= 3810.0 + 1e-6 for y in ys)

    # Overflow max_slots branch
    tight = [_GutterLabel(target_y=3790.1 + i * 0.1, text=f"L{i}", color="#fff") for i in range(6)]
    placed_tight = _place_non_overlapping_labels(tight, y_bot=3790.0, y_top=3795.0, min_gap=1.8)
    assert len(placed_tight) == 2

    # Force backward pull-down with exact clamping
    back_push = _place_non_overlapping_labels(
        [_GutterLabel(target_y=3799.8, text="A", color="#fff"), _GutterLabel(target_y=3799.9, text="B", color="#fff")],
        y_bot=3790.0,
        y_top=3800.0,
        min_gap=4.0,
    )
    assert back_push[-1][1] == 3800.0 and back_push[0][1] == 3796.0


def test_chart_v2_institutional_manifest_caption_and_ema_parity() -> None:
    warmup = _make_ohlcv(280, base_price=3750.0)
    visible = warmup[-80:]

    # Canonical EMA verification
    mas = compute_moving_averages(
        pd.Series([float(r["close"]) for r in warmup], dtype=float),
        sma_periods=(),
        ema_periods=(20, 50, 200),
    )
    assert len(mas["EMA_200"].dropna()) >= 80

    buf, _ = generate_smc_candlestick_chart(
        visible,
        symbol="XAUUSD",
        timeframe="H4",
        fvg_list=[
            {"top": 3825.0, "bottom": 3818.0, "direction": "bullish", "formed_at": visible[30]["timestamp"]},
            {
                "top": 3860.0,
                "bottom": 3852.0,
                "direction": "bearish",
                "formed_at": visible[50]["timestamp"].replace(tzinfo=None),
            },
            {"top": 0.0, "bottom": 0.0, "direction": "bullish"},
        ],
        order_blocks=[
            {"high": 3810.0, "low": 3802.0, "direction": "bullish", "formed_at": visible[20]["timestamp"]},
            {"high": 3812.0, "low": 3804.0, "direction": "bullish", "formed_at": pd.NaT},
            {"high": 3814.0, "low": 3806.0, "direction": "bullish"},
            {"high": 3816.0, "low": 3808.0, "direction": "bullish"},  # 4th bull OB capped at 3
            {"high": 3875.0, "low": 3866.0, "direction": "bearish", "formed_at": visible[60]["timestamp"]},
            {"high": 3878.0, "low": 3870.0, "direction": "bearish", "formed_at": visible[79]["timestamp"]},
            {
                "high": 3882.0,
                "low": 3874.0,
                "direction": "bearish",
                "formed_at": visible[5]["timestamp"] - timedelta(hours=5),
            },
            {"high": 3885.0, "low": 3877.0, "direction": "bearish"},  # 4th bear OB capped at 3
            {"high": 0.0, "low": 0.0, "direction": "bullish"},
        ],
        swing_points=[
            {"type": "high", "price": 3875.0, "timestamp": visible[60]["timestamp"]},
            {"type": "low", "price": 3800.0, "time": visible[20]["timestamp"] + timedelta(minutes=15)},
            {"type": "low", "price": 0.0, "time": visible[20]["timestamp"]},
        ],
        structure_breaks=[
            {"type": "BOS", "direction": "bullish", "price": 3840.0, "formed_at": visible[55]["timestamp"]},
            {"type": "CHoCH", "direction": "bearish", "price": 0.0},
        ],
        volume_profile={"poc": 3832.0, "vah": 3848.0, "val": 3815.0},
        show_ma=(20, 50, 200),
        ema_warmup_ohlcv=warmup,
        save_to_disk=False,
    )
    assert isinstance(buf, AnnotatedChartBuffer)
    assert isinstance(buf, io.BytesIO)
    assert buf.getvalue()[:4] == b"\x89PNG"
    assert buf.manifest["candles_plotted"] == 80
    assert buf.manifest["emas_plotted"] == [20, 50, 200]
    assert len(buf.manifest["rendered_obs"]) == 6
    assert len(buf.manifest["rendered_fvgs"]) == 2
    assert len(buf.manifest["rendered_structure_breaks"]) == 1
    assert buf.manifest["rendered_swings_count"] == 2
    assert "Demand" in buf.caption and "Supply" in buf.caption
    assert "Green boxes:" not in buf.caption

    c_buf = generate_candlestick_chart(visible, symbol="EURUSD", timeframe="H1", ema_warmup_ohlcv=warmup)
    assert c_buf.getvalue()[:4] == b"\x89PNG"


@pytest.mark.asyncio
async def test_get_chart_handler_multimodal_extract_and_vision_capability_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "get_chart" in _VISUAL_FILE_TOOL_NAMES
    warmup = _make_ohlcv(280, base_price=3750.0)
    bar_objs = [SimpleNamespace(**r) for r in reversed(warmup)]

    class StoreStub:
        async def list_ohlcv_bars(self, **_kw):
            return bar_objs

        async def list_fvg_zones(self, **_kw):
            return [
                SimpleNamespace(
                    gap_high=3825.0, gap_low=3818.0, direction="bullish", formed_at=warmup[-20]["timestamp"]
                )
            ]

        async def list_order_blocks(self, **_kw):
            return [
                SimpleNamespace(
                    price_high=3875.0, price_low=3866.0, direction="bearish", formed_at=warmup[-15]["timestamp"]
                )
            ]

        async def list_swing_points(self, **_kw):
            return [SimpleNamespace(price=3875.0, type="high", timestamp=warmup[-15]["timestamp"])]

        async def list_structure_breaks(self, **_kw):
            return [
                SimpleNamespace(type="CHoCH", direction="bearish", price=3840.0, formed_at=warmup[-10]["timestamp"])
            ]

    monkeypatch.setattr(md_charts, "_market_store", lambda: StoreStub())
    pending: dict = {}
    res = await md_charts.handle_get_chart(
        {"symbol": "XAUUSD", "timeframe": "H4", "candles": 80},
        executor=SimpleNamespace(_pending_charts=pending, session=object(), settings={}),
    )
    assert res["status"] == "ready"
    assert res["candles_plotted"] == 80
    assert res["rendered_manifest"]["emas_plotted"] == [20, 50, 200]
    assert res["image_data_uri"].startswith("data:image/png;base64,")

    cleaned, media_blocks = extract_media_blocks_from_tool_result(res, tool_name="get_chart")
    assert len(media_blocks) == 1
    assert cleaned["image_data_uri"] == "[image attached natively for multimodal inference]"

    def _run_processor(llm_client, settings=None):
        events: list = []
        surface = SimpleNamespace(append_event=lambda **kw: events.append(kw))
        harness = SimpleNamespace(
            llm_client=llm_client,
            settings=settings or {},
            tool_executor=SimpleNamespace(untrusted_content_ingested=False),
            stall_guard=SimpleNamespace(record_call=lambda *_a, **_kw: None),
            general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, content, **_kw: content),
        )
        ToolOutcomeProcessor.process_and_append_tool_outcomes(
            harness,
            outcomes=[ToolCallOutcome("c1", "get_chart", json.dumps(cleaned), media_blocks=media_blocks)],
            active_surface=surface,
            active_tools=[],
            active_tool_name_set=set(),
            dynamic_tool_schemas={},
            dynamic_promoted_lru=deque(),
            called_tools=set(),
            unpersisted_validation_failures=set(),
            mandatory_tool=None,
            turns=1,
            call_args_by_id={},
            max_tool_result_chars=4000,
            tool_calls_made=0,
            escalation_steps=0,
        )
        return events

    # Vision model attaches multimodal image block
    vis_events = _run_processor(SimpleNamespace(model_name="gemini-2.5-flash", provider_name="google"))
    assert any(ev["event_type"] == "user/message" for ev in vis_events)

    # Text-only model (deepseek) MUST NOT receive image block (prevents HTTP 400 crash)
    text_events = _run_processor(SimpleNamespace(model_name="deepseek-reasoner", provider_name="deepseek"))
    assert not any(ev["event_type"] == "user/message" for ev in text_events)

    # Explicit model_catalog override & explicit supports_vision bool & generic model branches
    cat_events = _run_processor(
        SimpleNamespace(model_name="custom-m", provider_name="openai"),
        settings={
            "llm": {"model_catalog": {"other": "skip", "m1": {"model_name": "custom-m", "supports_vision": False}}}
        },
    )
    assert not any(ev["event_type"] == "user/message" for ev in cat_events)
    assert any(ev["event_type"] == "user/message" for ev in _run_processor(SimpleNamespace(supports_vision=True)))
    assert any(ev["event_type"] == "user/message" for ev in _run_processor(SimpleNamespace(model="unknown-custom")))
    assert any(ev["event_type"] == "user/message" for ev in _run_processor(None))

    # Exercise StoreStub raising on OB/swing/structure breaks inside handle_plot_price_chart
    class PartialErrStore(StoreStub):
        async def list_order_blocks(self, **_kw):
            raise RuntimeError("no ob table")

        async def list_swing_points(self, **_kw):
            raise RuntimeError("no swing table")

        async def list_structure_breaks(self, **_kw):
            raise RuntimeError("no sb table")

    monkeypatch.setattr(md_charts, "_market_store", lambda: PartialErrStore())
    plot_res = await md_charts.handle_plot_price_chart(
        {"symbol": "XAUUSD", "timeframe": "H4", "candles": 80},
        executor=SimpleNamespace(_pending_charts=pending, session=object(), settings={}),
    )
    assert plot_res["status"] == "success" and plot_res["image_data_uri"].startswith("data:image/png;base64,")
