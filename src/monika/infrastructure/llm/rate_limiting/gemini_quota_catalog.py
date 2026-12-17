"""Gemini quota catalog, canonical model normalization, priority resolution, and token estimation."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import zoneinfo
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.http_retry import RateLimitError

logger = logging.getLogger("TradingAgent.GeminiRateLimiter")

PT_TZ = zoneinfo.ZoneInfo("America/Los_Angeles")

_STATE_LOCK = threading.RLock()
_STATE_IO_LOCK = threading.RLock()

_CUSTOM_QUOTAS: dict[str, int] = {}
_CATALOG_MODEL_QUOTAS: dict[str, dict[str, int | float]] = {}
_PROVIDER_RATE_CONFIG: dict[str, float] = {}
_CALIBRATED_LIMITS: dict[tuple[str, str, str], tuple[str, int]] = {}

DEFAULT_CORE_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-decision-1",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
    "gemini-embedding-2",
)


class GeminiQuotaExhaustedError(RateLimitError):
    """Raised when all candidate Gemini keys for a model are exhausted or exceed wait budget."""

    def __init__(
        self,
        message: str,
        *,
        model: str = "",
        all_keys_exhausted: bool = True,
        all_keys_rpd_exhausted: bool = False,
        earliest_ready_in: Optional[float] = None,
        reason: str = "quota_exhausted",
        body: str = "",
        retry_after: Optional[float] = None,
    ) -> None:
        self.model = model
        self.all_keys_exhausted = all_keys_exhausted
        self.all_keys_rpd_exhausted = all_keys_rpd_exhausted
        self.earliest_ready_in = earliest_ready_in
        self.exhaustion_reason = reason
        super().__init__(
            message=message,
            body=body or message,
            retry_after=retry_after if retry_after is not None else earliest_ready_in,
            status=429,
        )


@dataclass(frozen=True)
class GeminiModelQuota:
    rpm: int
    tpm: int
    rpd: int
    max_concurrent_per_key: int = 2
    tpm_safety_factor: float = 0.90
    window_seconds: float = 62.0
    min_dispatch_interval_seconds: float = 0.0


@dataclass
class GeminiKeyLease:
    api_key: str
    key_id: str
    canon_model: str
    lease_id: str
    reserved_tokens: int
    acquired_at_mono: float
    is_paid: bool = False
    prior_daily_count: int = 0
    prior_rpm_count: int = 0
    synthetic: bool = False
    released: bool = False
    payload_fingerprint: Optional[str] = None


def get_today_pt() -> str:
    """Return today's date string in US/Pacific (aligned with Google AI Studio RPD reset)."""
    return datetime.now(PT_TZ).strftime("%Y-%m-%d")


