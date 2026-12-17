"""Stealth Playwright launch helpers, cookie normalizer, and profile cache reaper."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import concurrent.futures
import logging
import os
from pathlib import Path
import shutil
import time
from typing import Any, Literal, Optional, TypeVar

from monika.core.paths import get_data_dir

_T = TypeVar("_T")

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.Stealth")

STEALTH_CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

STEALTH_ARGS: tuple[str, ...] = (
    "--disable-blink-features=AutomationControlled",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=192",
    "--mute-audio",
    "--disable-background-networking",
    "--disable-sync",
    "--no-first-run",
    "--disable-extensions",
    "--disable-webrtc",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--in-process-gpu",
    "--disable-software-rasterizer",
    "--disable-site-isolation-trials",
    "--disable-component-extensions-with-background-pages",
    "--disable-component-update",
    "--disable-default-apps",
    "--disk-cache-size=1",
    "--media-cache-size=1",
)

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
"""

DISPOSABLE_CACHE_SUBDIRS: tuple[tuple[str, ...], ...] = (
    ("Default", "Cache"),
    ("Default", "Code Cache"),
    ("Default", "GPUCache"),
    ("Default", "Service Worker", "CacheStorage"),
    ("Default", "Service Worker", "ScriptCache"),
    ("GrShaderCache",),
    ("ShaderCache",),
)

_PRUNE_TEST_PREFIXES: tuple[str, ...] = ("test_", "debug_", "bench_", "trace_", "check_")


def build_stealth_context_kwargs() -> dict[str, Any]:
    """Return zero-trust hardened stealth Playwright browser context arguments."""
    return {
        "service_workers": "block",
        "accept_downloads": False,
        "user_agent": STEALTH_CHROME_USER_AGENT,
        "locale": "en-US",
        "extra_http_headers": {"Accept-Language": "en-US,en;q=0.9"},
    }


def should_abort_resource_type(resource_type: str, blocked_types: frozenset[str]) -> bool:
    """Return True when a Playwright request resource_type matches the blocked set."""
    return resource_type.strip().lower() in blocked_types


async def launch_browser_with_stealth_fallback(
    playwright_obj: Any,
    *,
    headless: bool = True,
    proxy_config: Optional[dict[str, Any]] = None,
    tier_mode: Literal["auto", "chrome", "chromium"] = "auto",
) -> Any:
    """Launch stealth Chromium probing system chrome -> msedge -> bundled chromium fallback."""
    common_kwargs: dict[str, Any] = {
        "headless": headless,
        "ignore_default_args": ["--enable-automation"],
        "args": list(STEALTH_ARGS),
    }
    if proxy_config is not None:
        common_kwargs["proxy"] = proxy_config

    if tier_mode == "chrome":
        attempts: tuple[Optional[str], ...] = ("chrome",)
    elif tier_mode == "chromium":
        attempts = (None,)
    else:
        attempts = ("chrome", "msedge", None)
    last_exc: Optional[Exception] = None
    for idx, channel in enumerate(attempts):
        launch_kwargs = dict(common_kwargs)
        if channel is not None:
            launch_kwargs["channel"] = channel
        try:
            browser = await playwright_obj.chromium.launch(**launch_kwargs)
            if channel is None and last_exc is not None:
                logger.warning(
                    "[Playwright] Native chrome/msedge unavailable (%s); running bundled Playwright chromium fallback.",
                    last_exc,
                )
            return browser
        except Exception as exc:
            last_exc = exc
            if idx < len(attempts) - 1:
                logger.debug(f"[Playwright] Launch probe failed for channel={channel!r}: {exc}")
    assert last_exc is not None
    raise last_exc


def normalize_playwright_cookies(
    raw_cookies: Any,
    *,
    default_domain: str = ".x.com",
) -> list[dict[str, Any]]:
    """Normalize dict (`{name: value}`) or list-of-dicts session cookies into Playwright cookie objects."""
    if not raw_cookies:
        return []
    out: list[dict[str, Any]] = []
    if isinstance(raw_cookies, dict):
        for name, val in raw_cookies.items():
            c_name = str(name or "").strip()
            if not c_name:
                continue
            out.append(
                {
                    "name": c_name,
                    "value": "" if val is None else str(val),
                    "domain": default_domain,
                    "path": "/",
                    "secure": True,
                }
            )
        return out

    if isinstance(raw_cookies, list):
        for item in raw_cookies:
            if not isinstance(item, dict):
                continue
            c_name = str(item.get("name") or "").strip()
            if not c_name:
                continue
            domain = str(item.get("domain") or "").strip() or default_domain
            entry: dict[str, Any] = {
                "name": c_name,
                "value": "" if item.get("value") is None else str(item.get("value")),
                "domain": domain,
                "path": str(item.get("path") or "/"),
                "secure": bool(item.get("secure", True)),
            }
            if "httpOnly" in item:
                entry["httpOnly"] = bool(item["httpOnly"])
            raw_same_site = item.get("sameSite")
            if isinstance(raw_same_site, str):
                norm_ss = raw_same_site.strip().lower()
                ss_map = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None"}
                if norm_ss in ss_map:
                    entry["sameSite"] = ss_map[norm_ss]
            out.append(entry)
    return out


