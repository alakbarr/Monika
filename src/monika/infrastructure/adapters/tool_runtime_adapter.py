# ==============================================================================
# File: infrastructure/adapters/tool_runtime_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for ToolRuntimePort (PR R3.4 Slice A)."""

from __future__ import annotations

import importlib
import subprocess
from typing import Any, Mapping, Optional

from monika.domain.ports.sandbox_port import ContainerSandboxPort
from monika.domain.ports.tool_runtime_port import ToolRuntimePort


class InfrastructureToolRuntimeAdapter(ToolRuntimePort):
    """Concrete adapter bridging non-DB tool runtimes (sandbox, PTY, LSP, browser, web, broker, ML)."""

    def __init__(self) -> None:
        self._web_search_service: Any = None
        self._web_reader: Any = None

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
    ) -> ContainerSandboxPort:
        from monika.infrastructure.sandboxes import docker_backend as docker_mod

        extra: dict[str, Any] = {}
        if workspace_mount_mode != "ephemeral_tmpfs":
            extra["workspace_mount_mode"] = workspace_mount_mode
            extra["workspace_host_dir"] = workspace_host_dir
        return docker_mod.DockerTerminalBackend(
            image=image,
            memory_limit=memory_limit,
            cpu_limit=cpu_limit,
            pids_limit=pids_limit,
            ephemeral=ephemeral,
            **extra,
        )

    def create_win32_confined_job(self) -> Optional[object]:
        from monika.infrastructure.sandboxes import win32_job as win32_job_mod

        return win32_job_mod.create_confined_job_object()

    def assign_process_to_win32_job(self, job_handle: object, proc: object) -> bool:
        from monika.infrastructure.sandboxes import win32_job as win32_job_mod

        handle: Any = job_handle
        process: Any = proc
        return bool(win32_job_mod.assign_process_to_job(handle, process))

    def confine_existing_pid_to_win32_job(
        self,
        pid: int,
        *,
        memory_limit_bytes: Optional[int] = None,
    ) -> Optional[object]:
        from monika.infrastructure.sandboxes import win32_job as win32_job_mod

        if memory_limit_bytes is not None:
            return win32_job_mod.assign_existing_pid_with_priority(pid, memory_limit_bytes=memory_limit_bytes)
        return win32_job_mod.assign_existing_pid_with_priority(pid)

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
    ) -> tuple[subprocess.Popen[str], Optional[object]]:
        from monika.infrastructure.sandboxes import win32_job as win32_job_mod

        proc, h_job = win32_job_mod.spawn_in_confined_job(
            cmd,
            cwd=cwd,
            env=dict(env),
            memory_limit_bytes=memory_limit_bytes,
            active_process_limit=active_process_limit,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if stderr_to_stdout else subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=bufsize,
        )
        return proc, h_job

    def terminate_win32_job(self, job_handle: object) -> None:
        from monika.infrastructure.sandboxes import win32_job as win32_job_mod

        handle: Any = job_handle
        win32_job_mod.terminate_and_close_job(handle)

    def scan_pty_query_reply(self, line: str) -> Optional[str]:
        from monika.infrastructure.sandboxes.pty_query_responder import PtyQueryResponder

        res = PtyQueryResponder.scan_and_reply(line)
        return str(res) if res is not None else None

    def get_pty_bridge_manager(self) -> object:
        from monika.infrastructure.sandboxes import pty_bridge as pty_mod

        return pty_mod.get_pty_bridge_manager()

    def get_lsp_service(self) -> object:
        from monika.infrastructure.lsp import coordinator as lsp_mod

        return lsp_mod.get_lsp_service()

    def get_browser_controller(self) -> object:
        from monika.infrastructure.browser import playwright_controller as pw_mod

        return pw_mod.get_playwright_browser_controller()

    def is_browser_session_error(self, exc: BaseException) -> bool:
        from monika.infrastructure.browser.playwright_controller import BrowserSessionError

        return isinstance(exc, BrowserSessionError)

    async def web_search(
        self,
        *,
        query: str,
        max_results: int = 5,
        topic: str = "general",
        search_depth: str = "advanced",
        time_range: str = "any",
    ) -> object:
        if self._web_search_service is None:
            from monika.infrastructure.data_ingestion.sources.web_search import WebSearchService

            self._web_search_service = WebSearchService()
        return await self._web_search_service.search(
            query=query,
            max_results=max_results,
            topic=topic,
            search_depth=search_depth,
            time_range=time_range,
        )

    async def web_read_url(
        self,
        url: str,
        *,
        page_start: Optional[int] = None,
        page_end: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> dict[str, object]:
        if max_chars is not None:
            from monika.infrastructure.data_ingestion.sources.web_reader import WebReader

            reader = WebReader(max_chars=max_chars)
            res = await reader.read_url(url, page_start=page_start, page_end=page_end)
        else:
            if self._web_reader is None:
                from monika.infrastructure.data_ingestion.sources.web_reader import WebReader

                self._web_reader = WebReader()
            if page_start is not None or page_end is not None:
                res = await self._web_reader.read_url(url, page_start=page_start, page_end=page_end)
            else:
                res = await self._web_reader.read_url(url)
        return dict(res) if isinstance(res, Mapping) else {"success": False, "error": "Invalid web reader response"}

    def load_gui_automation_module(self) -> Optional[object]:
        try:
            mod = importlib.import_module("pyautogui")
            setattr(mod, "FAILSAFE", True)
            return mod
        except Exception:
            return None

    def get_terminal_info(self) -> Optional[object]:
        from monika.infrastructure.brokers import mt5_compat as mt5_compat_mod
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        mt5_mod = mt5_compat_mod.ensure_mt5_module()
        core = getattr(mt5_mod, "_core", None)
        core_file = getattr(core, "__file__", None)
        if isinstance(core_file, str) and core_file.lower().endswith(".pyd"):
            cli = getattr(mt5_client_mod.MT5Client, "_instance", None)
            if cli is not None and getattr(cli, "_uses_process_isolation", lambda: False)():
                return getattr(cli, "_cached_terminal_info", None)
        return mt5_mod.terminal_info()

    def get_broker_client(self) -> object:
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        return mt5_client_mod.get_mt5_client()

    async def ingest_prediction_market_odds(self, *, tx: object) -> dict[str, object]:
        from monika.infrastructure.data_ingestion.sources import prediction_market as pm_mod

        session: Any = tx
        client = pm_mod.PredictionMarketClient(session=session)
        res = await client.ingest_and_persist()
        return dict(res) if isinstance(res, Mapping) else {}

    async def get_or_generate_timesfm_forecast(
        self,
        *,
        settings: Mapping[str, object],
        tx: object,
        symbol: str,
        timeframe: str,
        horizon: int,
    ) -> Optional[dict[str, object]]:
        from monika.infrastructure.ml import timesfm_engine as tfm_mod

        cfg = settings if isinstance(settings, dict) else dict(settings)
        session: Any = tx
        engine = tfm_mod.TimesFMEngine(cfg)
        res = await engine.get_or_generate_forecast(session, symbol=symbol, timeframe=timeframe, horizon=horizon)
        return dict(res) if isinstance(res, Mapping) else None


__all__ = ["InfrastructureToolRuntimeAdapter"]
