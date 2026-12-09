"""Key-pool candidate scanning, waiter-fit evaluation, and fair selection helpers for GeminiRateLimiter."""

from __future__ import annotations

from dataclasses import is_dataclass, replace as dataclass_replace
import random
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import (
    _CALIBRATED_LIMITS,
    get_model_quota,
    seconds_until_midnight_pt,
)


def scan_ready_candidates_locked(
    limiter: Any,
    pool: list[str],
    canon: str,
    tier: str,
    estimated_tokens: int,
    now_mono: float,
    now_wall: float,
    today_pt: str,
    remaining_budget: float,
    allow_cooling_sole_key: bool,
) -> tuple[list[dict[str, Any]], Optional[float], int, int, int, int, bool]:
    """Scan all pool keys under `_STATE_LOCK` and classify ready vs cooling candidates."""
    ready_candidates: list[dict[str, Any]] = []
    earliest_ready_in: Optional[float] = None
    rpd_blocked_count = 0
    forbidden_count = 0
    pool_rpd_used = 0
    pool_rpd_cap = 0
    has_inflight_busy = False

    for k in pool:
        kid = limiter._resolve_key_id(k)
        kt = (canon, kid)
        quota = get_model_quota(canon, tier=tier, key_id=kid)
        limiter._prune_key_windows_locked(kt, quota.window_seconds, now_mono, now_wall, today_pt)

        f_mono = limiter._cooldowns_mono.get(("FORBIDDEN", kid), 0.0)
        prov_forb, prov_cd_rem = limiter._provider_cooldown_remaining(k, canon, now_wall)
        if f_mono > now_mono or prov_forb:
            forbidden_count += 1
            continue

        kt_mono = limiter._cooldowns_mono.get(kt, 0.0)
        cd_rem = max(0.0, kt_mono - now_mono, prov_cd_rem)

        rpd_used = int(limiter._daily_counts.get(kt, {}).get("count", 0))
        pool_rpd_used += rpd_used
        pool_rpd_cap += quota.rpd
        rpd_wait = 0.0
        if rpd_used >= quota.rpd:
            rpd_wait = seconds_until_midnight_pt()
            rpd_blocked_count += 1

        in_flight = limiter._in_flight[kt]
        is_busy_inflight = in_flight >= quota.max_concurrent_per_key

        rpm_win = limiter._rpm_windows[kt]
        rpm_used = len(rpm_win)
        rpm_wait = 0.0
        if rpm_used >= quota.rpm and rpm_win:
            head = rpm_win[0]
            head_ts = head[0] if isinstance(head, tuple) else float(head)
            head_mono = now_mono - (now_wall - head_ts) if (not isinstance(head, tuple) and head_ts > 1e9) else head_ts
            rpm_wait = max(0.05, quota.window_seconds - (now_mono - head_mono))

        tpm_map = limiter._tpm_leases[kt]
        effective_tpm = int(quota.tpm * quota.tpm_safety_factor)
        tpm_used = sum(tok for _ts, tok in tpm_map.values())
        tpm_wait = 0.0
        if estimated_tokens > 0 and tpm_used + estimated_tokens > effective_tpm:
            if tpm_used == 0 and estimated_tokens <= quota.tpm:
                tpm_wait = 0.0
            else:
                freed = 0
                target_ts = now_mono
                for ts_val, tok_val in sorted(tpm_map.values(), key=lambda x: x[0]):
                    freed += tok_val
                    target_ts = ts_val
                    if tpm_used - freed + estimated_tokens <= effective_tpm:
                        break
                tpm_wait = max(0.05, quota.window_seconds - (now_mono - target_ts))

        key_ready_in = max(cd_rem, rpd_wait, rpm_wait, tpm_wait)

        sole_cooling_ok = (
            allow_cooling_sole_key
            and len(pool) == 1
            and rpd_wait == 0.0
            and rpm_wait == 0.0
            and tpm_wait == 0.0
            and not is_busy_inflight
        )

        if (key_ready_in <= 0.0 and not is_busy_inflight) or sole_cooling_ok:
            recent_err_ts = getattr(limiter, "_recent_error_mono", {}).get(kt, 0.0)
            recent_error_penalty = 1 if (recent_err_ts > 0.0 and (now_mono - recent_err_ts) < 600.0) else 0
            ready_candidates.append(
                {
                    "key": k,
                    "kid": kid,
                    "kt": kt,
                    "quota": quota,
                    "in_flight": in_flight,
                    "recent_error_penalty": recent_error_penalty,
                    "rpm_used": rpm_used,
                    "tpm_used": tpm_used,
                    "rpd_used": rpd_used,
                    "rpm_ratio": rpm_used / max(1, quota.rpm),
                    "tpm_ratio": tpm_used / max(1, quota.tpm),
                    "rpd_ratio": rpd_used / max(1, quota.rpd),
                }
            )
        else:
            if earliest_ready_in is None or key_ready_in < earliest_ready_in:
                earliest_ready_in = key_ready_in
            if is_busy_inflight and rpd_wait == 0.0 and key_ready_in <= max(0.0, remaining_budget):
                has_inflight_busy = True

    return (
        ready_candidates,
        earliest_ready_in,
        rpd_blocked_count,
        forbidden_count,
        pool_rpd_used,
        pool_rpd_cap,
        has_inflight_busy,
    )


