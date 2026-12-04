# ==============================================================================
# Package: monika.infrastructure.auth
# File: acp_worker.py
# ==============================================================================

"""Persistent stdio JSON-RPC 2.0 worker driving `agy acp` subprocesses."""

from __future__ import annotations

import collections
import json
import logging
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from monika.core.config.antigravity_spec import AntigravityProfileConfig
from monika.infrastructure.auth.acp_protocol import (
    ACP_CLIENT_NAME,
    ACP_CLIENT_VERSION,
    ACPTurnResult,
    ANTIGRAVITY_AUTH_STDOUT_PREFIX,
    BUSY_WAIT_SEC,
    BridgeState,
    BridgeUpstreamError,
    MAX_WORKER_REQUESTS,
    _extract_model_family,
    _is_quota_banner_text,
    _kill_process_tree,
    _normalize_usage,
    _parse_reset_seconds,
    _select_deny_option,
    build_clean_agy_env,
    cleanup_ephemeral_session_artifacts,
    ensure_isolated_gemini_dir,
    ensure_isolated_sandbox_dir,
    find_agy_binary,
    format_blocked_tool_error,
    get_antigravity_gemini_dir,
    get_antigravity_sandbox_dir,
    map_acp_rpc_error,
    resolve_model_family_and_effort,
)
from monika.infrastructure.auth.antigravity_profiles import (
    APP_DATA_DIR_NAME,
    ProfilePaths,
    build_acp_worker_spawn_args,
    inspect_session_db_error,
    prepare_isolated_worker_spawn,
    terminate_acp_subprocess,
)

logger = logging.getLogger("monika.antigravity_bridge")


def _server_hook(name: str, default: Any) -> Any:
    """Resolve test-monkeypatchable helpers on `acp_server` when loaded."""
    srv = sys.modules.get("monika.infrastructure.auth.acp_server")
    if srv is not None and hasattr(srv, name):
        return getattr(srv, name)
    return default


