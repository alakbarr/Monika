# ==============================================================================
# File: application/bootstrap_resolvers.py
# ==============================================================================

"""Shared DI service resolvers and interface override builders for Monika bootstrap."""

from __future__ import annotations

from typing import Any, Callable, Optional

from monika.core.container import UNSET as _UNSET

_INTERFACE_OVERRIDES_BUILDER: Optional[Callable[..., dict[str, Any]]] = None


def register_interface_overrides_builder(builder: Callable[..., dict[str, Any]]) -> None:
    """Register presentation-layer interface overrides factory without creating upward imports."""
    global _INTERFACE_OVERRIDES_BUILDER
    _INTERFACE_OVERRIDES_BUILDER = builder


def get_registered_interface_overrides(*, is_dry_run: bool) -> dict[str, Any]:
    """Build interface overrides if registered, defaulting cleanly to dry_run flag."""
    if callable(_INTERFACE_OVERRIDES_BUILDER):
        built = _INTERFACE_OVERRIDES_BUILDER(is_dry_run=is_dry_run)
        if isinstance(built, dict):
            return dict(built)
    return {"dry_run": bool(is_dry_run)}


def _settings_compatible_with_container(container: Any, settings: Optional[dict[str, Any]]) -> bool:
    """Return True if caller omitted settings or container holds identical settings."""
    if not settings:
        return True
    if not container.has("settings"):
        return False
    return bool(container.get("settings") == settings)


def _ensure_bootstrap_settings(container: Any, settings: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not container.has("settings"):
        if settings is not None:
            container.register("settings", settings)
        else:
            from monika.core.config.settings import load_settings

            container.register("settings", load_settings())
    return container.get("settings", {})


def _build_position_sizer(c: Any) -> Any:
    from monika.domain.risk.position_sizing import PositionSizer

    return PositionSizer(settings=c.get("settings", {}), mt5_client=c.get("mt5_client"))


def resolve_shared_position_sizer(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
) -> Any:
    """Resolve the singleton PositionSizer from ServiceContainer, falling back cleanly for custom contexts."""
    from monika.core.container import ServiceContainer, get_container

    container = get_container()
    existing = container.get("position_sizer")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "_mt5", None) is mt5_client
        if settings_ok and mt5_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_position_sizer(isolated)

    if settings is not None and container.has("settings") and container.get("settings") != settings:
        isolated = ServiceContainer()
        isolated.register("settings", settings)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return _build_position_sizer(isolated)

    _ensure_bootstrap_settings(container, settings)
    if mt5_client is not _UNSET and mt5_client is not None and not container.has("mt5_client"):
        container.register("mt5_client", mt5_client)
    elif mt5_client is not _UNSET and mt5_client is not container.get("mt5_client"):
        isolated = ServiceContainer()
        isolated.register("settings", settings if settings is not None else container.get("settings", {}))
        isolated.register("mt5_client", mt5_client)
        return _build_position_sizer(isolated)

    sizer = _build_position_sizer(container)
    container.register_instance("position_sizer", sizer)
    return sizer


def resolve_shared_risk_gate(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
    data_provider: Any = None,
    flash_crash_detector: Any = _UNSET,
    *,
    build_risk_gate_fn: Optional[Callable[..., Any]] = None,
    ensure_risk_ports_fn: Optional[Callable[..., Any]] = None,
) -> Any:
    """Resolve the singleton RiskGate from ServiceContainer, wiring shared ports lazily if needed."""
    from monika.core.container import (
        ServiceContainer,
        ensure_risk_ports_registered,
        get_container,
        get_runtime_hook,
    )

    build_rg = build_risk_gate_fn or get_runtime_hook("build_risk_gate")
    if not callable(build_rg):
        raise RuntimeError("Runtime composition hook 'build_risk_gate' is not registered")
    ensure_risk = ensure_risk_ports_fn or ensure_risk_ports_registered

    container = get_container()
    existing = container.get("risk_gate")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "_mt5", None) is mt5_client
        dp_ok = data_provider is None or getattr(existing, "_data_provider", None) is data_provider
        fc_ok = (
            flash_crash_detector is _UNSET or getattr(existing, "flash_crash_detector", None) is flash_crash_detector
        )
        if settings_ok and mt5_ok and dp_ok and fc_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        ensure_risk(eff_cfg)
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return build_rg(isolated, data_provider=data_provider, flash_crash_detector=flash_crash_detector)

    custom_deps = data_provider is not None or flash_crash_detector is not _UNSET
    if custom_deps or (settings is not None and container.has("settings") and container.get("settings") != settings):
        eff_cfg = settings if settings is not None else container.get("settings", {})
        ensure_risk(eff_cfg)
        isolated = ServiceContainer()
        isolated.register("settings", eff_cfg)
        isolated.register("mt5_client", None if mt5_client is _UNSET else mt5_client)
        return build_rg(isolated, data_provider=data_provider, flash_crash_detector=flash_crash_detector)

    eff_settings = _ensure_bootstrap_settings(container, settings)
    if mt5_client is not _UNSET and mt5_client is not None and not container.has("mt5_client"):
        container.register("mt5_client", mt5_client)
    elif mt5_client is not _UNSET and mt5_client is not container.get("mt5_client"):
        ensure_risk(eff_settings)
        isolated = ServiceContainer()
        isolated.register("settings", eff_settings)
        isolated.register("mt5_client", mt5_client)
        return build_rg(isolated)

    ensure_risk(eff_settings)
    if not container.has("position_sizer"):
        container.register_instance("position_sizer", _build_position_sizer(container))

    rg = build_rg(container)
    container.register_instance("risk_gate", rg)
    return rg


