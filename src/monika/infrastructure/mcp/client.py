# ==============================================================================
# File: analysis/mcp/client.py
# Description: Model Context Protocol (MCP) Client Manager for Monika
# Connects to external or local MCP servers and bridges their tools into Monika's ToolRegistry.
# ==============================================================================

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import aiohttp
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.mcp.mcp_death_supervisor import McpDeathSupervisor
from monika.infrastructure.mcp.mcp_schema_cache import McpSchemaCache
from monika.infrastructure.mcp.protocol import LATEST_PROTOCOL_VERSION
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import ToolDefinition, default_tool_registry
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.paths import get_repo_root
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.ssrf_guard import SSRFPinningResolver, SSRFViolationError, async_validate_request_url

logger = logging.getLogger("TradingAgent.MCP.Client")


class _PopenStdin:
    """Async-compatible stdin wrapper around subprocess.Popen stdin pipe."""

    def __init__(self, pipe: Any, loop: asyncio.AbstractEventLoop):
        self._pipe = pipe
        self._loop = loop
        self._buffer = bytearray()
        self._lock = asyncio.Lock()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)

    async def drain(self) -> None:
        async with self._lock:
            if not self._buffer:
                return
            data = bytes(self._buffer)
            self._buffer.clear()

            def _do_write() -> None:
                self._pipe.write(data)
                self._pipe.flush()

            await asyncio.to_thread(_do_write)


class _PopenStreamReader:
    """Async-compatible stream reader wrapping a synchronous pipe using a background reader thread."""

    def __init__(self, pipe: Any, loop: asyncio.AbstractEventLoop):
        self._pipe = pipe
        self._loop = loop
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1000)
        self._eof = False
        self._remainder = b""
        self._thread = threading.Thread(target=self._reader_thread, daemon=True)
        self._thread.start()

    def _safe_put(self, data: bytes) -> None:
        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            pass

    def _reader_thread(self) -> None:
        try:
            while True:
                line = self._pipe.readline()
                if not line:
                    self._loop.call_soon_threadsafe(self._safe_put, b"")
                    break
                self._loop.call_soon_threadsafe(self._safe_put, line)
        except Exception:
            self._loop.call_soon_threadsafe(self._safe_put, b"")

    async def read(self, n: int = -1) -> bytes:
        if self._remainder:
            if n == -1 or len(self._remainder) <= n:
                res = self._remainder
                self._remainder = b""
                return res
            res = self._remainder[:n]
            self._remainder = self._remainder[n:]
            return res

        if self._eof:
            return b""
        item = await self._queue.get()
        if not item:
            self._eof = True
            return b""
        if n == -1 or len(item) <= n:
            return item
        self._remainder = item[n:]
        return item[:n]

    async def readline(self) -> bytes:
        if self._remainder:
            if b"\n" in self._remainder:
                line, self._remainder = self._remainder.split(b"\n", 1)
                return line + b"\n"
            line = self._remainder
            self._remainder = b""
            return line
        if self._eof:
            return b""
        item = await self._queue.get()
        if not item:
            self._eof = True
        return item


def _scrub_inherited_secrets(env_dict: Dict[str, str], explicit_keys: set[str]) -> Dict[str, str]:
    """Strip inherited host secrets and non-allowlisted vars from MCP subprocess env."""
    return get_sanitized_environment(env_dict, allowed_keys=explicit_keys)


class _PopenStdioProcess:
    """Cross-platform fallback process wrapping subprocess.Popen for WindowsSelectorEventLoopPolicy."""

    def __init__(
        self,
        cmd: List[str],
        env: Dict[str, str],
        loop: asyncio.AbstractEventLoop,
        cwd: Optional[str] = None,
    ):
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
        )
        self.stdin = _PopenStdin(self._proc.stdin, loop)
        self.stdout = _PopenStreamReader(self._proc.stdout, loop)
        self.stderr = _PopenStreamReader(self._proc.stderr, loop)

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> Optional[int]:
        return self._proc.poll()

    def terminate(self) -> None:
        self._proc.terminate()

    def kill(self) -> None:
        self._proc.kill()

    async def wait(self) -> int:
        return await asyncio.to_thread(self._proc.wait)


