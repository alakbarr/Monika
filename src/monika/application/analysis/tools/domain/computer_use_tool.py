# ==============================================================================
# File: analysis/tools/domain/computer_use_tool.py
# ==============================================================================

"""
OS Computer Use and GUI Automation Tool.
Institutional-grade engine turn protection architecture.

Enforces:
- 0-999 normalized coordinate space relative to target application windows
- Per-monitor DPI awareness to prevent coordinate scaling drift
- Visual bounding rect extraction via DwmGetWindowAttribute (stripping drop shadows)
- Multi-application window targeting (MT5 terminal, VSCode, Chrome, desktop)
- Fail-safe cursor bounds and cross-platform CI safety guards
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import json
import logging
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple

from pydantic import BaseModel, Field

from monika.application.analysis.tools.session_scope import (
    DEFAULT_TOOL_SESSION_ID,
    get_or_create_session_slot,
    resolve_tool_session_id,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.ComputerUse")
_SnapshotEntry = tuple[float, Optional[int], Optional[Tuple[int, int, int, int]], Tuple[float, float]]
_SNAPSHOT_METADATA: dict[str, _SnapshotEntry] = {}
_SESSION_SNAPSHOT_METADATA: OrderedDict[str, dict[str, _SnapshotEntry]] = OrderedDict(
    [(DEFAULT_TOOL_SESSION_ID, _SNAPSHOT_METADATA)]
)
_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT_TTL_SECONDS: float = 120.0


def get_snapshot_metadata_store(session_id: Optional[str] = None, context: Any = None) -> dict[str, _SnapshotEntry]:
    """Return the per-session snapshot metadata store with LRU capping."""
    sid = resolve_tool_session_id(context=context, session_id=session_id)
    return get_or_create_session_slot(
        _SESSION_SNAPSHOT_METADATA,
        _SNAPSHOT_METADATA,
        dict,
        session_id=sid,
        lock=_SNAPSHOT_LOCK,
    )


def _get_foreground_hwnd() -> Optional[int]:
    """Return the active foreground window handle on Windows, or None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if user32:
            hwnd = int(user32.GetForegroundWindow())
            return hwnd if hwnd else None
    except Exception:
        return None
    return None


def _get_window_dpi_scale(hwnd: Optional[int]) -> Tuple[float, float]:
    """Return (dpi_x, dpi_y) scale factor for a window handle (1.0 = 96 DPI)."""
    if sys.platform != "win32" or not hwnd:
        return (1.0, 1.0)
    try:
        import ctypes

        user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if user32 and hasattr(user32, "GetDpiForWindow"):
            dpi = int(user32.GetDpiForWindow(hwnd))
            if dpi > 0:
                scale = round(dpi / 96.0, 4)
                return (scale, scale)
    except Exception as exc:
        logger.debug("DPI scale lookup failed, defaulting to 1.0: %s", exc)
    return (1.0, 1.0)


def record_snapshot_metadata(
    snapshot_id: str,
    hwnd: Optional[int],
    rect: Optional[Tuple[int, int, int, int]],
    dpi: Tuple[float, float] = (1.0, 1.0),
    session_id: Optional[str] = None,
) -> None:
    """Bind a screenshot snapshot_id to its captured (hwnd, rect, dpi) metadata within session scope."""
    store = get_snapshot_metadata_store(session_id=session_id)
    with _SNAPSHOT_LOCK:
        store[snapshot_id] = (time.monotonic(), hwnd, rect, dpi)


