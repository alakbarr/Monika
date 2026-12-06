# ==============================================================================
# File: application/services/workspace_chart/presets.py
# ==============================================================================

"""Chart workspace preset loader and parameter normalizer backed by config/workspace_presets.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import threading
from typing import Any, Optional

from monika.core.paths import resolve_config_path

_PRESETS_PATH = resolve_config_path("workspace_presets.json")
_PRESETS_LOCK = threading.RLock()


def _load_presets() -> dict[str, dict[str, Any]]:
    data = json.loads(_PRESETS_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "smc_institutional" not in data:
        raise ValueError(f"Invalid workspace presets file at {_PRESETS_PATH}")
    return data


class _LazyPresetDict(dict):
    """Dictionary wrapper that defers disk JSON loading until first lookup."""

    def __init__(self, loader_fn: Any) -> None:
        super().__init__()
        self._loader_fn = loader_fn
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with _PRESETS_LOCK:
            if not self._loaded:
                super().update(self._loader_fn())
                self._loaded = True

    def __getitem__(self, key: Any) -> Any:
        self._ensure_loaded()
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        self._ensure_loaded()
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self._ensure_loaded()
        return super().__contains__(key)

    def __iter__(self) -> Any:
        self._ensure_loaded()
        return super().__iter__()

    def __len__(self) -> int:
        self._ensure_loaded()
        return super().__len__()

    def keys(self) -> Any:
        self._ensure_loaded()
        return super().keys()

    def values(self) -> Any:
        self._ensure_loaded()
        return super().values()

    def items(self) -> Any:
        self._ensure_loaded()
        return super().items()

    def copy(self) -> dict[str, Any]:
        self._ensure_loaded()
        return dict(super().items())

    def __eq__(self, other: object) -> bool:
        self._ensure_loaded()
        return super().__eq__(other)

    def __repr__(self) -> str:
        self._ensure_loaded()
        return super().__repr__()


CHART_WORKSPACE_PRESETS: dict[str, dict[str, Any]] = _LazyPresetDict(_load_presets)
DEFAULT_CHART_WORKSPACE_CONFIG: dict[str, Any] = _LazyPresetDict(lambda: CHART_WORKSPACE_PRESETS["smc_institutional"])


def get_chart_workspace_presets() -> dict[str, dict[str, Any]]:
    """Return workspace presets, loading from disk lazily on first access."""
    return copy.deepcopy(dict(CHART_WORKSPACE_PRESETS))


def get_default_chart_workspace_config() -> dict[str, Any]:
    """Return the default workspace preset configuration."""
    return copy.deepcopy(dict(DEFAULT_CHART_WORKSPACE_CONFIG))


def _clamp_int(val: Any, low: int = 2, high: int = 500, default: int = 20) -> int:
    """Clamps an integer within [low, high] with default fallback."""
    try:
        iv = int(val)
        return max(low, min(high, iv))
    except ValueError, TypeError:
        return default


def _clamp_float(val: Any, low: float = 0.1, high: float = 20.0, default: float = 2.0) -> float:
    """Clamps a float within [low, high] with default fallback."""
    try:
        fv = float(val)
        return max(low, min(high, fv))
    except ValueError, TypeError:
        return default


def _normalize_overlays(raw_overlays: Any, config: dict[str, Any]) -> None:
    if not isinstance(raw_overlays, dict):
        return
    bool_flags = {
        "smc_order_blocks",
        "smc_fvg",
        "smc_bos",
        "smc_liquidity",
        "volume_profile",
        "timesfm_cone",
        "show_positions",
        "show_ai_proposals",
    }
    for key, val in raw_overlays.items():
        if key in bool_flags:
            config["overlays"][key] = bool(val)
        elif key in ("ema", "sma", "wma") and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "periods" in val and isinstance(val["periods"], (list, tuple)):
                clamped = sorted(
                    {_clamp_int(p, 2, 500, 20) for p in val["periods"] if isinstance(p, (int, float, str))}
                )
                if clamped:
                    cur["periods"] = clamped
        elif key == "bollinger" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "period" in val:
                cur["period"] = _clamp_int(val["period"], 2, 500, 20)
            if "std_dev" in val:
                cur["std_dev"] = _clamp_float(val["std_dev"], 0.1, 10.0, 2.0)
        elif key == "keltner" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "window" in val:
                cur["window"] = _clamp_int(val["window"], 2, 500, 20)
            if "window_atr" in val:
                cur["window_atr"] = _clamp_int(val["window_atr"], 2, 500, 10)
            if "multiplier" in val:
                cur["multiplier"] = _clamp_float(val["multiplier"], 0.1, 10.0, 2.0)
        elif key == "donchian" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "window" in val:
                cur["window"] = _clamp_int(val["window"], 2, 500, 20)
        elif key == "vwap" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "window" in val:
                cur["window"] = _clamp_int(val["window"], 2, 500, 20) if val["window"] is not None else None
        elif key == "supertrend" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "period" in val:
                cur["period"] = _clamp_int(val["period"], 2, 500, 10)
            if "multiplier" in val:
                cur["multiplier"] = _clamp_float(val["multiplier"], 0.1, 20.0, 3.0)
        elif key == "ichimoku" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "tenkan" in val:
                cur["tenkan"] = _clamp_int(val["tenkan"], 2, 500, 9)
            if "kijun" in val:
                cur["kijun"] = _clamp_int(val["kijun"], 2, 500, 26)
            if "senkou_b" in val:
                cur["senkou_b"] = _clamp_int(val["senkou_b"], 2, 500, 52)
        elif key == "pivot_points" and isinstance(val, dict):
            cur = config["overlays"].setdefault(key, {})
            if "enabled" in val:
                cur["enabled"] = bool(val["enabled"])
            if "method" in val and str(val["method"]).lower() in ("classic", "fibonacci", "camarilla", "woodie", "all"):
                cur["method"] = str(val["method"]).lower()


def _normalize_oscillators(raw_oscillators: Any, config: dict[str, Any]) -> None:
    if not isinstance(raw_oscillators, dict):
        return
    for key, val in raw_oscillators.items():
        if not isinstance(val, dict):
            continue
        cur = config["oscillators"].setdefault(key, {})
        if "enabled" in val:
            cur["enabled"] = bool(val["enabled"])
        if key == "volume" and "ma_period" in val:
            cur["ma_period"] = _clamp_int(val["ma_period"], 2, 500, 20)
        elif key == "rsi":
            if "period" in val:
                cur["period"] = _clamp_int(val["period"], 2, 500, 14)
            if "overbought" in val:
                cur["overbought"] = _clamp_float(val["overbought"], 50.0, 95.0, 70.0)
            if "oversold" in val:
                cur["oversold"] = _clamp_float(val["oversold"], 5.0, 50.0, 30.0)
        elif key == "macd":
            if "fast" in val:
                cur["fast"] = _clamp_int(val["fast"], 2, 500, 12)
            if "slow" in val:
                cur["slow"] = _clamp_int(val["slow"], 2, 500, 26)
            if "signal" in val:
                cur["signal"] = _clamp_int(val["signal"], 1, 500, 9)
            if cur.get("fast", 12) >= cur.get("slow", 26):
                cur["slow"] = cur.get("fast", 12) + 1
        elif key == "stochastic":
            if "k_period" in val:
                cur["k_period"] = _clamp_int(val["k_period"], 2, 500, 14)
            if "d_period" in val:
                cur["d_period"] = _clamp_int(val["d_period"], 1, 100, 3)
        elif key in ("adx", "atr") and "period" in val:
            cur["period"] = _clamp_int(val["period"], 2, 500, 14)
        elif key == "cvd_volatility":
            if "mode" in val and str(val["mode"]).lower() in ("cvd", "yz_vol", "yang_zhang", "ac1"):
                m_val = str(val["mode"]).lower()
                cur["mode"] = "yz_vol" if m_val == "yang_zhang" else m_val
            if "window" in val:
                cur["window"] = _clamp_int(val["window"], 2, 500, 20)


def _normalize_custom_indicators(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or item.get("id") or "").strip().lower()
        ind_id = str(item.get("id") or "").strip()
        key = ind_id or slug
        if not key or key in seen:
            continue
        seen.add(key)
        raw_mode = str(item.get("render_mode") or "oscillator").strip().lower()
        mode = raw_mode if raw_mode in {"overlay", "oscillator", "probability_band"} else "oscillator"
        entry: dict[str, Any] = {
            "id": ind_id or slug,
            "slug": slug or ind_id,
            "name": str(item.get("name") or slug or ind_id)[:120],
            "render_mode": mode,
            "enabled": bool(item.get("enabled", False)),
        }
        if isinstance(item.get("color"), str) and item["color"].strip():
            entry["color"] = item["color"].strip()[:24]
        out.append(entry)
    return out[:12]


def normalize_chart_workspace_config(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Deep-merge raw chart workspace configuration against canonical JSON presets with strict bounds clamping."""
    if raw is None or not isinstance(raw, dict):
        return copy.deepcopy(DEFAULT_CHART_WORKSPACE_CONFIG)

    preset_id = str(raw.get("preset_id", "smc_institutional")).lower()
    base_template = CHART_WORKSPACE_PRESETS.get(preset_id, DEFAULT_CHART_WORKSPACE_CONFIG)
    config = copy.deepcopy(base_template)

    if "timeframe" in raw and isinstance(raw["timeframe"], str) and raw["timeframe"].strip():
        config["timeframe"] = raw["timeframe"].strip().upper()
    if "vision_sync_enabled" in raw:
        config["vision_sync_enabled"] = bool(raw["vision_sync_enabled"])

    _normalize_overlays(raw.get("overlays"), config)
    _normalize_oscillators(raw.get("oscillators"), config)
    raw_pc = raw.get("pane_count")
    if isinstance(raw_pc, (int, float)) and not isinstance(raw_pc, bool):
        config["pane_count"] = max(1, min(3, int(raw_pc)))
    elif isinstance(raw_pc, str) and raw_pc.strip().isdigit():
        config["pane_count"] = max(1, min(3, int(raw_pc.strip())))
    if "pane_oscillators" in raw and isinstance(raw["pane_oscillators"], (list, tuple)):
        allowed_osc = {"volume", "rsi", "macd", "stochastic", "adx", "atr", "cvd"}
        cleaned_slots = [str(s).lower() for s in raw["pane_oscillators"] if str(s).lower() in allowed_osc][:2]
        if cleaned_slots:
            config["pane_oscillators"] = cleaned_slots
    if "custom_indicators" in raw:
        config["custom_indicators"] = _normalize_custom_indicators(raw.get("custom_indicators"))
    return config
