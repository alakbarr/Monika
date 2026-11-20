"""Domain-level ports decoupling infrastructure/mcp from application tool registries, guardrails, and handlers."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class McpToolRegistryPort(Protocol):
    """Port for discovering and executing application tools exposed via MCP."""

    def list_tools(self, category: Optional[str] = None, only_available: bool = True) -> List[Any]: ...
    def get_tool(self, name: str) -> Any: ...
    async def execute_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Any: ...


@runtime_checkable
class McpGuardrailVerdictPort(Protocol):
    """Result shape from McpGuardrailPort.validate_tool_call."""

    allowed: bool
    reason: str


@runtime_checkable
class McpGuardrailPort(Protocol):
    """Port for validating and recording tool executions routed through MCP."""

    def validate_tool_call(
        self,
        tool_name: str,
        args: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Any: ...

    def record_tool_call(
        self,
        tool_name: str,
        args: Dict[str, Any],
        result: Any = None,
    ) -> None: ...


McpToolRegistrarFn = Callable[[str, Any, List[Dict[str, Any]]], None]
MacroRegimeHandlerFn = Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]
EconomicCalendarHandlerFn = Callable[[Dict[str, Any]], Awaitable[Any]]
SkillsListHandlerFn = Callable[[], Awaitable[Any]]
SkillViewHandlerFn = Callable[[str], Awaitable[Any]]


@dataclass(frozen=True)
class QuantIntelHandlers:
    """Typed bundle of async application handlers backing built-in quant MCP tools."""

    get_macro_regime: Optional[MacroRegimeHandlerFn] = None
    get_economic_calendar: Optional[EconomicCalendarHandlerFn] = None
    list_playbooks: Optional[SkillsListHandlerFn] = None
    get_playbook: Optional[SkillViewHandlerFn] = None


class McpPortRegistry:
    """Thread-safe Domain registry holding injected MCP application adapters."""

    _lock: threading.RLock = threading.RLock()
    bridge_registrar: Optional[McpToolRegistrarFn] = None
    tool_registry: Optional[McpToolRegistryPort] = None
    guardrail_factory: Optional[Callable[[Dict[str, Any]], McpGuardrailPort]] = None
    quant_intel_handlers: Optional[QuantIntelHandlers] = None


def register_mcp_bridge_registrar(fn: Optional[McpToolRegistrarFn]) -> None:
    with McpPortRegistry._lock:
        McpPortRegistry.bridge_registrar = fn


def get_mcp_bridge_registrar() -> Optional[McpToolRegistrarFn]:
    with McpPortRegistry._lock:
        return McpPortRegistry.bridge_registrar


def register_mcp_tool_registry(registry: Optional[McpToolRegistryPort]) -> None:
    with McpPortRegistry._lock:
        McpPortRegistry.tool_registry = registry


def get_mcp_tool_registry() -> Optional[McpToolRegistryPort]:
    with McpPortRegistry._lock:
        return McpPortRegistry.tool_registry


def register_mcp_tool_guardrail_factory(
    factory: Optional[Callable[[Dict[str, Any]], McpGuardrailPort]],
) -> None:
    with McpPortRegistry._lock:
        McpPortRegistry.guardrail_factory = factory


def get_mcp_tool_guardrail_factory() -> Optional[Callable[[Dict[str, Any]], McpGuardrailPort]]:
    with McpPortRegistry._lock:
        return McpPortRegistry.guardrail_factory


def register_mcp_quant_intel_handlers(handlers: Optional[QuantIntelHandlers]) -> None:
    with McpPortRegistry._lock:
        McpPortRegistry.quant_intel_handlers = handlers


def get_mcp_quant_intel_handlers() -> Optional[QuantIntelHandlers]:
    with McpPortRegistry._lock:
        return McpPortRegistry.quant_intel_handlers


__all__ = [
    "EconomicCalendarHandlerFn",
    "MacroRegimeHandlerFn",
    "McpGuardrailPort",
    "McpGuardrailVerdictPort",
    "McpPortRegistry",
    "McpToolRegistrarFn",
    "McpToolRegistryPort",
    "QuantIntelHandlers",
    "SkillViewHandlerFn",
    "SkillsListHandlerFn",
    "get_mcp_bridge_registrar",
    "get_mcp_quant_intel_handlers",
    "get_mcp_tool_guardrail_factory",
    "get_mcp_tool_registry",
    "register_mcp_bridge_registrar",
    "register_mcp_quant_intel_handlers",
    "register_mcp_tool_guardrail_factory",
    "register_mcp_tool_registry",
]