def validate_snapshot_metadata(
    snapshot_id: str,
    current_hwnd: Optional[int],
    current_rect: Optional[Tuple[int, int, int, int]],
    current_dpi: Tuple[float, float] = (1.0, 1.0),
    session_id: Optional[str] = None,
) -> Optional[str]:
    """
    Validate snapshot freshness and (hwnd, rect, dpi) binding before GUI mutation.
    Returns None when valid, or an error message string when stale/mismatched.
    """
    store = get_snapshot_metadata_store(session_id=session_id)
    with _SNAPSHOT_LOCK:
        entry = store.get(snapshot_id)
    if entry is None:
        return f"Error: Stale or unknown snapshot_id '{snapshot_id}'. Capture a fresh screenshot first."
    snap_ts, snap_hwnd, snap_rect, snap_dpi = entry
    if (time.monotonic() - snap_ts) > _SNAPSHOT_TTL_SECONDS:
        return f"Error: Stale or unknown snapshot_id '{snapshot_id}'. Capture a fresh screenshot first."
    if snap_hwnd != current_hwnd or snap_rect != current_rect or snap_dpi != current_dpi:
        return (
            f"Error: Snapshot '{snapshot_id}' geometry/window mismatch "
            f"(captured hwnd={snap_hwnd} rect={snap_rect} dpi={snap_dpi}, "
            f"current hwnd={current_hwnd} rect={current_rect} dpi={current_dpi}). Capture a fresh screenshot."
        )
    return None


class ComputerUseInput(BaseModel):
    """Schema for OS-level GUI automation actions."""

    action: str = Field(
        ...,
        description="The action to perform: 'list_windows', 'screenshot', 'mouse_move', 'left_click', 'double_click', 'right_click', 'type_text', or 'key_press'.",
    )
    coordinate: Optional[List[int]] = Field(
        None,
        description="Screen or window coordinates [x, y]. Coordinates in [0, 999] are treated as normalized relative to target_window. Larger values are treated as absolute physical pixels.",
    )
    text: Optional[str] = Field(None, description="Text string to type into the active window.")
    key: Optional[str] = Field(None, description="Key name to press (e.g. 'enter', 'tab', 'f9', 'ctrl+s').")
    target_window: Optional[str] = Field(
        None,
        description="Substring of window title to target (e.g. 'MetaTrader 5', 'Visual Studio Code', 'Chrome'). If omitted, defaults to MT5 if open, otherwise desktop.",
    )
    snapshot_id: Optional[str] = Field(
        None,
        description="Optional screenshot snapshot ID from a prior 'screenshot' action to enforce visual grounding.",
    )


def ensure_dpi_awareness() -> None:
    """Set process DPI awareness context to Per-Monitor v2 on Windows to avoid scaling drift."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if not windll:
            return
        user32 = windll.user32
        # -4 corresponds to DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext(-4)
        elif hasattr(user32, "SetProcessDPIAware"):
            user32.SetProcessDPIAware()
    except Exception as e:
        logger.debug(f"[ComputerUse] DPI awareness initialization notice: {e}")


def get_window_visual_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """
    Extract accurate visual bounding rect (left, top, right, bottom) of window,
    stripping Windows drop-shadow margins using DwmGetWindowAttribute.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if not windll:
            return None

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rect = RECT()
        dwmapi = getattr(windll, "dwmapi", None)
        # DWMWA_EXTENDED_FRAME_BOUNDS = 9
        if dwmapi and hasattr(dwmapi, "DwmGetWindowAttribute"):
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd,
                9,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            if hr == 0 and (rect.right > rect.left) and (rect.bottom > rect.top):
                return (rect.left, rect.top, rect.right, rect.bottom)

        # Fallback to standard GetWindowRect
        user32 = windll.user32
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception as e:
        logger.debug(f"[ComputerUse] Visual rect extraction notice: {e}")
    return None


def _get_virtual_screen_bounds(screen_w: int, screen_h: int) -> Tuple[int, int, int, int]:
    """Return (vx_left, vy_top, vx_right, vy_bottom) for multi-monitor virtual desktop."""
    if sys.platform == "win32":
        try:
            import ctypes

            user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
            if user32:
                vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
                vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
                vw = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
                vh = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
                if vw > 0 and vh > 0:
                    return (vx, vy, vx + vw, vy + vh)
        except Exception as exc:
            logger.debug("Virtual screen bounds lookup failed: %s", exc)
    return (0, 0, screen_w, screen_h)


