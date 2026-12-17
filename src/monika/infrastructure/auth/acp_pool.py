# ==============================================================================
# Package: monika.infrastructure.auth
# File: acp_pool.py
# ==============================================================================

"""Lazy multi-profile worker pool for the multiplexed Antigravity ACP bridge."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import logging
from pathlib import Path
import threading
import time
from typing import Any

from monika.core.config.antigravity_spec import (
    DEFAULT_ANTIGRAVITY_PROFILE,
    AntigravityProfileConfig,
    resolve_configured_antigravity_profiles,
    validate_profile_id,
)
from monika.infrastructure.auth.acp_protocol import (
    BRIDGE_PROTOCOL_VERSION,
    MAX_CONCURRENT_SESSIONS,
    BridgeState,
    BridgeUpstreamError,
    get_available_acp_models,
)
from monika.infrastructure.auth.antigravity_profiles import ProfilePaths, resolve_profile_paths
from monika.infrastructure.auth.acp_worker import AntigravityACPWorker

logger = logging.getLogger("monika.antigravity_bridge")


@dataclass
class ProfileRuntime:
    """Isolated runtime state, worker, and per-profile initialization lock."""

    profile_id: str
    spec: AntigravityProfileConfig
    paths: ProfilePaths
    state: BridgeState
    worker: AntigravityACPWorker
    init_lock: threading.Lock = field(default_factory=threading.Lock)


class ProfileWorkerPool:
    """Coordinates lazy per-profile `AntigravityACPWorker` instances inside one bridge daemon."""

    def __init__(
        self,
        profiles: Mapping[str, AntigravityProfileConfig] | None = None,
        *,
        run_dir: Path | None = None,
        load_from_settings: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self._run_dir = run_dir
        self._loaded = profiles is not None
        self._runtimes: dict[str, ProfileRuntime] = {}

        if profiles is not None:
            initial = dict(profiles)
        elif load_from_settings:
            initial = self._load_profiles_from_settings()
            self._loaded = True
        else:
            initial = {DEFAULT_ANTIGRAVITY_PROFILE: AntigravityProfileConfig()}

        self._rebuild_runtimes_locked(initial)

    def _load_profiles_from_settings(self) -> dict[str, AntigravityProfileConfig]:
        try:
            from monika.core.config.settings import load_settings

            cfg = load_settings()
            return resolve_configured_antigravity_profiles(cfg.get("llm") if isinstance(cfg, Mapping) else None)
        except Exception as exc:
            logger.warning("[AntigravityPool] Failed loading configured profiles (%s); using default.", exc)
            return {DEFAULT_ANTIGRAVITY_PROFILE: AntigravityProfileConfig()}

    def _build_runtime(self, profile_id: str, spec: AntigravityProfileConfig) -> ProfileRuntime:
        paths = resolve_profile_paths(profile_id, run_dir=self._run_dir)
        state = BridgeState(
            profile_id=profile_id,
            auth_method=spec.auth_method,
            storage_mode=spec.storage_mode,
        )
        worker = AntigravityACPWorker(state, profile=spec, paths=paths)
        return ProfileRuntime(profile_id=profile_id, spec=spec, paths=paths, state=state, worker=worker)

    def _rebuild_runtimes_locked(self, profiles: Mapping[str, AntigravityProfileConfig]) -> None:
        for pid, spec in profiles.items():
            if pid not in self._runtimes:
                self._runtimes[pid] = self._build_runtime(pid, spec)

    def _sync_profiles_locked(self, loaded: Mapping[str, AntigravityProfileConfig]) -> None:
        for pid, spec in loaded.items():
            existing = self._runtimes.get(pid)
            if existing is None:
                self._runtimes[pid] = self._build_runtime(pid, spec)
            elif existing.spec != spec:
                existing.spec = spec
                existing.state.auth_method = spec.auth_method
                existing.state.storage_mode = spec.storage_mode
                existing.worker.update_profile_config(spec)

    def ensure_loaded(self) -> None:
        """Lazily load configured profiles from settings on first daemon request or boot."""
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            self._sync_profiles_locked(self._load_profiles_from_settings())

    def refresh_from_catalog(
        self,
        *,
        force: bool = False,
        default_state: BridgeState | None = None,
    ) -> dict[str, Any]:
        """Hot-reload ModelCatalogStore on (mtime_ns, size) change and update active ACP models & profiles."""
        from monika.core.models.store import ModelCatalogStore

        store = ModelCatalogStore.get_instance()
        prev_ver = store.get_snapshot(refresh_if_stale=False).active_version
        snap = store.reload_active() if force else store.get_snapshot(refresh_if_stale=True)
        reloaded = snap.active_version != prev_ver
        live_models = get_available_acp_models()

        with self._lock:
            if reloaded or force:
                self._sync_profiles_locked(self._load_profiles_from_settings())
            seen_states: list[BridgeState] = [rt.state for rt in self._runtimes.values()]
            if default_state is not None and default_state not in seen_states:
                seen_states.append(default_state)

        for st in seen_states:
            with st.state_lock:
                st.available_models = list(live_models)

        return {
            "reloaded": reloaded,
            "catalog_version": snap.active_version,
            "models_count": len(live_models),
        }

    def default_runtime(self) -> ProfileRuntime:
        with self._lock:
            return self._runtimes[DEFAULT_ANTIGRAVITY_PROFILE]

    def get_runtime(self, raw_profile_id: str | None) -> ProfileRuntime:
        self.ensure_loaded()
        if raw_profile_id is None or not str(raw_profile_id).strip():
            pid = DEFAULT_ANTIGRAVITY_PROFILE
        else:
            try:
                pid = validate_profile_id(str(raw_profile_id))
            except ValueError as exc:
                raise BridgeUpstreamError(400, f"400 bad request: {exc}") from exc

        with self._lock:
            rt = self._runtimes.get(pid)
        if rt is None:
            raise BridgeUpstreamError(404, f"404 not found: Unknown Antigravity profile '{pid}'")
        if not rt.spec.enabled:
            raise BridgeUpstreamError(503, f"503 unavailable: Antigravity profile '{pid}' is disabled")
        return rt

    def probe_default_on_boot(self) -> None:
        self.ensure_loaded()
        rt = self.default_runtime()
        if not rt.spec.enabled:
            return
        with rt.init_lock:
            rt.worker.ensure_ready(probe_auth=True)

    @staticmethod
    def _single_profile_health(
        rt: ProfileRuntime,
        state: BridgeState,
        worker: AntigravityACPWorker,
        now: float,
        agy_path_fallback: str | None,
    ) -> dict[str, Any]:
        with state.state_lock:
            active_cooldowns = [max(0.0, ts - now) for ts in state.model_cooldowns.values() if ts > now]
            if state.global_cooldown_until > now:
                active_cooldowns.append(state.global_cooldown_until - now)
            max_cd = round(max(active_cooldowns, default=0.0), 2)
            authenticated = state.authenticated
            auth_halted = state.auth_halted
            auth_halt_reason = state.auth_halt_reason
            tier = state.tier
            agy_path = state.agy_path or agy_path_fallback

        healthy = rt.spec.enabled and bool(agy_path) and authenticated and not auth_halted
        if not rt.spec.enabled:
            msg = f"Profile '{rt.profile_id}' disabled"
        elif healthy:
            msg = "OK"
        else:
            msg = auth_halt_reason or "CLI not authenticated or agy binary unavailable"

        active_fn = getattr(worker, "active_turns_count", None)
        raw_active = active_fn() if callable(active_fn) else 0
        active_sessions = int(raw_active) if isinstance(raw_active, (int, float)) else 0
        return {
            "profile_id": rt.profile_id,
            "auth_method": rt.spec.auth_method,
            "storage_mode": rt.spec.storage_mode,
            "enabled": rt.spec.enabled,
            "healthy": healthy,
            "authenticated": authenticated,
            "auth_halted": auth_halted,
            "auth_halt_reason": auth_halt_reason,
            "tier": tier,
            "agy_path": agy_path,
            "active_sessions": active_sessions,
            "max_concurrent": MAX_CONCURRENT_SESSIONS,
            "cooldown_remaining": max_cd,
            "message": msg,
        }

    def health_payload(
        self,
        server_start_time: float,
        agy_path_fallback: str | None,
        *,
        default_state_override: BridgeState | None = None,
        default_worker_override: AntigravityACPWorker | None = None,
    ) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            runtimes = list(self._runtimes.values())

        profiles_map: dict[str, dict[str, Any]] = {}
        for rt in runtimes:
            st = (
                default_state_override
                if rt.profile_id == DEFAULT_ANTIGRAVITY_PROFILE and default_state_override
                else rt.state
            )
            wk = (
                default_worker_override
                if rt.profile_id == DEFAULT_ANTIGRAVITY_PROFILE and default_worker_override
                else rt.worker
            )
            profiles_map[rt.profile_id] = self._single_profile_health(rt, st, wk, now, agy_path_fallback)

        primary_entry = profiles_map[DEFAULT_ANTIGRAVITY_PROFILE]
        if not primary_entry["enabled"]:
            for entry in profiles_map.values():
                if entry["enabled"] and entry["healthy"]:
                    primary_entry = entry
                    break

        return {
            "status": "healthy" if primary_entry["healthy"] else "degraded",
            "healthy": primary_entry["healthy"],
            "authenticated": primary_entry["authenticated"],
            "auth_halted": primary_entry["auth_halted"],
            "auth_halt_reason": primary_entry["auth_halt_reason"],
            "tier": primary_entry["tier"],
            "agy_path": primary_entry["agy_path"],
            "version": BRIDGE_PROTOCOL_VERSION,
            "transport": "acp",
            "default_profile": DEFAULT_ANTIGRAVITY_PROFILE,
            "max_concurrent": MAX_CONCURRENT_SESSIONS,
            "active_sessions": primary_entry["active_sessions"],
            "cooldown_remaining": primary_entry["cooldown_remaining"],
            "uptime_seconds": round(now - server_start_time, 1),
            "message": primary_entry["message"],
            "profiles": profiles_map,
        }

    def shutdown_all(self) -> None:
        with self._lock:
            runtimes = list(self._runtimes.values())
        for rt in runtimes:
            try:
                rt.worker.shutdown()
            except Exception as exc:
                logger.debug("ACP worker pool shutdown skipped: %s", exc)


__all__ = ["ProfileRuntime", "ProfileWorkerPool"]
