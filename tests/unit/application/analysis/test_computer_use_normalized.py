# ==============================================================================
# File: tests/unit/application/analysis/test_computer_use_normalized.py
# ==============================================================================

"""
Unit tests for Computer Use Agent (CUA) enhancements (Phase 4):
- 0-999 normalized coordinate space mapping
- Per-monitor DPI awareness and visual rect extraction
- Target window focusing and relative actions
- Safeguards and boundary validation
"""

import ctypes
from unittest.mock import MagicMock, patch

import pytest

from monika.application.analysis.tools.domain.computer_use_tool import (
    ComputerUseInput,
    handle_computer_use,
    normalize_to_screen_coords,
)


def test_normalize_to_screen_coords_desktop():
    """Verify 0-999 normalized coordinates map correctly to desktop screen resolution."""
    screen_w, screen_h = 1920, 1080

    # Top-left
    x1, y1 = normalize_to_screen_coords([0, 0], None, screen_w, screen_h)
    assert x1 == 0
    assert y1 == 0

    # Center (500/1000)
    x2, y2 = normalize_to_screen_coords([500, 500], None, screen_w, screen_h)
    assert x2 == 960
    assert y2 == 540

    # Bottom-right (999/1000)
    x3, y3 = normalize_to_screen_coords([999, 999], None, screen_w, screen_h)
    assert 1910 <= x3 <= 1920
    assert 1070 <= y3 <= 1080


def test_normalize_to_screen_coords_target_window():
    """Verify 0-999 normalized coordinates map relative to target window visual rect."""
    # Window rect: left=200, top=100, right=800 (width=600), bottom=500 (height=400)
    window_rect = (200, 100, 800, 500)
    screen_w, screen_h = 1920, 1080

    # Window center
    x_c, y_c = normalize_to_screen_coords([500, 500], window_rect, screen_w, screen_h)
    assert x_c == 200 + 300  # 500
    assert y_c == 100 + 200  # 300

    # Window top-left
    x_tl, y_tl = normalize_to_screen_coords([0, 0], window_rect, screen_w, screen_h)
    assert x_tl == 200
    assert y_tl == 100


def test_normalize_to_screen_coords_raw_pixel_passthrough():
    """Verify values >= 1000 or negative are passed through for absolute coords or error validation."""
    assert normalize_to_screen_coords([1200, 800], None, 1920, 1080) == (1200, 800)
    assert normalize_to_screen_coords([-50, 500], None, 1920, 1080) == (-50, 500)


@pytest.mark.asyncio
async def test_handle_computer_use_mouse_move_mocked():
    """Verify handle_computer_use maps normalized coordinates and moves cursor."""
    from unittest.mock import AsyncMock

    mock_pyautogui = MagicMock()
    mock_pyautogui.size.return_value = (1920, 1080)

    with (
        patch.dict("sys.modules", {"pyautogui": mock_pyautogui}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.await_decision",
            new=AsyncMock(return_value=(True, "test-approved")),
        ),
        patch.object(ctypes, "windll", None, create=True),
    ):
        params = ComputerUseInput(
            action="mouse_move",
            coordinate=[500, 500],
        )
        res = await handle_computer_use(params)
        assert "Moved cursor to [960, 540]" in res
        mock_pyautogui.moveTo.assert_called_once_with(960, 540, duration=0.2)


@pytest.mark.asyncio
async def test_handle_computer_use_key_press_and_type_mocked():
    """Verify typing and keypress hotkey handling."""
    from unittest.mock import AsyncMock

    mock_pyautogui = MagicMock()
    mock_pyautogui.size.return_value = (1920, 1080)

    with (
        patch.dict("sys.modules", {"pyautogui": mock_pyautogui}),
        patch(
            "monika.domain.risk.approval_hub.ApprovalHub.await_decision",
            new=AsyncMock(return_value=(True, "test-approved")),
        ),
        patch.object(ctypes, "windll", None, create=True),
    ):
        # Hotkey press
        p_key = ComputerUseInput(action="key_press", key="ctrl+s")
        res_key = await handle_computer_use(p_key)
        assert "Pressed key 'ctrl+s'" in res_key
        mock_pyautogui.hotkey.assert_called_once_with("ctrl", "s")

        # Type text
        p_text = ComputerUseInput(action="type_text", text="EURUSD")
        res_text = await handle_computer_use(p_text)
        assert "Typed 6 characters" in res_text
        mock_pyautogui.write.assert_called_once_with("EURUSD", interval=0.02)
