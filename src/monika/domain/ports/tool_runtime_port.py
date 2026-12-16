# ==============================================================================
# File: domain/ports/tool_runtime_port.py
# ==============================================================================

"""Typed Domain Runtime Port for `application/analysis/tools/` non-DB infrastructure."""

from __future__ import annotations

import subprocess
from typing import Mapping, Optional, Protocol, runtime_checkable

from monika.domain.ports.sandbox_port import ContainerSandboxPort


@runtime_checkable
class ToolRuntimePort(Protocol):
    """Typed gateway for sandbox, PTY, LSP, browser, web, GUI, broker, and ML tool runtimes."""

    def create_docker_sandbox(
        self,
        *,
        image: str,
        memory_limit: str,
        cpu_limit: str,
        pids_limit: int,
        ephemeral: bool = True,
        workspace_mount_mode: str = "ephemeral_tmpfs",
        workspace_host_dir: Optional[str] = None,
    ) -> ContainerSandboxPort: ...

    def create_win32_confined_job(self) -> Optional[object]: ...

    def assign_process_to_win32_job(self, job_handle: object, proc: object) -> bool: ...

    def confine_existing_pid_to_win32_job(
        self,
        pid: int,
        *,
        memory_limit_bytes: Optional[int] = None,
    ) -> Optional[object]: ...

    def spawn_in_win32_confined_job(
        self,
        cmd: list[str],
        *,
        cwd: str,
        env: Mapping[str, str],
        memory_limit_bytes: int,
        active_process_limit: int = 1,
        stderr_to_stdout: bool = False,
        bufsize: int = -1,
    ) -> tuple[subprocess.Popen[str], Optional[object]]: ...

    def terminate_win32_job(self, job_handle: object) -> None: ...

    def scan_pty_query_reply(self, line: str) -> Optional[str]: ...

    def get_pty_bridge_manager(self) -> object: ...

    def get_lsp_service(self) -> object: ...

    def get_browser_controller(self) -> object: ...

    def is_browser_session_error(self, exc: BaseException) -> bool: ...

    async def web_search(
        self,
        *,
        query: str,
        max_results: int = 5,
        topic: str = "general",
        search_depth: str = "advanced",
        time_range: str = "any",
    ) -> object: ...

    async def web_read_url(
        self,
        url: str,
        *,
        page_start: Optional[int] = None,
        page_end: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> dict[str, object]: ...

    def load_gui_automation_module(self) -> Optional[object]: ...

    def get_terminal_info(self) -> Optional[object]: ...

    def get_broker_client(self) -> object: ...

    async def ingest_prediction_market_odds(self, *, tx: object) -> dict[str, object]: ...

    async def get_or_generate_timesfm_forecast(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
        symbol: str,
        timeframe: str,
        horizon: int,
    ) -> Optional[dict[str, object]]: ...


__all__ = ["ToolRuntimePort"]
