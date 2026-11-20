# ==============================================================================
# Package: monika.domain.ports
# File: sandbox_port.py
# ==============================================================================

"""
Domain Port Protocols for Sandboxed Container & Runtime Execution.
Enforces Hexagonal Clean Architecture: application layer tools depend on this
protocol rather than directly coupling to concrete infrastructure backends.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class ContainerSandboxPort(Protocol):
    """Protocol for containerized execution sandboxes (e.g. Docker, Podman)."""

    def is_available(self) -> bool:
        """Return True if the container daemon/runtime is available."""
        ...

    async def aexecute(
        self,
        command: str,
        *,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        env: Optional[Dict[str, str]] = None,
        session_id: Optional[str] = None,
        stdin_data: Optional[bytes] = None,
    ) -> Any:
        """Asynchronously execute a command inside the container sandbox."""
        ...

    async def get_or_create_session_container(self, session_id: str) -> Optional[str]:
        """Ensure a session-scoped persistent container exists."""
        ...

    async def stop_session_container(self, session_id: str) -> None:
        """Stop and tear down the container for a session."""
        ...

    async def aclose(self) -> None:
        """Gracefully release all container resources."""
        ...

    def close(self) -> None:
        """Synchronously release resources during process shutdown."""
        ...


@runtime_checkable
class SandboxRuntimePort(Protocol):
    """Protocol for abstract runtime execution environments."""

    def is_available(self) -> bool:
        """Return True if the runtime environment is operational."""
        ...

    async def run_command(
        self,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: float = 30.0,
        env_vars: Optional[Dict[str, str]] = None,
        session_id: Optional[str] = None,
    ) -> Any:
        """Execute a shell command inside the sandbox."""
        ...

    async def run_python_code(
        self,
        code: str,
        timeout_seconds: float = 30.0,
        session_id: Optional[str] = None,
    ) -> Any:
        """Execute Python code inside the sandbox."""
        ...

    async def aclose(self) -> None:
        """Asynchronously close sandbox resources."""
        ...
