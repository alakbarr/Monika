# ==============================================================================
# File: infrastructure/sandboxes/docker_backend.py
# ==============================================================================

"""
Hardened OCI / Docker Container Execution Backend.
Single canonical Docker isolation engine for untrusted workloads.

Security guarantees:
- Strictly hardened container flags on BOTH ephemeral and persistent sessions:
  `--init --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges:true`
  `--pids-limit --memory --cpus --tmpfs /tmp:rw,noexec,nosuid --tmpfs /work:rw,noexec,nosuid`
  `--user 65534:65534`.
- Explicit allowlist validation of image tags, memory/CPU specs, session IDs, cwd, and env keys.
- Bounded output capture (2 MiB) preventing host OOM DoS.
- Deterministic timeout cleanup: kills CLI process AND `docker rm -f`s target container so zero
  runaway PIDs survive inside persistent or ephemeral containers.
- Zero-interpolation binary stdin writes and strictly separated `daemon_unavailable` vs `blocked_by_guard` outcomes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from typing import Dict, List, Literal, Optional, Tuple
import uuid

from monika.core.security.env_sanitizer import DANGEROUS_INJECTION_KEYS, SENSITIVE_PATTERNS
from monika.core.security.nt_guard import is_dangerous_nt_namespace
from monika.core.security.terminal_guard import is_hardline_blocked_command, is_secret_credential_file
from monika.infrastructure.sandboxes.base import BaseTerminalBackend

logger = logging.getLogger("TradingAgent.Execution.DockerBackend")

_SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_SAFE_MEM_RE = re.compile(r"^[1-9][0-9]{0,5}[bkmgBKMG]?$")
_SAFE_CPU_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_SAFE_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

MAX_DOCKER_OUTPUT_BYTES = 2 * 1024 * 1024  # 2 MiB host OOM shield
_ALLOWED_CONTAINER_WRITE_ROOTS = (PurePosixPath("/tmp"), PurePosixPath("/work"))
WorkspaceMountMode = Literal["ephemeral_tmpfs", "readonly", "workspace_write"]
_VALID_WORKSPACE_MOUNT_MODES = frozenset({"ephemeral_tmpfs", "readonly", "workspace_write"})


def _validate_workspace_host_dir(workspace_host_dir: Optional[str]) -> str:
    """Validate and resolve a host workspace directory for Docker bind-mounting."""
    cleaned = (workspace_host_dir or "").strip()
    if not cleaned or is_dangerous_nt_namespace(cleaned):
        raise ValueError(f"Unsafe or empty workspace_host_dir rejected: {workspace_host_dir!r}")
    resolved = os.path.realpath(cleaned)
    path_obj = Path(resolved)
    if path_obj.parent == path_obj:
        raise ValueError(f"Refusing to mount filesystem root into container: {resolved!r}")
    if is_secret_credential_file(path_obj.name):
        raise ValueError(f"Refusing to mount secret path into container: {resolved!r}")
    if not path_obj.is_dir():
        raise ValueError(f"workspace_host_dir does not exist or is not a directory: {resolved!r}")
    return resolved


@dataclass(frozen=True)
class DockerExecResult:
    """Typed execution outcome separating daemon unavailability from policy/timeout failures."""

    stdout: str
    stderr: str
    exit_code: int
    is_timeout: bool = False
    daemon_unavailable: bool = False
    blocked_by_guard: bool = False


def _validate_token(value: str, pattern: re.Pattern[str], label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or cleaned.startswith("-") or not pattern.fullmatch(cleaned):
        raise ValueError(f"Invalid or unsafe Docker {label}: {value!r}")
    return cleaned


def _sanitize_container_env(env: Optional[Dict[str, str]]) -> Dict[str, str]:
    if not env:
        return {}
    clean: Dict[str, str] = {}
    for raw_k, raw_v in env.items():
        k = str(raw_k).strip()
        if not _SAFE_ENV_KEY_RE.fullmatch(k):
            continue
        k_upper = k.upper()
        if k_upper in DANGEROUS_INJECTION_KEYS or any(pat in k_upper for pat in SENSITIVE_PATTERNS):
            continue
        clean[k] = str(raw_v)
    return clean


def _normalize_container_path(raw_path: str, *, require_writable_root: bool = False) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned or is_dangerous_nt_namespace(cleaned):
        raise ValueError(f"Unsafe container path rejected: {raw_path!r}")
    if cleaned.startswith("-"):
        raise ValueError(f"Container path must not start with '-': {raw_path!r}")
    norm = PurePosixPath(cleaned)
    if not norm.is_absolute():
        norm = PurePosixPath("/work") / norm
    # Reject parent traversal components
    if ".." in norm.parts:
        raise ValueError(f"Path traversal blocked in container path: {raw_path!r}")
    if require_writable_root and not any(
        norm == root or root in norm.parents for root in _ALLOWED_CONTAINER_WRITE_ROOTS
    ):
        raise ValueError(f"Read-only rootfs forbids writes outside /tmp or /work: {raw_path!r}")
    return str(norm)


async def _read_bounded_stream(stream: Optional[asyncio.StreamReader], cap: int = MAX_DOCKER_OUTPUT_BYTES) -> str:
    if stream is None:
        return ""
    buf = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        remaining = cap - len(buf)
        if remaining > 0:
            buf.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True
        else:
            truncated = True
    text = bytes(buf).decode("utf-8", errors="replace")
    if truncated:
        text += "\n... [TRUNCATED DUE TO DOCKER OUTPUT CAP]"
    return text


class DockerTerminalBackend(BaseTerminalBackend):
    """Hardened containerized execution backend supporting ephemeral and persistent sessions."""

    def __init__(
        self,
        container_name_or_id: str = "monika_sandbox",
        image: str = "python:3.11-slim",
        memory_limit: str = "512m",
        cpu_limit: str = "1.0",
        pids_limit: int = 64,
        ephemeral: bool = True,
        auto_start: bool = True,
        workspace_mount_mode: WorkspaceMountMode = "ephemeral_tmpfs",
        workspace_host_dir: Optional[str] = None,
    ):
        self.container_id = _validate_token(container_name_or_id, _SAFE_SESSION_RE, "container name")
        self.image = _validate_token(image, _SAFE_IMAGE_RE, "image")
        self.memory_limit = _validate_token(memory_limit, _SAFE_MEM_RE, "memory_limit")
        self.cpu_limit = _validate_token(cpu_limit, _SAFE_CPU_RE, "cpu_limit")
        self.pids_limit = max(8, min(int(pids_limit), 512))
        self.ephemeral = bool(ephemeral)
        self.auto_start = bool(auto_start)
        mode_clean = str(workspace_mount_mode or "ephemeral_tmpfs").strip().lower()
        if mode_clean not in _VALID_WORKSPACE_MOUNT_MODES:
            raise ValueError(f"Invalid Docker workspace_mount_mode: {workspace_mount_mode!r}")
        self.workspace_mount_mode: str = mode_clean
        self.workspace_host_dir: Optional[str] = (
            None if mode_clean == "ephemeral_tmpfs" else _validate_workspace_host_dir(workspace_host_dir)
        )
        self._docker_bin = shutil.which("docker")
        self._active_containers: Dict[str, str] = {}  # session_id -> container_name
        self._default_session_id: Optional[str] = None if ephemeral else self.container_id

    def is_available(self) -> bool:
        """Return True if the docker CLI binary is present on PATH."""
        return self._docker_bin is not None

    def is_docker_available(self) -> bool:
        """Check synchronously if Docker CLI is present and the daemon responds."""
        if not self._docker_bin:
            return False
        try:
            res = subprocess.run(
                [self._docker_bin, "info"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

    async def aprobe_daemon(self) -> bool:
        """Check asynchronously if Docker CLI and daemon are responsive before execution."""
        if not self._docker_bin:
            return False
        proc: Optional[asyncio.subprocess.Process] = None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._docker_bin,
                "info",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            async with asyncio.timeout(3.0):
                rc = await proc.wait()
            return rc == 0
        except Exception:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except Exception as exc:
                    logger.debug("[DockerSandbox] Killing timed-out image pull proc skipped: %s", exc)
            return False

    def _hardened_run_flags(
        self, container_name: str, *, detached: bool = False, interactive: bool = False
    ) -> List[str]:
        flags = ["run"]
        if detached:
            flags.append("-d")
        else:
            flags.append("--rm")
        if interactive:
            flags.append("-i")
        flags.extend(
            [
                "--init",
                f"--name={container_name}",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                f"--pids-limit={self.pids_limit}",
                f"--memory={self.memory_limit}",
                f"--cpus={self.cpu_limit}",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m,uid=65534,gid=65534",
            ]
        )
        if self.workspace_mount_mode == "ephemeral_tmpfs":
            flags.extend(["--tmpfs", "/work:rw,noexec,nosuid,size=64m,uid=65534,gid=65534"])
        else:
            ro_flag = "ro" if self.workspace_mount_mode == "readonly" else "rw"
            flags.extend(["-v", f"{self.workspace_host_dir}:/work:{ro_flag}"])
        flags.extend(
            [
                "-w",
                "/work",
                "-e",
                "HOME=/tmp",
                "--user",
                "65534:65534",
            ]
        )
        return flags

    async def _force_remove_container(self, container_name: str) -> None:
        if not self._docker_bin:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                self._docker_bin,
                "rm",
                "-f",
                container_name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            async with asyncio.timeout(5.0):
                await proc.communicate()
        except Exception as exc:
            logger.debug(f"[DockerBackend] Failed rm -f '{container_name}': {exc}")

    def _get_session_lock(self, clean_sid: str) -> asyncio.Lock:
        from monika.core.primitives.async_locks import LoopBoundKeyedLocks

        if not hasattr(self, "_session_locks"):
            self._session_locks = LoopBoundKeyedLocks(max_keys=256)
        return self._session_locks.get(clean_sid)

    async def get_or_create_session_container(self, session_id: str) -> Optional[str]:
        """Ensure an isolated hardened persistent container exists and passes security inspection."""
        clean_sid = _validate_token(session_id, _SAFE_SESSION_RE, "session_id")
        if not await self.aprobe_daemon() or not self._docker_bin:
            return None

        async with self._get_session_lock(clean_sid):
            container_name = f"monika-sandbox-{clean_sid}"
            if clean_sid in self._active_containers:
                insp = await asyncio.create_subprocess_exec(
                    self._docker_bin,
                    "inspect",
                    "-f",
                    "{{.State.Running}}|{{.HostConfig.NetworkMode}}|{{.HostConfig.ReadonlyRootfs}}",
                    container_name,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                out_b, _ = await insp.communicate()
                parts = out_b.decode("utf-8", errors="replace").strip().lower().split("|")
                if insp.returncode == 0 and parts == ["true", "none", "true"]:
                    return container_name
                self._active_containers.pop(clean_sid, None)

            await self._force_remove_container(container_name)

            docker_cmd = [
                self._docker_bin,
                *self._hardened_run_flags(container_name, detached=True, interactive=False),
                self.image,
                "tail",
                "-f",
                "/dev/null",
            ]
            try:
                run_proc = await asyncio.create_subprocess_exec(
                    *docker_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                async with asyncio.timeout(15.0):
                    _, _ = await run_proc.communicate()
                if run_proc.returncode == 0:
                    self._active_containers[clean_sid] = container_name
                    logger.info(f"[DockerBackend] Launched hardened persistent container: {container_name}")
                    return container_name
            except Exception as exc:
                logger.debug(f"[DockerBackend] Failed launching persistent container '{container_name}': {exc}")
            return None

    async def stop_session_container(self, session_id: str) -> None:
        """Terminate and remove persistent container for `session_id`."""
        clean_sid = _validate_token(session_id, _SAFE_SESSION_RE, "session_id")
        async with self._get_session_lock(clean_sid):
            c_name = self._active_containers.pop(clean_sid, None) or f"monika-sandbox-{clean_sid}"
            await self._force_remove_container(c_name)

    def is_alive(self) -> bool:
        if not self.is_docker_available() or not self._docker_bin:
            return False
        target = self._active_containers.get(self._default_session_id or "", self.container_id)
        try:
            res = subprocess.run(
                [self._docker_bin, "inspect", "-f", "{{.State.Running}}", target],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3.0,
                check=False,
            )
            return res.stdout.strip().lower() == "true"
        except Exception:
            return False

    async def aexecute(
        self,
        cmd: str,
        cwd: Optional[str] = None,
        timeout: float = 30.0,
        env: Optional[Dict[str, str]] = None,
        session_id: Optional[str] = None,
        stdin_data: Optional[bytes] = None,
    ) -> DockerExecResult:
        """Execute `cmd` inside a hardened Docker container with bounded output and strict timeout reaping."""
        is_blocked, reason = is_hardline_blocked_command(cmd)
        if is_blocked:
            logger.warning(f"[DockerBackend] Security violation blocked: {cmd[:100]} ({reason})")
            return DockerExecResult(
                stdout="",
                stderr=f"Security Violation: {reason}",
                exit_code=126,
                blocked_by_guard=True,
            )

        if not self.is_available() or not await self.aprobe_daemon() or not self._docker_bin:
            return DockerExecResult(
                stdout="",
                stderr="Docker container sandbox is unavailable on host.",
                exit_code=-1,
                daemon_unavailable=True,
            )

        safe_env = _sanitize_container_env(env)
        safe_cwd: Optional[str] = None
        if cwd is not None:
            if self.workspace_mount_mode != "ephemeral_tmpfs" and self.workspace_host_dir:
                host_real = Path(self.workspace_host_dir)
                cwd_path = Path(await asyncio.to_thread(os.path.realpath, cwd))
                if cwd_path == host_real:
                    safe_cwd = "/work"
                elif cwd_path.is_relative_to(host_real):
                    rel_posix = cwd_path.relative_to(host_real).as_posix()
                    safe_cwd = _normalize_container_path(f"/work/{rel_posix}")
                else:
                    safe_cwd = "/work"
            else:
                safe_cwd = _normalize_container_path(cwd)

        eff_session = session_id or self._default_session_id
        container_name: Optional[str] = None
        ephemeral_name: Optional[str] = None

        if eff_session:
            container_name = await self.get_or_create_session_container(eff_session)
            if container_name is None:
                return DockerExecResult(
                    stdout="",
                    stderr="Failed to launch hardened Docker session container.",
                    exit_code=-1,
                    daemon_unavailable=True,
                )
            docker_cmd = [self._docker_bin, "exec", "-i"]
            if safe_cwd:
                docker_cmd.extend(["-w", safe_cwd])
            for k, v in safe_env.items():
                docker_cmd.extend(["-e", f"{k}={v}"])
            docker_cmd.extend([container_name, "sh", "-c", cmd])
        else:
            ephemeral_name = f"monika-eph-{uuid.uuid4().hex[:12]}"
            container_name = ephemeral_name
            docker_cmd = [
                self._docker_bin,
                *self._hardened_run_flags(ephemeral_name, detached=False, interactive=True),
            ]
            if safe_cwd:
                docker_cmd.extend(["-w", safe_cwd])
            for k, v in safe_env.items():
                docker_cmd.extend(["-e", f"{k}={v}"])
            docker_cmd.extend([self.image, "sh", "-c", cmd])

        proc: Optional[asyncio.subprocess.Process] = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *docker_cmd,
                stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            if stdin_data is not None and proc.stdin is not None:
                proc.stdin.write(stdin_data)
                await proc.stdin.drain()
                proc.stdin.close()

            async with asyncio.timeout(max(0.1, float(timeout))):
                stdout_str, stderr_str, rc = await asyncio.gather(
                    _read_bounded_stream(proc.stdout),
                    _read_bounded_stream(proc.stderr),
                    proc.wait(),
                )
            return DockerExecResult(
                stdout=stdout_str,
                stderr=stderr_str,
                exit_code=int(rc) if rc is not None else 0,
            )
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except Exception as exc:
                    logger.debug("[DockerSandbox] Killing timed-out exec proc skipped: %s", exc)
            # Destroy container unconditionally on timeout so orphan loop/fork bombs cannot survive
            if eff_session:
                async with self._get_session_lock(eff_session):
                    await self._force_remove_container(container_name)
                    self._active_containers.pop(eff_session, None)
            else:
                await self._force_remove_container(container_name)
            return DockerExecResult(
                stdout="",
                stderr=f"Docker container timed out after {timeout} seconds.",
                exit_code=-1,
                is_timeout=True,
            )
        except Exception as exc:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except Exception as kill_exc:
                    logger.debug("[DockerSandbox] Killing errored exec proc skipped: %s", kill_exc)
            return DockerExecResult(
                stdout="",
                stderr=f"Docker execution error: {exc}",
                exit_code=-1,
            )

    def execute(
        self,
        cmd: str,
        cwd: Optional[str] = None,
        timeout: float = 60.0,
        env: Optional[Dict[str, str]] = None,
    ) -> Tuple[str, str, int]:
        try:
            asyncio.get_running_loop()
            return "", "Use await aexecute() inside an active async event loop.", -1
        except RuntimeError:
            res = asyncio.run(self.aexecute(cmd, cwd=cwd, timeout=timeout, env=env))
            return res.stdout, res.stderr, res.exit_code

    async def aread_file(self, path: str, offset: int = 0, limit: int = -1, *, session_id: Optional[str] = None) -> str:
        eff_session = session_id or self._default_session_id
        if not eff_session:
            raise RuntimeError("Persistent session container required for Docker read_file.")
        safe_path = _normalize_container_path(path)
        # Use positional script arg safely instead of interpolating path
        res = await self.aexecute(
            'sh -c \'head -c "$2" -- "$1"\' _ ' + self._shell_single_quote(safe_path) + f" {MAX_DOCKER_OUTPUT_BYTES}",
            session_id=eff_session,
        )
        if res.exit_code != 0:
            raise FileNotFoundError(f"Failed to read file in container: {res.stderr}")
        text = res.stdout
        if offset > 0:
            text = text[offset:]
        if limit >= 0:
            text = text[:limit]
        return text

    @staticmethod
    def _shell_single_quote(val: str) -> str:
        return "'" + val.replace("'", "'\\''") + "'"

    async def awrite_file(
        self, path: str, content: str, append: bool = False, *, session_id: Optional[str] = None
    ) -> bool:
        eff_session = session_id or self._default_session_id
        if not eff_session:
            raise RuntimeError("Persistent session container required for Docker write_file.")
        safe_path = _normalize_container_path(path, require_writable_root=True)
        redir = ">>" if append else ">"
        quoted_target = self._shell_single_quote(safe_path)
        res = await self.aexecute(
            f'mkdir -p "$(dirname {quoted_target})" && cat {redir} {quoted_target}',
            session_id=eff_session,
            stdin_data=content.encode("utf-8", errors="replace"),
        )
        if res.exit_code != 0:
            logger.error(f"[DockerBackend] Write failed: {res.stderr}")
            return False
        return True

    def read_file(self, path: str, offset: int = 0, limit: int = -1) -> str:
        try:
            asyncio.get_running_loop()
            raise RuntimeError("Use await aread_file() inside an active async event loop.")
        except RuntimeError as exc:
            if "no running event loop" not in str(exc).lower():
                raise
        return asyncio.run(self.aread_file(path, offset=offset, limit=limit))

    def write_file(self, path: str, content: str, append: bool = False) -> bool:
        try:
            asyncio.get_running_loop()
            return False
        except RuntimeError:
            return asyncio.run(self.awrite_file(path, content, append=append))

    async def aclose(self) -> None:
        for sid in list(self._active_containers.keys()):
            await self.stop_session_container(sid)

    def close(self) -> None:
        if not self._docker_bin or not self._active_containers:
            self._active_containers.clear()
            return
        for sid, c_name in list(self._active_containers.items()):
            try:
                subprocess.run(
                    [self._docker_bin, "rm", "-f", c_name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
            except Exception as exc:
                logger.debug("[DockerSandbox] Container cleanup rm -f skipped for %s: %s", sid, exc)
            self._active_containers.pop(sid, None)
