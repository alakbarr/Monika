# ==============================================================================
# Package: monika.core
# File: container.py
# ==============================================================================

"""
Dependency Injection / Service Container (I1).
Provides centralized registry for core system services and lifecycle resources.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, ClassVar, Dict, Optional, TypeVar

logger = logging.getLogger("TradingAgent.Container")
T = TypeVar("T")
_PortT = TypeVar("_PortT")
UNSET: Any = object()


class ContainerSingletonMeta(type):
    """Metaclass delegating `_instance` class access cleanly to the active ServiceContainer."""

    _singleton_key: str = ""
    _singleton_catalog: bool = False

    def _resolve_singleton_key(cls) -> str:
        explicit = cls.__dict__.get("_singleton_key")
        if isinstance(explicit, str) and explicit:
            return explicit
        return f"singleton:{cls.__module__}.{cls.__qualname__}"

    @property
    def _instance(cls) -> Any:
        key = cls._resolve_singleton_key()
        if bool(cls.__dict__.get("_singleton_catalog", False)):
            return ServiceContainer.get_catalog_singleton(key)
        return get_container().get(key)

    @_instance.setter
    def _instance(cls, value: Any) -> None:
        key = cls._resolve_singleton_key()
        is_cat = bool(cls.__dict__.get("_singleton_catalog", False))
        if value is None:
            clear_container_singleton(key, catalog=is_cat)
        else:
            set_container_singleton(key, value, catalog=is_cat)

    @_instance.deleter
    def _instance(cls) -> None:
        key = cls._resolve_singleton_key()
        is_cat = bool(cls.__dict__.get("_singleton_catalog", False))
        clear_container_singleton(key, catalog=is_cat)


class ServiceContainer:
    """Lightweight inversion of control (IoC) service container with hierarchical scoping."""

    _instance: Optional["ServiceContainer"] = None
    _instance_lock: ClassVar[threading.Lock] = threading.Lock()
    _singleton_lock: ClassVar[threading.RLock] = threading.RLock()
    _catalog_singletons: ClassVar[Dict[str, Any]] = {}
    _preserved_ports: ClassVar[Dict[str, Any]] = {}
    _port_initializer: ClassVar[Optional[Callable[["ServiceContainer"], None]]] = None
    _runtime_hooks: ClassVar[Dict[str, Callable[..., Any]]] = {}

    def __init__(self, parent: Optional["ServiceContainer"] = None):
        seen_parents: set[int] = {id(self)}
        cursor = parent
        while cursor is not None:
            if id(cursor) in seen_parents:
                raise ValueError("Circular ServiceContainer parent chain detected")
            seen_parents.add(id(cursor))
            cursor = cursor._parent
        self._parent: Optional["ServiceContainer"] = parent
        self._services: Dict[str, Any] = {}
        self._factories: Dict[str, Callable[["ServiceContainer"], Any]] = {}
        self._ports: Dict[str, Any] = dict(ServiceContainer._preserved_ports) if parent is None else {}
        self._lock = threading.RLock()
        self._resolving = threading.local()
        if parent is None:
            with ServiceContainer._singleton_lock:
                for key, inst in ServiceContainer._catalog_singletons.items():
                    self._services.setdefault(key, inst)

    @classmethod
    def get_catalog_singleton(cls, key: str) -> Any:
        with cls._singleton_lock:
            return cls._catalog_singletons.get(key)

    @classmethod
    def set_catalog_singleton(cls, key: str, value: Any) -> None:
        with cls._singleton_lock:
            if value is None:
                cls._catalog_singletons.pop(key, None)
            else:
                cls._catalog_singletons[key] = value
        c = get_container()
        if value is None:
            c.pop_singleton(key)
        else:
            c.register(key, value)

    def register_singleton(self, key: str, value: Any) -> None:
        with self._lock:
            self._services[key] = value
            self._factories.pop(key, None)

    def pop_singleton(self, key: str) -> Any:
        with self._lock:
            self._factories.pop(key, None)
            return self._services.pop(key, None)

    def resolve_singleton(
        self,
        key: str,
        factory: Callable[[], T],
        *,
        lock: Any = None,
        catalog: bool = False,
    ) -> T:
        if catalog:
            with ServiceContainer._singleton_lock:
                if key in ServiceContainer._catalog_singletons:
                    inst: T = ServiceContainer._catalog_singletons[key]
                    self.register_singleton(key, inst)
                    return inst
                created = factory()
                ServiceContainer._catalog_singletons[key] = created
                self.register_singleton(key, created)
                return created
        guard = lock if lock is not None else ServiceContainer._singleton_lock
        with guard:
            existing = self.get(key)
            if existing is not None:
                return existing
            created = factory()
            self.register_singleton(key, created)
            return created

    def get_port(self, name: str, default: Any = None) -> Any:
        with self._lock:
            if name in self._ports:
                return self._ports[name]
        if self._parent is not None:
            return self._parent.get_port(name, default)
        return ServiceContainer._preserved_ports.get(name, default)

    def set_port(self, name: str, value: Any) -> None:
        with self._lock:
            if value is None:
                self._ports.pop(name, None)
                ServiceContainer._preserved_ports.pop(name, None)
            else:
                self._ports[name] = value
                ServiceContainer._preserved_ports[name] = value

    def list_ports(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._ports)

    def reset_ports(self) -> None:
        with self._lock:
            self._ports.clear()
            ServiceContainer._preserved_ports.clear()

    def register(self, name: str, instance: Any) -> None:
        """Register an existing singleton instance."""
        with self._lock:
            self._services[name] = instance
            self._factories.pop(name, None)
        logger.debug(f"[Container] Registered instance for '{name}'")

    register_instance = register
    provide = register

    def register_factory(self, name: str, factory: Callable[["ServiceContainer"], Any]) -> None:
        """Register a lazy factory for a service."""
        with self._lock:
            self._factories[name] = factory
            self._services.pop(name, None)
        logger.debug(f"[Container] Registered factory for '{name}'")

    def get(self, name: str, default: Any = None) -> Any:
        """Resolve a service by name, walking parent chain if not present locally."""
        with self._lock:
            if name in self._services:
                return self._services[name]
            if name in self._factories:
                factory = self._factories[name]
                active_stack = getattr(self._resolving, "stack", None)
                if active_stack is None:
                    active_stack = set()
                    self._resolving.stack = active_stack
                key = (id(self), name)
                if key in active_stack:
                    raise RuntimeError(f"Circular service factory dependency detected for '{name}'")
                active_stack.add(key)
                try:
                    instance = factory(self)
                finally:
                    active_stack.discard(key)
                self._services[name] = instance
                return instance
        if self._parent is not None:
            return self._parent.get(name, default)
        return default

    def resolve(self, name: str, default: Any = None) -> Any:
        return self.get(name, default)

    def has(self, name: str) -> bool:
        """Check if service is registered in local container or any parent."""
        with self._lock:
            if name in self._services or name in self._factories:
                return True
        if self._parent is not None:
            return self._parent.has(name)
        return False

    def extend(self) -> "ServiceContainer":
        """Returns a child scope inheriting this container with scoped isolation."""
        return ServiceContainer(parent=self)

    def isolate(self, name: str) -> "ServiceContainer":
        """Returns an independent child bucket isolated under a namespace."""
        child = self.extend()
        child.register("_scope_name", name)
        return child

    def intercept(self, overrides: Dict[str, Any]) -> "ServiceContainer":
        """Returns a child scope with injected configuration or mock overrides."""
        child = self.extend()
        for k, v in overrides.items():
            child.register(k, v)
        return child

    def clear(self) -> None:
        """Clear all registered services in this container."""
        with self._lock:
            self._services.clear()
            self._factories.clear()

    # Typed convenience properties
    @property
    def settings(self) -> dict:
        return self.get("settings", {})

    @property
    def activity_logger(self) -> Any:
        return self.get("activity_logger")

    @property
    def mt5_client(self) -> Any:
        return self.get("mt5_client")

    @property
    def plugin_engine(self) -> Any:
        return self.get("plugin_engine")

    @classmethod
    def get_instance(cls) -> "ServiceContainer":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._instance_lock:
            cls._instance = None


# Backward compatibility alias for ServiceContainer
Context = ServiceContainer


def get_container() -> ServiceContainer:
    """Get the global ServiceContainer singleton."""
    return ServiceContainer.get_instance()


def get_container_singleton(key: str, *, catalog: bool = False) -> Any:
    """Retrieve a container-managed singleton by key if initialized."""
    if catalog:
        return ServiceContainer.get_catalog_singleton(key)
    return get_container().get(key)


def set_container_singleton(key: str, value: Any, *, catalog: bool = False) -> None:
    """Bind or clear a container-managed singleton instance."""
    if catalog:
        ServiceContainer.set_catalog_singleton(key, value)
        return
    if value is None:
        get_container().pop_singleton(key)
    else:
        get_container().register_singleton(key, value)


def resolve_container_singleton(
    key: str,
    factory: Callable[[], T],
    *,
    lock: Any = None,
    catalog: bool = False,
) -> T:
    """Resolve or lazily initialize a container-managed singleton instance."""
    container = get_container()
    if not hasattr(container, "resolve_singleton"):
        return ServiceContainer.get_instance().resolve_singleton(key, factory, lock=lock, catalog=catalog)
    return container.resolve_singleton(key, factory, lock=lock, catalog=catalog)


def clear_container_singleton(key: str, *, lock: Any = None, catalog: bool = False) -> None:
    """Clear a container-managed singleton instance (primarily for test isolation)."""
    if catalog:
        ServiceContainer.set_catalog_singleton(key, None)
        return
    guard = lock if lock is not None else ServiceContainer._singleton_lock
    with guard:
        get_container().pop_singleton(key)


def register_port_initializer(fn: Optional[Callable[[ServiceContainer], None]]) -> None:
    """Register the composition-root callback that lazily populates canonical ports."""
    ServiceContainer._port_initializer = fn


def register_runtime_hook(name: str, fn: Optional[Callable[..., Any]]) -> None:
    """Register or clear a named composition-root factory/initializer hook."""
    if fn is None:
        ServiceContainer._runtime_hooks.pop(name, None)
    else:
        ServiceContainer._runtime_hooks[name] = fn


def get_runtime_hook(name: str) -> Optional[Callable[..., Any]]:
    """Return a registered composition-root runtime hook callback, if any."""
    return ServiceContainer._runtime_hooks.get(name)


def invoke_runtime_hook(name: str, *args: Any, **kwargs: Any) -> Any:
    """Execute a registered composition-root hook, failing closed if missing."""
    hook = get_runtime_hook(name)
    if not callable(hook):
        raise RuntimeError(f"Runtime composition hook '{name}' is not registered")
    return hook(*args, **kwargs)


def resolve_port(name: str, expected_type: type[_PortT], explicit: Optional[_PortT] = None) -> _PortT:
    """Resolve a strictly-typed port from explicit DI or ServiceContainer, initializing lazily."""
    if explicit is not None:
        return explicit
    container = get_container()
    if not container.has(name):
        initializer = ServiceContainer._port_initializer
        if callable(initializer):
            initializer(container)
    resolved = container.get(name)
    if not isinstance(resolved, expected_type):
        raise RuntimeError(f"Port '{name}' is not an instance of {expected_type.__name__}")
    return resolved


def ensure_infra_ports_registered(settings: Optional[dict[str, Any]] = None) -> None:
    """Trigger the composition-root infrastructure/LLM/MCP port wiring hook."""
    invoke_runtime_hook("ensure_infra_ports", settings)


def ensure_risk_ports_registered(settings: Optional[dict[str, Any]] = None) -> None:
    """Trigger the composition-root domain risk port wiring hook."""
    invoke_runtime_hook("ensure_risk_ports", settings)


def resolve_shared_position_sizer(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = UNSET,
) -> Any:
    """Resolve the shared PositionSizer via composition-root DI hook."""
    return invoke_runtime_hook("resolve_position_sizer", settings, mt5_client)


def resolve_shared_risk_gate(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = UNSET,
    data_provider: Any = None,
    flash_crash_detector: Any = UNSET,
    *,
    build_risk_gate_fn: Optional[Callable[..., Any]] = None,
    ensure_risk_ports_fn: Optional[Callable[..., Any]] = None,
) -> Any:
    """Resolve the shared RiskGate via composition-root DI hook."""
    return invoke_runtime_hook(
        "resolve_risk_gate",
        settings,
        mt5_client,
        data_provider,
        flash_crash_detector,
        build_risk_gate_fn=build_risk_gate_fn,
        ensure_risk_ports_fn=ensure_risk_ports_fn,
    )


def resolve_shared_execution_service(
    settings: Optional[dict[str, Any]] = None,
    mt5_client: Any = UNSET,
    dry_run: Any = UNSET,
    broker_adapter: Any = UNSET,
    risk_gate: Any = UNSET,
    position_sizer: Any = UNSET,
) -> Any:
    """Resolve the shared ExecutionService via composition-root DI hook."""
    return invoke_runtime_hook(
        "resolve_execution_service",
        settings,
        mt5_client,
        dry_run,
        broker_adapter,
        risk_gate,
        position_sizer,
    )


def bootstrap_application(
    settings: Optional[dict[str, Any]] = None,
    overrides: Optional[dict[str, Any]] = None,
) -> Any:
    """Run unified application composition root via registered hook."""
    return invoke_runtime_hook("bootstrap_application", settings, overrides)


__all__ = [
    "ContainerSingletonMeta",
    "ServiceContainer",
    "Context",
    "UNSET",
    "bootstrap_application",
    "clear_container_singleton",
    "ensure_infra_ports_registered",
    "ensure_risk_ports_registered",
    "get_container",
    "get_container_singleton",
    "get_runtime_hook",
    "invoke_runtime_hook",
    "register_port_initializer",
    "register_runtime_hook",
    "resolve_container_singleton",
    "resolve_port",
    "resolve_shared_execution_service",
    "resolve_shared_position_sizer",
    "resolve_shared_risk_gate",
    "set_container_singleton",
]
