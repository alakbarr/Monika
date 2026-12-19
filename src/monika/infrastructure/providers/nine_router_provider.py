"""
NineRouterProvider — Provider untuk 9Router (NymRouter) AI Proxy & Gateway.
Mendukung routing 40+ provider AI, format translation (OpenAI-compatible),
smart auto-fallback (Subscription -> Cheap -> Free), RTK token compression,
dan dynamic model introspection via GET /v1/models.
Base URL default: http://localhost:20128/v1
"""

import asyncio
import hashlib
import logging
import os
import threading
import time
from typing import Any, ClassVar, Dict, List, Optional

from monika.core.models.store import ModelCatalogStore
from monika.infrastructure.providers.base_provider import (
    resolve_catalog_api_key,
    resolve_catalog_model_spec,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.openai_provider import OpenAIProvider, validate_provider_base_url

logger = logging.getLogger("TradingAgent.NineRouterProvider")

_NINEROUTER_PREFIXES: tuple[str, ...] = (
    "kr/",
    "if/",
    "oc/",
    "ocz/",
    "mmf/",
    "gc/",
    "af/",
    "ag/",
    "cx/",
    "cc/",
    "gh/",
    "combo/",
)


def get_9router_free_model_ids() -> frozenset[str]:
    """Return live free-tier model IDs routed via 9Router from UDMC."""
    snap = ModelCatalogStore.get_instance().get_snapshot()
    ids: set[str] = set()
    for mid, spec in snap.document.models.items():
        if (spec.provider == "ninerouter" or "ninerouter" in spec.provider_wire_models) and spec.pricing.is_free:
            ids.add(mid.lower())
            if spec.wire_model:
                ids.add(spec.wire_model.lower())
    return frozenset(ids)


def normalize_9router_model_name(model_name: str) -> str:
    """Normalisasi identifier model untuk 9Router berbasis katalog UDMC."""
    if not model_name:
        return ""
    clean = str(model_name).strip()
    low = clean.lower()
    if low.startswith("9router/"):
        clean = clean[8:].strip()
    elif low.startswith("9r/"):
        clean = clean[3:].strip()
    if not clean:
        return ""

    snap = ModelCatalogStore.get_instance().get_snapshot()
    nr_prov = snap.provider_index.get("ninerouter")
    if nr_prov is not None:
        alias_hit = nr_prov.model_aliases.get(clean) or nr_prov.model_aliases.get(clean.lower())
        if alias_hit:
            return alias_hit

    low_clean = clean.lower()
    if low_clean.startswith(_NINEROUTER_PREFIXES):
        return low_clean
    mspec = snap.model_index.get(low_clean)
    if mspec is not None and mspec.provider == "ninerouter":
        return mspec.wire_model or clean
    return clean


class NineRouterProvider(OpenAIProvider):
    """
    Provider untuk 9Router (NymRouter) Local/Remote AI Gateway.
    Menggunakan OpenAI-compatible API endpoint (default: http://localhost:20128/v1).
    Mendukung dynamic model discovery, multi-vendor prefix routing, dan free-tier tracking.
    """

    _client_pool: ClassVar[Dict[str, Any]] = {}
    _pool_lock: ClassVar[threading.RLock] = threading.RLock()

    def __init__(
        self,
        model: str,
        max_tokens: int = 8192,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        resolved_model = normalize_9router_model_name(model)
        self.raw_model_name = model

        # Resolusi Base URL
        provider_cfg = resolve_provider_runtime_config(settings, "ninerouter", "9router", "nine_router")
        resolved_base_url = validate_provider_base_url(
            base_url
            or os.getenv("NINEROUTER_BASE_URL")
            or os.getenv("NINEROUTER_URL")
            or provider_cfg.get("base_url")
            or "http://localhost:20128/v1"
        )

        # Resolusi API Key (default sk-9router-local jika tidak diatur)
        resolved_api_key = (
            resolve_catalog_api_key(
                "ninerouter",
                explicit_key=api_key,
                settings=settings,
                fallback_envs=("NINEROUTER_API_KEY", "NINEROUTER_KEY"),
            )
            or "sk-9router-local"
        )

        super().__init__(
            model=resolved_model,
            max_tokens=max_tokens,
            api_key=resolved_api_key,
            settings=settings,
            temperature=temperature,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            provider_name="9router",
            init_client=False,
            resolve_openai_env_key=False,
            **kwargs,
        )

        self.provider_name = "9router"
        self.model = resolved_model
        self.temperature = temperature
        self.base_url = resolved_base_url
        self.api_key = resolved_api_key
        self.is_free = self.is_model_free(resolved_model) or self.is_model_free(model)

        # Inisialisasi client khusus untuk 9Router endpoint
        self.client = self._get_client(self.api_key, self.base_url)

    def _get_provider_name(self) -> str:
        return "9router"

    def is_model_free(self, model_name: Optional[str] = None) -> bool:
        """Cek apakah model termasuk free-tier 9Router berdasarkan katalog UDMC."""
        target = normalize_9router_model_name(model_name or self.model).lower()
        if not target:
            return False
        spec = resolve_catalog_model_spec(target, provider_hint="ninerouter")
        if spec is not None:
            return bool(spec.pricing.is_free)
        if target in get_9router_free_model_ids():
            return True
        return target.endswith(":free") or ":free" in target or target.startswith("combo/free")

    @staticmethod
    def _pool_cache_key(base_url: str, api_key: str) -> str:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"{base_url}::{loop_id}::{key_hash}"

    def _get_client(self, api_key: str, base_url: str):
        """Returns or initializes a pooled AsyncOpenAI client for the 9Router endpoint."""
        validated_url = validate_provider_base_url(base_url)
        cache_key = self._pool_cache_key(validated_url, api_key)
        with self.__class__._pool_lock:
            cached = self.__class__._client_pool.get(cache_key)
            if cached is not None:
                return cached
            try:
                from openai import AsyncOpenAI

                provider_cfg = resolve_provider_runtime_config(self.settings, "ninerouter", "9router", "nine_router")
                timeout_sec = float(provider_cfg.get("timeout_seconds", 180.0))
                explicit_retries = self.kwargs.get("max_retries")
                max_retries = int(
                    explicit_retries if explicit_retries is not None else provider_cfg.get("max_retries", 0)
                )

                client = AsyncOpenAI(
                    api_key=api_key,
                    base_url=validated_url,
                    timeout=timeout_sec,
                    max_retries=max_retries,
                    default_headers={
                        "HTTP-Referer": "https://monika.local",
                        "X-Title": "Monika MT5 Trading Agent (9Router Gateway)",
                        "X-Session-ID": "monika_9router_session",
                    },
                )
                self.__class__._client_pool[cache_key] = client
                return client
            except ImportError:
                logger.warning("OpenAI package not installed. Run `pip install openai`.")
                return None

    async def fetch_available_models(self, timeout: float = 5.0) -> List[Dict[str, Any]]:
        """
        Dynamic Model Introspection:
        Mengambil daftar model real-time dari 9Router instance via GET /v1/models.
        """
        if not self.client:
            return []
        try:
            import asyncio

            coro = self.client.models.list()
            response = await asyncio.wait_for(coro, timeout=timeout)
            models = []
            for m in getattr(response, "data", []):
                model_id = getattr(m, "id", None)
                if model_id:
                    models.append(
                        {
                            "id": model_id,
                            "owned_by": getattr(m, "owned_by", "9router"),
                            "is_free": self.is_model_free(model_id),
                        }
                    )
            logger.info(f"[9Router] Introspected {len(models)} active models from {self.base_url}")
            return models
        except Exception as e:
            logger.debug(f"[9Router] Failed to fetch live models from {self.base_url}: {e}")
            return []

    @classmethod
    def is_alive(cls, host: str = "127.0.0.1", port: int = 20128) -> bool:
        """Cek apakah 9Router gateway aktif di localhost/remote port."""
        return is_9router_alive(host, port)

    @classmethod
    def ensure_running(cls, host: str = "127.0.0.1", port: int = 20128, wait_seconds: float = 3.0) -> bool:
        """Pastikan 9Router aktif, atau otomatis spawn jika offline."""
        return try_auto_spawn_9router(host, port, wait_seconds)

    @classmethod
    async def async_ensure_running(cls, host: str = "127.0.0.1", port: int = 20128, wait_seconds: float = 3.0) -> bool:
        """Async non-blocking check/auto-spawn for 9Router AI Gateway."""
        return await async_try_auto_spawn_9router(host, port, wait_seconds)


def is_9router_alive(host: str = "127.0.0.1", port: int = 20128, timeout: float = 1.0) -> bool:
    """Cek apakah 9Router gateway aktif dan merespon port TCP."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError, ConnectionRefusedError:
        return False


def _spawn_9router_process() -> bool:
    import shutil
    import subprocess

    cmd = None
    router_bin = shutil.which("9router")
    npx_cmd_bin = shutil.which("npx.cmd")
    npx_bin = shutil.which("npx")
    if router_bin:
        cmd = [router_bin, "--no-browser", "--skip-update"]
    elif npx_cmd_bin:
        cmd = [npx_cmd_bin, "-y", "9router", "--no-browser", "--skip-update"]
    elif npx_bin:
        cmd = [npx_bin, "-y", "9router", "--no-browser", "--skip-update"]

    if not cmd:
        logger.warning("[9Router] Gateway offline and neither '9router' nor 'npx' binary was found.")
        return False

    logger.info(f"[9Router] Starting 9Router AI Gateway automatically: {' '.join(cmd)}...")
    if os.name == "nt":
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        create_new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(
            cmd,
            creationflags=create_no_window | create_new_process_group,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            shell=False,
        )
    else:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            shell=False,
        )
    return True


def try_auto_spawn_9router(host: str = "127.0.0.1", port: int = 20128, wait_seconds: float = 3.0) -> bool:
    """
    Mencoba menyalakan 9Router AI Gateway secara otomatis di background
    jika belum aktif. Mendukung binary `9router` atau `npx -y 9router`.
    """
    if is_9router_alive(host, port):
        return True

    import threading

    try:
        if not _spawn_9router_process():
            return False
        stop_wait = threading.Event()
        start_time = time.monotonic()
        while time.monotonic() - start_time < wait_seconds:
            stop_wait.wait(0.3)
            if is_9router_alive(host, port):
                logger.info(f"[9Router] Gateway started and listening on port {port}.")
                return True
    except Exception as e:
        logger.warning(f"[9Router] Failed to start 9Router gateway automatically: {e}")

    return is_9router_alive(host, port)


async def async_try_auto_spawn_9router(host: str = "127.0.0.1", port: int = 20128, wait_seconds: float = 3.0) -> bool:
    """Async non-blocking version of try_auto_spawn_9router using asyncio.sleep."""
    if await asyncio.to_thread(is_9router_alive, host, port):
        return True
    try:
        spawned = await asyncio.to_thread(_spawn_9router_process)
        if not spawned:
            return False
        start_time = time.monotonic()
        while time.monotonic() - start_time < wait_seconds:
            await asyncio.sleep(0.3)
            if await asyncio.to_thread(is_9router_alive, host, port):
                logger.info(f"[9Router] Gateway started and listening on port {port}.")
                return True
    except Exception as e:
        logger.warning(f"[9Router] Failed to start 9Router gateway automatically: {e}")
    return await asyncio.to_thread(is_9router_alive, host, port)
