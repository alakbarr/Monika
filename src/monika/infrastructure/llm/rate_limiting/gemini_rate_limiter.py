"""
GeminiRateLimiter — Per-model, per-key RPM/TPM/RPD quota scheduler with 4-tier priority queue.
Tracks quotas per (canonical_model, key_id) with US/Pacific midnight RPD reset and atomic JSON persistence.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Optional

from monika.core.paths import get_data_dir
from monika.infrastructure.llm.rate_limiting.gemini_quota_alerts import (
    check_shared_project_collision_locked,
    dispatch_quota_warning_task,
    notify_key_forbidden,
    notify_rpd_exhausted,
    notify_rpd_threshold_if_needed,
    persist_daily_count_async,
    schedule_quota_warning,
)
from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import (
    _CALIBRATED_LIMITS,
    _CATALOG_MODEL_QUOTAS,
    _CUSTOM_QUOTAS,
    _PROVIDER_RATE_CONFIG,
    _STATE_IO_LOCK,
    _STATE_LOCK,
    GeminiKeyLease,
    GeminiModelQuota,
    GeminiQuotaExhaustedError,
    _get_num_keys,
    _resolve_quota_cfg,
    canonical_gemini_model_name,
    compute_all_models_snapshot,
    compute_usage_snapshot,
    configure_from_settings,
    estimate_gemini_payload_tokens,
    get_model_quota,
    get_pool_key_counts,
    get_quota_for_model,
    get_today_pt,
    load_db_quota_counts,
    load_disk_state,
    persist_db_quota_count,
    resolve_gemini_priority,
    save_disk_state,
    seconds_until_midnight_pt,
    try_acquire_locked,
)

logger = logging.getLogger("TradingAgent.GeminiRateLimiter")

_QUOTA_LOCK: Optional[asyncio.Lock] = None
_QUOTA_LOCK_LOOP: Any = None


@dataclass
class _QueueWaiter:
    priority: int
    seq: int
    est_tokens: int
    event: asyncio.Event
    loop: asyncio.AbstractEventLoop
    cancelled: bool = False


def _get_quota_lock() -> asyncio.Lock:
    global _QUOTA_LOCK, _QUOTA_LOCK_LOOP
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if _QUOTA_LOCK is None or _QUOTA_LOCK_LOOP != loop:
        _QUOTA_LOCK = asyncio.Lock()
        _QUOTA_LOCK_LOOP = loop
    return _QUOTA_LOCK


class GeminiRateLimiter:
    """Thread-safe and event-loop-safe Gemini per-(model, key_id) quota scheduler."""

    _STATE_LOCK: ClassVar[threading.RLock] = threading.RLock()
    _STATE_IO_LOCK: ClassVar[threading.RLock] = threading.RLock()

    _daily_counts: ClassVar[dict[Any, dict[str, Any]]] = {}
    _rpm_windows: ClassVar[dict[tuple[str, str], deque[Any]]] = defaultdict(deque)
    _tpm_leases: ClassVar[dict[tuple[str, str], dict[str, tuple[float, int]]]] = defaultdict(dict)
    _in_flight: ClassVar[dict[tuple[str, str], int]] = defaultdict(int)
    _cooldowns_mono: ClassVar[dict[Any, float]] = {}
    _cooldown_reasons: ClassVar[dict[Any, str]] = {}
    _waiters: ClassVar[dict[str, list[_QueueWaiter]]] = defaultdict(list)
    _waiter_seq: ClassVar[int] = 0
    _rr_cursors: ClassVar[dict[str, int]] = defaultdict(int)
    _recent_zero_429s: ClassVar[dict[str, list[tuple[float, str, str]]]] = defaultdict(list)
    _last_shared_proj_warn: ClassVar[dict[str, float]] = {}
    _sent_quota_alerts: ClassVar[set[tuple[str, str, str]]] = set()
    _disk_loaded: ClassVar[bool] = False
    _save_scheduled: ClassVar[bool] = False

    _rpm_lock: ClassVar[Optional[asyncio.Lock]] = None
    _rpm_lock_loop: ClassVar[Any] = None
    _BACKGROUND_TASKS: ClassVar[set[asyncio.Task[Any]]] = set()
    _initialized: ClassVar[bool] = False

    def __init__(self, session: Any = None) -> None:
        self._session = session

    @classmethod
    def configure_from_settings(cls, settings: dict[str, Any]) -> None:
        configure_from_settings(settings)

    @classmethod
    def _get_rpm_lock(cls) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if cls._rpm_lock is None or cls._rpm_lock_loop != loop:
            cls._rpm_lock = asyncio.Lock()
            cls._rpm_lock_loop = loop
        return cls._rpm_lock

    @staticmethod
    def _resolve_key_id(api_key: Optional[str] = None) -> str:
        if api_key:
            return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]
        return "default"

    @classmethod
    def _state_file_path(cls) -> Path:
        return get_data_dir() / "gemini_rate_limit_state.json"

    @classmethod
    def _ensure_disk_loaded(cls) -> None:
        with cls._STATE_LOCK:
            if cls._disk_loaded:
                return
            cls._disk_loaded = True
            load_disk_state(cls._state_file_path(), cls._daily_counts, cls._cooldowns_mono, cls._cooldown_reasons)

    @classmethod
    def _save_state(cls) -> None:
        save_disk_state(cls._state_file_path(), cls._daily_counts, cls._cooldowns_mono, cls._cooldown_reasons)

    @classmethod
    async def _flush_state_task(cls, delay: float) -> None:
        if delay > 0.0:
            await asyncio.sleep(delay)
        with cls._STATE_LOCK:
            cls._save_scheduled = False
        await asyncio.to_thread(cls._save_state)

    @classmethod
    def _schedule_state_save(cls, *, immediate: bool = False) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        with cls._STATE_LOCK:
            if cls._save_scheduled and not immediate:
                return
            cls._save_scheduled = True
            task = asyncio.create_task(cls._flush_state_task(0.0 if immediate else 2.0))
            cls._BACKGROUND_TASKS.add(task)
            task.add_done_callback(cls._BACKGROUND_TASKS.discard)

    @classmethod
    async def _dispatch_quota_warning_task(cls, alert_key: tuple[str, str, str], message: str) -> None:
        await dispatch_quota_warning_task(cls, alert_key, message)

    @classmethod
    def _schedule_quota_warning(cls, alert_key: tuple[str, str, str], message: str) -> None:
        schedule_quota_warning(cls, alert_key, message)

    @classmethod
    def _wake_waiters_locked(cls, canon_model: str) -> None:
        waiters = cls._waiters.get(canon_model)
        if not waiters:
            return
        live = [w for w in waiters if not w.cancelled]
        live.sort(key=lambda w: (w.priority, w.seq))
        cls._waiters[canon_model] = live
        for w in live:
            if not w.loop.is_closed():
                w.loop.call_soon_threadsafe(w.event.set)

    @classmethod
    def _prune_key_windows_locked(
        cls,
        kt: tuple[str, str],
        window_seconds: float,
        now_mono: float,
        now_wall: float,
        today_pt: str,
    ) -> None:
        rpm_win = cls._rpm_windows[kt]
        while rpm_win:
            head = rpm_win[0]
            ts = head[0] if isinstance(head, tuple) else float(head)
            ref_now = now_wall if (not isinstance(head, tuple) and ts > 1e9) else now_mono
            if ref_now - ts > window_seconds:
                rpm_win.popleft()
            else:
                break

        tpm_map = cls._tpm_leases[kt]
        expired_lids = [lid for lid, (ts, _tok) in tpm_map.items() if now_mono - ts > window_seconds]
        for lid in expired_lids:
            del tpm_map[lid]

        if cls._daily_counts.get(kt, {}).get("date") != today_pt:
            cls._daily_counts[kt] = {"date": today_pt, "count": 0}

    @classmethod
    def _check_shared_project_collision_locked(cls, lease: GeminiKeyLease, kind: str, now_mono: float) -> None:
        check_shared_project_collision_locked(cls, lease, kind, now_mono)

    @classmethod
    def _mirror_provider_cooldown(
        cls, api_key: str, canon_model: str, until_wall: float, *, is_forbidden: bool = False
    ) -> None:
        from monika.infrastructure.providers.gemini.client import GeminiProvider

        if is_forbidden:
            GeminiProvider._key_cooldowns[("FORBIDDEN", api_key)] = until_wall
            GeminiProvider._key_cooldowns[("ALL", api_key)] = until_wall
        else:
            GeminiProvider._key_cooldowns[(canon_model, api_key)] = until_wall

    @classmethod
    def _provider_cooldown_remaining(cls, api_key: str, canon_model: str, now_wall: float) -> tuple[bool, float]:
        from monika.infrastructure.providers.gemini.client import GeminiProvider

        f_exp = GeminiProvider._key_cooldowns.get(("FORBIDDEN", api_key), 0.0)
        if f_exp > now_wall:
            return (True, f_exp - now_wall)
        all_exp = GeminiProvider._key_cooldowns.get(("ALL", api_key), 0.0)
        mod_exp = GeminiProvider._key_cooldowns.get((canon_model, api_key), 0.0)
        return (False, max(0.0, all_exp - now_wall, mod_exp - now_wall))

    async def acquire_lease(
        self,
        model: str,
        candidate_keys: list[str],
        *,
        estimated_tokens: int = 0,
        task_role: Optional[str] = None,
        exclude_keys: Optional[set[str]] = None,
        preferred_key: Optional[str] = None,
        prefer_sticky_cache: bool = False,
        tier: str = "free",
        max_wait_seconds: Optional[float] = None,
        timeout_seconds: Optional[float] = None,
        allow_cooling_sole_key: bool = False,
    ) -> GeminiKeyLease:
        """Acquire an atomic per-(model, key) lease from the priority queue."""
        self._ensure_disk_loaded()

        pool = [k for k in candidate_keys if k and (not exclude_keys or k not in exclude_keys)]
        if not pool:
            raise GeminiQuotaExhaustedError(
                f"No eligible Gemini API keys for {model}",
                model=model,
                all_keys_exhausted=True,
            )

        canon = canonical_gemini_model_name(model)
        priority, role_wait = resolve_gemini_priority(task_role)
        budget = role_wait if max_wait_seconds is None else float(max_wait_seconds)
        if timeout_seconds is not None:
            budget = min(budget, max(0.0, float(timeout_seconds) * 0.5))
        deadline_mono = time.monotonic() + max(0.0, budget)

        base_quota = get_model_quota(canon, tier=tier)
        if tier == "free" and estimated_tokens > base_quota.tpm > 0:
            raise GeminiQuotaExhaustedError(
                f"Gemini {canon} prompt ({estimated_tokens} tok) exceeds single-minute TPM limit ({base_quota.tpm})",
                model=canon,
                all_keys_exhausted=True,
                reason="prompt_exceeds_tpm",
            )

        pool_idx = {k: i for i, k in enumerate(pool)}
        loop = asyncio.get_running_loop()
        waiter: Optional[_QueueWaiter] = None

        try:
            while True:
                sleep_cap = 0.0
                with self._STATE_LOCK:
                    now_mono = time.monotonic()
                    now_wall = time.time()
                    today_pt = get_today_pt()
                    remaining_budget = deadline_mono - now_mono

                    has_higher_or_equal_waiter = waiter is None and any(
                        not w.cancelled and w.priority <= priority for w in self._waiters[canon]
                    )

                    ready_candidates: list[dict[str, Any]] = []
                    earliest_ready_in: Optional[float] = None
                    rpd_blocked_count = 0
                    forbidden_count = 0
                    pool_rpd_used = 0
                    pool_rpd_cap = 0
                    has_inflight_busy = False

                    for k in pool:
                        kid = self._resolve_key_id(k)
                        kt = (canon, kid)
                        quota = get_model_quota(canon, tier=tier, key_id=kid)
                        self._prune_key_windows_locked(kt, quota.window_seconds, now_mono, now_wall, today_pt)

                        f_mono = self._cooldowns_mono.get(("FORBIDDEN", kid), 0.0)
                        prov_forb, prov_cd_rem = self._provider_cooldown_remaining(k, canon, now_wall)
                        if f_mono > now_mono or prov_forb:
                            forbidden_count += 1
                            continue

                        kt_mono = self._cooldowns_mono.get(kt, 0.0)
                        cd_rem = max(0.0, kt_mono - now_mono, prov_cd_rem)

                        rpd_used = int(self._daily_counts.get(kt, {}).get("count", 0))
                        pool_rpd_used += rpd_used
                        pool_rpd_cap += quota.rpd
                        rpd_wait = 0.0
                        if rpd_used >= quota.rpd:
                            rpd_wait = seconds_until_midnight_pt()
                            rpd_blocked_count += 1

                        in_flight = self._in_flight[kt]
                        is_busy_inflight = in_flight >= quota.max_concurrent_per_key

                        rpm_win = self._rpm_windows[kt]
                        rpm_used = len(rpm_win)
                        rpm_wait = 0.0
                        if rpm_used >= quota.rpm and rpm_win:
                            head = rpm_win[0]
                            head_ts = head[0] if isinstance(head, tuple) else float(head)
                            head_mono = (
                                now_mono - (now_wall - head_ts)
                                if (not isinstance(head, tuple) and head_ts > 1e9)
                                else head_ts
                            )
                            rpm_wait = max(0.05, quota.window_seconds - (now_mono - head_mono))

                        tpm_map = self._tpm_leases[kt]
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
                            ready_candidates.append(
                                {
                                    "key": k,
                                    "kid": kid,
                                    "kt": kt,
                                    "quota": quota,
                                    "in_flight": in_flight,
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

                    if ready_candidates and not has_higher_or_equal_waiter:
                        chosen: Optional[dict[str, Any]] = None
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
                                    chosen = cand
                                    break

                        if chosen is None:
                            cursor = self._rr_cursors[canon] % len(pool)
                            chosen = min(
                                ready_candidates,
                                key=lambda c: (
                                    c["in_flight"],
                                    max(c["rpm_ratio"], c["tpm_ratio"]),
                                    c["rpd_ratio"],
                                    (pool_idx[c["key"]] - cursor) % len(pool),
                                ),
                            )
                            self._rr_cursors[canon] = (pool_idx[chosen["key"]] + 1) % len(pool)

                        lease_id = uuid.uuid4().hex[:12]
                        kt_c = chosen["kt"]
                        self._in_flight[kt_c] += 1
                        self._rpm_windows[kt_c].append((now_mono, lease_id))
                        if estimated_tokens > 0:
                            self._tpm_leases[kt_c][lease_id] = (now_mono, estimated_tokens)
                        self._daily_counts[kt_c] = {"date": today_pt, "count": chosen["rpd_used"] + 1}

                        if waiter is not None:
                            waiter.cancelled = True
                            if waiter in self._waiters[canon]:
                                self._waiters[canon].remove(waiter)

                        self._schedule_state_save(immediate=False)
                        notify_rpd_threshold_if_needed(
                            self.__class__,
                            canon=canon,
                            tier=tier,
                            pool_rpd_used=pool_rpd_used,
                            pool_rpd_cap=pool_rpd_cap,
                            healthy_cnt=len(pool) - forbidden_count,
                            today_pt=today_pt,
                        )
                        return GeminiKeyLease(
                            api_key=chosen["key"],
                            key_id=chosen["kid"],
                            canon_model=canon,
                            lease_id=lease_id,
                            reserved_tokens=estimated_tokens,
                            acquired_at_mono=now_mono,
                            is_paid=(tier == "paid"),
                            prior_daily_count=chosen["rpd_used"],
                            prior_rpm_count=chosen["rpm_used"],
                        )

                    all_rpd = (rpd_blocked_count + forbidden_count) == len(pool) and rpd_blocked_count > 0
                    if remaining_budget <= 0.0 or (
                        not has_inflight_busy and (earliest_ready_in is None or earliest_ready_in > remaining_budget)
                    ):
                        if all_rpd:
                            notify_rpd_exhausted(
                                self.__class__, canon=canon, healthy_cnt=len(pool) - forbidden_count, today_pt=today_pt
                            )
                        raise GeminiQuotaExhaustedError(
                            f"All Gemini keys exhausted or cooling for {canon}",
                            model=canon,
                            all_keys_exhausted=True,
                            all_keys_rpd_exhausted=all_rpd,
                            earliest_ready_in=earliest_ready_in,
                            reason="rpd_exhausted" if all_rpd else "quota_exhausted",
                        )

                    eff_wait = earliest_ready_in if earliest_ready_in is not None else 2.0
                    sleep_cap = min(remaining_budget, max(0.05, eff_wait))

                    if waiter is None:
                        self.__class__._waiter_seq += 1
                        waiter = _QueueWaiter(
                            priority=priority,
                            seq=self.__class__._waiter_seq,
                            est_tokens=estimated_tokens,
                            event=asyncio.Event(),
                            loop=loop,
                        )
                        self._waiters[canon].append(waiter)
                        self._waiters[canon].sort(key=lambda w: (w.priority, w.seq))
                    waiter.event.clear()

                try:
                    await asyncio.wait_for(waiter.event.wait(), timeout=sleep_cap)
                except TimeoutError:
                    continue
        finally:
            if waiter is not None:
                with self._STATE_LOCK:
                    waiter.cancelled = True
                    if waiter in self._waiters[canon]:
                        self._waiters[canon].remove(waiter)
                    self._wake_waiters_locked(canon)

    @classmethod
    def commit_lease(
        cls,
        lease: GeminiKeyLease,
        *,
        actual_input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        thinking_tokens: int = 0,
    ) -> None:
        """Finalize a successful Gemini call, reconciling TPM and releasing in_flight."""
        with cls._STATE_LOCK:
            if lease.released or lease.synthetic:
                lease.released = True
                return
            lease.released = True
            kt = (lease.canon_model, lease.key_id)
            cls._in_flight[kt] = max(0, cls._in_flight[kt] - 1)
            if actual_input_tokens > 0:
                cls._tpm_leases[kt][lease.lease_id] = (lease.acquired_at_mono, int(actual_input_tokens))
            cls._schedule_state_save(immediate=False)
            cls._wake_waiters_locked(lease.canon_model)

        try:
            from monika.infrastructure.credentials.credential_pool import get_credential_pool

            pool = get_credential_pool()
            if pool is not None:
                total_tok = int(actual_input_tokens + output_tokens + thinking_tokens)
                pool.report_success("gemini", lease.api_key, model=lease.canon_model, tokens=total_tok, cost_usd=0.0)
        except Exception as exc:
            logger.debug(f"CredentialPool report_success non-fatal: {exc}")

    @classmethod
    def release_on_error(
        cls,
        lease: GeminiKeyLease,
        error: Exception,
        parsed: Any,
        *,
        method_name: str = "generate",
    ) -> None:
        """Release lease on failure, rolling back reservations if unbilled and applying cooldowns."""
        kind_val = str(getattr(parsed.kind, "value", parsed.kind))
        now_wall = time.time()
        with cls._STATE_LOCK:
            if lease.released or lease.synthetic:
                lease.released = True
                return
            lease.released = True
            kt = (lease.canon_model, lease.key_id)
            cls._in_flight[kt] = max(0, cls._in_flight[kt] - 1)
            now_mono = time.monotonic()
            today_pt = get_today_pt()

            if parsed.should_rollback_usage:
                cls._tpm_leases[kt].pop(lease.lease_id, None)
                cls._rpm_windows[kt] = deque(
                    entry
                    for entry in cls._rpm_windows[kt]
                    if not (isinstance(entry, tuple) and len(entry) >= 2 and entry[1] == lease.lease_id)
                )
                if cls._daily_counts.get(kt, {}).get("date") == today_pt:
                    cls._daily_counts[kt]["count"] = max(0, int(cls._daily_counts[kt]["count"]) - 1)

            if kind_val in ("key_forbidden", "key_invalid"):
                cls._cooldowns_mono[("FORBIDDEN", lease.key_id)] = now_mono + parsed.cooldown_seconds
                cls._cooldown_reasons[("FORBIDDEN", lease.key_id)] = "forbidden"
                cls._mirror_provider_cooldown(
                    lease.api_key, lease.canon_model, now_wall + parsed.cooldown_seconds, is_forbidden=True
                )
                cls._schedule_state_save(immediate=True)
                notify_key_forbidden(
                    cls,
                    key_id=lease.key_id,
                    kind_val=kind_val,
                    canon_model=lease.canon_model,
                    today_pt=today_pt,
                    now_mono=now_mono,
                )
            elif kind_val == "rpd_exhausted":
                q = get_model_quota(lease.canon_model, tier="paid" if lease.is_paid else "free", key_id=lease.key_id)
                if parsed.quota_value and parsed.quota_value > 0 and parsed.quota_value < q.rpd:
                    _CALIBRATED_LIMITS[(lease.canon_model, lease.key_id, "rpd")] = (today_pt, int(parsed.quota_value))
                prev_cnt = cls._daily_counts.get(kt, {}).get("count", 0)
                cls._daily_counts[kt] = {
                    "date": today_pt,
                    "count": max(int(prev_cnt), int(parsed.quota_value or q.rpd)),
                }
                cls._cooldowns_mono[kt] = now_mono + parsed.cooldown_seconds
                cls._cooldown_reasons[kt] = "rpd"
                cls._mirror_provider_cooldown(lease.api_key, lease.canon_model, now_wall + parsed.cooldown_seconds)
                cls._check_shared_project_collision_locked(lease, kind_val, now_mono)
                cls._schedule_state_save(immediate=True)
            elif kind_val == "tier_limit_zero":
                cls._cooldowns_mono[kt] = now_mono + parsed.cooldown_seconds
                cls._cooldown_reasons[kt] = "tier_zero"
                cls._mirror_provider_cooldown(lease.api_key, lease.canon_model, now_wall + parsed.cooldown_seconds)
                cls._schedule_state_save(immediate=True)
            elif kind_val in ("tpm_exhausted", "rpm_exhausted", "server_overload", "stream_timeout", "network_error"):
                cls._cooldowns_mono[kt] = max(cls._cooldowns_mono.get(kt, 0.0), now_mono + parsed.cooldown_seconds)
                cls._cooldown_reasons[kt] = kind_val
                if kind_val in ("tpm_exhausted", "rpm_exhausted") and parsed.quota_value and parsed.quota_value > 0:
                    q = get_model_quota(
                        lease.canon_model, tier="paid" if lease.is_paid else "free", key_id=lease.key_id
                    )
                    metric = "tpm" if kind_val == "tpm_exhausted" else "rpm"
                    cur_lim = q.tpm if metric == "tpm" else q.rpm
                    if int(parsed.quota_value) < cur_lim:
                        _CALIBRATED_LIMITS[(lease.canon_model, lease.key_id, metric)] = (
                            today_pt,
                            int(parsed.quota_value),
                        )
                cls._mirror_provider_cooldown(lease.api_key, lease.canon_model, now_wall + parsed.cooldown_seconds)
                if kind_val in ("tpm_exhausted", "rpm_exhausted"):
                    cls._check_shared_project_collision_locked(lease, kind_val, now_mono)

            cls._wake_waiters_locked(lease.canon_model)

        try:
            from monika.infrastructure.credentials.credential_pool import get_credential_pool

            pool = get_credential_pool()
            if pool is not None:
                if kind_val in ("key_forbidden", "key_invalid"):
                    pool.report_failure(
                        "gemini",
                        lease.api_key,
                        reason="project_free_tier_forbidden_403"
                        if kind_val == "key_forbidden"
                        else (parsed.detail or "api_key_invalid_401"),
                        is_permanent=True,
                    )
                elif kind_val in ("rpd_exhausted", "tier_limit_zero", "tpm_exhausted", "rpm_exhausted"):
                    pool.report_rate_limit(
                        "gemini",
                        lease.api_key,
                        model=lease.canon_model,
                        reset_at=now_wall + parsed.cooldown_seconds,
                    )
        except Exception as exc:
            logger.debug(f"CredentialPool error sync non-fatal ({method_name}): {exc}")

    @classmethod
    def release_aborted(cls, lease: GeminiKeyLease) -> None:
        """Release an aborted/cancelled lease without applying error cooldowns."""
        with cls._STATE_LOCK:
            if lease.released or lease.synthetic:
                lease.released = True
                return
            lease.released = True
            kt = (lease.canon_model, lease.key_id)
            cls._in_flight[kt] = max(0, cls._in_flight[kt] - 1)
            cls._wake_waiters_locked(lease.canon_model)

    @classmethod
    def clear_cooldowns(cls) -> None:
        """Clear in-memory cooldowns and recent zero-usage 429 collision markers."""
        with cls._STATE_LOCK:
            cls._cooldowns_mono.clear()
            cls._cooldown_reasons.clear()
            cls._recent_zero_429s.clear()
            cls._rr_cursors.clear()

    @classmethod
    def reset_state(cls) -> None:
        """Reset all class-level state (used by unit tests)."""
        with cls._STATE_LOCK:
            cls._daily_counts.clear()
            cls._rpm_windows.clear()
            cls._tpm_leases.clear()
            cls._in_flight.clear()
            cls._cooldowns_mono.clear()
            cls._cooldown_reasons.clear()
            cls._waiters.clear()
            cls._waiter_seq = 0
            cls._rr_cursors.clear()
            cls._recent_zero_429s.clear()
            cls._last_shared_proj_warn.clear()
            cls._sent_quota_alerts.clear()
            cls._disk_loaded = False
            cls._save_scheduled = False
            cls._initialized = False
            _CUSTOM_QUOTAS.clear()
            _CATALOG_MODEL_QUOTAS.clear()
            _PROVIDER_RATE_CONFIG.clear()
            _CALIBRATED_LIMITS.clear()
            for task in list(cls._BACKGROUND_TASKS):
                task.cancel()
            cls._BACKGROUND_TASKS.clear()

    # ------------------------------------------------------------------
    # Legacy DB & try_acquire / check_quota / get_usage compatibility
    # ------------------------------------------------------------------

    @classmethod
    async def _ensure_initialized(cls, session: Any) -> None:
        """Load today's DB quota counts (legacy SystemConfig path)."""
        async with _get_quota_lock():
            if cls._initialized:
                return
            try:
                await load_db_quota_counts(session, cls._daily_counts)
                cls._initialized = True
            except Exception as e:
                cls._initialized = True
                logger.warning(f"Failed to load Gemini quota from DB: {e}")

    async def _persist_count(self, model: str, key_id: str = "default") -> None:
        """Persist current daily count to DB (legacy best-effort)."""
        await persist_db_quota_count(self._session, model, key_id, self._daily_counts)

    async def try_acquire(
        self,
        model: str,
        api_key: Optional[str] = None,
        estimated_tokens: int = 0,
    ) -> bool:
        """Atomically acquire a single RPM+TPM+RPD slot (legacy non-blocking API)."""
        if self._session:
            await self._ensure_initialized(self._session)

        today = get_today_pt()
        canon = canonical_gemini_model_name(model)
        key_id = self._resolve_key_id(api_key)
        key_tuple = (canon, key_id)

        cfg = _resolve_quota_cfg(canon, per_key=(key_id != "default"), quota_fn=get_quota_for_model)
        max_rpd = cfg.get("rpd", 0)
        max_rpm = cfg.get("rpm", 999)
        q_full = get_model_quota(canon, key_id=key_id)

        acquired = False
        async with _get_quota_lock():
            async with self._get_rpm_lock():
                acquired = try_acquire_locked(
                    self, canon, key_id, key_tuple, today, max_rpm, max_rpd, q_full, estimated_tokens
                )

        if acquired and self._daily_counts[key_tuple]["count"] % 5 == 0:
            task = asyncio.create_task(self._persist_async(canon, today, key_tuple))
            self._BACKGROUND_TASKS.add(task)
            task.add_done_callback(self._BACKGROUND_TASKS.discard)

        return acquired

    async def _persist_async(self, canon_model: str, today: str, key_tuple: tuple[str, str]) -> None:
        """Persist daily count asynchronously without blocking caller."""
        await persist_daily_count_async(self, canon_model, today, key_tuple)

    async def check_quota(self, model: str, api_key: Optional[str] = None) -> bool:
        """Check remaining daily quota without consuming a slot."""
        if self._session:
            await self._ensure_initialized(self._session)
        today = get_today_pt()
        canon = canonical_gemini_model_name(model)
        key_id = self._resolve_key_id(api_key)
        key_tuple = (canon, key_id)

        cfg = _resolve_quota_cfg(canon, per_key=(key_id != "default"), quota_fn=get_quota_for_model)
        max_rpd = cfg.get("rpd", 0)
        async with _get_quota_lock():
            entry = self._daily_counts.get(key_tuple, {})
            current = entry.get("count", 0) if entry.get("date") == today else 0
            return current < max_rpd

    async def consume_quota(self, model: str, api_key: Optional[str] = None) -> bool:
        """Deprecated: use try_acquire() or acquire_lease()."""
        return await self.try_acquire(model, api_key=api_key)

    async def get_usage(self, model: str) -> dict[str, Any]:
        """Return current daily and rolling-minute usage stats for model or category."""
        self._ensure_disk_loaded()
        if self._session:
            await self._ensure_initialized(self._session)
        _, healthy_keys, _, _ = get_pool_key_counts(self.__class__)
        try:
            cfg = get_quota_for_model(model, healthy_keys=healthy_keys)
        except TypeError:
            cfg = get_quota_for_model(model)
        return compute_usage_snapshot(self.__class__, model, cfg=cfg)

    async def get_all_models_usage(self) -> dict[str, Any]:
        """Return PT-day per-model quota snapshots and healthy-key pool summary."""
        self._ensure_disk_loaded()
        if self._session:
            await self._ensure_initialized(self._session)
        return compute_all_models_snapshot(self.__class__)
