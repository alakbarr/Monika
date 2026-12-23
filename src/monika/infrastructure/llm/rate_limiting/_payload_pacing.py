"""Payload-fingerprint QPS pacing and provider cooldown mirror helpers for GeminiRateLimiter."""

from __future__ import annotations

from collections import deque
import time
from typing import Any, Optional


def prune_key_windows_locked(
    rpm_win: deque[Any],
    tpm_map: dict[str, tuple[float, int]],
    daily_counts: dict[Any, dict[str, Any]],
    kt: tuple[str, str],
    window_seconds: float,
    now_mono: float,
    now_wall: float,
    today_pt: str,
) -> None:
    """Prune expired RPM timestamps, TPM leases, and roll over PT-day counts."""
    while rpm_win:
        head = rpm_win[0]
        ts = head[0] if isinstance(head, tuple) else float(head)
        ref_now = now_wall if (not isinstance(head, tuple) and ts > 1e9) else now_mono
        if ref_now - ts > window_seconds:
            rpm_win.popleft()
        else:
            break

    expired_lids = [lid for lid, (ts, _tok) in tpm_map.items() if now_mono - ts > window_seconds]
    for lid in expired_lids:
        del tpm_map[lid]

    if daily_counts.get(kt, {}).get("date") != today_pt:
        daily_counts[kt] = {"date": today_pt, "count": 0}


def compute_payload_qps_and_pace_wait(
    *,
    payload_qps_until: dict[tuple[str, str], float],
    payload_last_dispatch: dict[tuple[str, str], float],
    canon: str,
    payload_fingerprint: Optional[str],
    payload_pacing_seconds: Optional[float],
    now_mono: float,
    pool_size: int = 1,
) -> tuple[float, float]:
    """Return `(fp_qps_wait, fp_pace_wait)` scaled cleanly by active multi-key pool size."""
    fp_key = (canon, payload_fingerprint) if payload_fingerprint else None
    if fp_key is None:
        return 0.0, 0.0
    fp_until = payload_qps_until.get(fp_key, 0.0)
    fp_qps_wait = fp_until - now_mono
    if fp_qps_wait <= 0.0 and fp_key in payload_qps_until:
        payload_qps_until.pop(fp_key, None)
    eff_pool = max(1, int(pool_size))
    eff_fp_pace = max(0.0, float(payload_pacing_seconds or 0.0)) / float(eff_pool)
    fp_pace_wait = 0.0
    if eff_fp_pace > 0.0:
        last_fp = payload_last_dispatch.get(fp_key, -1e9)
        fp_pace_wait = max(0.0, eff_fp_pace - (now_mono - last_fp))
    return fp_qps_wait, fp_pace_wait


def record_payload_qps_cooldown(
    *,
    payload_qps_until: dict[tuple[str, str], float],
    canon_model: str,
    payload_fingerprint: Optional[str],
    now_mono: float,
    qps_cd: float,
) -> None:
    """Record per-payload QPS burst cooldown floor."""
    if not payload_fingerprint:
        return
    fp_k = (canon_model, payload_fingerprint)
    payload_qps_until[fp_k] = max(
        payload_qps_until.get(fp_k, 0.0),
        now_mono + max(qps_cd, 1.5),
    )


GEMINI_PROVIDER_KEY_COOLDOWNS: dict[Any, float] = {}


def mirror_provider_cooldown(api_key: str, canon_model: str, until_wall: float, *, is_forbidden: bool = False) -> None:
    """Mirror key cooldown timestamps onto shared GeminiProvider cooldown map."""
    if is_forbidden:
        GEMINI_PROVIDER_KEY_COOLDOWNS[("FORBIDDEN", api_key)] = until_wall
        GEMINI_PROVIDER_KEY_COOLDOWNS[("ALL", api_key)] = until_wall
    else:
        GEMINI_PROVIDER_KEY_COOLDOWNS[(canon_model, api_key)] = until_wall


def provider_cooldown_remaining(api_key: str, canon_model: str, now_wall: float) -> tuple[bool, float]:
    """Return `(is_forbidden, remaining_seconds)` from shared GeminiProvider cooldown map."""
    f_exp = GEMINI_PROVIDER_KEY_COOLDOWNS.get(("FORBIDDEN", api_key), 0.0)
    if f_exp > now_wall:
        return (True, f_exp - now_wall)
    all_exp = GEMINI_PROVIDER_KEY_COOLDOWNS.get(("ALL", api_key), 0.0)
    mod_exp = GEMINI_PROVIDER_KEY_COOLDOWNS.get((canon_model, api_key), 0.0)
    return (False, max(0.0, all_exp - now_wall, mod_exp - now_wall))


def record_model_overload_cooldown(
    overload_map: dict[str, float],
    canon: str,
    cooldown_seconds: float,
) -> None:
    """Record monotonic overload cooldown ceiling for canonical Gemini model."""
    if not canon or cooldown_seconds <= 0.0:
        return
    overload_map[canon] = max(overload_map.get(canon, 0.0), time.monotonic() + float(cooldown_seconds))


def raise_if_model_overloaded(
    overload_map: dict[str, float],
    canon: str,
    now_mono: float,
    exc_cls: Any,
) -> None:
    """Fail closed with server_overload exhaustion if model overload shield is active."""
    overload_until = overload_map.get(canon, 0.0)
    if overload_until > now_mono:
        rem = overload_until - now_mono
        raise exc_cls(
            f"Gemini {canon} in transient 503 overload shield ({rem:.1f}s remaining)",
            model=canon,
            all_keys_exhausted=True,
            earliest_ready_in=rem,
            reason="server_overload",
            retry_after=rem,
        )
    overload_map.pop(canon, None)
