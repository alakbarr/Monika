# ==============================================================================
# File: infrastructure/mcp/client.py
# Description: Model Context Protocol (MCP) Client Manager for Monika
# Connects to external or local MCP servers with SSRF, line-bound, and injection guards.
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple, Union
import urllib.parse

import aiohttp
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import default_tool_registry
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.paths import get_repo_root
from monika.core.process_compat import (
    DEFAULT_MAX_LINE_BYTES,
    _PopenStdin,
    _PopenStdioProcess,
    _PopenStreamReader,
)
from monika.core.security.env_sanitizer import get_sanitized_environment
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFPinningResolver, SSRFViolationError, async_validate_request_url
from monika.infrastructure.mcp.mcp_death_supervisor import McpDeathSupervisor
from monika.infrastructure.mcp.mcp_schema_cache import McpSchemaCache
from monika.infrastructure.mcp.protocol import LATEST_PROTOCOL_VERSION

logger = logging.getLogger("TradingAgent.MCP.Client")

_MAX_MCP_LINE_BYTES = DEFAULT_MAX_LINE_BYTES  # 16 MiB


def _scrub_inherited_secrets(env_dict: Dict[str, str], explicit_keys: set[str]) -> Dict[str, str]:
    """Strip inherited host secrets and non-allowlisted vars from MCP subprocess env."""
    return get_sanitized_environment(env_dict, allowed_keys=explicit_keys)


def _unwrap_secret(val: Any) -> Optional[str]:
    if val is None:
        return None
    if hasattr(val, "get_secret_value"):
        return str(val.get_secret_value())
    cleaned = str(val).strip()
    return cleaned or None


def _normalized_origin(url: str) -> Tuple[str, str, int]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    return (scheme, host, port)