def waiter_can_use_ready(waiter: Any, ready_candidates: list[dict[str, Any]]) -> bool:
    """Return True when a queued waiter has at least one matching ready key with TPM headroom."""
    return any(
        c["kid"] in waiter.key_ids
        and (
            c["tpm_used"] == 0
            or c["tpm_used"] + waiter.est_tokens <= int(c["quota"].tpm * c["quota"].tpm_safety_factor)
        )
        for c in ready_candidates
    )


def select_ready_candidate_locked(
    limiter: Any,
    canon: str,
    pool: list[str],
    pool_idx: dict[str, int],
    ready_candidates: list[dict[str, Any]],
    estimated_tokens: int,
    preferred_key: Optional[str],
    prefer_sticky_cache: bool,
) -> dict[str, Any]:
    """Choose the best ready candidate honoring sticky cache preference and fair 1% RPD round-robin."""
    if prefer_sticky_cache and preferred_key:
        for cand in ready_candidates:
            q_c = cand["quota"]
            if (
                cand["key"] == preferred_key
                and cand["in_flight"] == 0
                and cand["rpm_ratio"] < 0.6
                and ((cand["tpm_used"] + estimated_tokens) / max(1, q_c.tpm)) < 0.6
                and cand["rpd_ratio"] < 0.85
            ):
                return cand

    cursor = limiter._rr_cursors[canon] % len(pool)
    chosen = min(
        ready_candidates,
        key=lambda c: (
            c["in_flight"],
            c.get("recent_error_penalty", 0),
            max(c["rpm_ratio"], c["tpm_ratio"]),
            int(c["rpd_ratio"] * 100),
            (pool_idx[c["key"]] - cursor) % len(pool),
        ),
    )
    limiter._rr_cursors[canon] = (pool_idx[chosen["key"]] + 1) % len(pool)
    return chosen


def effective_adaptive_min_interval_locked(limiter: Any, canon: str, base_interval: float, now_mono: float) -> float:
    """Return effective dispatch spacing including any active bare-429 adaptive pacing."""
    adaptive_entry = limiter._adaptive_pace_until.get(canon)
    if adaptive_entry is None:
        return base_interval
    if now_mono < adaptive_entry[1]:
        return max(base_interval, float(adaptive_entry[0]))
    limiter._adaptive_pace_until.pop(canon, None)
    return base_interval