class AntigravityACPWorker:
    """
    Persistent stdio JSON-RPC 2.0 ACP worker wrapping `agy acp --sandbox --stdio --process-per-session`.

    Supports bounded concurrent session turns (`N=2` default) with atomic `_active_turns` /
    `_recycle_pending` lifecycle gating, single per-turn FIFO event queues, `worker_epoch` kill-race
    guards, and strict permission refusal.
    """

    def __init__(
        self,
        state: BridgeState,
        max_requests: int = MAX_WORKER_REQUESTS,
        *,
        profile: AntigravityProfileConfig | None = None,
        paths: ProfilePaths | None = None,
    ) -> None:
        self._state = state
        self._max_requests = max_requests
        self._profile = profile
        self._paths = paths
        self._runtime_temp_dir: Path | None = None
        self._process_op_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._lifecycle_cond = threading.Condition(self._lifecycle_lock)
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._epoch: int = 0
        self._request_id: int = 0
        self._requests_served: int = 0
        self._active_turns: int = 0
        self._recycle_pending: bool = False
        self._initialized: bool = False
        self._pending_rpc: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._turn_queues: dict[str, queue.Queue[tuple[str, Any]]] = {}
        self._turn_rpc_to_sid: dict[int, str] = {}
        self._stderr_lines: collections.deque[str] = collections.deque(maxlen=200)
        self._permission_denials: dict[str, int] = {}

    def update_profile_config(self, profile: AntigravityProfileConfig) -> None:
        """Update profile configuration and schedule clean worker recycle when idle."""
        with self._lifecycle_cond:
            self._profile = profile
            if self._proc is not None and self._proc.poll() is None:
                self._recycle_pending = True

    def _resolve_sandbox_dir(self) -> Path:
        if self._paths is not None:
            self._paths.sandbox_dir.mkdir(parents=True, exist_ok=True)
            return self._paths.sandbox_dir
        sbx_dir_fn = _server_hook("get_antigravity_sandbox_dir", get_antigravity_sandbox_dir)
        iso_sbx_fn = _server_hook("ensure_isolated_sandbox_dir", ensure_isolated_sandbox_dir)
        return iso_sbx_fn(sbx_dir_fn()) if iso_sbx_fn is ensure_isolated_sandbox_dir else iso_sbx_fn()

    def _resolve_profile_root_and_app_dir(self) -> tuple[Path, Path]:
        if self._paths is not None:
            return self._paths.profile_root, self._paths.app_data_dir
        gem_dir = _server_hook("get_antigravity_gemini_dir", get_antigravity_gemini_dir)()
        return gem_dir, gem_dir / APP_DATA_DIR_NAME

    def _next_id(self) -> int:
        with self._pending_lock:
            self._request_id += 1
            return self._request_id

    def _spawn_process(self) -> tuple[subprocess.Popen[str], int]:
        agy_bin = _server_hook("find_agy_binary", find_agy_binary)()
        if agy_bin is None:
            raise BridgeUpstreamError(503, "Antigravity CLI binary `agy` not found on system.")
        self._state.agy_path = str(agy_bin)

        if self._profile is not None and self._paths is not None:
            try:
                gemini_dir, sandbox_dir, clean_env, app_dir_args, self._runtime_temp_dir = (
                    prepare_isolated_worker_spawn(self._profile, self._paths)
                )
            except ValueError as exc:
                raise BridgeUpstreamError(503, f"Antigravity profile hygiene failed: {exc}") from exc
            except PermissionError as exc:
                raise BridgeUpstreamError(401, f"401 unauthorized: {exc}") from exc
        else:
            gem_dir_fn = _server_hook("get_antigravity_gemini_dir", get_antigravity_gemini_dir)
            iso_gem_fn = _server_hook("ensure_isolated_gemini_dir", ensure_isolated_gemini_dir)
            gemini_dir = iso_gem_fn(gem_dir_fn()) if iso_gem_fn is ensure_isolated_gemini_dir else iso_gem_fn()
            sandbox_dir = self._resolve_sandbox_dir()
            clean_env = _server_hook("build_clean_agy_env", build_clean_agy_env)()
            app_dir_args = []

        cmd, popen_kwargs = build_acp_worker_spawn_args(agy_bin, gemini_dir, app_dir_args)
        popen_cls = getattr(_server_hook("subprocess", subprocess), "Popen", subprocess.Popen)
        proc = popen_cls(
            cmd,
            cwd=str(sandbox_dir),
            env=clean_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **popen_kwargs,
        )
        self._epoch += 1
        epoch = self._epoch
        self._proc = proc
        self._requests_served = 0
        self._initialized = False

        threading.Thread(
            target=self._stdout_reader_loop,
            args=(proc, epoch),
            daemon=True,
            name=f"agy-acp-stdout-{epoch}",
        ).start()
        threading.Thread(
            target=self._stderr_drainer_loop,
            args=(proc, epoch),
            daemon=True,
            name=f"agy-acp-stderr-{epoch}",
        ).start()
        return proc, epoch

    def _write_jsonrpc(self, proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
        stdin = proc.stdin
        if stdin is None:
            raise BridgeUpstreamError(502, "Antigravity ACP stdin unavailable.")
        raw = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._write_lock:
            if proc.poll() is not None:
                raise BridgeUpstreamError(502, "Antigravity ACP worker exited unexpectedly.")
            stdin.write(raw)
            stdin.flush()

    def _stdout_reader_loop(self, proc: subprocess.Popen[str], epoch: int) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            for line in stdout:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    if ANTIGRAVITY_AUTH_STDOUT_PREFIX in raw:
                        with self._state.state_lock:
                            self._state.authenticated = False
                        self._fail_waiters_for_epoch(epoch, auth_required=True)
                        return
                    logger.debug("[ACP stdout] Non-JSON line: %s", raw[:200])
                    continue
                if not isinstance(msg, dict):
                    continue

                if "method" in msg and "id" in msg and msg["id"] is not None:
                    if str(msg.get("method") or "") == "session/request_permission":
                        params = msg.get("params") or {}
                        sid = str(params.get("sessionId") or "")
                        if sid:
                            with self._pending_lock:
                                self._permission_denials[sid] = self._permission_denials.get(sid, 0) + 1
                    threading.Thread(
                        target=self._handle_server_request,
                        args=(proc, msg),
                        daemon=True,
                        name="acp-perm-responder",
                    ).start()
                    continue

                if "id" in msg and msg["id"] is not None:
                    rpc_id = msg["id"]
                    with self._pending_lock:
                        waiter = self._pending_rpc.pop(rpc_id, None)
                        turn_sid = self._turn_rpc_to_sid.pop(rpc_id, None)
                        turn_q = self._turn_queues.get(turn_sid) if turn_sid else None
                    if waiter is not None:
                        waiter.put(msg)
                    elif turn_q is not None:
                        turn_q.put(("rpc", msg))
                    continue

                if msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    sid = params.get("sessionId")
                    if sid:
                        with self._pending_lock:
                            turn_q = self._turn_queues.get(sid)
                        if turn_q is not None:
                            turn_q.put(("update", params))
        except Exception as exc:
            logger.debug("[ACP stdout] Reader loop ended (epoch=%d): %s", epoch, exc)
        finally:
            self._fail_waiters_for_epoch(epoch)

    def _stderr_drainer_loop(self, proc: subprocess.Popen[str], epoch: int) -> None:
        stderr = proc.stderr
        if stderr is None:
            return
        try:
            for line in stderr:
                text = line.rstrip()
                if text:
                    self._stderr_lines.append(text)
                    logger.debug("[ACP stderr e%d] %s", epoch, text[:300])
                    if ANTIGRAVITY_AUTH_STDOUT_PREFIX in text:
                        with self._state.state_lock:
                            self._state.authenticated = False
                        self._fail_waiters_for_epoch(epoch, auth_required=True)
                        return
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    def _handle_server_request(self, proc: subprocess.Popen[str], msg: dict[str, Any]) -> None:
        rpc_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        if method == "session/request_permission":
            sid = str(params.get("sessionId") or "")
            raw_options = params.get("options")
            options: list[dict[str, Any]] = (
                [item for item in raw_options if isinstance(item, dict)] if isinstance(raw_options, list) else []
            )
            result = _select_deny_option(options)
            logger.warning("[ACP Security] Rejected permission request from worker (session=%s).", sid)
            try:
                self._write_jsonrpc(proc, {"jsonrpc": "2.0", "id": rpc_id, "result": result})
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            return

        sid = str(params.get("sessionId") or "")
        if sid:
            with self._pending_lock:
                turn_q = self._turn_queues.get(sid)
            if turn_q is not None:
                turn_q.put(("abort", f"Blocked ACP server method: {method}"))

        try:
            self._write_jsonrpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                },
            )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    def _fail_waiters_for_epoch(self, epoch: int, *, auth_required: bool = False) -> None:
        with self._lifecycle_lock:
            if epoch != self._epoch:
                return
            self._initialized = False
        with self._pending_lock:
            pending = list(self._pending_rpc.values())
            self._pending_rpc.clear()
            self._turn_rpc_to_sid.clear()
            turns = list(self._turn_queues.values())
            self._turn_queues.clear()
        err_msg = (
            {"error": {"code": -32000, "message": "401 unauthorized: Antigravity interactive login required"}}
            if auth_required
            else {"error": {"code": -32000, "message": "Antigravity ACP worker terminated unexpectedly."}}
        )
        for q in pending:
            q.put(err_msg)
        for tq in turns:
            tq.put(("auth_required", None) if auth_required else ("eof", None))

    def _call_rpc(
        self,
        proc: subprocess.Popen[str],
        method: str,
        params: dict[str, Any],
        timeout: float,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        rpc_id = self._next_id()
        waiter: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending_rpc[rpc_id] = waiter
        try:
            self._write_jsonrpc(proc, {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params})
            resp = waiter.get(timeout=timeout)
        except queue.Empty as exc:
            with self._pending_lock:
                self._pending_rpc.pop(rpc_id, None)
            raise BridgeUpstreamError(504, f"504 gateway timeout: Antigravity ACP {method} deadline exceeded") from exc

        if "error" in resp and resp["error"] is not None:
            raise self._map_rpc_error(resp["error"], model_id=model_id)
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    def _map_rpc_error(self, err_obj: Any, model_id: str | None = None) -> BridgeUpstreamError:
        err, mark_unauth, trip_halt = map_acp_rpc_error(err_obj, model_id=model_id)
        if mark_unauth or trip_halt:
            with self._state.state_lock:
                if mark_unauth:
                    self._state.authenticated = False
                if trip_halt:
                    self._state.auth_halted = True
                    self._state.auth_halt_reason = str(
                        err_obj.get("message") or err_obj if isinstance(err_obj, dict) else err_obj
                    )
        return err

    def _initialize_process(self, proc: subprocess.Popen[str]) -> dict[str, Any]:
        init_params_base = {
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": ACP_CLIENT_NAME, "version": ACP_CLIENT_VERSION},
        }
        try:
            init_res = self._call_rpc(proc, "initialize", {"protocolVersion": 2, **init_params_base}, timeout=15.0)
        except BridgeUpstreamError as exc:
            if exc.rpc_code not in (-32602, -32600):
                raise
            init_res = self._call_rpc(proc, "initialize", {"protocolVersion": 1, **init_params_base}, timeout=15.0)
        if self._profile and self._profile.auth_method in ("gemini-api-key", "agent-platform"):
            self._call_rpc(proc, "authenticate", {"methodId": self._profile.auth_method}, timeout=15.0)
        return init_res

    def ensure_ready(self, probe_auth: bool = True) -> dict[str, Any]:
        """Start/initialize persistent worker if needed and probe zero-token auth metadata."""
        with self._process_op_lock:
            with self._lifecycle_cond:
                need_spawn = self._proc is None or self._proc.poll() is not None or not self._initialized
                if not need_spawn and (self._requests_served >= self._max_requests or self._recycle_pending):
                    if self._active_turns > 0:
                        self._recycle_pending = True
                        return {"authenticated": self._state.authenticated, "tier": self._state.tier}
                    need_spawn = True

                if need_spawn and self._active_turns > 0 and self._proc is not None and self._proc.poll() is None:
                    self._recycle_pending = True
                    return {"authenticated": self._state.authenticated, "tier": self._state.tier}

            if need_spawn:
                self._shutdown_locked_proc()
                with self._lifecycle_cond:
                    self._recycle_pending = False
                    proc, _ = self._spawn_process()
                init_res = self._initialize_process(proc)
                with self._lifecycle_cond:
                    self._initialized = True
                if not probe_auth:
                    return init_res

            with self._lifecycle_cond:
                if self._proc is None:
                    raise BridgeUpstreamError(503, "Antigravity ACP worker failed to initialize.")

        if probe_auth:
            return self.probe_auth_session()
        return {"authenticated": self._state.authenticated, "tier": self._state.tier}

    def _enter_active_turn(self, timeout_sec: float = 15.0) -> tuple[subprocess.Popen[str], int]:
        with self._lifecycle_cond:
            if self._requests_served >= self._max_requests and self._proc is not None and self._proc.poll() is None:
                self._recycle_pending = True

            deadline = time.monotonic() + max(timeout_sec, 1.0)
            while self._recycle_pending and self._active_turns > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise BridgeUpstreamError(
                        429,
                        "antigravity_bridge_busy: Antigravity bridge draining for worker recycle",
                        retry_after=5,
                    )
                self._lifecycle_cond.wait(timeout=min(0.5, rem))

            if self._proc is None or self._proc.poll() is not None or not self._initialized or self._recycle_pending:
                self.ensure_ready(probe_auth=False)

            proc = self._proc
            epoch = self._epoch
            if proc is None or proc.poll() is not None:
                raise BridgeUpstreamError(503, "Antigravity ACP worker failed to initialize.")
            self._active_turns += 1
            return proc, epoch

    def _exit_active_turn(self) -> None:
        with self._lifecycle_cond:
            self._active_turns = max(0, self._active_turns - 1)
            if self._active_turns == 0:
                self._lifecycle_cond.notify_all()

    def active_turns_count(self) -> int:
        with self._lifecycle_lock:
            return self._active_turns

    def probe_auth_session(self) -> dict[str, Any]:
        """Execute a zero-inference `session/new -> session/close` to verify auth & tier."""
        proc, _ = self._enter_active_turn(timeout_sec=15.0)
        sandbox_dir = self._resolve_sandbox_dir()
        profile_root, _ = self._resolve_profile_root_and_app_dir()
        sid = ""
        try:
            sess_res = self._call_rpc(
                proc,
                "session/new",
                {
                    "cwd": str(sandbox_dir),
                    "mcpServers": [],
                    "_meta": {"disableBuiltInTools": True, "disable_built_in_tools": True},
                },
                timeout=15.0,
            )
            sid = str(sess_res.get("sessionId") or "")
            tier_info = (sess_res.get("_meta") or {}).get("antigravity", {}).get("tier")
            tier_name = tier_info.get("name") if isinstance(tier_info, dict) else None
            avail = [
                str(m.get("modelId"))
                for m in (sess_res.get("models") or {}).get("availableModels", [])
                if isinstance(m, dict) and m.get("modelId")
            ]
            with self._state.state_lock:
                self._state.authenticated = bool(sid)
                self._state.tier = tier_name
                if avail:
                    self._state.available_models = avail
                self._state.auth_halted = False
                self._state.auth_halt_reason = ""
            if sid:
                try:
                    self._call_rpc(proc, "session/close", {"sessionId": sid}, timeout=5.0)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            return {
                "authenticated": bool(sid),
                "tier": tier_name,
                "available_models": avail or self._state.available_models,
            }
        except BridgeUpstreamError as exc:
            if exc.http_status in (401, 403):
                with self._state.state_lock:
                    self._state.authenticated = False
            raise
        finally:
            if sid:
                cleanup_ephemeral_session_artifacts(profile_root, sid)
            self._exit_active_turn()

    def recycle_if_epoch(self, expected_epoch: int) -> None:
        with self._lifecycle_cond:
            if self._epoch == expected_epoch:
                if self._active_turns > 0:
                    self._recycle_pending = True
                else:
                    self.shutdown()

    def _shutdown_locked_proc(self) -> None:
        with self._lifecycle_cond:
            proc = self._proc
            runtime_temp = self._runtime_temp_dir
            self._proc = None
            self._initialized = False
            self._recycle_pending = False
            self._runtime_temp_dir = None
            self._epoch += 1
            self._lifecycle_cond.notify_all()
        terminate_acp_subprocess(proc, runtime_temp, _server_hook("_kill_process_tree", _kill_process_tree))

    def shutdown(self) -> None:
        with self._process_op_lock:
            self._shutdown_locked_proc()

    def _apply_turn_model_selection(
        self, proc: subprocess.Popen[str], sid: str, model_id: str, sess_res: dict[str, Any]
    ) -> None:
        config_opts = sess_res.get("configOptions")
        if isinstance(config_opts, list):
            opt_ids = {str(o.get("id") or o.get("category") or "") for o in config_opts if isinstance(o, dict)}
            if "model" in opt_ids:
                family, effort, _ = resolve_model_family_and_effort(model_id)
                try:
                    self._call_rpc(
                        proc,
                        "session/set_config_option",
                        {"sessionId": sid, "configId": "model", "value": family},
                        timeout=10.0,
                        model_id=model_id,
                    )
                    if "thought_level" in opt_ids:
                        self._call_rpc(
                            proc,
                            "session/set_config_option",
                            {"sessionId": sid, "configId": "thought_level", "value": effort},
                            timeout=10.0,
                            model_id=model_id,
                        )
                    return
                except BridgeUpstreamError as exc:
                    if exc.rpc_code not in (-32601, -32602):
                        raise
        self._call_rpc(
            proc, "session/set_model", {"sessionId": sid, "modelId": model_id}, timeout=10.0, model_id=model_id
        )

    def run_turn(
        self,
        model_id: str,
        prompt_blocks: list[dict[str, Any]],
        timeout_sec: float,
        disconnect_check: Any = None,
        on_chunk: Any = None,
    ) -> ACPTurnResult:
        """
        Execute a strictly stateless concurrent-safe ACP turn:
        `session/new -> set model -> session/prompt -> session/close`.
        """
        proc, epoch = self._enter_active_turn(timeout_sec=min(max(timeout_sec, 15.0), float(BUSY_WAIT_SEC)))
        sandbox_dir = self._resolve_sandbox_dir()
        profile_root, app_data_dir = self._resolve_profile_root_and_app_dir()
        sid: str | None = None
        turn_q: queue.Queue[tuple[str, Any]] = queue.Queue()
        prompt_rpc_id: int | None = None

        try:
            sess_res = self._call_rpc(
                proc,
                "session/new",
                {
                    "cwd": str(sandbox_dir),
                    "mcpServers": [],
                    "_meta": {"disableBuiltInTools": True, "disable_built_in_tools": True},
                },
                timeout=15.0,
                model_id=model_id,
            )
            sid = str(sess_res.get("sessionId") or "")
            if not sid:
                raise BridgeUpstreamError(502, "Antigravity ACP `session/new` returned empty sessionId.")

            tier_info = (sess_res.get("_meta") or {}).get("antigravity", {}).get("tier")
            tier_name = tier_info.get("name") if isinstance(tier_info, dict) else None
            with self._state.state_lock:
                self._state.authenticated = True
                if tier_name:
                    self._state.tier = tier_name

            self._apply_turn_model_selection(proc, sid, model_id, sess_res)

            with self._pending_lock:
                self._turn_queues[sid] = turn_q
                self._permission_denials[sid] = 0
                self._request_id += 1
                prompt_rpc_id = self._request_id
                self._turn_rpc_to_sid[prompt_rpc_id] = sid

            self._write_jsonrpc(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": prompt_rpc_id,
                    "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": prompt_blocks},
                },
            )

            prompt_resp = self._collect_turn_events(proc, sid, turn_q, timeout_sec, disconnect_check, on_chunk)
            if "error" in prompt_resp and prompt_resp["error"] is not None:
                raise self._map_rpc_error(prompt_resp["error"], model_id=model_id)

            res_obj = prompt_resp.get("result")
            if not isinstance(res_obj, dict):
                res_obj = {}

            full_text = "".join(prompt_resp["_text_parts"])
            full_thought = "".join(prompt_resp["_thought_parts"])
            raw_usage = res_obj.get("usage")
            stop_reason = str(res_obj.get("stopReason") or "end_turn")
            is_quota_banner, retry_sec = _is_quota_banner_text(full_text, raw_usage)
            if stop_reason == "refusal" or not full_text.strip() or is_quota_banner:
                db_err = inspect_session_db_error(app_data_dir, sid)
                if db_err is not None:
                    db_status, db_msg, db_retry = db_err
                    if db_status == 403:
                        with self._state.state_lock:
                            self._state.auth_halted = True
                            self._state.auth_halt_reason = db_msg
                            self._state.authenticated = False
                    raise BridgeUpstreamError(
                        db_status, db_msg, retry_after=db_retry, model_family=_extract_model_family(model_id)
                    )
            if is_quota_banner:
                raise BridgeUpstreamError(
                    429,
                    "429 rate limit: Antigravity upstream model cooldown active",
                    retry_after=retry_sec,
                    model_family=_extract_model_family(model_id),
                )

            with self._lifecycle_lock:
                self._requests_served += 1
                if self._requests_served >= self._max_requests:
                    self._recycle_pending = True

            with self._pending_lock:
                denied_count = self._permission_denials.get(sid, 0)

            return ACPTurnResult(
                text=full_text,
                reasoning=full_thought,
                usage=_normalize_usage(raw_usage),
                permission_denied_count=denied_count,
                stop_reason=stop_reason,
            )
        except BridgeUpstreamError as exc:
            if exc.http_status >= 500 and proc.poll() is not None:
                with self._lifecycle_lock:
                    if self._epoch == epoch:
                        self._recycle_pending = True
            raise
        except Exception as exc:
            with self._lifecycle_lock:
                if self._epoch == epoch and (proc.poll() is not None or isinstance(exc, OSError)):
                    self._recycle_pending = True
            raise BridgeUpstreamError(502, f"Antigravity ACP transport failure: {exc}") from exc
        finally:
            if prompt_rpc_id is not None:
                with self._pending_lock:
                    self._turn_rpc_to_sid.pop(prompt_rpc_id, None)
            if sid:
                with self._pending_lock:
                    self._turn_queues.pop(sid, None)
                    self._permission_denials.pop(sid, None)
                try:
                    if proc.poll() is None:
                        self._call_rpc(proc, "session/close", {"sessionId": sid}, timeout=3.0)
                except Exception:
                    if proc.poll() is not None:
                        with self._lifecycle_lock:
                            if self._epoch == epoch:
                                self._recycle_pending = True
                finally:
                    cleanup_ephemeral_session_artifacts(profile_root, sid)
            self._exit_active_turn()

    def _collect_turn_events(
        self,
        proc: subprocess.Popen[str],
        sid: str,
        turn_q: queue.Queue[tuple[str, Any]],
        timeout_sec: float,
        disconnect_check: Any,
        on_chunk: Any,
    ) -> dict[str, Any]:
        text_parts: list[str] = []
        thought_parts: list[str] = []
        deadline = time.monotonic() + max(float(timeout_sec), 0.05)

        while True:
            if disconnect_check is not None and disconnect_check():
                self._cancel_session(proc, sid)
                raise BridgeUpstreamError(499, "Client disconnected before Antigravity turn completed.")

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._cancel_session(proc, sid)
                raise BridgeUpstreamError(504, "504 gateway timeout: Antigravity ACP execution deadline exceeded")

            try:
                evt_kind, evt_val = turn_q.get(timeout=min(0.20, remaining))
            except queue.Empty:
                if proc.poll() is not None:
                    raise BridgeUpstreamError(502, "Antigravity ACP worker exited during turn.")
                continue

            if evt_kind == "auth_required":
                raise BridgeUpstreamError(
                    401, "401 unauthorized: Antigravity CLI session unauthenticated", rpc_code=-32000
                )
            if evt_kind == "abort":
                self._cancel_session(proc, sid)
                raise BridgeUpstreamError(502, f"Unexpected tool/client invocation blocked: {evt_val}")
            if evt_kind == "eof":
                raise BridgeUpstreamError(502, "Antigravity ACP stream closed unexpectedly.")
            if evt_kind == "update":
                update = evt_val.get("update") or {}
                upd_kind = update.get("sessionUpdate")
                if upd_kind in ("tool_call", "tool_call_update"):
                    err_msg = format_blocked_tool_error(update)
                    logger.warning("[AntigravityACP] %s", err_msg)
                    self._cancel_session(proc, sid)
                    raise BridgeUpstreamError(502, err_msg)
                chunk_txt = (update.get("content") or {}).get("text")
                if upd_kind == "agent_message_chunk" and isinstance(chunk_txt, str) and chunk_txt:
                    text_parts.append(chunk_txt)
                    self._emit_stream_chunk(proc, sid, on_chunk, "content", chunk_txt)
                elif upd_kind == "agent_thought_chunk" and isinstance(chunk_txt, str) and chunk_txt:
                    thought_parts.append(chunk_txt)
                    self._emit_stream_chunk(proc, sid, on_chunk, "reasoning", chunk_txt)
                continue
            if evt_kind == "rpc":
                prompt_resp = dict(evt_val)
                prompt_resp["_text_parts"] = text_parts
                prompt_resp["_thought_parts"] = thought_parts
                return prompt_resp

    def _emit_stream_chunk(
        self, proc: subprocess.Popen[str], sid: str, on_chunk: Any, kind: str, chunk_txt: str
    ) -> None:
        if on_chunk is None:
            return
        try:
            on_chunk(kind, chunk_txt)
        except (BrokenPipeError, ConnectionResetError, OSError) as sock_exc:
            self._cancel_session(proc, sid)
            raise BridgeUpstreamError(499, "Client socket closed while streaming Antigravity chunks.") from sock_exc

    def _cancel_session(self, proc: subprocess.Popen[str], sid: str) -> None:
        try:
            self._write_jsonrpc(
                proc,
                {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}},
            )
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")


__all__ = ["AntigravityACPWorker"]
