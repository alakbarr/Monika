"""
GroqRateLimiter — In-memory rate limiter untuk Groq API.
Groq memiliki limit sangat ketat: RPM 30, RPD 250-1000.
"""

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, ClassVar, Optional

from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.GroqRateLimiter")


def _state_file_path() -> Path:
    return get_data_dir() / "groq_rate_limit_state.json"


def _hash_key_id(api_key: Optional[str]) -> str:
    if not api_key:
        return "default"
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


_STATE_IO_LOCK = threading.RLock()


def get_api_keys() -> list[str]:
    """Parse GROQ_API_KEYS env var. Fallback ke GROQ_API_KEY (backward compat)."""
    raw = os.getenv("GROQ_API_KEYS", os.getenv("GROQ_API_KEY", ""))
    return [k.strip() for k in raw.split(",") if k.strip()]


_num_keys = max(1, len(get_api_keys()))

# Quota per model alias (per individual key)
GROQ_QUOTA_PER_KEY = {
    "groq/compound": {"rpm": 30, "rpd": 250, "tpm": 70000},
    "groq/compound-mini": {"rpm": 30, "rpd": 250, "tpm": 70000},
    "groq-compound": {"rpm": 30, "rpd": 250, "tpm": 70000},
    "openai/gpt-oss-120b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
    "openai/gpt-oss-20b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
    "groq-gpt-oss-120b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
    "groq-gpt-oss-20b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
    "qwen/qwen3.6-27b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
    "qwen/qwen3.8-27b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 2000000},
    "groq-qwen3.8-27b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 2000000},
    "groq-qwen3.6-27b": {"rpm": 30, "rpd": 1000, "tpm": 8000, "tpd": 200000},
}
DEFAULT_QUOTA_PER_KEY = {"rpm": 30, "rpd": 250, "tpm": 70000}

# Expose multiplied quota for backward compatibility
GROQ_QUOTA = {k: {sub_k: sub_v * _num_keys for sub_k, sub_v in v.items()} for k, v in GROQ_QUOTA_PER_KEY.items()}
DEFAULT_QUOTA = {k: v * _num_keys for k, v in DEFAULT_QUOTA_PER_KEY.items()}


def _resolve_groq_quota_per_key(model: str) -> dict[str, int]:
    """Resolve Groq per-key RPM/RPD/TPM/TPD limits dynamically from UDMC rate_limits + legacy fallback."""
    base = dict(GROQ_QUOTA_PER_KEY.get(model, DEFAULT_QUOTA_PER_KEY))
    try:
        from monika.core.models.resolver import resolve_model_entry
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        _, spec = resolve_model_entry(model, snap, provider_hint="groq")
        if spec is not None and spec.rate_limits is not None:
            for k in ("rpm", "rpd", "tpm", "tpd"):
                val = getattr(spec.rate_limits, k, None)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and int(val) > 0:
                    base[k] = int(val)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Optional UDMC Groq rate_limits lookup skipped: %s", exc)
    return base