def seconds_until_midnight_pt() -> float:
    """Return seconds until next US/Pacific midnight."""
    now_pt = datetime.now(PT_TZ)
    next_midnight = (now_pt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(60.0, (next_midnight - now_pt).total_seconds())


def canonical_gemini_model_name(model_name: str) -> str:
    """Normalize Gemini model name to canonical form (strip provider prefixes, -high, resolve aliases)."""
    if not model_name:
        return ""
    m = model_name.strip()
    prefixes = ("models/", "gc/", "ag/", "google/", "gemini:")
    changed = True
    while changed:
        changed = False
        for prefix in prefixes:
            if m.startswith(prefix):
                m = m[len(prefix) :]
                changed = True
    if m.endswith("-high"):
        m = m[:-5]
    try:
        from monika.core.models.resolver import resolve_wire_model
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        resolved = resolve_wire_model("gemini", m, snap)
        return resolved or m
    except OSError, ValueError, RuntimeError:
        return m


def _read_secret_or_env(var_name: str) -> str:
    try:
        from monika.core.security.credential_vault import vault

        val = vault.get_secret(var_name)
        if val and val.strip():
            return val.strip()
    except Exception as exc:
        logger.debug("Vault lookup skipped for %s: %s", var_name, exc)
    return os.getenv(var_name, "").strip()


def _get_num_keys() -> int:
    raw = _read_secret_or_env("GEMINI_API_KEYS")
    keys = [k for k in raw.split(",") if k.strip()]
    if not keys:
        single = _read_secret_or_env("GEMINI_API_KEY")
        if single:
            keys = [single]
    return max(1, len(keys))


def _builtin_per_key_quota(canon_lower: str, tier: str = "free") -> tuple[int, int, int]:
    """Return built-in per-key (rpm, tpm, rpd) matching live Google AI Studio Table A.1."""
    if "decision" in canon_lower:
        return (200, 50_000, _CUSTOM_QUOTAS.get("decision_daily_quota_per_key", 10_000))
    if canon_lower.startswith("antigravity-preview-"):
        return (60, 100_000, _CUSTOM_QUOTAS.get("interactions_daily_quota_per_key", 100))
    if "embedding" in canon_lower:
        return (100, 30_000, 1_000)
    if "gemma" in canon_lower:
        return (30, 16_000, 14_400)
    if "2.5-flash-lite" in canon_lower:
        return (10, 250_000, _CUSTOM_QUOTAS.get("flash_lite_daily_quota", 20))
    if "lite" in canon_lower:
        return (15, 250_000, _CUSTOM_QUOTAS.get("flash_lite_daily_quota", 500))
    if any(k in canon_lower for k in ("pro", "argon", "carbon", "neon", "ultra")):
        if tier == "free":
            return (2, 125_000, 25)
        return (360, 2_000_000, _CUSTOM_QUOTAS.get("pro_daily_quota", 10_000))
    return (5, 250_000, _CUSTOM_QUOTAS.get("flash_daily_quota", 20))


def get_model_quota(
    model_name: str,
    *,
    tier: str = "free",
    key_id: Optional[str] = None,
) -> GeminiModelQuota:
    """Resolve effective per-key GeminiModelQuota with catalog and self-calibration overlays."""
    canon = canonical_gemini_model_name(model_name)
    canon_lower = canon.lower()
    with _STATE_LOCK:
        rpm, tpm, rpd = _builtin_per_key_quota(canon_lower, tier=tier)
        cat = _CATALOG_MODEL_QUOTAS.get(canon_lower)
        cat_mc: Optional[int] = None
        min_dispatch_interval = 0.0
        if cat:
            if "rpm" in cat:
                rpm = int(cat["rpm"])
            if "tpm" in cat:
                tpm = int(cat["tpm"])
            if "rpd" in cat:
                rpd = int(cat["rpd"])
            if "max_concurrent_per_key" in cat:
                cat_mc = int(cat["max_concurrent_per_key"])
            if "min_dispatch_interval_seconds" in cat:
                min_dispatch_interval = float(cat["min_dispatch_interval_seconds"])

        if key_id:
            today_pt = get_today_pt()
            cal_rpm = _CALIBRATED_LIMITS.get((canon, key_id, "rpm"))
            if cal_rpm and cal_rpm[0] == today_pt:
                rpm = min(rpm, cal_rpm[1])
            cal_tpm = _CALIBRATED_LIMITS.get((canon, key_id, "tpm"))
            if cal_tpm and cal_tpm[0] == today_pt:
                tpm = min(tpm, cal_tpm[1])
            cal_rpd = _CALIBRATED_LIMITS.get((canon, key_id, "rpd"))
            if cal_rpd and cal_rpd[0] == today_pt:
                rpd = min(rpd, cal_rpd[1])

        cfg_mc = _PROVIDER_RATE_CONFIG.get("max_concurrent_per_key")
        if cat_mc is not None:
            max_concurrent = int(cat_mc)
        elif cfg_mc is not None:
            max_concurrent = int(cfg_mc)
        else:
            max_concurrent = 1 if rpm <= 5 else 2

        safety_factor = float(_PROVIDER_RATE_CONFIG.get("tpm_safety_factor", 0.90))
        window_seconds = float(_PROVIDER_RATE_CONFIG.get("window_seconds", 62.0))

    return GeminiModelQuota(
        rpm=rpm,
        tpm=tpm,
        rpd=rpd,
        max_concurrent_per_key=max(1, max_concurrent),
        tpm_safety_factor=safety_factor,
        window_seconds=window_seconds,
        min_dispatch_interval_seconds=max(0.0, min_dispatch_interval),
    )


def get_rpd_alert_threshold_pct() -> float:
    """Return configured pool RPD warning threshold percentage (0 = disabled, default 85%)."""
    with _STATE_LOCK:
        return float(_PROVIDER_RATE_CONFIG.get("rpd_alert_threshold_pct", 85.0))


def get_pool_key_counts(
    limiter_cls: Any,
    *,
    now_mono: Optional[float] = None,
) -> tuple[int, int, int, list[str]]:
    """Return (total_keys, healthy_keys, forbidden_keys, forbidden_key_ids) for configured Gemini keys."""
    import time

    total_keys = _get_num_keys()
    ref_mono = time.monotonic() if now_mono is None else now_mono
    with limiter_cls._STATE_LOCK:
        forbidden_ids = sorted(
            str(cd_key[1])
            for cd_key, until_mono in list(limiter_cls._cooldowns_mono.items())
            if isinstance(cd_key, tuple) and len(cd_key) >= 2 and cd_key[0] == "FORBIDDEN" and until_mono > ref_mono
        )
    forbidden_keys = len(forbidden_ids)
    healthy_keys = max(0, total_keys - forbidden_keys)
    return (total_keys, healthy_keys, forbidden_keys, forbidden_ids)


def get_quota_for_model(
    model_name: str,
    *,
    per_key: bool = False,
    healthy_keys: Optional[int] = None,
) -> dict[str, int]:
    """Return backward-compatible {'rpd': ..., 'rpm': ...} quota dict."""
    canon_lower = canonical_gemini_model_name(model_name).lower()
    tier = "paid" if any(k in canon_lower for k in ("pro", "argon", "carbon", "neon", "ultra")) else "free"
    q = get_model_quota(model_name, tier=tier)
    if per_key or tier == "paid":
        mult = 1
    elif healthy_keys is not None:
        mult = max(0, int(healthy_keys))
    else:
        mult = _get_num_keys()
    return {"rpd": q.rpd * mult, "rpm": q.rpm * mult}


def _sync_gemini_rl_from_dict(rl_cfg: dict[str, Any]) -> None:
    for wait_key in (
        "hot_path_max_wait_seconds",
        "interactive_max_wait_seconds",
        "normal_max_wait_seconds",
    ):
        if wait_key in rl_cfg and rl_cfg[wait_key] is not None:
            _PROVIDER_RATE_CONFIG[wait_key] = max(0.0, float(rl_cfg[wait_key]))
    if "max_concurrent_per_key" in rl_cfg and rl_cfg["max_concurrent_per_key"] is not None:
        _PROVIDER_RATE_CONFIG["max_concurrent_per_key"] = float(max(1, int(rl_cfg["max_concurrent_per_key"])))
    if "tpm_safety_factor" in rl_cfg and rl_cfg["tpm_safety_factor"] is not None:
        sf = float(rl_cfg["tpm_safety_factor"])
        _PROVIDER_RATE_CONFIG["tpm_safety_factor"] = min(1.0, max(0.5, sf))
    if "window_seconds" in rl_cfg and rl_cfg["window_seconds"] is not None:
        ws = float(rl_cfg["window_seconds"])
        _PROVIDER_RATE_CONFIG["window_seconds"] = min(120.0, max(60.0, ws))
    if "rpd_alert_threshold_pct" in rl_cfg and rl_cfg["rpd_alert_threshold_pct"] is not None:
        rpd_pct = float(rl_cfg["rpd_alert_threshold_pct"])
        _PROVIDER_RATE_CONFIG["rpd_alert_threshold_pct"] = min(100.0, max(0.0, rpd_pct))


def _record_catalog_quota(canon_key: str, rl: dict[str, Any]) -> None:
    parsed_rl: dict[str, int | float] = {}
    for field in ("rpm", "tpm", "rpd", "max_concurrent_per_key"):
        val = rl.get(field)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and int(val) > 0:
            parsed_rl[field] = int(val)
    iv_val = rl.get("min_dispatch_interval_seconds")
    if isinstance(iv_val, (int, float)) and not isinstance(iv_val, bool):
        iv_f = float(iv_val)
        if math.isfinite(iv_f) and iv_f >= 0.0:
            parsed_rl["min_dispatch_interval_seconds"] = min(10.0, iv_f)
    if parsed_rl:
        _CATALOG_MODEL_QUOTAS[canon_key] = parsed_rl


def configure_from_settings(settings: dict[str, Any]) -> None:
    """Load per-key Gemini quotas, UDMC rate_limits, and wait budgets from catalog and settings."""
    with _STATE_LOCK:
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            gem_prov = snap.provider_index.get("gemini")
            if gem_prov is not None and gem_prov.rate_limits is not None:
                _sync_gemini_rl_from_dict(gem_prov.rate_limits.model_dump(exclude_none=True))
            for mid, mspec in snap.document.models.items():
                if mspec.provider == "gemini" and mspec.rate_limits is not None:
                    rl_dict = mspec.rate_limits.model_dump(exclude_none=True)
                    if rl_dict:
                        _record_catalog_quota(canonical_gemini_model_name(mid).lower(), rl_dict)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC Gemini rate-limit load skipped: %s", exc)

        llm_cfg = (settings or {}).get("llm", {})
        if not isinstance(llm_cfg, dict):
            llm_cfg = {}

        model_catalog = llm_cfg.get("model_catalog", {})
        if isinstance(model_catalog, dict):
            for entry_key, entry in model_catalog.items():
                if not isinstance(entry, dict):
                    continue
                if entry.get("provider") not in ("gemini", None):
                    continue
                rl = entry.get("rate_limits")
                if not isinstance(rl, dict):
                    continue
                _record_catalog_quota(canonical_gemini_model_name(str(entry_key)).lower(), rl)
                raw_mname = entry.get("model_name")
                if isinstance(raw_mname, str) and raw_mname.strip():
                    _record_catalog_quota(canonical_gemini_model_name(raw_mname).lower(), rl)

        gemini_cfg = (settings or {}).get("gemini", {}) or llm_cfg.get("providers", {}).get("gemini", {})
        if isinstance(gemini_cfg, dict):
            legacy_map = {
                "flash_daily_quota": "flash_daily_quota",
                "flash_lite_daily_quota": "flash_lite_daily_quota",
                "decision_daily_quota": "decision_daily_quota_per_key",
                "interactions_daily_quota": "interactions_daily_quota_per_key",
                "pro_daily_quota": "pro_daily_quota",
            }
            for src_key, dst_key in legacy_map.items():
                if src_key in gemini_cfg and gemini_cfg[src_key] is not None:
                    _CUSTOM_QUOTAS[dst_key] = max(1, int(gemini_cfg[src_key]))

            rl_cfg = gemini_cfg.get("rate_limits") or gemini_cfg.get("rate_limiting") or {}
            if isinstance(rl_cfg, dict):
                _sync_gemini_rl_from_dict(rl_cfg)


def _resolve_quota_cfg(canon: str, per_key: bool, quota_fn: Any = None) -> dict[str, int]:
    """Resolve model quota config with backward compatibility for 1-arg get_quota_for_model stubs."""
    fn = quota_fn if quota_fn is not None else get_quota_for_model
    if not per_key:
        return fn(canon)
    try:
        return fn(canon, per_key=True)
    except TypeError:
        return fn(canon)


def estimate_gemini_payload_tokens(payload: Any) -> int:
    """Estimate Gemini input token count without double-counting raw base64 inlineData."""
    from monika.core.primitives.prompt_primitives import estimate_tokens

    text_chunks: list[str] = []
    media_tokens = 0

    def _walk(obj: Any) -> None:
        nonlocal media_tokens
        if obj is None or isinstance(obj, (bool, int, float)):
            return
        if isinstance(obj, str):
            if obj:
                text_chunks.append(obj)
            return
        if isinstance(obj, list):
            for item in obj:
                _walk(item)
            return
        if isinstance(obj, dict):
            block_type = str(obj.get("type") or "").strip().lower()
            if block_type in ("image", "audio", "video", "document", "file") and (
                "data" in obj or isinstance(obj.get("source"), dict)
            ):
                if block_type == "audio":
                    raw_b64 = str(obj.get("data") or (obj.get("source") or {}).get("data") or "")
                    media_tokens += max(256, len(raw_b64) // 256)
                else:
                    media_tokens += 1100
                return
            if "inlineData" in obj and isinstance(obj["inlineData"], dict):
                inline = obj["inlineData"]
                mime = str(inline.get("mimeType") or "").lower()
                raw_b64 = str(inline.get("data") or "")
                if mime.startswith("image/"):
                    media_tokens += 512
                elif mime.startswith("audio/"):
                    media_tokens += max(256, len(raw_b64) // 256)
                else:
                    media_tokens += 256
            for k, v in obj.items():
                if k in ("inlineData", "generationConfig"):
                    if k == "generationConfig" and isinstance(v, dict) and "responseSchema" in v:
                        text_chunks.append(json.dumps(v["responseSchema"], separators=(",", ":")))
                    continue
                if k in ("response_format", "tools", "questions"):
                    text_chunks.append(json.dumps(v, separators=(",", ":"), default=str))
                    continue
                _walk(v)

    _walk(payload)
    text_tokens = estimate_tokens("\n".join(text_chunks)) if text_chunks else 0
    return max(64, text_tokens + media_tokens)


def resolve_gemini_priority(task_role: Optional[str]) -> tuple[int, float]:
    """Map task_role to (priority_tier, max_wait_seconds)."""
    from monika.infrastructure.providers.circuit_breaker import HOT_PATH_ROLES

    r = (task_role or "").strip().lower()
    with _STATE_LOCK:
        hot_wait = float(_PROVIDER_RATE_CONFIG.get("hot_path_max_wait_seconds", 10.0))
        interactive_wait = float(_PROVIDER_RATE_CONFIG.get("interactive_max_wait_seconds", 20.0))
        normal_wait = float(_PROVIDER_RATE_CONFIG.get("normal_max_wait_seconds", 65.0))

    if r in HOT_PATH_ROLES:
        return (0, hot_wait)
    if r.startswith(("chat_", "voice_")) or r in ("coding_agent", "cua_desktop_operator"):
        return (1, interactive_wait)
    if r == "embedding" or r.startswith(("memory_", "background_", "benchmark", "eval", "deep_research")):
        return (3, normal_wait)
    return (2, normal_wait)


def load_disk_state(
    path: Any,
    daily_counts: dict[Any, dict[str, Any]],
    cooldowns_mono: dict[Any, float],
    cooldown_reasons: dict[Any, str],
) -> None:
    """Load persisted daily counts, calibrated limits, and long cooldowns from JSON."""
    import time

    if not path.exists():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.debug(f"Failed to read Gemini rate-limit state file: {exc}")
        return
    if not isinstance(raw, dict):
        return

    today_pt = get_today_pt()
    now_wall = time.time()
    now_mono = time.monotonic()

    if raw.get("date_pt") == today_pt:
        daily = raw.get("daily_counts")
        if isinstance(daily, dict):
            for k, cnt in daily.items():
                if isinstance(k, str) and "||" in k and isinstance(cnt, (int, float)):
                    canon, kid = k.split("||", 1)
                    kt = (canon, kid)
                    prev = daily_counts.get(kt, {})
                    prev_cnt = prev.get("count", 0) if prev.get("date") == today_pt else 0
                    daily_counts[kt] = {"date": today_pt, "count": max(prev_cnt, int(cnt))}

        cals = raw.get("calibrated_limits")
        if isinstance(cals, dict):
            for k, lim_val in cals.items():
                if isinstance(k, str) and k.count("||") == 2 and isinstance(lim_val, (int, float)):
                    canon, kid, metric = k.split("||", 2)
                    if int(lim_val) > 0:
                        _CALIBRATED_LIMITS[(canon, kid, metric)] = (today_pt, int(lim_val))

    cds = raw.get("long_cooldowns")
    if isinstance(cds, dict):
        for k, entry in cds.items():
            if not isinstance(k, str) or "||" not in k or not isinstance(entry, dict):
                continue
            until_utc = entry.get("until_utc")
            reason = str(entry.get("reason") or "rpd")
            if not isinstance(until_utc, (int, float)):
                continue
            rem = float(until_utc) - now_wall
            if rem <= 0.0:
                continue
            part_a, part_b = k.split("||", 1)
            cd_key = (part_a, part_b)
            cooldowns_mono[cd_key] = max(cooldowns_mono.get(cd_key, 0.0), now_mono + rem)
            cooldown_reasons[cd_key] = reason


def save_disk_state(
    path: Any,
    daily_counts: dict[Any, dict[str, Any]],
    cooldowns_mono: dict[Any, float],
    cooldown_reasons: dict[Any, str],
) -> None:
    """Atomically snapshot and write rate-limit state JSON to disk."""
    import tempfile
    import time

    with _STATE_LOCK:
        today_pt = get_today_pt()
        now_wall = time.time()
        now_mono = time.monotonic()

        daily_out: dict[str, int] = {}
        for kt, val in daily_counts.items():
            if isinstance(kt, tuple) and len(kt) == 2 and isinstance(val, dict) and val.get("date") == today_pt:
                daily_out[f"{kt[0]}||{kt[1]}"] = int(val.get("count", 0))

        cds_out: dict[str, dict[str, Any]] = {}
        for cd_key, until_mono in cooldowns_mono.items():
            rem = until_mono - now_mono
            if rem > 120.0 and isinstance(cd_key, tuple) and len(cd_key) == 2:
                cds_out[f"{cd_key[0]}||{cd_key[1]}"] = {
                    "until_utc": round(now_wall + rem, 3),
                    "reason": cooldown_reasons.get(cd_key, "rpd"),
                }

        cals_out: dict[str, int] = {}
        for (canon, kid, metric), (dt, lim_val) in _CALIBRATED_LIMITS.items():
            if dt == today_pt:
                cals_out[f"{canon}||{kid}||{metric}"] = int(lim_val)

        payload = {
            "version": 1,
            "date_pt": today_pt,
            "daily_counts": daily_out,
            "long_cooldowns": cds_out,
            "calibrated_limits": cals_out,
        }

    with _STATE_IO_LOCK:
        tmp_path: Optional[str] = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(path.parent),
                prefix="gemini_rl_",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = tf.name
                json.dump(payload, tf, separators=(",", ":"))
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.debug(f"Gemini state save failed (non-fatal): {exc}")
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)


async def load_db_quota_counts(session: Any, daily_counts: dict[Any, dict[str, Any]]) -> None:
    """Load today's DB quota counts into daily_counts (legacy SystemConfig path)."""
    today = get_today_pt()
    from sqlalchemy import select
    from monika.infrastructure.database.models import SystemConfig

    prefix = "gemini_quota_%"
    suffix = f"%_{today}"
    cfgs = (
        (
            await session.execute(
                select(SystemConfig).where(SystemConfig.key.like(prefix)).where(SystemConfig.key.like(suffix))
            )
        )
        .scalars()
        .all()
    )
    for cfg in cfgs:
        parts = cfg.key.split("_")
        if len(parts) < 4:
            continue
        if len(parts) >= 5 and len(parts[-2]) == 12 and all(c in "0123456789abcdef" for c in parts[-2]):
            raw_model = "_".join(parts[2:-2])
            key_id = parts[-2]
        else:
            raw_model = "_".join(parts[2:-1])
            key_id = "default"
        canon_model = canonical_gemini_model_name(raw_model)
        try:
            count = int(cfg.value) if cfg.value else 0
        except ValueError:
            count = 0
        daily_counts[(canon_model, key_id)] = {"date": today, "count": count}


async def persist_db_quota_count(
    session: Any,
    model: str,
    key_id: str,
    daily_counts: dict[Any, dict[str, Any]],
) -> None:
    """Persist current daily count to DB (legacy best-effort)."""
    if not session:
        return
    try:
        today = get_today_pt()
        canon = canonical_gemini_model_name(model)
        key = f"gemini_quota_{canon}_{key_id}_{today}"
        count = daily_counts.get((canon, key_id), {}).get("count", 0)
        from monika.infrastructure.database.models import SystemConfig

        await SystemConfig.upsert(session, key=key, value=str(count))
        await session.commit()
    except Exception as e:
        logger.debug(f"Gemini quota persist failed (non-fatal): {e}")


def compute_usage_snapshot(limiter_cls: Any, model: str, *, cfg: Optional[dict[str, int]] = None) -> dict[str, Any]:
    """Compute daily and rolling-minute usage snapshot for a model or category."""
    import time

    today = get_today_pt()
    q = model.lower().strip()
    now_mono = time.monotonic()
    now_wall = time.time()
    total_keys, healthy_keys, forbidden_keys, _ = get_pool_key_counts(limiter_cls, now_mono=now_mono)
    resolved_cfg = cfg if cfg is not None else get_quota_for_model(model, healthy_keys=healthy_keys)
    max_rpd = resolved_cfg.get("rpd", 0)
    max_rpm = resolved_cfg.get("rpm", 0)
    is_category_query = q in ("flash", "flash_lite", "flash-lite")

    with limiter_cls._STATE_LOCK:
        if is_category_query:
            total_used = 0
            for k, val in list(limiter_cls._daily_counts.items()):
                if not isinstance(k, tuple) or not isinstance(val, dict) or val.get("date") != today:
                    continue
                m_str = str(k[0]).lower()
                c_count = int(val.get("count", 0))
                if q in ("flash_lite", "flash-lite"):
                    if "lite" in m_str:
                        total_used += c_count
                elif "flash" in m_str and "lite" not in m_str:
                    total_used += c_count
            current = total_used
            rpm_used = tpm_used = queue_depth = cooling_keys = rpd_exhausted_keys = max_tpm = 0
        else:
            canon = canonical_gemini_model_name(model)
            q_model = get_model_quota(canon)
            max_tpm = q_model.tpm * healthy_keys
            current = rpm_used = tpm_used = cooling_keys = rpd_exhausted_keys = 0
            for k, val in list(limiter_cls._daily_counts.items()):
                if isinstance(k, tuple) and k[0] == canon and isinstance(val, dict) and val.get("date") == today:
                    cnt = int(val.get("count", 0))
                    current += cnt
                    if cnt >= q_model.rpd:
                        rpd_exhausted_keys += 1
            for kt, win in list(limiter_cls._rpm_windows.items()):
                if kt[0] == canon:
                    limiter_cls._prune_key_windows_locked(kt, q_model.window_seconds, now_mono, now_wall, today)
                    rpm_used += len(win)
                    tpm_used += sum(tok for _ts, tok in limiter_cls._tpm_leases[kt].values())
            for cd_key, until_mono in list(limiter_cls._cooldowns_mono.items()):
                if isinstance(cd_key, tuple) and cd_key[0] == canon and until_mono > now_mono:
                    cooling_keys += 1
            queue_depth = sum(1 for w in limiter_cls._waiters.get(canon, []) if not w.cancelled)

    pct_used = round((current / max_rpd) * 100.0, 1) if max_rpd > 0 else 0.0
    return {
        "tier": model,
        "date": today,
        "used": current,
        "remaining": max(0, max_rpd - current),
        "max_rpd": max_rpd,
        "pct_used": pct_used,
        "rpm_used": rpm_used,
        "max_rpm": max_rpm,
        "tpm_used": tpm_used,
        "max_tpm": max_tpm,
        "queue_depth": queue_depth,
        "cooling_keys": cooling_keys,
        "rpd_exhausted_keys": rpd_exhausted_keys,
        "forbidden_keys": forbidden_keys,
        "total_keys": total_keys,
        "healthy_keys": healthy_keys,
        "reset_tz": "America/Los_Angeles",
        "seconds_until_reset_pt": round(seconds_until_midnight_pt(), 1),
    }


def compute_all_models_snapshot(limiter_cls: Any) -> dict[str, Any]:
    """Return PT-day per-model quota snapshots and healthy-key pool summary."""
    import time

    today = get_today_pt()
    now_mono = time.monotonic()
    total_keys, healthy_keys, forbidden_keys, forbidden_ids = get_pool_key_counts(limiter_cls, now_mono=now_mono)
    active_models: set[str] = set(DEFAULT_CORE_GEMINI_MODELS)
    with limiter_cls._STATE_LOCK:
        for k, val in list(limiter_cls._daily_counts.items()):
            if isinstance(k, tuple) and len(k) >= 2 and isinstance(val, dict) and val.get("date") == today:
                m_name = str(k[0]).strip()
                if m_name:
                    active_models.add(m_name)

    models_out: dict[str, dict[str, Any]] = {
        m_name: compute_usage_snapshot(limiter_cls, m_name) for m_name in sorted(active_models)
    }
    return {
        "models": models_out,
        "pool": {
            "total_keys": total_keys,
            "healthy_keys": healthy_keys,
            "forbidden_keys": forbidden_keys,
            "forbidden_key_ids": forbidden_ids,
            "date_pt": today,
            "reset_tz": "America/Los_Angeles",
            "seconds_until_reset_pt": round(seconds_until_midnight_pt(), 1),
        },
    }


def try_acquire_locked(
    limiter: Any,
    canon: str,
    key_id: str,
    key_tuple: tuple[str, str],
    today: str,
    max_rpm: int,
    max_rpd: int,
    q_full: GeminiModelQuota,
    estimated_tokens: int,
) -> bool:
    """Atomically check cooldowns/RPM/TPM/RPD and reserve a legacy slot under _STATE_LOCK."""
    import time
    import uuid

    with limiter._STATE_LOCK:
        now_wall = time.time()
        now_mono = time.monotonic()
        if limiter._cooldowns_mono.get(("FORBIDDEN", key_id), 0.0) > now_mono:
            return False
        if limiter._cooldowns_mono.get(key_tuple, 0.0) > now_mono:
            return False

        limiter._prune_key_windows_locked(key_tuple, 60.0, now_mono, now_wall, today)
        window = limiter._rpm_windows[key_tuple]

        if len(window) >= max_rpm:
            logger.warning(f"Gemini {canon} [{key_id}] RPM limit reached ({len(window)}/{max_rpm})")
            return False

        if estimated_tokens > 0:
            tpm_used = sum(tok for _ts, tok in limiter._tpm_leases[key_tuple].values())
            if tpm_used + estimated_tokens > int(q_full.tpm * q_full.tpm_safety_factor):
                return False

        current = int(limiter._daily_counts[key_tuple]["count"])
        if max_rpd > 0 and current >= max_rpd:
            logger.warning(f"Gemini {canon} [{key_id}] daily quota exhausted ({current}/{max_rpd})")
            return False

        lid = uuid.uuid4().hex[:12]
        window.append((now_mono, lid))
        if estimated_tokens > 0:
            limiter._tpm_leases[key_tuple][lid] = (now_mono, estimated_tokens)
        limiter._daily_counts[key_tuple]["count"] = current + 1
        return True