def record_adaptive_clean_commit_locked(limiter_cls: Any, canon_model: str) -> None:
    """Decay adaptive pacing back to zero after 3 consecutive clean commits."""
    if canon_model in limiter_cls._adaptive_pace_until:
        streak = limiter_cls._adaptive_clean_streak.get(canon_model, 0) + 1
        if streak >= 3:
            limiter_cls._adaptive_pace_until.pop(canon_model, None)
            limiter_cls._adaptive_clean_streak.pop(canon_model, None)
        else:
            limiter_cls._adaptive_clean_streak[canon_model] = streak


def apply_transient_error_cooldown_locked(
    limiter_cls: Any,
    lease: Any,
    kt: tuple[str, str],
    kind_val: str,
    parsed: Any,
    today_pt: str,
    now_mono: float,
    now_wall: float,
) -> Any:
    """Apply transient 429/5xx cooldowns, bare-429 adaptive pacing, and cross-wrapper burst shield."""
    is_bare_zero = (
        kind_val == "rpm_exhausted"
        and bool(getattr(parsed, "is_bare_capacity_429", False))
        and lease.prior_rpm_count == 0
    )
    eff_cd = (12.0 + random.uniform(1.0, 4.0)) if is_bare_zero else parsed.cooldown_seconds
    parsed_for_sync = parsed
    parsed_dc: object = parsed
    if is_bare_zero and is_dataclass(parsed_dc) and not isinstance(parsed_dc, type):
        parsed_for_sync = dataclass_replace(parsed_dc, cooldown_seconds=eff_cd)
    limiter_cls._cooldowns_mono[kt] = max(limiter_cls._cooldowns_mono.get(kt, 0.0), now_mono + eff_cd)
    limiter_cls._cooldown_reasons[kt] = kind_val
    if kind_val in ("tpm_exhausted", "rpm_exhausted"):
        limiter_cls._recent_error_mono[kt] = now_mono
    if kind_val in ("tpm_exhausted", "rpm_exhausted") and parsed.quota_value and parsed.quota_value > 0:
        q = get_model_quota(lease.canon_model, tier="paid" if lease.is_paid else "free", key_id=lease.key_id)
        metric = "tpm" if kind_val == "tpm_exhausted" else "rpm"
        cur_lim = q.tpm if metric == "tpm" else q.rpm
        if int(parsed.quota_value) < cur_lim:
            _CALIBRATED_LIMITS[(lease.canon_model, lease.key_id, metric)] = (
                today_pt,
                int(parsed.quota_value),
            )
    limiter_cls._mirror_provider_cooldown(lease.api_key, lease.canon_model, now_wall + eff_cd)
    if kind_val in ("tpm_exhausted", "rpm_exhausted"):
        limiter_cls._check_shared_project_collision_locked(lease, kind_val, now_mono)
        if lease.prior_rpm_count == 0:
            if is_bare_zero:
                limiter_cls._adaptive_clean_streak.pop(lease.canon_model, None)
                prev_entry = limiter_cls._adaptive_pace_until.get(lease.canon_model)
                prev_iv = prev_entry[0] if (prev_entry is not None and now_mono < prev_entry[1]) else 0.0
                next_iv = min(1.2, 0.25 if prev_iv <= 0.0 else round(prev_iv * 1.8, 2))
                limiter_cls._adaptive_pace_until[lease.canon_model] = (next_iv, now_mono + 90.0)
            distinct_kids = {
                ev[1] for ev in limiter_cls._recent_zero_429s.get(lease.canon_model, ()) if ev[2] == kind_val
            }
            if len(distinct_kids) >= 3:
                shield_cd = (
                    12.0 + random.uniform(0.0, 3.0) if is_bare_zero else min(max(float(eff_cd or 15.0), 5.0), 30.0)
                )
                limiter_cls._model_qps_until[lease.canon_model] = max(
                    limiter_cls._model_qps_until.get(lease.canon_model, 0.0),
                    now_mono + shield_cd,
                )
    return parsed_for_sync


__all__ = [
    "apply_transient_error_cooldown_locked",
    "effective_adaptive_min_interval_locked",
    "record_adaptive_clean_commit_locked",
    "scan_ready_candidates_locked",
    "select_ready_candidate_locked",
    "waiter_can_use_ready",
]
