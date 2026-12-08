"""Payload-fingerprint QPS pacing and provider cooldown mirror helpers for GeminiRateLimiter."""

from __future__ import annotations

from collections import deque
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
) -> tuple[float, float]:
    """Return `(fp_qps_wait, fp_pace_wait)` for the given model and payload fingerprint."""
    fp_key = (canon, payload_fingerprint) if payload_fingerprint else None
    if fp_key is None:
        return 0.0, 0.0
    fp_until = payload_qps_until.get(fp_key, 0.0)
    fp_qps_wait = fp_until - now_mono
    if fp_qps_wait <= 0.0 and fp_key in payload_qps_until:
        payload_qps_until.pop(fp_key, None)
    eff_fp_pace = max(0.0, float(payload_pacing_seconds or 0.0))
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


def mirror_provider_cooldown(api_key: str, canon_model: str, until_wall: float, *, is_forbidden: bool = False) -> None:
    """Mirror key cooldown timestamps onto GeminiProvider shared dict."""
    from monika.infrastructure.providers.gemini.client import GeminiProvider

    if is_forbidden:
        GeminiProvider._key_cooldowns[("FORBIDDEN", api_key)] = until_wall
        GeminiProvider._key_cooldowns[("ALL", api_key)] = until_wall
    else:
        GeminiProvider._key_cooldowns[(canon_model, api_key)] = until_wall


def provider_cooldown_remaining(api_key: str, canon_model: str, now_wall: float) -> tuple[bool, float]:
    """Return `(is_forbidden, remaining_seconds)` from GeminiProvider cooldown map."""
    from monika.infrastructure.providers.gemini.client import GeminiProvider

    f_exp = GeminiProvider._key_cooldowns.get(("FORBIDDEN", api_key), 0.0)
    if f_exp > now_wall:
        return (True, f_exp - now_wall)
    all_exp = GeminiProvider._key_cooldowns.get(("ALL", api_key), 0.0)
    mod_exp = GeminiProvider._key_cooldowns.get((canon_model, api_key), 0.0)
    return (False, max(0.0, all_exp - now_wall, mod_exp - now_wall))