def get_profiles_dir() -> Path:
    """Return (creating if absent) legacy browser profile storage directory under get_data_dir()."""
    p = get_data_dir() / "sessions" / "browser_profile"
    p.mkdir(parents=True, exist_ok=True)
    return p


def prune_browser_profile_caches(
    max_cache_size_mb: float = 50.0,
    profile_name: Optional[str] = None,
) -> int:
    """Prune disposable cache directories across `get_data_dir()/sessions/browser_profile` exceeding threshold."""
    profiles_dir = get_profiles_dir()
    if not profiles_dir.exists():
        return 0

    total_freed_bytes = 0
    threshold_bytes = int(max_cache_size_mb * 1024 * 1024)
    candidates = [profiles_dir / profile_name] if profile_name else list(profiles_dir.iterdir())
    for profile in candidates:
        if not profile.exists() or not profile.is_dir():
            continue
        profile_cache_bytes = 0
        paths_to_prune: list[tuple[Path, int]] = []
        for sub_parts in DISPOSABLE_CACHE_SUBDIRS:
            target = profile
            for part in sub_parts:
                target = target / part
            if target.exists() and target.is_dir():
                subdir_bytes = 0
                for root, _, files in os.walk(str(target)):
                    for fname in files:
                        try:
                            subdir_bytes += os.path.getsize(os.path.join(root, fname))
                        except OSError as exc:
                            logger.debug("Chromium profile size stat skipped for %s: %s", fname, exc)
                paths_to_prune.append((target, subdir_bytes))
                profile_cache_bytes += subdir_bytes

        if profile_cache_bytes > threshold_bytes:
            for path, subdir_bytes in paths_to_prune:
                try:
                    shutil.rmtree(str(path), ignore_errors=True)
                    total_freed_bytes += subdir_bytes
                except Exception as err:
                    logger.debug(f"[ProfileReaper] Error removing {path}: {err}")

    if profile_name is None:
        prune_stale_test_profiles(max_age_days=7.0)
    return total_freed_bytes


def prune_stale_test_profiles(max_age_days: float = 7.0) -> int:
    """Purge stale temporary test/debug/bench browser profile directories older than `max_age_days`."""
    profiles_dir = get_profiles_dir()
    if not profiles_dir.exists():
        return 0
    cutoff = time.time() - (max_age_days * 86400.0)
    removed_count = 0
    for profile in profiles_dir.iterdir():
        if not profile.is_dir():
            continue
        name_lower = profile.name.lower()
        if any(name_lower.startswith(prefix) for prefix in _PRUNE_TEST_PREFIXES):
            try:
                if profile.stat().st_mtime < cutoff:
                    shutil.rmtree(str(profile), ignore_errors=True)
                    removed_count += 1
            except Exception as err:
                logger.debug(f"[ProfileReaper] Could not prune {profile.name}: {err}")
    return removed_count


def run_coro_sync(coro_fn: Callable[[], Awaitable[_T]]) -> _T:
    """Run an async coroutine cleanly from sync CLI scripts or legacy synchronous callers."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_await_coro(coro_fn))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(_await_coro(coro_fn))).result()


async def _await_coro(coro_fn: Callable[[], Awaitable[_T]]) -> _T:
    return await coro_fn()


__all__ = [
    "DISPOSABLE_CACHE_SUBDIRS",
    "STEALTH_ARGS",
    "STEALTH_CHROME_USER_AGENT",
    "STEALTH_INIT_SCRIPT",
    "build_stealth_context_kwargs",
    "get_profiles_dir",
    "launch_browser_with_stealth_fallback",
    "normalize_playwright_cookies",
    "prune_browser_profile_caches",
    "prune_stale_test_profiles",
    "run_coro_sync",
    "should_abort_resource_type",
]
