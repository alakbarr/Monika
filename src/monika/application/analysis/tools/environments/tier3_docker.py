# ==============================================================================
# File: application/analysis/tools/environments/tier3_docker.py
# ==============================================================================

"""
Tier 3: Isolated Docker/OCI Container Execution Environment.
Delegates execution and lifecycle directly to an implementation of `ContainerSandboxPort`.

Security invariants:
- `allow_fallback` defaults to `False` (fail-closed) so host execution is never silently reached.
- Even when `allow_fallback=True`, fallback ONLY occurs when Docker daemon availability probe fails
  before launch — NEVER based on container `stderr` strings, `TerminalGuard` rejections, or timeouts.
- Python payloads execute via stdin pipe (`python3 -`), zero shell interpolation.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from monika.application.analysis.tools.environments.base_environment import (
    BaseExecutionEnvironment,
    ExecutionOutcome,
)
from monika.application.analysis.tools.environments.tier2_kernel import Tier2HostKernelEnvironment
from monika.domain.ports.sandbox_port import ContainerSandboxPort

logger = logging.getLogger("TradingAgent.Analysis.Tools.Environments.Tier3Docker")


def _get_default_docker_backend(image: str, memory_limit: str, cpu_limit: str, pids_limit: int) -> ContainerSandboxPort:
    """Resolve hardened container sandbox backend via ToolRuntimePort."""
    from monika.application.bootstrap import resolve_port
    from monika.domain.ports.tool_runtime_port import ToolRuntimePort

    return resolve_port("tool_runtime_port", ToolRuntimePort).create_docker_sandbox(
        image=image,
        memory_limit=memory_limit,
        cpu_limit=cpu_limit,
        pids_limit=pids_limit,
        ephemeral=True,
    )


class Tier3DockerEnvironment(BaseExecutionEnvironment):
    """
    Executes untrusted workloads inside a hardened Docker container by delegating
    to a `ContainerSandboxPort` backend.
    """

    def __init__(
        self,
        image_name: str = "python:3.11-slim",
        memory_limit: str = "512m",
        cpu_limit: str = "1.0",
        pids_limit: int = 64,
        fallback_tier: Optional[BaseExecutionEnvironment] = None,
        allow_fallback: bool = False,
        backend: Optional[ContainerSandboxPort] = None,
    ):
        self.image_name = image_name
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.pids_limit = pids_limit
        self.allow_fallback = bool(allow_fallback)
        self.fallback_tier = fallback_tier or Tier2HostKernelEnvironment()
        self._backend = backend or _get_default_docker_backend(
            image=image_name,
            memory_limit=memory_limit,
            cpu_limit=cpu_limit,
            pids_limit=pids_limit,
        )

    @property
    def _active_containers(self) -> Dict[str, str]:
        containers = getattr(self._backend, "_active_containers", None)
        return dict(containers) if isinstance(containers, dict) else {}

    def is_available(self) -> bool:
        """Return True if docker CLI binary is installed on host and daemon is reachable."""
        return bool(self._backend.is_available())

    async def get_or_create_container(self, session_id: str) -> Optional[str]:
        """Ensure a hardened persistent sandbox container exists for `session_id`."""
        return await self._backend.get_or_create_session_container(session_id)

    async def stop_container(self, session_id: str) -> None:
        """Stop and remove the persistent sandbox container for `session_id`."""
        await self._backend.stop_session_container(session_id)

    async def run_command(
        self,
        command: str,
        cwd: Optional[str] = None,
        timeout_seconds: float = 30.0,
        env_vars: Optional[Dict[str, str]] = None,
        session_id: Optional[str] = None,
    ) -> ExecutionOutcome:
        if not self.is_available():
            if not self.allow_fallback:
                logger.error("[Tier3Docker] Docker unavailable and host fallback is disabled (fail-closed).")
                return ExecutionOutcome(
                    exit_code=-1,
                    stdout="",
                    stderr="Docker container sandbox is unavailable and host fallback is disabled.",
                    execution_time_ms=0.0,
                )
            logger.warning("[Tier3Docker] Docker not available on host; explicitly falling back to Tier 2.")
            return await self.fallback_tier.run_command(command, cwd, timeout_seconds, env_vars)

        start_time = time.perf_counter()
        res = await self._backend.aexecute(
            command,
            cwd=cwd,
            timeout=timeout_seconds,
            env=env_vars,
            session_id=session_id,
        )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        # Never trigger host fallback on container stderr, TerminalGuard rejection, or timeout!
        daemon_unavailable = getattr(res, "daemon_unavailable", False)
        blocked_by_guard = getattr(res, "blocked_by_guard", False)
        is_timeout = getattr(res, "is_timeout", False)
        if daemon_unavailable and not blocked_by_guard and not is_timeout:
            if not self.allow_fallback:
                return ExecutionOutcome(
                    exit_code=-1,
                    stdout="",
                    stderr=getattr(res, "stderr", None) or "Docker daemon unavailable (host fallback disabled).",
                    execution_time_ms=elapsed_ms,
                )
            logger.warning("[Tier3Docker] Pre-flight Docker daemon unreachable; falling back to Tier 2.")
            return await self.fallback_tier.run_command(command, cwd, timeout_seconds, env_vars)

        return ExecutionOutcome(
            exit_code=getattr(res, "exit_code", -1),
            stdout=getattr(res, "stdout", ""),
            stderr=getattr(res, "stderr", ""),
            execution_time_ms=elapsed_ms,
            is_timeout=is_timeout,
        )

    async def run_python_code(
        self,
        code: str,
        timeout_seconds: float = 30.0,
        session_id: Optional[str] = None,
    ) -> ExecutionOutcome:
        if not self.is_available():
            if not self.allow_fallback:
                return ExecutionOutcome(
                    exit_code=-1,
                    stdout="",
                    stderr="Docker container sandbox is unavailable and host fallback is disabled.",
                    execution_time_ms=0.0,
                )
            return await self.fallback_tier.run_python_code(code, timeout_seconds)

        start_time = time.perf_counter()
        res = await self._backend.aexecute(
            "python3 -",
            timeout=timeout_seconds,
            session_id=session_id,
            stdin_data=(code or "").encode("utf-8", errors="replace"),
        )
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0

        daemon_unavailable = getattr(res, "daemon_unavailable", False)
        blocked_by_guard = getattr(res, "blocked_by_guard", False)
        is_timeout = getattr(res, "is_timeout", False)
        if daemon_unavailable and not blocked_by_guard and not is_timeout:
            if not self.allow_fallback:
                return ExecutionOutcome(
                    exit_code=-1,
                    stdout="",
                    stderr=getattr(res, "stderr", None) or "Docker daemon unavailable (host fallback disabled).",
                    execution_time_ms=elapsed_ms,
                )
            return await self.fallback_tier.run_python_code(code, timeout_seconds)

        return ExecutionOutcome(
            exit_code=getattr(res, "exit_code", -1),
            stdout=getattr(res, "stdout", ""),
            stderr=getattr(res, "stderr", ""),
            execution_time_ms=elapsed_ms,
            is_timeout=is_timeout,
        )

    async def aclose(self) -> None:
        if hasattr(self._backend, "aclose"):
            await self._backend.aclose()

    def cleanup(self) -> None:
        """Synchronously tear down all tracked persistent containers without orphaned async tasks."""
        if hasattr(self._backend, "close"):
            self._backend.close()


def get_execution_environment(
    backend: str = "host",
    allow_fallback: bool = False,
    image_name: str = "python:3.11-slim",
    custom_backend: Optional[ContainerSandboxPort] = None,
) -> BaseExecutionEnvironment:
    """
    EnvironmentSelector resolving Tier 2 Host Kernel or Tier 3 Docker sandbox.
    Fails closed when Docker backend is requested but unavailable without allow_fallback.
    """
    if str(backend).strip().lower() in ("docker", "container", "sandbox"):
        return Tier3DockerEnvironment(
            image_name=image_name,
            allow_fallback=allow_fallback,
            backend=custom_backend,
        )
    return Tier2HostKernelEnvironment()


Tier3DockerContainerEnvironment = Tier3DockerEnvironment