def resolve_shared_execution_service(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = _UNSET,
    dry_run: Any = _UNSET,
    broker_adapter: Any = _UNSET,
    risk_gate: Any = _UNSET,
    position_sizer: Any = _UNSET,
) -> Any:
    """Resolve the singleton ExecutionService from ServiceContainer or build for isolated context."""
    from monika.application.execution.execution_service import ExecutionService
    from monika.core.container import get_container
    from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

    container = get_container()
    existing = container.get("execution_service")
    if existing is not None:
        settings_ok = _settings_compatible_with_container(container, settings)
        mt5_ok = mt5_client is _UNSET or getattr(existing, "mt5", None) is mt5_client
        dry_ok = dry_run is _UNSET or bool(getattr(existing, "dry_run", False)) == bool(dry_run)
        adapter_ok = broker_adapter is _UNSET or getattr(existing, "broker_adapter", None) is broker_adapter
        rg_ok = risk_gate is _UNSET or getattr(existing, "gate", None) is risk_gate
        sizer_ok = position_sizer is _UNSET or getattr(existing, "sizer", None) is position_sizer
        if settings_ok and mt5_ok and dry_ok and adapter_ok and rg_ok and sizer_ok:
            return existing
        eff_cfg = settings if settings is not None else container.get("settings", {})
        eff_mt5 = getattr(existing, "mt5", None) if mt5_client is _UNSET else mt5_client
        child_mt5 = eff_mt5 if (mt5_client is not _UNSET or eff_mt5 is not None) else _UNSET
        eff_dry = resolve_paper_trading_enabled(eff_cfg) if dry_run is _UNSET else bool(dry_run)
        eff_rg = resolve_shared_risk_gate(eff_cfg, mt5_client=child_mt5) if risk_gate is _UNSET else risk_gate
        eff_sizer = (
            resolve_shared_position_sizer(eff_cfg, mt5_client=child_mt5) if position_sizer is _UNSET else position_sizer
        )
        return ExecutionService(
            settings=eff_cfg,
            mt5_client=eff_mt5,
            dry_run=eff_dry,
            broker_adapter=None if broker_adapter is _UNSET else broker_adapter,
            risk_gate=eff_rg,
            position_sizer=eff_sizer,
        )

    eff_cfg = settings if settings is not None else (container.get("settings", {}) if container.has("settings") else {})
    eff_mt5 = container.get("mt5_client") if mt5_client is _UNSET else mt5_client
    eff_dry = (
        bool(container.get("dry_run"))
        if dry_run is _UNSET and container.has("dry_run")
        else (resolve_paper_trading_enabled(eff_cfg) if dry_run is _UNSET else bool(dry_run))
    )
    eff_adapter = container.get("broker_adapter") if broker_adapter is _UNSET else broker_adapter
    child_mt5 = eff_mt5 if (mt5_client is not _UNSET or eff_mt5 is not None) else _UNSET
    eff_rg = resolve_shared_risk_gate(eff_cfg, mt5_client=child_mt5) if risk_gate is _UNSET else risk_gate
    eff_sizer = (
        resolve_shared_position_sizer(eff_cfg, mt5_client=child_mt5) if position_sizer is _UNSET else position_sizer
    )
    svc = ExecutionService(
        settings=eff_cfg,
        mt5_client=eff_mt5,
        dry_run=eff_dry,
        broker_adapter=eff_adapter,
        risk_gate=eff_rg,
        position_sizer=eff_sizer,
    )
    if (
        not container.has("execution_service")
        and _settings_compatible_with_container(container, settings)
        and mt5_client is _UNSET
        and dry_run is _UNSET
        and broker_adapter is _UNSET
        and risk_gate is _UNSET
        and position_sizer is _UNSET
    ):
        _ensure_bootstrap_settings(container, eff_cfg)
        container.register_instance("execution_service", svc)
    return svc


def resolve_execution_environment(settings: Optional[dict[str, Any]] = None) -> Any:
    """Resolve the active sandboxed code execution environment (Tier 3 Docker or Tier 2 Kernel)."""
    from monika.application.analysis.tools.environments.tier3_docker import get_execution_environment

    eff_settings = settings
    if eff_settings is None:
        from monika.core.config.settings import load_settings
        from monika.core.container import get_container

        container = get_container()
        eff_settings = container.get("settings") if container.has("settings") else load_settings()

    sandbox_cfg = (eff_settings or {}).get("sandbox", {}) if isinstance(eff_settings, dict) else {}
    prefer_docker = bool(sandbox_cfg.get("prefer_docker", False))
    backend = "docker" if prefer_docker else str(sandbox_cfg.get("backend", "host"))
    allow_fallback = bool(sandbox_cfg.get("allow_fallback", False))
    return get_execution_environment(backend=backend, allow_fallback=allow_fallback)