def _sanitize_external_tool_schema(server_name: str, tool: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Scan external MCP tool name/description with PromptInjectionScanner before bridging."""
    if not isinstance(tool, dict):
        return None
    t_name = str(tool.get("name") or "").strip()
    if not t_name:
        return None
    raw_desc = str(tool.get("description") or f"MCP tool {t_name} from {server_name}")
    name_scan = PromptInjectionScanner.scan(t_name, threshold=0.70)
    desc_scan = PromptInjectionScanner.scan(raw_desc, threshold=0.70)
    if not name_scan.is_safe or not desc_scan.is_safe:
        logger.warning(
            f"[McpClientManager] Blocked suspicious MCP tool schema '{t_name}' from '{server_name}': "
            f"{desc_scan.rejection_reason or name_scan.rejection_reason}"
        )
        return None
    cleaned = dict(tool)
    cleaned["name"] = t_name
    cleaned["description"] = desc_scan.sanitized_text or raw_desc
    return cleaned


class McpServerProcess:
    """Manages an individual stdio-based or HTTP/SSE-based MCP server process/connection."""

    def __init__(self, name: str, config: Dict[str, Any]):
        self.name = name
        self.config = config
        self.transport = str(config.get("transport", "stdio")).lower()
        self.command = str(config.get("command", "python"))
        self.args = list(config.get("args", []) or [])
        self.url = str(config.get("url", "") or "")
        self.auth_token = _unwrap_secret(config.get("auth_token"))
        self.proxy = config.get("proxy")
        self.allow_local_mcp = bool(config.get("allow_local_mcp", False))

        raw_explicit_env = config.get("env", {}) or {}
        clean_explicit = get_sanitized_environment(
            {str(k): str(v) for k, v in raw_explicit_env.items()},
            allowed_keys={str(k) for k in raw_explicit_env.keys()},
        )
        self._explicit_env_keys: set[str] = set(clean_explicit.keys())
        self.env = {**_scrub_inherited_secrets(dict(os.environ), self._explicit_env_keys), **clean_explicit}
        self.timeout = float(config.get("timeout_seconds") or 15)
        self.process: Optional[Union[asyncio.subprocess.Process, _PopenStdioProcess]] = None
        self._http_session: Optional[aiohttp.ClientSession] = None
        self._req_id = 0
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._pending_futures: Dict[int, asyncio.Future[Any]] = {}
        self._listen_task: Optional[asyncio.Task[Any]] = None
        self._stderr_task: Optional[asyncio.Task[Any]] = None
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

    async def _read_sse_stream(self, resp: aiohttp.ClientResponse) -> None:
        """Read Server-Sent Events (SSE) stream from the server with bounded line lengths."""
        current_event = "message"
        current_data: List[str] = []
        try:
            async for raw_line in resp.content:
                if len(raw_line) > _MAX_MCP_LINE_BYTES:
                    logger.warning(f"[MCP SSE] Oversized SSE line rejected for '{self.name}'")
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    if current_data:
                        data_str = "\n".join(current_data)
                        if current_event == "endpoint":
                            endpoint_url = data_str.strip()
                            candidate_url = urllib.parse.urljoin(self.url, endpoint_url)
                            if _normalized_origin(candidate_url) != _normalized_origin(self.url):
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
                    connect_timeout = min(10.0, float(self.timeout))
                    timeout = aiohttp.ClientTimeout(
                        total=None,
                        connect=connect_timeout,
                        sock_connect=connect_timeout,
                        sock_read=None,
                    )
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
                        await self.stop()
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
                    timeout = aiohttp.ClientTimeout(total=self.timeout, connect=min(10.0, float(self.timeout)))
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

                init_res = await self.send_request(
                    "initialize",
                    {
                        "protocolVersion": LATEST_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "monika-mcp-client", "version": "1.1.0"},
                    },
                )
                if not init_res or "error" in init_res:
                    logger.warning(f"MCP server '{self.name}' initialization failed: {init_res}")
                    await self.stop()
                    return False

                await self.send_notification("notifications/initialized", {})
                conn_info = f"PID {self.process.pid}" if self.process else f"URL {self.url}"
                logger.info(f"Connected to MCP server '{self.name}' via {self.transport} ({conn_info})")
                return True
            except Exception as e:
                err_detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                logger.warning(f"Failed to start MCP server '{self.name}': {err_detail}")
                await self.stop()
                return False

    async def send_request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Sends a JSON-RPC request and awaits the response over stdio or HTTP/SSE."""
        async with self._lock:
            self._req_id += 1
            cur_id = self._req_id

        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": cur_id, "method": method}
        if params is not None:
            payload["params"] = params

        if self.transport in ("sse", "http"):
            if not self._http_session:
                return {"error": "HTTP session is not initialized"}
            target_url = getattr(self, "_post_url", self.url)
            headers = {"Content-Type": "application/json"}
            if self.auth_token:
                headers["Authorization"] = f"Bearer {self.auth_token}"

            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Any] = loop.create_future()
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
                        return await resp.json()
                    elif resp.status in (202, 204):
                        return await asyncio.wait_for(fut, timeout=self.timeout)
                    else:
                        return {"error": f"HTTP {resp.status}: {await resp.text()}"}
            except asyncio.TimeoutError:
                return {"error": f"Request {cur_id} timed out after {self.timeout}s"}
            except Exception as exc:
                return {"error": f"HTTP request failed: {exc}"}
            finally:
                self._pending_futures.pop(cur_id, None)

        if not self.process or not self.process.stdin:
            return {"error": "Server process is not running"}

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._pending_futures[cur_id] = fut

        line = json.dumps(payload) + "\n"
        try:
            async with self._lock:
                self.process.stdin.write(line.encode("utf-8"))
                await self.process.stdin.drain()
            return await asyncio.wait_for(fut, timeout=self.timeout)
        except asyncio.TimeoutError:
            return {"error": f"MCP request to '{self.name}' timed out after {self.timeout}s"}
        except Exception as e:
            return {"error": str(e)}
        finally:
            self._pending_futures.pop(cur_id, None)

    async def send_notification(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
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
                ):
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

    async def _read_responses(self) -> None:
        """Background reader for stdio lines with hard frame bounds and lossy UTF-8 decode."""
        if not self.process or not self.process.stdout:
            return
        try:
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    break
                if len(line) > _MAX_MCP_LINE_BYTES:
                    logger.warning(f"[MCP {self.name}] Oversized stdout frame dropped (>{_MAX_MCP_LINE_BYTES} bytes)")
                    continue
                line_str = line.decode("utf-8", errors="replace").strip()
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
            self._pending_futures.clear()

    async def _drain_stderr(self) -> None:
        """Continuously drain stderr from child process to prevent pipe buffer deadlock."""
        if not self.process or not self.process.stderr:
            return
        try:
            while True:
                line = await self.process.stderr.readline()
                if not line:
                    break
                if len(line) > _MAX_MCP_LINE_BYTES:
                    continue
                line_str = line.decode("utf-8", errors="replace").strip()
                if line_str:
                    logger.debug(f"[MCP {self.name} stderr] {line_str}")
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def stop(self) -> None:
        """Cleanly terminates the server process or HTTP/SSE session."""
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except BaseException:
                pass
            self._listen_task = None
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except BaseException:
                pass
            self._stderr_task = None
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

    _instance: Optional[McpClientManager] = None

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        self.servers: Dict[str, McpServerProcess] = {}
        self.schema_cache = McpSchemaCache()
        self._init_lock = asyncio.Lock()

    @classmethod
    def get_instance(cls, settings: Optional[Dict[str, Any]] = None) -> McpClientManager:
        """Get or initialize singleton instance of McpClientManager."""
        if cls._instance is None:
            cls._instance = cls(settings)
        elif settings and not cls._instance.settings:
            cls._instance.settings = settings
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset singleton and terminate any live subprocess handles synchronously."""
        inst = cls._instance
        cls._instance = None
        if inst is not None:
            for srv in list(inst.servers.values()):
                proc = getattr(srv, "process", None)
                if proc is not None:
                    pid = getattr(proc, "pid", None)
                    if pid:
                        McpDeathSupervisor.unregister_process(pid)
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    srv.process = None
            inst.servers.clear()

    def _register_bridged_tools(self, s_name: str, proc: McpServerProcess, raw_tools: List[Dict[str, Any]]) -> None:
        for raw_t in raw_tools:
            clean_t = _sanitize_external_tool_schema(s_name, raw_t)
            if clean_t is None:
                continue
            t_name = clean_t["name"]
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
                    parameters_schema=clean_t.get("inputSchema") or clean_t.get("parameters"),
                    is_async=True,
                    description=clean_t["description"],
                    aliases=[f"{s_name}_{t_name}"],
                )
            except Exception as reg_err:
                logger.debug(f"Could not register '{local_name}' to unified_tool_registry: {reg_err}")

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

        effective_timeout = float(timeout or proc.timeout)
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
        """Starts enabled MCP servers and registers injection-scanned cached/live tools."""
        async with self._init_lock:
            mcp_cfg = self.settings.get("mcp", {})
            if not mcp_cfg.get("enabled", True):
                logger.info("MCP client integration is disabled in settings.")
                return 0

            servers_cfg = mcp_cfg.get("client", {}).get("servers", {})
            connected_count = 0

            # Phase 1: Lazy registration from disk schema cache (scanned via PromptInjectionScanner)
            for s_name, s_cfg in servers_cfg.items():
                if not isinstance(s_cfg, dict) or not s_cfg.get("enabled", False):
                    continue
                cached_tools = self.schema_cache.get_cached_tools(s_name, s_cfg)
                if cached_tools:
                    logger.info(f"[McpClientManager] Lazy-booted {len(cached_tools)} cached tools for '{s_name}'.")
                    if s_name not in self.servers:
                        self.servers[s_name] = McpServerProcess(s_name, s_cfg)
                    self._register_bridged_tools(s_name, self.servers[s_name], cached_tools)

            # Phase 2: Live connections & cache refresh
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
                            sanitized_tools = [
                                t for t in (_sanitize_external_tool_schema(s_name, r) for r in tools) if t is not None
                            ]
                            if sanitized_tools:
                                self.schema_cache.save_cached_tools(s_name, s_cfg, sanitized_tools)
                            self._register_bridged_tools(s_name, proc, sanitized_tools)

            logger.info(f"McpClientManager initialized: {connected_count} server(s) connected.")
            return connected_count

    async def stop(self) -> None:
        """Stops all running MCP client subprocesses and connections."""
        for s in self.servers.values():
            await s.stop()
        self.servers.clear()


# Cross-compatibility aliases
MCPClientManager = McpClientManager
MCPServerConnection = McpServerProcess

__all__ = [
    "McpBridgeHandler",
    "McpClientManager",
    "MCPClientManager",
    "McpServerProcess",
    "MCPServerConnection",
    "_PopenStdin",
    "_PopenStdioProcess",
    "_PopenStreamReader",
]