class GroqRateLimiter:
    """Sliding window rate limiter untuk Groq API — keyed per (model, key_id)."""

    _rpm_windows: ClassVar[dict] = defaultdict(deque)
    _daily_counts: ClassVar[dict] = {}
    _cooldowns: ClassVar[dict] = {}
    _lock: ClassVar[Optional[asyncio.Lock]] = None
    _lock_loop: ClassVar[Any] = None
    _loaded_from_disk: ClassVar[bool] = False

    @classmethod
    def _get_lock(cls) -> asyncio.Lock:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if cls._lock is None or cls._lock_loop != current_loop:
            cls._lock = asyncio.Lock()
            cls._lock_loop = current_loop
        return cls._lock

    @classmethod
    def _ensure_loaded(cls):
        with _STATE_IO_LOCK:
            if cls._loaded_from_disk:
                return
            cls._loaded_from_disk = True
            state_file = _state_file_path()
            try:
                if state_file.exists():
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                    groq_data = data.get("groq", data)
                    counts = groq_data.get("daily_counts", {})
                    for k_str, val in counts.items():
                        if "||" in k_str:
                            model, key_id = k_str.split("||", 1)
                            cls._daily_counts[(model, key_id)] = val
                    cooldowns = groq_data.get("cooldowns", {})
                    for k_str, until in cooldowns.items():
                        if "||" in k_str:
                            model, key_id = k_str.split("||", 1)
                            cls._cooldowns[(model, key_id)] = until
            except Exception as e:
                logger.debug(f"Could not load Groq rate limit state from disk: {e}")

    @classmethod
    def _save_state(cls):
        state_file = _state_file_path()
        tmp_name = None
        with _STATE_IO_LOCK:
            try:
                state_file.parent.mkdir(parents=True, exist_ok=True)
                daily_payload = {
                    f"{k[0]}||{k[1]}": v for k, v in list(cls._daily_counts.items()) if isinstance(k, tuple)
                }
                now_ts = time.time()
                cooldown_payload = {
                    f"{k[0]}||{k[1]}": v for k, v in list(cls._cooldowns.items()) if isinstance(k, tuple) and v > now_ts
                }
                data = {"groq": {"daily_counts": daily_payload, "cooldowns": cooldown_payload, "updated_at": now_ts}}
                with tempfile.NamedTemporaryFile("w", dir=state_file.parent, delete=False, encoding="utf-8") as tf:
                    json.dump(data, tf, indent=2)
                    tmp_name = tf.name
                os.replace(tmp_name, state_file)
            except Exception as e:
                if tmp_name and os.path.exists(tmp_name):
                    try:
                        os.remove(tmp_name)
                    except OSError as exc:
                        logger.debug("Failed removing temp Groq rate limit file %s: %s", tmp_name, exc)
                logger.debug(f"Could not save Groq rate limit state to disk: {e}")

    @classmethod
    async def _save_state_async(cls):
        await asyncio.to_thread(cls._save_state)

    def _resolve_key_id(self, api_key: Optional[str] = None) -> str:
        return _hash_key_id(api_key)

    @classmethod
    def mark_cooldown(cls, model: str, api_key: Optional[str] = None, cooldown_seconds: float = 3600) -> None:
        """Tandai kunci API / model sedang dalam masa cooldown (misal setelah HTTP 429)."""
        cls._ensure_loaded()
        key_id = _hash_key_id(api_key)
        key_tuple = (model, key_id)
        until = time.time() + cooldown_seconds
        cls._cooldowns[key_tuple] = until
        cls._save_state()
        logger.warning(f"Groq [{key_id}] cooldown marked for {model} until {time.ctime(until)} ({cooldown_seconds}s)")

    async def try_acquire(self, model: str, api_key: Optional[str] = None) -> bool:
        self._ensure_loaded()
        quota = _resolve_groq_quota_per_key(model)
        max_rpm = quota.get("rpm", 30)
        max_rpd = quota.get("rpd", 250)
        today = time.strftime("%Y-%m-%d", time.gmtime())
        now = time.time()
        key_tuple = (model, self._resolve_key_id(api_key))

        async with self._get_lock():
            # Check cooldown
            if key_tuple in self._cooldowns:
                cooldown_until = self._cooldowns[key_tuple]
                if now < cooldown_until:
                    logger.warning(f"Groq {model} [{key_tuple[1]}] is in cooldown for {int(cooldown_until - now)}s")
                    return False
                else:
                    self._cooldowns.pop(key_tuple, None)

            # RPM check
            window = self._rpm_windows[key_tuple]
            while window and now - window[0] > 60.0:
                window.popleft()
            if len(window) >= max_rpm:
                logger.warning(f"Groq {model} [{key_tuple[1]}] RPM limit reached ({len(window)}/{max_rpm})")
                return False

            # RPD check
            if self._daily_counts.get(key_tuple, {}).get("date") != today:
                self._daily_counts[key_tuple] = {"date": today, "count": 0}
            count = self._daily_counts[key_tuple]["count"]
            if count >= max_rpd:
                logger.warning(f"Groq {model} [{key_tuple[1]}] RPD limit reached ({count}/{max_rpd})")
                return False

            window.append(now)
            self._daily_counts[key_tuple]["count"] += 1
            await self._save_state_async()
            return True

    async def check_quota(self, model: str, api_key: Optional[str] = None) -> bool:
        self._ensure_loaded()
        quota = _resolve_groq_quota_per_key(model)
        today = time.strftime("%Y-%m-%d", time.gmtime())
        key_tuple = (model, self._resolve_key_id(api_key))
        async with self._get_lock():
            if key_tuple in self._cooldowns and time.time() < self._cooldowns[key_tuple]:
                return False
            if self._daily_counts.get(key_tuple, {}).get("date") != today:
                return True
            return self._daily_counts[key_tuple]["count"] < quota.get("rpd", 250)

    async def get_usage(self, model: str, api_key: Optional[str] = None) -> dict:
        self._ensure_loaded()
        quota = _resolve_groq_quota_per_key(model)
        today = time.strftime("%Y-%m-%d", time.gmtime())
        key_tuple = (model, self._resolve_key_id(api_key))
        count = 0
        if self._daily_counts.get(key_tuple, {}).get("date") == today:
            count = self._daily_counts[key_tuple]["count"]
        cooldown_remaining = max(0, int(self._cooldowns.get(key_tuple, 0) - time.time()))
        return {
            "model": model,
            "key_id": key_tuple[1],
            "date": today,
            "used": count,
            "remaining": max(0, quota.get("rpd", 250) - count),
            "max_rpd": quota.get("rpd", 250),
            "max_rpm": quota.get("rpm", 30),
            "cooldown_remaining_s": cooldown_remaining,
        }

    @classmethod
    def reset(cls, model: Optional[str] = None) -> None:
        if model:
            keys_to_del_rpm = [k for k in cls._rpm_windows if (isinstance(k, tuple) and k[0] == model) or k == model]
            for k in keys_to_del_rpm:
                cls._rpm_windows.pop(k, None)
            keys_to_del_daily = [k for k in cls._daily_counts if (isinstance(k, tuple) and k[0] == model) or k == model]
            for k in keys_to_del_daily:
                cls._daily_counts.pop(k, None)
            keys_to_del_cd = [k for k in cls._cooldowns if (isinstance(k, tuple) and k[0] == model) or k == model]
            for k in keys_to_del_cd:
                cls._cooldowns.pop(k, None)
        else:
            cls._rpm_windows.clear()
            cls._daily_counts.clear()
            cls._cooldowns.clear()
        cls._save_state()
