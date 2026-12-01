"""Deduplicated PT-day Gemini quota & key-health alerting helpers."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from monika.infrastructure.llm.rate_limiting.gemini_quota_catalog import (
    get_pool_key_counts,
    get_rpd_alert_threshold_pct,
    seconds_until_midnight_pt,
)

logger = logging.getLogger("TradingAgent.GeminiRateLimiter")


async def dispatch_quota_warning_task(limiter_cls: Any, alert_key: tuple[str, str, str], message: str) -> None:
    """Dispatch a single non-blocking Gemini quota warning via the domain notifier port."""
    try:
        from monika.domain.ports.risk_ports import get_default_notifier

        notifier = get_default_notifier()
        if notifier is not None:
            await notifier.send_warning(message)
    except asyncio.CancelledError:
        with limiter_cls._STATE_LOCK:
            limiter_cls._sent_quota_alerts.discard(alert_key)
        raise
    except Exception as exc:
        with limiter_cls._STATE_LOCK:
            limiter_cls._sent_quota_alerts.discard(alert_key)
        logger.warning(f"[GeminiRateLimiter] Quota warning dispatch failed: {exc}")


def schedule_quota_warning(limiter_cls: Any, alert_key: tuple[str, str, str], message: str) -> None:
    """Schedule a deduplicated once-per-PT-day warning task when an event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    with limiter_cls._STATE_LOCK:
        if alert_key in limiter_cls._sent_quota_alerts:
            return
        limiter_cls._sent_quota_alerts.add(alert_key)
        task = asyncio.create_task(limiter_cls._dispatch_quota_warning_task(alert_key, message))
        limiter_cls._BACKGROUND_TASKS.add(task)
        task.add_done_callback(limiter_cls._BACKGROUND_TASKS.discard)


def notify_rpd_threshold_if_needed(
    limiter_cls: Any,
    *,
    canon: str,
    tier: str,
    pool_rpd_used: int,
    pool_rpd_cap: int,
    healthy_cnt: int,
    today_pt: str,
) -> None:
    """Emit a once-per-PT-day warning when healthy-pool free-tier RPD crosses threshold."""
    rpd_threshold = get_rpd_alert_threshold_pct()
    if tier == "free" and rpd_threshold > 0.0 and pool_rpd_cap > 0:
        projected_used = pool_rpd_used + 1
        used_pct = (projected_used / pool_rpd_cap) * 100.0
        if used_pct >= rpd_threshold:
            mins = int(seconds_until_midnight_pt() // 60)
            limiter_cls._schedule_quota_warning(
                (canon, "rpd_warning", today_pt),
                f"<b>Gemini RPD Quota Warning</b>\n"
                f"Model <code>{canon}</code> at {used_pct:.1f}% "
                f"({projected_used:,}/{pool_rpd_cap:,} RPD across {healthy_cnt} healthy keys).\n"
                f"Resets at 00:00 US/Pacific (~{mins // 60}h {mins % 60}m).",
            )


def notify_rpd_exhausted(limiter_cls: Any, *, canon: str, healthy_cnt: int, today_pt: str) -> None:
    """Emit a once-per-PT-day warning when all healthy keys exhaust daily RPD for a model."""
    mins = int(seconds_until_midnight_pt() // 60)
    limiter_cls._schedule_quota_warning(
        (canon, "rpd_exhausted", today_pt),
        f"<b>Gemini RPD Quota Exhausted</b>\n"
        f"All {healthy_cnt} healthy keys for <code>{canon}</code> reached daily RPD limit ({today_pt} PT).\n"
        f"Resets at 00:00 US/Pacific (~{mins // 60}h {mins % 60}m).",
    )


def notify_key_forbidden(
    limiter_cls: Any,
    *,
    key_id: str,
    kind_val: str,
    canon_model: str,
    today_pt: str,
    now_mono: float,
) -> None:
    """Emit a once-per-PT-day warning when a Gemini API key is marked FORBIDDEN or INVALID."""
    total_k, healthy_k, _forb_k, _forb_ids = get_pool_key_counts(limiter_cls, now_mono=now_mono)
    limiter_cls._schedule_quota_warning(
        (key_id, kind_val, today_pt),
        f"<b>Gemini API Key Health Warning</b>\n"
        f"Key <code>{key_id}</code> marked <code>{kind_val.upper()}</code> on "
        f"<code>{canon_model}</code> ({healthy_k}/{total_k} keys remaining healthy). "
        "Check Google AI Studio key status.",
    )


def check_shared_project_collision_locked(limiter_cls: Any, lease: Any, kind: str, now_mono: float) -> None:
    """Detect and log rapid zero-usage 429 collisions across distinct Gemini keys."""
    is_zero_rpd = kind == "rpd_exhausted" and lease.prior_daily_count == 0
    is_zero_rpm_tpm = kind in ("rpm_exhausted", "tpm_exhausted") and lease.prior_rpm_count == 0
    if not (is_zero_rpd or is_zero_rpm_tpm):
        return
    canon = lease.canon_model
    events = limiter_cls._recent_zero_429s[canon]
    events.append((now_mono, lease.key_id, kind))
    limiter_cls._recent_zero_429s[canon] = [ev for ev in events if now_mono - ev[0] <= 15.0]
    distinct_kids = {ev[1] for ev in limiter_cls._recent_zero_429s[canon] if ev[2] == kind}
    if len(distinct_kids) >= 2 and now_mono - limiter_cls._last_shared_proj_warn.get(canon, -1e9) >= 3600.0:
        limiter_cls._last_shared_proj_warn[canon] = now_mono
        logger.warning(
            f"[GeminiRateLimiter] Possible shared Google Cloud project detected "
            f"(or upstream/IP burst throttling / oversized payload) for '{canon}' "
            f"across keys {sorted(distinct_kids)} (hit {kind} with 0 local usage). "
            "Google enforces Gemini limits per GCP project, not per API key."
        )


async def persist_daily_count_async(limiter_obj: Any, canon_model: str, today: str, key_tuple: tuple[str, str]) -> None:
    """Persist daily count asynchronously without blocking caller (legacy SystemConfig path)."""
    try:
        from monika.infrastructure.database.db import get_session as _gs

        async with _gs(immediate_write=True) as persist_session:
            key_id = key_tuple[1] if isinstance(key_tuple, tuple) and len(key_tuple) >= 2 else "default"
            key = f"gemini_quota_{canon_model}_{key_id}_{today}"
            count = limiter_obj._daily_counts.get(key_tuple, {}).get("count", 0)
            from monika.infrastructure.database.models import SystemConfig as _SC

            await _SC.upsert(persist_session, key=key, value=str(count))
            await persist_session.commit()
    except Exception as e:
        logger.debug(f"Gemini quota async persist failed (non-fatal): {e}")


def sync_credential_pool_on_error(
    lease: Any,
    kind_val: str,
    parsed: Any,
    *,
    now_wall: float,
    method_name: str,
) -> None:
    """Propagate permanent/rate-limit Gemini failures to CredentialPool (best-effort)."""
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