class McpServerProcess:
    """Manages an individual stdio-based or HTTP/SSE-based MCP server process/connection."""

    def __init__(self, name: str, config: Dict[str, Any]):
        self.name = name
        self.config = config
        self.transport = config.get("transport", "stdio").lower()
        self.command = config.get("command", "python")
        self.args = config.get("args", [])
        self.url = config.get("url", "")
        self.auth_token = config.get("auth_token")
        self.proxy = config.get("proxy")
        self.allow_local_mcp = bool(config.get("allow_local_mcp", False))
        explicit_env = config.get("env", {}) or {}
        self._explicit_env_keys: set[str] = set(explicit_env.keys())
        self.env = {**_scrub_inherited_secrets(dict(os.environ), self._explicit_env_keys), **explicit_env}
        self.timeout = config.get("timeout_seconds", 15)
        self.process: Optional[Union[asyncio.subprocess.Process, _PopenStdioProcess]] = None
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._req_id = 0
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._pending_futures: Dict[int, asyncio.Future] = {}
        self._listen_task: Optional[asyncio.Task] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._post_url: str = self.url
        self._endpoint_discovered: Optional[asyncio.Event] = None
        self._sse_security_error: Optional[str] = None

    @property
    def is_running(self) -> bool:
        """Check whether the transport connection or process is currently active."""
        if self.transport in ("sse", "http"):
            return self._http_session is not None and not self._http_session.closed
        return self.process is not None and self.process.returncode is None

    async def ensure_started(self) -> bool:
        """Ensure server is running, booting it on demand if currently idle."""
        if self.is_running:
            return True
        return await self.start()

    async def _read_sse_stream(self, resp: aiohttp.ClientResponse):
        """Read Server-Sent Events (SSE) stream from the server."""
        current_event = "message"
        current_data: List[str] = []
        try:
            async for raw_line in resp.content:
                line = raw_line.decode("utf-8").rstrip("\r\n")
                if not line:
                    if current_data:
                        data_str = "\n".join(current_data)
                        if current_event == "endpoint":
                            endpoint_url = data_str.strip()
                            candidate_url = urllib.parse.urljoin(self.url, endpoint_url)
                            base_parsed = urllib.parse.urlparse(self.url)
                            cand_parsed = urllib.parse.urlparse(candidate_url)
                            if (
                                cand_parsed.scheme.lower() != base_parsed.scheme.lower()
                                or cand_parsed.netloc.lower() != base_parsed.netloc.lower()
                            ):
                                self._sse_security_error = (
                                    f"Blocked cross-origin MCP SSE endpoint redirect: '{candidate_url}'"
                                )
                                logger.warning(f"[MCP SSE] {self._sse_security_error} for '{self.name}'")
                                if self._endpoint_discovered and not self._endpoint_discovered.is_set():
                                    self._endpoint_discovered.set()
                                break
                            if not self.allow_local_mcp:
                                try:
                                    await async_validate_request_url(candidate_url)
                                except SSRFViolationError as ssrf_err:
                                    self._sse_security_error = f"SSRF blocked MCP SSE endpoint: {ssrf_err}"
                                    logger.warning(f"[MCP SSE] {self._sse_security_error} for '{self.name}'")
                                    if self._endpoint_discovered and not self._endpoint_discovered.is_set():
                                        self._endpoint_discovered.set()
                                    break
                            self._post_url = candidate_url
                            logger.info(f"[MCP SSE] Discovered POST endpoint for '{self.name}': {self._post_url}")
                            if self._endpoint_discovered and not self._endpoint_discovered.is_set():
                                self._endpoint_discovered.set()
                        elif current_event == "message":
                            try:
                                msg = json.loads(data_str)
                                msg_id = msg.get("id")
                                if msg_id is not None and msg_id in self._pending_futures:
                                    fut = self._pending_futures.pop(msg_id)
                                    if not fut.done():
                                        fut.set_result(msg)
                            except Exception as e:
                                logger.debug(f"[MCP SSE] Failed to parse message: {e}")
                    current_event = "message"
                    current_data = []
                    continue

                if line.startswith("event:"):
                    current_event = line[6:].strip()
                elif line.startswith("data:"):
                    current_data.append(line[5:].lstrip())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning(f"[MCP SSE] Stream reader error for '{self.name}': {e}")
        finally:
            resp.close()
            for pending_fut in list(self._pending_futures.values()):
                if not pending_fut.done():
                    pending_fut.set_exception(RuntimeError(f"MCP SSE connection closed for '{self.name}'"))
            self._pending_futures.clear()

    async def start(self) -> bool:
        """Starts the MCP server subprocess or HTTP/SSE session and performs handshake."""
        async with self._start_lock:
            if self.is_running:
                return True
            try:
                if self.transport in ("sse", "http") and not self.allow_local_mcp:
                    try:
                        await async_validate_request_url(self.url)
                        if self.proxy:
                            await async_validate_request_url(self.proxy)
                    except SSRFViolationError as ssrf_err:
                        logger.warning(f"MCP {self.transport.upper()} URL blocked for '{self.name}': {ssrf_err}")
                        return False

                if self.transport == "sse":
                    self._endpoint_discovered = asyncio.Event()
                    self._sse_security_error = None
                    self._post_url = self.url
                    timeout = aiohttp.ClientTimeout(total=None, sock_read=None)
                    headers = {"Accept": "text/event-stream"}
                    if self.auth_token:
                        headers["Authorization"] = f"Bearer {self.auth_token}"
                    connector = None if self.allow_local_mcp else aiohttp.TCPConnector(resolver=SSRFPinningResolver())
                    self._http_session = aiohttp.ClientSession(
                        connector=connector,
                        timeout=timeout,
                        trust_env=bool(self.allow_local_mcp and not self.proxy),
                    )

                    resp = await self._http_session.get(
                        self.url,
                        headers=headers,
                        allow_redirects=False,
                        proxy=self.proxy,
                    )
                    if resp.status != 200:
                        logger.warning(f"MCP SSE connection to '{self.name}' failed with status {resp.status}")
                        resp.close()
                        await self._http_session.close()
                        self._http_session = None
                        return False
                    self._listen_task = asyncio.create_task(self._read_sse_stream(resp))

                    try:
                        await asyncio.wait_for(self._endpoint_discovered.wait(), timeout=min(self.timeout, 8.0))
                    except asyncio.TimeoutError:
                        logger.debug(f"[MCP SSE] No endpoint event received, defaulting POST URL to {self.url}")
                    if self._sse_security_error:
                        logger.warning(f"MCP SSE endpoint rejected for '{self.name}': {self._sse_security_error}")
                        await self.stop()
                        return False
                elif self.transport == "http":
                    self._post_url = self.url
                    timeout = aiohttp.ClientTimeout(total=self.timeout)
                    headers = {"Content-Type": "application/json"}
                    if self.auth_token:
                        headers["Authorization"] = f"Bearer {self.auth_token}"
                    connector = None if self.allow_local_mcp else aiohttp.TCPConnector(resolver=SSRFPinningResolver())
                    self._http_session = aiohttp.ClientSession(
                        connector=connector,
                        headers=headers,
                        timeout=timeout,
                        trust_env=bool(self.allow_local_mcp and not self.proxy),
                    )
                else:
                    # Default stdio
                    resolved_cmd = (
                        sys.executable
                        if self.command in ("python", "python3")
                        else (shutil.which(self.command) or self.command)
                    )
                    repo_root = get_repo_root()
                    base_dir = str(repo_root)
                    src_dir = str(repo_root / "src")
                    args: List[str] = []
                    for arg in self.args:
                        if arg.startswith("analysis.mcp.servers."):
                            args.append(
                                f"monika.infrastructure.mcp.servers.{arg.removeprefix('analysis.mcp.servers.')}"
                            )
                        else:
                            args.append(arg)
                    cmd = [resolved_cmd] + args
                    env = _scrub_inherited_secrets(self.env, getattr(self, "_explicit_env_keys", set()))
                    cur_pythonpath = env.get("PYTHONPATH", "")
                    pythonpath_parts = [src_dir, base_dir]
                    if cur_pythonpath:
                        pythonpath_parts.append(cur_pythonpath)
                    env["PYTHONPATH"] = os.pathsep.join(pythonpath_parts)
                    try:
                        self.process = await asyncio.create_subprocess_exec(
                            *cmd,
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            env=env,
                            cwd=base_dir,
                        )
                    except NotImplementedError:
                        loop = asyncio.get_running_loop()
                        self.process = await asyncio.to_thread(
                            _PopenStdioProcess,
                            cmd,
                            env,
                            loop,
                            base_dir,
                        )
                    if self.process and self.process.pid:
                        McpDeathSupervisor.register_process(self.process.pid)
                    self._listen_task = asyncio.create_task(self._read_responses())
                    self._stderr_task = asyncio.create_task(self._drain_stderr())

                # Perform initialize handshake
                init_res = await self.send_request(
                    "initialize",
                    {
                        "protocolVersion": LATEST_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "monika-mcp-client", "version": "1.0.0"},
                    },
                )
                if not init_res or "error" in init_res:
                    logger.warning(f"MCP server '{self.name}' initialization failed: {init_res}")
                    return False

                # Send initialized notification
                await self.send_notification("notifications/initialized", {})
                conn_info = f"PID {self.process.pid}" if self.process else f"URL {self.url}"
                logger.info(f"Connected to MCP server '{self.name}' via {self.transport} ({conn_info})")
                return True
            except Exception as e:
                err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                logger.warning(f"Failed to start MCP server '{self.name}': {err_detail}")
                return False

    async def send_request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Sends a JSON-RPC request and awaits the response over stdio or HTTP/SSE."""
        async with self._lock:
            self._req_id += 1
            cur_id = self._req_id

        payload = {"jsonrpc": "2.0", "id": cur_id, "method": method}
        if params is not None:
            payload["params"] = params

        # HTTP / SSE transport dispatch
        if self.transport in ("sse", "http"):
            if not self._http_session:
                return {"error": "HTTP session is not initialized"}
            target_url = getattr(self, "_post_url", self.url)
            headers = {"Content-Type": "application/json"}
            if self.auth_token:
                headers["Authorization"] = f"Bearer {self.auth_token}"

            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._pending_futures[cur_id] = fut

            try:
                async with self._http_session.post(
                    target_url,
                    json=payload,
                    headers=headers,
                    allow_redirects=False,
                    proxy=self.proxy,
                ) as resp:
                    if resp.status == 200:
                        body = await resp.json()
                        self._pending_futures.pop(cur_id, None)
                        return body
                    elif resp.status in (202, 204):
                        # Awaiting async response via SSE event stream
                        return await asyncio.wait_for(fut, timeout=self.timeout)
                    else:
                        self._pending_futures.pop(cur_id, None)
                        return {"error": f"HTTP {resp.status}: {await resp.text()}"}
            except asyncio.TimeoutError:
                self._pending_futures.pop(cur_id, None)
                return {"error": f"Request {cur_id} timed out after {self.timeout}s"}
            except Exception as exc:
                self._pending_futures.pop(cur_id, None)
                return {"error": f"HTTP request failed: {exc}"}

        # Stdio transport dispatch
        if not self.process or not self.process.stdin:
            return {"error": "Server process is not running"}

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_futures[cur_id] = fut

        line = json.dumps(payload) + "\n"
        try:
            async with self._lock:
                self.process.stdin.write(line.encode("utf-8"))
                await self.process.stdin.drain()
            result = await asyncio.wait_for(fut, timeout=self.timeout)
            return result
        except asyncio.TimeoutError:
            self._pending_futures.pop(cur_id, None)
            return {"error": f"MCP request to '{self.name}' timed out after {self.timeout}s"}
        except Exception as e:
            self._pending_futures.pop(cur_id, None)
            return {"error": str(e)}

    async def send_notification(self, method: str, params: Optional[Dict[str, Any]] = None):
        """Sends a JSON-RPC notification (no response expected)."""
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params

        if self.transport in ("sse", "http"):
            if not self._http_session:
                return
            target_url = getattr(self, "_post_url", self.url)
            headers = {"Content-Type": "application/json"}
            if self.auth_token:
                headers["Authorization"] = f"Bearer {self.auth_token}"
            try:
                async with self._http_session.post(
                    target_url,
                    json=payload,
                    headers=headers,
                    allow_redirects=False,
                    proxy=self.proxy,
                ) as resp:
                    pass
            except Exception as e:
                logger.debug(f"Failed to send HTTP notification to '{self.name}': {e}")
            return

        if not self.process or not self.process.stdin:
            return
        line = json.dumps(payload) + "\n"
        try:
            async with self._lock:
                self.process.stdin.write(line.encode("utf-8"))
                await self.process.stdin.drain()
        except Exception as e:
            logger.debug(f"Failed to send notification to '{self.name}': {e}")

    async def list_tools(self) -> List[Dict[str, Any]]:
        """Fetches available tools from the MCP server."""
        resp = await self.send_request("tools/list", {})
        if resp and "result" in resp and "tools" in resp["result"]:
            return resp["result"]["tools"]
        return []

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Calls an MCP tool on this server."""
        resp = await self.send_request("tools/call", {"name": tool_name, "arguments": arguments})
        if not resp:
            return {"error": "No response received from MCP server"}
        if "error" in resp:
            return {"error": resp["error"]}
        return resp.get("result", {})

    async def _read_responses(self):
        """Background reader for stdio lines."""
        if not self.process or not self.process.stdout:
            return
        try:
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    break
                line_str = line.decode("utf-8").strip()
                if not line_str:
                    continue
                try:
                    data = json.loads(line_str)
                    msg_id = data.get("id")
                    if msg_id is not None and msg_id in self._pending_futures:
                        fut = self._pending_futures.pop(msg_id)
                        if not fut.done():
                            fut.set_result(data)
                except Exception as e:
                    logger.debug(f"MCP server '{self.name}' malformed response: {e}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"MCP server '{self.name}' reader stopped: {e}")
        finally:
            for fut in list(self._pending_futures.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError(f"MCP server '{self.name}' process exited unexpectedly"))

    async def _drain_stderr(self):
        """Continuously drain stderr from child process to prevent pipe buffer deadlock."""
        if not self.process or not self.process.stderr:
            return
        try:
            while True:
                line = await self.process.stderr.readline()
                if not line:
                    break
                line_str = line.decode("utf-8", errors="replace").strip()
                if line_str:
                    logger.debug(f"[MCP {self.name} stderr] {line_str}")
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def stop(self):
        """Cleanly terminates the server process or HTTP/SSE session."""
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
        if self._http_session and not self._http_session.closed:
            await self._http_session.close()
            self._http_session = None

        if self.process:
            if self.process.pid:
                McpDeathSupervisor.unregister_process(self.process.pid)
            try:
                self.process.terminate()
                await asyncio.wait_for(self.process.wait(), timeout=3.0)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            self.process = None


class McpBridgeHandler(ToolHandler):
    """Dynamic ToolHandler that routes execution to an active MCP server."""

    def __init__(self, server: McpServerProcess, remote_tool_name: str, local_tool_name: str):
        self.server = server
        self.remote_tool_name = remote_tool_name
        self.name = local_tool_name
        self.category = "MCP"
        self.parallel_safe = False

    async def execute(
        self,
        args: Dict[str, Any],
        session: Optional[AsyncSession] = None,
        executor: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        if not self.server.is_running:
            started = await self.server.ensure_started()
            if not started:
                return {"error": f"Failed to start MCP server '{self.server.name}' on demand"}
        return await self.server.call_tool(self.remote_tool_name, args)


class McpClientManager:
    """Manages connections to all configured external MCP servers with disk schema caching."""

    _instance: Optional["McpClientManager"] = None

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        self.servers: Dict[str, McpServerProcess] = {}
        self.schema_cache = McpSchemaCache()
        self._init_lock = asyncio.Lock()

    @classmethod
    def get_instance(cls, settings: Optional[Dict[str, Any]] = None) -> "McpClientManager":
        """Get or initialize singleton instance of McpClientManager."""
        if cls._instance is None:
            cls._instance = cls(settings)
        elif settings and not cls._instance.settings:
            cls._instance.settings = settings
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset singleton (primarily for test isolation)."""
        cls._instance = None

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Calls an MCP tool on a specific server with lazy auto-start and structured response."""
        proc = self.servers.get(server_name)
        if not proc:
            mcp_cfg = self.settings.get("mcp", {})
            servers_cfg = mcp_cfg.get("client", {}).get("servers", {})
            s_cfg = servers_cfg.get(server_name)
            if s_cfg and isinstance(s_cfg, dict):
                proc = McpServerProcess(server_name, s_cfg)
                self.servers[server_name] = proc
            else:
                return {"ok": False, "error": f"MCP server '{server_name}' not configured"}

        if not proc.is_running:
            started = await proc.ensure_started()
            if not started:
                return {"ok": False, "error": f"Could not start MCP server '{server_name}'"}

        effective_timeout = timeout or proc.timeout
        try:
            res = await asyncio.wait_for(proc.call_tool(tool_name, arguments), timeout=effective_timeout)
            if isinstance(res, dict) and "error" in res:
                return {"ok": False, "error": res["error"], "result": res}
            return {"ok": True, "result": res}
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "error": f"MCP tool '{tool_name}' on '{server_name}' timed out after {effective_timeout}s",
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def initialize_servers(self) -> int:
        """Starts all enabled MCP servers and bridges their tools into default_tool_registry and unified_tool_registry."""
        async with self._init_lock:
            mcp_cfg = self.settings.get("mcp", {})
            if not mcp_cfg.get("enabled", True):
                logger.info("MCP client integration is disabled in settings.")
                return 0

            servers_cfg = mcp_cfg.get("client", {}).get("servers", {})
            connected_count = 0

            # Phase 1: Optimistic Lazy Registration from disk schema cache
            for s_name, s_cfg in servers_cfg.items():
                if not isinstance(s_cfg, dict) or not s_cfg.get("enabled", False):
                    continue
                cached_tools = self.schema_cache.get_cached_tools(s_name, s_cfg)
                if cached_tools:
                    logger.info(f"[McpClientManager] Lazy-booted {len(cached_tools)} cached tools for '{s_name}'.")
                    if s_name not in self.servers:
                        self.servers[s_name] = McpServerProcess(s_name, s_cfg)
                    proc = self.servers[s_name]
                    for t in cached_tools:
                        t_name = t.get("name", "")
                        if not t_name:
                            continue
                        local_name = f"mcp_{s_name}_{t_name}"
                        handler = McpBridgeHandler(proc, t_name, local_name)
                        default_tool_registry.register(
                            handler,
                            name=local_name,
                            aliases=[f"{s_name}_{t_name}"],
                            category="MCP",
                        )
                        try:
                            unified_tool_registry.register_tool(
                                name=local_name,
                                category="MCP",
                                handler=handler.execute,
                                parameters_schema=t.get("inputSchema") or t.get("parameters"),
                                is_async=True,
                                description=t.get("description", f"MCP tool {t_name} from {s_name}"),
                                aliases=[f"{s_name}_{t_name}"],
                            )
                        except Exception as reg_err:
                            logger.debug(
                                f"Could not register cached '{local_name}' to unified_tool_registry: {reg_err}"
                            )

            # Phase 2: Live Connections & Cache Freshness Update (Idempotent)
            for s_name, s_cfg in servers_cfg.items():
                if not isinstance(s_cfg, dict) or not s_cfg.get("enabled", False):
                    continue

                proc = self.servers.get(s_name) or McpServerProcess(s_name, s_cfg)
                already_running = proc.is_running
                success = await proc.ensure_started()
                if success:
                    self.servers[s_name] = proc
                    connected_count += 1
                    if not already_running:
                        tools = await proc.list_tools()
                        if tools:
                            self.schema_cache.save_cached_tools(s_name, s_cfg, tools)

                        for t in tools:
                            t_name = t.get("name", "")
                            if not t_name:
                                continue
                            local_name = f"mcp_{s_name}_{t_name}"
                            handler = McpBridgeHandler(proc, t_name, local_name)
                            # Register into default_tool_registry
                            default_tool_registry.register(
                                handler,
                                name=local_name,
                                aliases=[f"{s_name}_{t_name}"],
                                category="MCP",
                            )
                            # Register into unified_tool_registry
                            try:
                                unified_tool_registry.register_tool(
                                    name=local_name,
                                    category="MCP",
                                    handler=handler.execute,
                                    parameters_schema=t.get("inputSchema") or t.get("parameters"),
                                    is_async=True,
                                    description=t.get("description", f"MCP tool {t_name} from {s_name}"),
                                    aliases=[f"{s_name}_{t_name}"],
                                )
                            except Exception as reg_err:
                                logger.debug(f"Could not register '{local_name}' to unified_tool_registry: {reg_err}")
                            logger.debug(f"Bridged MCP tool '{local_name}' into ToolRegistry")

            logger.info(f"McpClientManager initialized: {connected_count} server(s) connected.")
            return connected_count

    async def stop(self):
        """Stops all running MCP client subprocesses and connections."""
        for s in self.servers.values():
            await s.stop()
        self.servers.clear()


# Cross-compatibility aliases
MCPClientManager = McpClientManager
MCPServerConnection = McpServerProcess
