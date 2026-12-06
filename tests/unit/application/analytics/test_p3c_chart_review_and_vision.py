"""Tests for Fase P3-C: HD workspace co-charting, drawing overlay, and Vision Specialist fallback."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.harness import tool_scheduler
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor, client_supports_vision
from monika.application.analytics import _workspace_chart_renderer as wcr
from monika.application.analytics._workspace_chart_renderer import (
    _render_user_drawings,
    _resolve_drawing_x,
    generate_configured_workspace_chart,
)
from monika.application.analysis.tools.domain.multimodal_tools import VisionImageProcessor
from monika.application.analysis.tools.handlers.user_chart_review_tools import (
    InspectUserChartHandler,
    InspectUserChartInput,
    ManageChartDrawingsHandler,
    ManageChartDrawingsInput,
    handle_inspect_user_chart,
    handle_manage_chart_drawings,
    unified_inspect_user_chart,
    unified_manage_chart_drawings,
)
from monika.application.analysis.tools.registry import ToolRegistry
from monika.application.analysis.tools.unified_registry import ToolCapability, unified_tool_registry
from monika.core.security._tool_safety_predicates import (
    is_autonomous_cron_safe_tool,
    resolve_tool_capability,
)


def _sample_candles(count: int = 36) -> list[dict[str, Any]]:
    base = datetime(2026, 5, 1, 0, 0, tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    price = 2350.0
    for idx in range(count):
        ts = base + timedelta(hours=4 * idx)
        o = price + (idx % 3 - 1) * 1.5
        c = o + (2.2 if idx % 2 == 0 else -1.1)
        h = max(o, c) + 3.0
        lo = min(o, c) - 2.5
        rows.append(
            {
                "timestamp": ts.isoformat(),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(lo, 2),
                "close": round(c, 2),
                "volume": 1000 + idx * 50,
            }
        )
        price = c
    return rows


def _make_png_bytes(width: int = 64, height: int = 48, mode: str = "RGB") -> bytes:
    img = Image.new(mode, (width, height), color=(40, 120, 200) if mode == "RGB" else 128)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Renderer drawing overlay & HD profile
# ---------------------------------------------------------------------------


def test_resolve_drawing_x_and_render_user_drawings_all_primitives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pandas as pd

    candles = _sample_candles(30)
    df = pd.DataFrame(candles)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp")

    # Small dataframe edge case
    assert _resolve_drawing_x(df.iloc[:1], "2026-05-01T00:00:00Z") == 0.0
    # Numeric index within bounds
    assert _resolve_drawing_x(df, 5) == 5.0
    # Numeric Unix epoch outside index range
    epoch_val = int(df.index[10].timestamp())
    assert _resolve_drawing_x(df, epoch_val) == 10.0
    # ISO timestamp string
    assert _resolve_drawing_x(df, candles[3]["timestamp"]) == 3.0
    # Invalid timestamp falls back to rightmost candle
    assert _resolve_drawing_x(df, "not-a-timestamp") == float(len(df) - 1)

    class _FakeAx:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def axhline(self, *_a: Any, **_kw: Any) -> None:
            self.calls.append("axhline")

        def text(self, *_a: Any, **_kw: Any) -> None:
            self.calls.append("text")

        def scatter(self, *_a: Any, **_kw: Any) -> None:
            self.calls.append("scatter")

        def plot(self, *_a: Any, **_kw: Any) -> None:
            self.calls.append("plot")

        def add_patch(self, *_a: Any, **_kw: Any) -> None:
            self.calls.append("patch")

    ax = _FakeAx()
    t0 = candles[2]["timestamp"]
    t1 = candles[14]["timestamp"]
    mixed_drawings: list[Any] = [
        "not-a-dict",
        {"drawing_type": "horizontal", "points": []},
        {"drawing_type": "horizontal", "points": ["bad", {"price": "bad"}, {"time": t0, "price": None}]},
        {
            "drawing_type": "horizontal",
            "points": [{"time": t0, "price": 2360.0}],
            "style": {"lineWidth": "bad"},
            "label": "Res",
        },
        {"drawing_type": "horizontal", "points": [{"time": t0, "price": 2345.0}]},
        {"drawing_type": "text", "points": [{"time": t0, "price": 2355.0}], "label": ""},
        {
            "drawing_type": "trendline",
            "points": [{"time": t0, "price": 2340.0}, {"time": t1, "price": 2370.0}],
            "label": "TL",
        },
        {"drawing_type": "trendline", "points": [{"time": t0, "price": 2340.0}, {"time": t1, "price": 2370.0}]},
        {
            "drawing_type": "ray",
            "points": [{"time": 5, "price": 2350.0}, {"time": 5, "price": 2355.0}],
            "label": "FlatX",
        },
        {"drawing_type": "ray", "points": [{"time": 4, "price": 2345.0}, {"time": 12, "price": 2365.0}]},
        {
            "drawing_type": "rect",
            "points": [{"time": t0, "price": 2345.0}, {"time": t1, "price": 2365.0}],
            "label": "OB",
        },
        {"drawing_type": "rect", "points": [{"time": t0, "price": 2345.0}, {"time": t1, "price": 2365.0}]},
        {"drawing_type": "fib", "points": [{"time": t0, "price": 2340.0}, {"time": t1, "price": 2380.0}]},
        {"drawing_type": "unknown", "points": [{"time": t0, "price": 2350.0}]},
    ]
    rendered = _render_user_drawings(
        ax,
        df,
        mixed_drawings,
    )
    assert rendered == 10

    # HD chart rendering + DPI step-down when > 1 MB
    monkeypatch.setattr(wcr, "get_data_dir", lambda: tmp_path)
    buf_hd, path_hd = generate_configured_workspace_chart(
        candles,
        symbol="XAUUSD",
        timeframe="H4",
        drawings=[{"drawing_type": "horizontal", "points": [{"time": t0, "price": 2352.0}], "label": "Pivot"}],
        hd_profile=True,
        save_to_disk=True,
    )
    assert buf_hd.getbuffer().nbytes > 0
    assert path_hd is not None and Path(path_hd).is_file()

    # Force > 1 MB check to cover the DPI step-down branch cleanly without breaking plt.close(fig)
    from matplotlib.figure import Figure

    orig_savefig = Figure.savefig
    save_calls = {"n": 0}

    def _wrapped_savefig(self_fig: Figure, target_buf: Any, *a: Any, **kw: Any) -> Any:
        save_calls["n"] += 1
        if save_calls["n"] == 1 and isinstance(target_buf, io.BytesIO):
            target_buf.write(b"\x89PNG" + b"0" * (1024 * 1024 + 32))
            return None
        return orig_savefig(self_fig, target_buf, *a, **kw)

    monkeypatch.setattr(Figure, "savefig", _wrapped_savefig)
    buf_step, _ = generate_configured_workspace_chart(
        candles,
        symbol="XAUUSD",
        timeframe="H4",
        hd_profile=True,
        save_to_disk=False,
    )
    assert save_calls["n"] == 2 and 0 < buf_step.getbuffer().nbytes < 1024 * 1024


# ---------------------------------------------------------------------------
# 2. HD chart clamping & ToolScheduler extraction
# ---------------------------------------------------------------------------


def test_clamp_hd_chart_to_budget_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    small_png = _make_png_bytes(64, 48, "RGB")
    out_small, mime_small = VisionImageProcessor.clamp_hd_chart_to_budget(small_png)
    assert mime_small == "image/png"
    assert len(out_small) <= 1024 * 1024

    # Oversized dimensions (> 1600px) & grayscale mode ('L') -> converted + resized
    gray_large = _make_png_bytes(1800, 900, "L")
    out_gray, mime_gray = VisionImageProcessor.clamp_hd_chart_to_budget(gray_large, max_bytes=1024 * 1024, max_dim=1600)
    assert mime_gray == "image/png"
    with Image.open(io.BytesIO(out_gray)) as im:
        assert max(im.size) <= 1600

    # Quantized PNG tier when initial PNG exceeds max_bytes, and JPEG fallback when both exceed tight budget
    noisy_rgb = Image.effect_noise((640, 480), 80.0).convert("RGB")
    noisy_buf = io.BytesIO()
    noisy_rgb.save(noisy_buf, format="PNG")
    noisy_raw = noisy_buf.getvalue()

    q_png, q_mime = VisionImageProcessor.clamp_hd_chart_to_budget(noisy_raw, max_bytes=len(noisy_raw) - 1, max_dim=640)
    # Either quantized PNG or JPEG depending on entropy; test explicit ultra-tight budget forces JPEG loop
    assert q_mime in {"image/png", "image/jpeg"}

    # Force quantized PNG hit cleanly on synthetic image
    banded = Image.new("RGB", (512, 512), (10, 20, 30))
    for y in range(0, 512, 2):
        for x in range(0, 512, 2):
            banded.putpixel((x, y), ((x + y) % 64, (x * 2) % 64, 120))
    b_buf = io.BytesIO()
    banded.save(b_buf, format="PNG")
    banded_raw = b_buf.getvalue()
    # Tight budget that triggers quantize (or JPEG if still over) -> cover quantized branch & JPEG loop explicitly
    jpg_bytes, jpg_mime = VisionImageProcessor.clamp_hd_chart_to_budget(noisy_raw, max_bytes=15_000, max_dim=640)
    assert jpg_mime == "image/jpeg" and len(jpg_bytes) > 0

    # Also test exact quantized-PNG return branch via moderate budget
    q_only, q_only_mime = VisionImageProcessor.clamp_hd_chart_to_budget(
        banded_raw, max_bytes=max(500, len(banded_raw) // 2), max_dim=512
    )
    assert q_only_mime in {"image/png", "image/jpeg"} and len(q_only) > 0

    # Corrupt payload fallback (> max_bytes and <= max_bytes)
    corrupt_big = b"not-an-image-" * 20
    trunc, mime_trunc = VisionImageProcessor.clamp_hd_chart_to_budget(corrupt_big, max_bytes=50)
    assert mime_trunc == "application/octet-stream" and len(trunc) == 50
    exact_err, mime_err = VisionImageProcessor.clamp_hd_chart_to_budget(b"bad", max_bytes=50)
    assert mime_err == "application/octet-stream" and exact_err == b"bad"

    # ToolScheduler extraction: HD PNG under 1 MB stays raw PNG; HD file > 1 MB clamps cleanly; failure handled
    hd_ok = tmp_path / "hd_ok.png"
    hd_ok.write_bytes(small_png)
    _, blocks_ok = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(hd_ok)}, tool_name="inspect_user_chart"
    )
    assert len(blocks_ok) == 1 and blocks_ok[0]["source"]["media_type"] == "image/png"

    hd_big = tmp_path / "hd_big.png"
    hd_big.write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * (1024 * 1024 + 128))
    monkeypatch.setattr(
        VisionImageProcessor, "clamp_hd_chart_to_budget", classmethod(lambda cls, b: (small_png, "image/png"))
    )
    _, blocks_big = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(hd_big)}, tool_name="inspect_user_chart"
    )
    assert blocks_big[0]["source"]["media_type"] == "image/png"

    monkeypatch.setattr(
        VisionImageProcessor,
        "clamp_hd_chart_to_budget",
        classmethod(lambda cls, b: (b"raw", "application/octet-stream")),
    )
    _, blocks_oct = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(hd_big)}, tool_name="inspect_user_chart"
    )
    assert blocks_oct[0]["source"]["media_type"] == "image/png"

    def _boom_clamp(cls: Any, b: bytes) -> tuple[bytes, str]:
        raise RuntimeError("clamp boom")

    monkeypatch.setattr(VisionImageProcessor, "clamp_hd_chart_to_budget", classmethod(_boom_clamp))
    _, blocks_err = tool_scheduler.extract_media_blocks_from_tool_result(
        {"file_path": str(hd_big)}, tool_name="inspect_user_chart"
    )
    assert len(blocks_err) == 1


# ---------------------------------------------------------------------------
# 3. inspect_user_chart & manage_chart_drawings handlers + DB persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_chart_review_and_drawings_end_to_end(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from monika.application.analysis.tools.handlers import ui_control_tools
    from monika.application.services.market_workspace_service import MarketWorkspaceService

    candles = _sample_candles(40)
    monkeypatch.setattr(wcr, "get_data_dir", lambda: tmp_path)

    async def _fake_ws(**kwargs: Any) -> dict[str, Any]:
        return {
            "symbol": kwargs["symbol"],
            "timeframe": kwargs.get("timeframe") or "H4",
            "candles": candles,
            "workspace_config": {"overlays": ["ema_20"], "oscillators": ["rsi"]},
            "indicator_summary": {"rsi": 61.5},
            "structure": {"fair_value_gaps": [], "order_blocks": [], "structure_breaks": []},
            "active_positions": [],
        }

    monkeypatch.setattr(MarketWorkspaceService, "get_chart_workspace", staticmethod(_fake_ws))

    ui_calls: list[dict[str, Any]] = []

    async def _fake_ui_bridge(params: Any) -> dict[str, Any]:
        ui_calls.append(params.model_dump())
        return {"status": "SUCCESS"}

    monkeypatch.setattr(ui_control_tools, "invoke_ui_bridge", _fake_ui_bridge)

    # Registration & security predicate verification
    reg_tools = ToolRegistry.get_instance().list_tools()
    assert "inspect_user_chart" in reg_tools
    assert "manage_chart_drawings" in reg_tools
    assert "inspect_user_chart" in unified_tool_registry._tools
    assert "manage_chart_drawings" in unified_tool_registry._tools
    assert resolve_tool_capability("inspect_user_chart") == ToolCapability.READ
    assert is_autonomous_cron_safe_tool("inspect_user_chart") is True
    assert resolve_tool_capability("manage_chart_drawings") == ToolCapability.WORKSPACE_WRITE
    assert is_autonomous_cron_safe_tool("manage_chart_drawings") is False

    # manage_chart_drawings validation paths
    assert (await handle_manage_chart_drawings({"action": "bad", "symbol": "XAUUSD"}))["status"] == "error"
    assert (await handle_manage_chart_drawings({"action": "list", "symbol": ""}))["status"] == "error"
    assert (await handle_manage_chart_drawings({"action": "create", "symbol": "XAUUSD"}))["status"] == "error"
    assert (await handle_manage_chart_drawings({"action": "create", "symbol": "XAUUSD", "timeframe": "H4"}))[
        "status"
    ] == "error"
    assert (await handle_manage_chart_drawings({"action": "update", "symbol": "XAUUSD"}))["status"] == "error"
    assert (await handle_manage_chart_drawings({"action": "delete", "symbol": "XAUUSD"}))["status"] == "error"
    assert (await handle_manage_chart_drawings({"action": "update", "symbol": "XAUUSD", "drawing_id": "missing"}))[
        "status"
    ] == "error"
    assert (await handle_manage_chart_drawings({"action": "delete", "symbol": "XAUUSD", "drawing_id": "missing"}))[
        "status"
    ] == "error"

    # Real SQLite create -> list -> update -> inspect_user_chart -> delete
    created_res = await handle_manage_chart_drawings(
        {
            "action": "create",
            "symbol": "XAUUSD",
            "timeframe": "H4",
            "drawing_type": "horizontal",
            "points": [{"time": candles[5]["timestamp"], "price": 2358.5}],
            "style": {"color": "#38bdf8", "lineWidth": 2},
            "label": "WeeklyPivot",
        },
        session=db_session,
    )
    assert created_res["status"] == "success"
    assert created_res["ui_synced"] is True
    drawing_id = created_res["drawing"]["id"]

    listed = await handle_manage_chart_drawings(
        {"action": "list", "symbol": "XAUUSD", "timeframe": "H4"}, session=db_session
    )
    assert listed["status"] == "success" and len(listed["items"]) == 1

    # Full handler + unified registry dispatch coverage
    insp_res = await InspectUserChartHandler().execute(
        {"symbol": "XAU/USD", "timeframe": "H4", "candles": "bad_int", "include_drawings": True, "hd": True},
        session=db_session,
    )
    assert insp_res["status"] == "success"
    assert insp_res["symbol"] == "XAUUSD"
    assert insp_res["user_drawings_count"] == 1
    assert insp_res["mime_type"] == "image/png"
    assert Path(insp_res["file_path"]).is_file()

    # Standard resolution (hd=False) without drawings overlay
    insp_sd = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "timeframe": "H4", "include_drawings": False, "hd": False},
        session=db_session,
    )
    assert insp_sd["status"] == "success" and insp_sd["user_drawings_count"] == 0

    # Custom screenshot path & base64 data URI
    custom_png = tmp_path / "ui_canvas.png"
    custom_png.write_bytes(_make_png_bytes(120, 80))
    from_path = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "screenshot_path_or_base64": str(custom_png)},
        session=db_session,
    )
    assert from_path["status"] == "success" and from_path["capture_source"] == "uploaded_or_ui_screenshot"

    raw_b64_only = base64.b64encode(_make_png_bytes(32, 24)).decode("ascii")
    from_raw_b64 = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "screenshot_path_or_base64": raw_b64_only},
        session=db_session,
    )
    assert from_raw_b64["status"] == "success"

    b64_uri = "data:image/png;base64," + base64.b64encode(_make_png_bytes(40, 30)).decode("ascii")
    from_b64 = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "screenshot_path_or_base64": b64_uri},
        session=db_session,
    )
    assert from_b64["status"] == "success"

    # Bad base64 screenshot & missing symbol & empty raw payload
    bad_ss = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "screenshot_path_or_base64": "data:image/png;base64,!!!invalid!!!"},
        session=db_session,
    )
    assert bad_ss["status"] == "error"
    empty_file = tmp_path / "empty.png"
    empty_file.write_bytes(b"")
    empty_ss = await handle_inspect_user_chart(
        {"symbol": "XAUUSD", "screenshot_path_or_base64": str(empty_file)},
        session=db_session,
    )
    assert empty_ss["status"] == "error"
    assert (await handle_inspect_user_chart({"symbol": ""}))["status"] == "error"

    # Unified wrapper calls
    uni_insp = json.loads(
        await unified_inspect_user_chart(
            InspectUserChartInput(symbol="XAUUSD", screenshot_path_or_base64=str(custom_png)),
            context={"session": db_session},
        )
    )
    assert uni_insp["status"] == "success"

    uni_upd = json.loads(
        await unified_manage_chart_drawings(
            ManageChartDrawingsInput(
                action="update",
                symbol="XAUUSD",
                drawing_id=drawing_id,
                label="UpdatedPivot",
            ),
            context={"session": db_session},
        )
    )
    assert uni_upd["status"] == "success"

    # Error resilience branches: UI bridge failure + workspace exception + drawing exception + DB exception
    async def _boom_ui(_params: Any) -> dict[str, Any]:
        raise RuntimeError("ws down")

    monkeypatch.setattr(ui_control_tools, "invoke_ui_bridge", _boom_ui)
    upd_no_ui = await ManageChartDrawingsHandler().execute(
        {"action": "update", "symbol": "XAUUSD", "drawing_id": drawing_id, "label": "Resilient"},
        session=db_session,
    )
    assert upd_no_ui["status"] == "success" and upd_no_ui["ui_synced"] is False

    # Cover no-commit session path (e.g. session=None with session_factory mock) & delete success
    no_commit_sess = SimpleNamespace()
    monkeypatch.setattr(
        "monika.application.services.terminal_workspace_service.TerminalWorkspaceService.create_drawing",
        staticmethod(lambda **_kw: asyncio.sleep(0, result={"id": "d_tmp", "timeframe": "H4"})),
    )
    monkeypatch.setattr(
        "monika.application.services.terminal_workspace_service.TerminalWorkspaceService.update_drawing",
        staticmethod(lambda *_a, **_kw: asyncio.sleep(0, result={"id": "d_tmp", "timeframe": "H4"})),
    )
    monkeypatch.setattr(
        "monika.application.services.terminal_workspace_service.TerminalWorkspaceService.delete_drawing",
        staticmethod(lambda *_a, **_kw: asyncio.sleep(0, result=True)),
    )
    assert (
        await handle_manage_chart_drawings(
            {
                "action": "create",
                "symbol": "XAUUSD",
                "timeframe": "H4",
                "drawing_type": "horizontal",
                "points": [{"time": 1, "price": 2350}],
            },
            session=no_commit_sess,
        )
    )["status"] == "success"
    assert (
        await handle_manage_chart_drawings(
            {"action": "update", "symbol": "XAUUSD", "drawing_id": "d_tmp"},
            session=no_commit_sess,
        )
    )["status"] == "success"
    assert (
        await handle_manage_chart_drawings(
            {"action": "delete", "symbol": "XAUUSD", "drawing_id": "d_tmp"},
            session=no_commit_sess,
        )
    )["status"] == "success"

    # Real delete + exception branch
    monkeypatch.undo()
    monkeypatch.setattr(wcr, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ui_control_tools, "invoke_ui_bridge", _fake_ui_bridge)
    del_res = await handle_manage_chart_drawings(
        {"action": "delete", "symbol": "XAUUSD", "drawing_id": drawing_id},
        session=db_session,
    )
    assert del_res["status"] == "success" and del_res["deleted"] is True

    # Workspace & Drawing failures return graceful error on inspect_user_chart
    async def _ws_boom(**_kw: Any) -> dict[str, Any]:
        raise RuntimeError("feed offline")

    async def _draw_boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("db error")

    from monika.application.services.terminal_workspace_service import TerminalWorkspaceService

    monkeypatch.setattr(MarketWorkspaceService, "get_chart_workspace", staticmethod(_ws_boom))
    monkeypatch.setattr(TerminalWorkspaceService, "list_drawings", staticmethod(_draw_boom))
    err_insp = await handle_inspect_user_chart({"symbol": "XAUUSD", "timeframe": "H4"}, session=db_session)
    assert err_insp["status"] == "error" and "feed offline" in err_insp["error"]

    err_manage = await handle_manage_chart_drawings({"action": "list", "symbol": "XAUUSD"}, session=db_session)
    assert err_manage["status"] == "error" and "db error" in err_manage["error"]


# ---------------------------------------------------------------------------
# 4. Vision capability detection & Vision Specialist fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vision_capability_and_specialist_fallback_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core import container as container_mod
    from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort

    assert client_supports_vision(None) is True
    assert client_supports_vision(SimpleNamespace(supports_vision=False, model_name="gpt-4o")) is False
    assert client_supports_vision(SimpleNamespace(supports_vision=True, model_name="deepseek-reasoner")) is True

    catalog_settings = {
        "llm": {
            "model_catalog": {
                "bad-entry": "skip",
                "other-model": {"model_name": "other", "supports_vision": True},
                "deepseek-r1": {"model_name": "deepseek/r1", "supports_vision": False},
                "custom-vision": {"model_name": "custom-vision", "supports_vision": "not-bool"},
            }
        }
    }
    assert client_supports_vision(SimpleNamespace(model="deepseek/r1"), catalog_settings) is False
    assert client_supports_vision(SimpleNamespace(model_name="deepseek-chat"), {}) is False
    assert client_supports_vision(SimpleNamespace(model_name="gemini-2.5-flash"), None) is True
    assert client_supports_vision(SimpleNamespace(model_name="other"), {"llm": {"model_catalog": "not-a-dict"}}) is True
    assert client_supports_vision(SimpleNamespace(model_name="custom-vision"), catalog_settings) is True

    # Slotted harness covers setattr exception graceful logging
    class _SlottedHarness:
        __slots__ = ("llm_client", "settings", "stall_guard", "general_tool_pruner")

        def __init__(self) -> None:
            self.llm_client = SimpleNamespace(model_name="deepseek-reasoner", supports_vision=False)
            self.settings = {}
            self.stall_guard = SimpleNamespace(record_call=lambda *a, **kw: None)
            self.general_tool_pruner = SimpleNamespace(prune_by_tool_type=lambda _n, content, max_chars=0: str(content))

    slotted = _SlottedHarness()
    surf_slot = SessionSurface()
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        slotted,
        outcomes=[
            tool_scheduler.ToolCallOutcome(
                "1", "inspect_user_chart", "{}", media_blocks=[{"type": "image", "source": {"data": "AA=="}}]
            )
        ],
        active_surface=surf_slot,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=__import__("collections").deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=12000,
        tool_calls_made=0,
        escalation_steps=0,
    )

    # Standard harness queues fallback instead of raw image block for text-only model
    harness = SimpleNamespace(
        llm_client=SimpleNamespace(model_name="deepseek-reasoner", supports_vision=False),
        settings={},
        stall_guard=SimpleNamespace(record_call=lambda *a, **kw: None),
        general_tool_pruner=SimpleNamespace(prune_by_tool_type=lambda _n, content, max_chars=0: str(content)),
        vision_fallback_analyzer=None,
        vision_fallback_client=None,
    )
    surface = SessionSurface()

    # Cover _auto_promote_spilled_reader edge cases (missing tool entry + exception path)
    orig_get_tool = unified_tool_registry.get_tool
    monkeypatch.setattr(unified_tool_registry, "get_tool", lambda _n: None)
    ToolOutcomeProcessor._auto_promote_spilled_reader(
        harness=harness,
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=__import__("collections").deque(),
    )
    monkeypatch.setattr(unified_tool_registry, "get_tool", orig_get_tool)
    monkeypatch.setattr(unified_tool_registry, "get_tool", lambda _n: (_ for _ in ()).throw(RuntimeError("boom")))
    ToolOutcomeProcessor._auto_promote_spilled_reader(
        harness=harness,
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=__import__("collections").deque(),
    )
    monkeypatch.setattr(unified_tool_registry, "get_tool", orig_get_tool)
    ToolOutcomeProcessor.process_and_append_tool_outcomes(
        harness,
        outcomes=[
            tool_scheduler.ToolCallOutcome(
                "c1",
                "inspect_user_chart",
                '{"status": "success"}',
                media_blocks=[
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}
                ],
            )
        ],
        active_surface=surface,
        active_tools=[],
        active_tool_name_set=set(),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=__import__("collections").deque(),
        called_tools=set(),
        unpersisted_validation_failures=set(),
        mandatory_tool=None,
        turns=1,
        call_args_by_id={},
        max_tool_result_chars=12000,
        tool_calls_made=0,
        escalation_steps=0,
    )
    assert isinstance(harness._pending_vision_fallback, dict)

    # Custom async vision_fallback_analyzer
    async def _async_analyzer(**_kw: Any) -> str:
        return "Trendline resistance sits at 2365.0 with RSI 61.5."

    harness.vision_fallback_analyzer = _async_analyzer
    out_custom = await ToolOutcomeProcessor.flush_pending_vision_fallback(
        harness, active_surface=surface, user_query="Check my trendline"
    )
    assert out_custom is not None and "<vision_specialist_report" in out_custom
    assert await ToolOutcomeProcessor.flush_pending_vision_fallback(harness, active_surface=surface) is None

    # Empty media_blocks short-circuit + slotted attribute clear failure
    class _LockedClearHarness:
        __slots__ = ("_pending_vision_fallback",)

        def __init__(self) -> None:
            object.__setattr__(self, "_pending_vision_fallback", {"media_blocks": [], "sources_label": "empty"})

        def __setattr__(self, name: str, value: Any) -> None:
            raise AttributeError("locked")

    assert (
        await ToolOutcomeProcessor.flush_pending_vision_fallback(_LockedClearHarness(), active_surface=surface) is None
    )

    # _extract_response_text branches
    assert ToolOutcomeProcessor._extract_response_text(None) == ""
    assert ToolOutcomeProcessor._extract_response_text("  hello ") == "hello"
    assert ToolOutcomeProcessor._extract_response_text(SimpleNamespace(content="  obj str ")) == "obj str"
    assert (
        ToolOutcomeProcessor._extract_response_text(
            SimpleNamespace(
                content=[
                    {"type": "text", "text": "part1"},
                    SimpleNamespace(type="text", text="part2"),
                    {"type": "other", "text": "skip"},
                ]
            )
        )
        == "part1\npart2"
    )
    assert ToolOutcomeProcessor._extract_response_text(12345) == "12345"

    # Vision client interfaces: run_tool_agent, generate_with_tools, generate_content, empty response, missing method
    for iface_name, resp_obj in (
        ("run_tool_agent", SimpleNamespace(content="via tool agent")),
        ("generate_with_tools", SimpleNamespace(content="")),
        ("generate_content", "via generate_content"),
    ):
        cli_attrs: dict[str, Any] = {"model_name": "gemini-2.5-flash"}
        if iface_name == "run_tool_agent":
            cli_attrs["run_tool_agent"] = lambda **_kw: asyncio.sleep(0, result=resp_obj)
        elif iface_name == "generate_with_tools":
            cli_attrs["generate_with_tools"] = lambda **_kw: asyncio.sleep(0, result=resp_obj)
        else:
            cli_attrs["generate_content"] = lambda **_kw: asyncio.sleep(0, result=resp_obj)
        harness.vision_fallback_analyzer = None
        harness.vision_fallback_client = SimpleNamespace(**cli_attrs)
        harness._pending_vision_fallback = {
            "media_blocks": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}
            ],
            "sources_label": "inspect_user_chart",
        }
        res_cli = await ToolOutcomeProcessor.flush_pending_vision_fallback(harness, active_surface=surface)
        assert res_cli is not None and "<vision_specialist_report" in res_cli

    # Lacking supported interface -> fail-closed <vision_specialist_unavailable>
    harness.vision_fallback_client = SimpleNamespace(model_name="broken-client")
    harness._pending_vision_fallback = {
        "media_blocks": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}],
        "sources_label": "inspect_user_chart",
    }
    res_unavail = await ToolOutcomeProcessor.flush_pending_vision_fallback(harness, active_surface=surface)
    assert res_unavail is not None and "<vision_specialist_unavailable" in res_unavail

    # Runtime port resolution (role error -> skip text-only -> pick vision -> no vision -> container error)
    class _FakeRuntimePort(AgentChatRuntimePort):
        def get_client_for_task(self, task_name: str, settings: dict[str, Any] | None = None) -> Any:
            if task_name == "vision_specialist":
                raise RuntimeError("role error")
            if task_name == "chat_deep":
                return SimpleNamespace(model_name="deepseek-reasoner")
            if task_name == "deep_research":
                return SimpleNamespace(
                    model_name="gpt-4o", generate_content=lambda **_kw: asyncio.sleep(0, result="ok")
                )
            return None

    class _FakeContainer:
        def __init__(self, port: Any) -> None:
            self._port = port

        def get_port(self, _name: str) -> Any:
            return self._port

    harness.vision_fallback_client = None
    with monkeypatch.context() as mp:
        mp.setattr(container_mod, "get_container", lambda: _FakeContainer(_FakeRuntimePort()))
        resolved = ToolOutcomeProcessor._resolve_vision_specialist_client(harness)
        assert resolved is not None and resolved.model_name == "gpt-4o"

        # No matching runtime port or all text-only -> None -> fail-closed
        class _NoVisionPort(AgentChatRuntimePort):
            def get_client_for_task(self, _task_name: str, _settings: dict[str, Any] | None = None) -> Any:
                return None

        mp.setattr(container_mod, "get_container", lambda: _FakeContainer(_NoVisionPort()))
        assert ToolOutcomeProcessor._resolve_vision_specialist_client(harness) is None
        mp.setattr(container_mod, "get_container", lambda: (_ for _ in ()).throw(RuntimeError("no container")))
        assert ToolOutcomeProcessor._resolve_vision_specialist_client(harness) is None
        mp.setattr(container_mod, "get_container", lambda: _FakeContainer("not-a-port"))
        assert ToolOutcomeProcessor._resolve_vision_specialist_client(harness) is None

        harness._pending_vision_fallback = {
            "media_blocks": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}
            ],
            "sources_label": "inspect_user_chart",
        }
        res_no_client = await ToolOutcomeProcessor.flush_pending_vision_fallback(harness, active_surface=surface)
        assert res_no_client is not None and "<vision_specialist_unavailable" in res_no_client

    # CancelledError must propagate untouched
    async def _cancel_analyzer(**_kw: Any) -> str:
        raise asyncio.CancelledError()

    harness.vision_fallback_analyzer = _cancel_analyzer
    harness._pending_vision_fallback = {
        "media_blocks": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}],
        "sources_label": "inspect_user_chart",
    }
    with pytest.raises(asyncio.CancelledError):
        await ToolOutcomeProcessor.flush_pending_vision_fallback(harness, active_surface=surface)
