"""Unit tests for Commit 5: Gemini multimodal inlineData parity & breakout-aware ZOMA telemetry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from monika.application.analysis.validators.chart_visual_auditor import (
    audit_charts_batch,
    compute_zoma_structural_telemetry,
)
from monika.application.analysis.validators.multi_tf_chart_renderer import render_multi_tf_chart_png
from monika.infrastructure.providers.gemini.client import GeminiProvider
from monika.infrastructure.providers.gemini.request_builder import (
    build_generate_payload,
    messages_to_gemini_contents,
)


def _dummy_provider() -> SimpleNamespace:
    return SimpleNamespace(
        model="gemini-3.5-flash-lite",
        resolved_model="gemini-3.5-flash-lite",
        thinking_level="none",
        resolved_thinking_level="MINIMAL",
        thinking_budget=None,
        max_tokens=4096,
        default_temperature=0.0,
        settings={},
        _build_thinking_config=lambda **_kw: None,
    )


def _make_ohlcv_bars(
    n: int,
    *,
    start_at: datetime,
    step_minutes: int,
    base_price: float = 2650.0,
    low_override: dict[int, float] | None = None,
    high_override: dict[int, float] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    px = base_price
    for i in range(n):
        ts = start_at + timedelta(minutes=step_minutes * i)
        lo = low_override[i] if low_override and i in low_override else px - 2.0
        hi = high_override[i] if high_override and i in high_override else px + 2.0
        rows.append(
            {
                "timestamp": ts.isoformat(),
                "open": px,
                "high": hi,
                "low": lo,
                "close": px + 0.5,
                "volume": 100.0,
            }
        )
        px += 0.5
    return rows


def test_request_builder_normalizes_flat_nested_and_image_url_blocks() -> None:
    provider = _dummy_provider()
    blocks = [
        {"type": "text", "text": "Inspect chart"},
        {"type": "image", "data": "QUFB", "mime_type": "image/png", "resolution": "high"},
        {"type": "image", "source": {"data": "QkJC", "media_type": "image/jpeg"}},
        {"type": "image_url", "image_url": {"url": "data:image/webp;base64,Q0ND"}},
        {"type": "image", "data": ""},
        {"type": "image_url", "image_url": {"url": "https://example.com/not-inline.png"}},
        {"type": "unknown_block", "foo": "bar"},
        SimpleNamespace(type="image", data="RERE", mime_type="image/png"),
        SimpleNamespace(type="text", text=None),
    ]

    payload, _ = build_generate_payload(
        provider,
        prompt="Return verdict JSON",
        system="You are a chart auditor.",
        temperature=0.0,
        max_tokens=1024,
        response_schema=None,
        blocks=blocks,
    )
    parts = payload["contents"][0]["parts"]
    assert parts[0] == {"text": "Inspect chart"}
    assert parts[1] == {"inlineData": {"mimeType": "image/png", "data": "QUFB"}}
    assert "resolution" not in parts[1]
    assert "resolution" not in parts[1]["inlineData"]
    assert parts[2] == {"inlineData": {"mimeType": "image/jpeg", "data": "QkJC"}}
    assert parts[3] == {"inlineData": {"mimeType": "image/webp", "data": "Q0ND"}}
    assert parts[4] == {"inlineData": {"mimeType": "image/png", "data": "RERE"}}
    assert parts[5] == {"text": ""}
    assert parts[-1] == {"text": "Return verdict JSON"}

    # Empty prompt with non-empty blocks must not append a trailing empty text part
    payload_no_prompt, _ = build_generate_payload(
        provider,
        prompt="",
        system="",
        temperature=0.0,
        max_tokens=1024,
        response_schema=None,
        blocks=[{"type": "image", "data": "QUFB", "mime_type": "image/png", "resolution": "medium"}],
    )
    assert payload_no_prompt["contents"][0]["parts"] == [{"inlineData": {"mimeType": "image/png", "data": "QUFB"}}]

    # Empty prompt with no blocks keeps single empty text part
    payload_empty, _ = build_generate_payload(
        provider,
        prompt="",
        system="",
        temperature=0.0,
        max_tokens=1024,
        response_schema=None,
        blocks=None,
    )
    assert payload_empty["contents"][0]["parts"] == [{"text": ""}]

    # Multi-turn messages_to_gemini_contents reuses the same flat + nested normalization
    contents = messages_to_gemini_contents(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Flat image turn"},
                    {"type": "image", "data": "WVlZ", "mime_type": "image/png", "resolution": "high"},
                    {"type": "image", "source": {"data": "Wlpa", "media_type": "image/jpeg"}},
                ],
            }
        ],
        "",
    )
    msg_parts = contents[0]["parts"]
    assert msg_parts == [
        {"text": "Flat image turn"},
        {"inlineData": {"mimeType": "image/png", "data": "WVlZ"}},
        {"inlineData": {"mimeType": "image/jpeg", "data": "Wlpa"}},
    ]


@pytest.mark.asyncio
async def test_gemini_provider_classify_json_preserves_multimodal_inline_data_and_retry_diagnostic() -> None:
    provider = GeminiProvider(model="gemini-3.5-flash-lite", api_key="test-key", settings={})
    captured_payloads: list[dict[str, Any]] = []
    captured_kwargs: list[dict[str, Any]] = []

    async def _fake_exec(_self: Any, payload: dict[str, Any], _eff: int, _req: Any, kwargs: dict[str, Any]) -> str:
        captured_payloads.append(payload)
        captured_kwargs.append(dict(kwargs))
        if len(captured_payloads) == 1:
            return "not-valid-json"
        return '{"verdict": "APPROVE"}'

    vision_state = [
        {"type": "text", "text": "Chart telemetry context"},
        {"type": "image", "data": "QUJDRA==", "mime_type": "image/png", "resolution": "high"},
    ]

    with patch("monika.infrastructure.providers.gemini.client.execute_generate_loop", side_effect=_fake_exec):
        res = await provider.classify_json(
            prompt="Classify chart setup.",
            system_prompt="Visual auditor.",
            schema={"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"]},
            state=vision_state,
        )

    assert res == {"verdict": "APPROVE"}
    assert len(captured_payloads) == 2

    # Both attempt 1 and retry attempt 2 must carry inlineData without resolution and pop state/blocks from kwargs
    for idx, payload in enumerate(captured_payloads):
        parts = payload["contents"][0]["parts"]
        inline_parts = [p for p in parts if "inlineData" in p]
        assert inline_parts == [{"inlineData": {"mimeType": "image/png", "data": "QUJDRA=="}}]
        assert "state" not in captured_kwargs[idx]
        assert "blocks" not in captured_kwargs[idx]

    retry_parts = captured_payloads[1]["contents"][0]["parts"]
    assert "inlineData" in retry_parts[1]
    assert "[TURN FAILURE DIAGNOSTIC" in retry_parts[-1]["text"]

    # Direct generate() also supports blocks= kwarg cleanly
    gen_payloads: list[dict[str, Any]] = []

    async def _fake_gen(_self: Any, payload: dict[str, Any], _eff: int, _req: Any, _kwargs: dict[str, Any]) -> str:
        gen_payloads.append(payload)
        return "vision-ok"

    with patch("monika.infrastructure.providers.gemini.client.execute_generate_loop", side_effect=_fake_gen):
        out = await provider.generate(
            "Explain chart",
            blocks=[{"type": "image", "source": {"data": "RUZHS", "media_type": "image/jpeg"}}],
        )
    assert out == "vision-ok"
    assert gen_payloads[0]["contents"][0]["parts"][0] == {"inlineData": {"mimeType": "image/jpeg", "data": "RUZHS"}}


def test_breakout_aware_telemetry_separates_pre_and_post_breakout_sl_pierces() -> None:
    start = datetime(2026, 11, 17, 0, 0, tzinfo=UTC)
    # 12 H1 bars: bars 1..4 (pre-breakout Asian range) dip below SL=2651.0; bar 7 is breakout;
    # bar 8 is clean; bar 9 pierces SL post-breakout; bar 11 is future (after as_of)
    h1_bars = _make_ohlcv_bars(
        12,
        start_at=start,
        step_minutes=60,
        base_price=2655.0,
        low_override={1: 2648.0, 2: 2649.0, 3: 2650.0, 9: 2650.5, 11: 2640.0},
    )
    h4_bars = _make_ohlcv_bars(25, start_at=start - timedelta(days=4), step_minutes=240, base_price=2640.0)
    m15_bars = _make_ohlcv_bars(30, start_at=start, step_minutes=15, base_price=2655.0)

    bo_time = start + timedelta(hours=7)
    # Case 1: Fresh breakout at as_of = bar 8 (zero post-breakout pierces despite 3 pre-breakout range wicks)
    b64_fresh, meta_fresh = render_multi_tf_chart_png(
        "XAUUSD",
        bars_by_tf={"H4": h4_bars, "H1": h1_bars, "M15": m15_bars},
        direction="BUY",
        entry_price=2660.0,
        stop_loss=2651.0,
        take_profit=2680.0,
        as_of=start + timedelta(hours=8),
        strategy_id="london_gold_breakout",
        breakout_bar_time=bo_time,
    )
    assert b64_fresh is not None
    assert meta_fresh["execution_tf"] == "H1"
    assert meta_fresh["recent_22bar_wick_pierces_beyond_sl"] == 3
    assert meta_fresh["recent_post_breakout_sl_pierces"] == 0

    # Case 2: Closed bar 9 pierces SL post-breakout; future bar 11 is excluded by as_of=bar 10
    b64_pierced, meta_pierced = render_multi_tf_chart_png(
        "XAUUSD",
        bars_by_tf={"H4": h4_bars, "H1": h1_bars, "M15": m15_bars},
        direction="BUY",
        entry_price=2660.0,
        stop_loss=2651.0,
        take_profit=2680.0,
        as_of=start + timedelta(hours=10),
        telemetry_summary={"strategy_id": "london_gold_breakout", "breakout_bar_time": bo_time.isoformat()},
    )
    assert b64_pierced is not None
    assert meta_pierced["execution_tf"] == "H1"
    assert meta_pierced["recent_22bar_wick_pierces_beyond_sl"] == 4
    assert meta_pierced["recent_post_breakout_sl_pierces"] == 1

    # Case 3: SELL direction + M15 execution TF for S5 equity_intraday_gap_fade
    m15_sell = _make_ohlcv_bars(
        10,
        start_at=start,
        step_minutes=15,
        base_price=150.0,
        high_override={2: 158.0, 8: 157.5},
    )
    df_sell = pd.DataFrame(m15_sell)
    df_sell["Timestamp"] = pd.to_datetime(df_sell["timestamp"], utc=True)
    df_sell = df_sell.set_index("Timestamp").rename(
        columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"}
    )
    tel_sell, _ = compute_zoma_structural_telemetry(
        df_sell,
        direction="SELL",
        entry_price=152.0,
        stop_loss=157.0,
        take_profit=142.0,
        breakout_bar_time=start + timedelta(minutes=75),
    )
    assert tel_sell["recent_22bar_wick_pierces_beyond_sl"] == 2
    assert tel_sell["recent_post_breakout_sl_pierces"] == 1

    b64_s5, meta_s5 = render_multi_tf_chart_png(
        "AAPL",
        bars_by_tf={"H4": h4_bars, "M15": m15_sell},
        direction="SELL",
        entry_price=152.0,
        stop_loss=157.0,
        take_profit=142.0,
        strategy_id="equity_intraday_gap_fade",
        breakout_bar_time=start + timedelta(minutes=75),
    )
    assert b64_s5 is not None
    assert meta_s5["execution_tf"] == "M15"
    assert meta_s5["recent_post_breakout_sl_pierces"] == 1


@pytest.mark.asyncio
async def test_audit_charts_batch_forwards_post_breakout_telemetry_in_packed_and_fallback_prompts() -> None:
    start = datetime(2026, 11, 17, 0, 0, tzinfo=UTC)
    h1_bars = _make_ohlcv_bars(12, start_at=start, step_minutes=60, base_price=2655.0, low_override={9: 2650.0})
    h4_bars = _make_ohlcv_bars(25, start_at=start - timedelta(days=4), step_minutes=240, base_price=2640.0)
    captured_states: list[list[dict[str, Any]]] = []

    async def _fake_classify(**kwargs: Any) -> dict[str, Any]:
        captured_states.append(kwargs["state"])
        # Fail packed pass (2 charts) to force QPS single-chart fallback
        if len(captured_states) == 1:
            return {}
        return {
            next(iter(kwargs["decision_questions"].keys())): 0.1,
        }

    client = SimpleNamespace(
        supports_native_decisions=True,
        supports_vision=True,
        classify_json=AsyncMock(side_effect=_fake_classify),
    )
    cands = [
        {
            "symbol": "XAUUSD",
            "strategy_id": "london_gold_breakout",
            "direction": "BUY",
            "bars_by_tf": {"H4": h4_bars, "H1": h1_bars},
            "entry_price": 2660.0,
            "stop_loss": 2651.0,
            "take_profit": 2680.0,
            "breakout_bar_time": start + timedelta(hours=7),
        },
        {
            "symbol": "XAGUSD",
            "strategy_id": "metals_donchian_trend",
            "direction": "BUY",
            "bars_by_tf": {"H4": h4_bars, "H1": h1_bars},
            "entry_price": 2660.0,
            "stop_loss": 2651.0,
            "take_profit": 2680.0,
            "breakout_bar_time": start + timedelta(hours=7),
        },
    ]
    await audit_charts_batch(
        cands,
        vision_client=client,
        settings={"analysis": {"zoma_visual_auditor": {"single_chart_qps_seconds": 0.0}}},
    )
    assert len(captured_states) == 3  # 1 packed + 2 single-chart fallbacks
    packed_texts = " ".join(b["text"] for b in captured_states[0] if b.get("type") == "text")
    assert "recent_post_breakout_sl_pierces=1" in packed_texts
    single_xau_text = " ".join(b["text"] for b in captured_states[1] if b.get("type") == "text")
    assert "recent_post_breakout_sl_pierces=1" in single_xau_text