def _is_hwnd_uipi_blocked(hwnd: int) -> bool:
    """Return True if target window runs at higher integrity (UIPI) than current process."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if not windll:
            return False
        pid = ctypes.c_ulong(0)
        windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        kernel32 = windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            err = kernel32.GetLastError()
            return err == 5  # ERROR_ACCESS_DENIED (UIPI / elevated target)
        kernel32.CloseHandle(handle)
    except Exception:
        return False
    return False


def find_and_focus_window(target_name: Optional[str] = None) -> Optional[Tuple[int, int, int, int]]:
    """
    Find window matching target_name (case-insensitive substring), bring to foreground,
    and return its visual bounding rect (left, top, right, bottom).
    Raises PermissionError('CUA_ELEVATED_TARGET_DENIED: ...') if blocked by Win32 UIPI.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        winfunc = getattr(ctypes, "WINFUNCTYPE", None)
        if not windll or not winfunc:
            return None
        user32 = windll.user32

        ensure_dpi_awareness()

        target_query = (target_name or "").lower().strip()
        matched_hwnd = None

        if target_query:

            def enum_cb(hwnd: int, extra: Any) -> bool:
                nonlocal matched_hwnd
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        title = buff.value.lower()
                        if target_query in title:
                            matched_hwnd = hwnd
                            return False
                return True

            WNDENUMPROC = winfunc(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
            user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

        target_hwnd = matched_hwnd
        if target_hwnd:
            if _is_hwnd_uipi_blocked(target_hwnd):
                raise PermissionError("CUA_ELEVATED_TARGET_DENIED: Target window runs with elevated privileges (UIPI).")
            user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(target_hwnd)
            time.sleep(0.05)
            return get_window_visual_rect(target_hwnd)
        elif not target_query:
            fg_hwnd = user32.GetForegroundWindow()
            if fg_hwnd:
                if _is_hwnd_uipi_blocked(fg_hwnd):
                    raise PermissionError(
                        "CUA_ELEVATED_TARGET_DENIED: Foreground window runs with elevated privileges (UIPI)."
                    )
                return get_window_visual_rect(fg_hwnd)
    except PermissionError:
        raise
    except Exception as e:
        logger.debug(f"[ComputerUse] Window focus notice: {e}")
    return None


def normalize_to_screen_coords(
    coord: List[int],
    window_rect: Optional[Tuple[int, int, int, int]],
    screen_w: int,
    screen_h: int,
) -> Tuple[int, int]:
    """
    Convert 0-999 normalized coordinates to physical screen pixel coordinates.
    Values >= 1000 or negative values are preserved as raw absolute coordinates.
    """
    x, y = coord[0], coord[1]
    # Check if raw physical pixels or out-of-bounds sentinel
    if x >= 1000 or y >= 1000 or x < 0 or y < 0:
        return x, y

    # Normalized [0, 999] mapping
    x_norm = max(0, min(999, x))
    y_norm = max(0, min(999, y))

    if window_rect:
        left, top, right, bottom = window_rect
        w = max(1, right - left)
        h = max(1, bottom - top)
        phys_x = left + int((x_norm / 1000.0) * w)
        phys_y = top + int((y_norm / 1000.0) * h)
        return phys_x, phys_y
    else:
        phys_x = int((x_norm / 1000.0) * screen_w)
        phys_y = int((y_norm / 1000.0) * screen_h)
        return phys_x, phys_y


@unified_tool_registry.register(
    name="computer_use",
    category="SYSTEM_AUTOMATION",
    input_model=ComputerUseInput,
)
async def handle_computer_use(
    params: ComputerUseInput,
    context: Optional[Any] = None,
) -> str:
    """Execute desktop GUI interaction or capture screen state."""
    action = params.action.lower().strip()

    if action == "list_windows":
        if sys.platform != "win32":
            return json.dumps({"status": "ok", "windows": [], "note": "Window enumeration available on win32 hosts."})

        def _enum_visible_windows() -> List[str]:
            import ctypes

            titles: List[str] = []
            windll = getattr(ctypes, "windll", None)
            winfunc = getattr(ctypes, "WINFUNCTYPE", None)
            if not windll or not winfunc:
                return titles
            user32 = windll.user32

            def _cb(hwnd: int, extra: Any) -> bool:
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        title = buff.value.strip()
                        if title:
                            titles.append(title)
                return True

            WNDENUMPROC = winfunc(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
            user32.EnumWindows(WNDENUMPROC(_cb), 0)
            return titles[:50]

        win_titles = await asyncio.to_thread(_enum_visible_windows)
        return json.dumps({"status": "ok", "windows": win_titles}, ensure_ascii=False)

    # Mutating GUI actions (clicks, cursor moves, typing, keystrokes) require Level-2 ApprovalHub gate.
    # Read-only 'screenshot' remains available without blocking.
    if action in {"mouse_move", "left_click", "double_click", "right_click", "type_text", "key_press"}:
        if params.snapshot_id:
            cur_hwnd = _get_foreground_hwnd()
            cur_rect = get_window_visual_rect(cur_hwnd) if cur_hwnd else None
            cur_dpi = _get_window_dpi_scale(cur_hwnd)
            cua_sid = resolve_tool_session_id(context=context)
            snap_err = validate_snapshot_metadata(params.snapshot_id, cur_hwnd, cur_rect, cur_dpi, session_id=cua_sid)
            if snap_err is not None:
                return snap_err

        from monika.domain.risk.approval_hub import ApprovalHub, ApprovalStatus

        hub = ApprovalHub.get_instance()
        req = hub.request_approval(
            action_type="computer_use",
            level=2,
            description=f"Desktop GUI action '{action}' on window '{params.target_window or 'active'}'",
            details={"action": action, "target_window": params.target_window, "coordinate": params.coordinate},
            ttl_seconds=30.0,
        )
        if req.status != ApprovalStatus.APPROVED:
            approved, reason = await hub.await_decision(req.token, timeout_seconds=30.0)
            if not approved:
                return f"Error: Computer use action '{action}' denied by ApprovalHub ({reason})."

    pyautogui: Any = None
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.tool_runtime_port import ToolRuntimePort

        pyautogui = resolve_port("tool_runtime_port", ToolRuntimePort).load_gui_automation_module()
    except Exception:
        pyautogui = None
    if pyautogui is None:
        # Graceful fallback when desktop GUI libraries are not present
        if action == "screenshot":
            try:
                from PIL import ImageGrab

                def _grab_and_save() -> Tuple[Path, int, int]:
                    img = ImageGrab.grab(all_screens=True)
                    tmp_dir = Path(tempfile.gettempdir()) / "monika_screenshots"
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    f_path = tmp_dir / f"screenshot_{int(time.time())}.png"
                    img.save(f_path, "PNG")
                    return f_path, img.width, img.height

                file_path, img_w, img_h = await asyncio.to_thread(_grab_and_save)
                return f"[SCREENSHOT CAPTURED via PIL]: Saved to {file_path} ({img_w}x{img_h})"
            except Exception as e:
                return f"GUI Automation Unavailable: 'pyautogui' and 'PIL.ImageGrab' could not be initialized ({e})."
        return "GUI Automation Unavailable: 'pyautogui' is required for desktop mouse/keyboard automation."

    try:
        ensure_dpi_awareness()
        screen_w, screen_h = pyautogui.size()
        vx_left, vy_top, vx_right, vy_bottom = _get_virtual_screen_bounds(screen_w, screen_h)

        # Resolve target window bounding rect if requested or available
        window_rect: Optional[Tuple[int, int, int, int]] = None
        if action in {
            "screenshot",
            "mouse_move",
            "left_click",
            "double_click",
            "right_click",
            "type_text",
            "key_press",
        }:
            try:
                window_rect = await asyncio.to_thread(find_and_focus_window, params.target_window)
            except PermissionError as uipi_err:
                return f"Error: {uipi_err}"

        if action == "screenshot":

            def _capture_screenshot() -> Tuple[Path, int, int]:
                screenshot = pyautogui.screenshot()
                if window_rect:
                    left, top, right, bottom = window_rect
                    c_left = max(0, min(screenshot.width - 1, left - vx_left))
                    c_top = max(0, min(screenshot.height - 1, top - vy_top))
                    c_right = max(c_left + 1, min(screenshot.width, right - vx_left))
                    c_bottom = max(c_top + 1, min(screenshot.height, bottom - vy_top))
                    screenshot = screenshot.crop((c_left, c_top, c_right, c_bottom))

                tmp_dir = Path(tempfile.gettempdir()) / "monika_screenshots"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                f_path = tmp_dir / f"screenshot_{int(time.time())}.png"
                screenshot.save(f_path, "PNG")
                return f_path, screenshot.width, screenshot.height

            file_path, cap_w, cap_h = await asyncio.to_thread(_capture_screenshot)
            snap_id = f"snap_{int(time.monotonic() * 1000)}"
            cap_hwnd = _get_foreground_hwnd()
            cap_dpi = _get_window_dpi_scale(cap_hwnd)
            cua_sid = resolve_tool_session_id(context=context)
            record_snapshot_metadata(snap_id, cap_hwnd, window_rect, cap_dpi, session_id=cua_sid)
            target_desc = f" window '{params.target_window}'" if params.target_window else ""
            return f"[SCREENSHOT CAPTURED]: Saved{target_desc} to {file_path} ({cap_w}x{cap_h}) snapshot_id={snap_id}"

        if action in {"mouse_move", "left_click", "double_click", "right_click"}:
            if not params.coordinate or len(params.coordinate) != 2:
                return f"Error: Action '{action}' requires [x, y] coordinates."

            phys_x, phys_y = normalize_to_screen_coords(params.coordinate, window_rect, screen_w, screen_h)
            if not (vx_left <= phys_x < vx_right and vy_top <= phys_y < vy_bottom):
                return (
                    f"Error: Coordinates [{phys_x}, {phys_y}] are out of virtual screen bounds "
                    f"([{vx_left},{vy_top}]..[{vx_right},{vy_bottom}])."
                )

            if action == "mouse_move":
                await asyncio.to_thread(pyautogui.moveTo, phys_x, phys_y, duration=0.2)
                return f"Moved cursor to [{phys_x}, {phys_y}]."
            elif action == "left_click":
                await asyncio.to_thread(pyautogui.click, phys_x, phys_y, button="left")
                return f"Left clicked at [{phys_x}, {phys_y}]."
            elif action == "double_click":
                await asyncio.to_thread(pyautogui.doubleClick, phys_x, phys_y, button="left")
                return f"Double clicked at [{phys_x}, {phys_y}]."
            else:
                await asyncio.to_thread(pyautogui.click, phys_x, phys_y, button="right")
                return f"Right clicked at [{phys_x}, {phys_y}]."

        elif action == "type_text":
            if not params.text:
                return "Error: Action 'type_text' requires 'text' parameter."
            await asyncio.to_thread(pyautogui.write, params.text, interval=0.02)
            return f"Typed {len(params.text)} characters into active focus."

        elif action == "key_press":
            if not params.key:
                return "Error: Action 'key_press' requires 'key' parameter."
            keys = [k.strip() for k in params.key.split("+")]
            if len(keys) > 1:
                await asyncio.to_thread(pyautogui.hotkey, *keys)
            else:
                await asyncio.to_thread(pyautogui.press, keys[0])
            return f"Pressed key '{params.key}'."

        return f"Error: Unrecognized computer_use action '{action}'."

    except Exception as exc:
        logger.error(f"[ComputerUse] Failed to perform '{action}': {exc}", exc_info=True)
        return f"Error executing GUI action '{action}': {exc}"
