# Antigravity Bridge ACP Hardening & OAuth Ban-Risk Elimination Specification

> **Status:** `Implemented` (Audited by `egm-design`, `egm-zoom-out`, `egm-implementation-readiness` & Owner-Approved Plan 2026-11-17)
> **Scope:** `scripts/antigravity_bridge_server.py`, `src/monika/infrastructure/auth/`, `src/monika/infrastructure/providers/`, `src/monika/application/agent/startup_checks.py`, `src/monika/core/telemetry/doctor.py`, `src/monika/interfaces/cli/commands/`, `config/settings*.yaml`, `.env.example`, `PRD.md`, `docs/architecture/OVERVIEW.md`
> **Safety Anchor:** Strictly preserves Mechanical Fortress (`RiskGate`), fail-closed trading/auth boundaries, zero host tool/secret exposure, non-blocking event loop, and `/api/v1/kill` responsiveness (`PRD.md`, `AGENTS.md` §1).

---

## 1. Confirmed Owner Decisions

1. **Eliminate OAuth Spoofing & Multi-Account Pooling (Decision A1):** Permanently delete hardcoded Antigravity OAuth client ID/secret extraction (`1071006060591-...`), manual PKCE browser impersonation, `ya29.*` bearer REST injection into `generativelanguage.googleapis.com`, and multi-account pooling from `antigravity_bridge.py`, `auth/__init__.py`, `ProviderRegistry`, `GeminiProvider`, `auth_ctrl.py`, and `parser.py`. Update legacy contract tests in sync.
2. **Persistent `agy.exe acp` Sole Transport (Decision A2):** Replace the broken cold-spawn CLI invocation (missing `-p=""`) with a single persistent `agy.exe acp --include-default-customizations=false --gemini-dir <isolated_dir> --sandbox --stdio` JSON-RPC worker. *(Per Goldfish `egm-zoom-out` review: drop the dual `-p=""` print-mode engine so there is one clean, hardened, zero-bloat protocol implementation.)*
3. **Retain All 7 Task Roles with Serial Pacing & Fast Failover (Decision A3):** Keep all 7 configured Antigravity roles in `config/settings.yaml`, protected by serialized execution (`threading.Semaphore(1)` + minimum inter-request spacing jitter), immediate `429` (`RATE_LIMIT_MODEL`) busy/cooldown shedding, `AntigravityProvider(OpenAIProvider)` subclass error propagation, and `max_retries=0` so overflow bursts fail over cleanly in milliseconds to `fallback_1` (`openrouter` / `gemini` API key) without blocking non-hot-path roles or the asyncio event loop.
4. **Spec & Docs Sync (Decision A4):** Update `PRD.md` (add Antigravity ACP Sandbox & credential safety contract under FR-6.3) and `docs/architecture/OVERVIEW.md` §5, followed by `scripts/generate_ast_docs.py`.

---

## 2. Empirical Root-Cause Evidence (`agy.exe` v1.5.9)

- **Broken current command:** `scripts/antigravity_bridge_server.py` invokes `agy.exe --input-format stream-json --output-format stream-json` without `-p=""`, causing `agy.exe` to hang indefinitely (`TIMEOUT_NO_P_FLAG`). Passing `-p` without `=` exits with code 2.
- **Cold-start & context bloat:** Invoking `agy.exe` with default `~/.gemini` injects 10 plugins, 146 skills, 14 MCP servers, and 60+ built-in host tools (~26,917 input tokens, `cache_read_tokens=0`, `permission_mode="always-proceed"`, ~52.6s for `"OK"`).
- **Verified ACP optimization:** Launching `agy.exe acp --include-default-customizations=false --gemini-dir <isolated_dir> --sandbox --stdio` preserves official `Google AI Pro` (`g1-pro-tier`) OS authentication while shrinking `available_commands_update` by 99.3% (391 KB -> 2.6 KB) and cutting baseline `inputTokens` by 62.1% (26,898 -> 10,202).
- **Verified ACP model/permission wire contracts:**
  - `session/set_model` (`{"sessionId": sid, "modelId": "gemini-4-hydrogen-xhigh"}`) succeeds cleanly (`{"result": {}}`).
  - Writing `<isolated_gemini_dir>/antigravity-cli/settings.json` with `{"agentMode": "default", "toolPermission": "request-review", "allowNonWorkspaceAccess": false, "notifications": false}` overrides the user's global `always-proceed` setting cleanly without altering `~/.gemini/antigravity-cli/settings.json`.

---

## 3. Target Architecture & Resolved Goldfish Corrections

### 3.1 `scripts/antigravity_bridge_server.py` (Hardened ACP HTTP Bridge)

1. **Process, Auth & Sandbox Isolation:**
   - **Shared Binary Discovery:** Import `find_agy_binary()` (defined in `monika.infrastructure.auth.antigravity_bridge` with fallback inline resolver if run standalone) checking `ANTIGRAVITY_CLI_PATH`, `shutil.which("agy")`, `%LOCALAPPDATA%\agy\bin\agy.exe`, and `~/.gemini/antigravity-cli/bin/agy.exe`.
   - **Strict Env Allowlist (No Secret Blanking Loop Needed):** Build `clean_env` for `subprocess.Popen(..., env=clean_env)` strictly from `env_sanitizer.SAFE_SYSTEM_KEYS` plus `HOME`, `APPDATA`, `LOCALAPPDATA`, `USERPROFILE`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` (non-allowlisted Monika secrets `MT5_*`, `DATABASE_URL`, `TELEGRAM_*`, API keys are completely omitted).
   - **Isolated `--gemini-dir` & Sandbox `cwd`:** Initialize `<temp>/monika_antigravity_gemini/antigravity-cli/settings.json` (`agentMode="default"`, `toolPermission="request-review"`, `allowNonWorkspaceAccess=false`, `notifications=false`) and `<temp>/monika_antigravity_sandbox/{AGENTS,GEMINI}.md`. Do **not** pass `--disable-telemetry`.
   - **Localhost CSRF & Auth Protection:** Strip all `Access-Control-Allow-*` wildcard CORS headers. Generate a per-boot random bridge token when running `main()` (persisted to `<temp>/monika_antigravity_sandbox/.bridge_token` with owner-only permissions) and require `Authorization: Bearer <token>` on `POST /v1/chat/completions` using `hmac.compare_digest` when `_BRIDGE_AUTH_TOKEN` is active. Enforce max `Content-Length` (16 MiB) and safe JSON validation.

2. **`AntigravityACPWorker` (Thread-Safe Pipe Demultiplexer & Lifecycle):**
   - **Dedicated I/O Threads (Zero Windows Pipe Deadlock):**
     - `_stdout_reader_loop`: continuously reads NDJSON lines from `proc.stdout`:
       - Responses matching `id` resolve the registered `queue.Queue` / pending future.
       - Notifications (`method == "session/update"`) push onto the active `sessionId` queue.
       - Incoming server requests (`method == "session/request_permission"`, or unknown server requests) immediately write a response on a separate non-blocking responder path (`_send_jsonrpc_response`) choosing the first `reject_always` / `reject_once` optionId if present in `params.options`, else `{"outcome": {"outcome": "cancelled"}}`.
     - `_stderr_drainer_loop`: continuously drains `proc.stderr` into a bounded ring buffer (`collections.deque(maxlen=200)`) and parses `AGY_ERROR: {...}` payloads cleanly without blocking OS pipes.
   - **Atomic `worker_epoch` Guard & Recycle:** Every spawn increments `self._epoch`. Timeout kill / cleanup only terminates `proc` if `epoch == self._epoch`, preventing Thread A from killing Thread B's freshly respawned worker. Recycle cleanly after `max_requests=100` (when idle) and kill entire PID tree (`taskkill /F /T /PID` on Win32, `os.killpg` on POSIX) on shutdown/hang.

3. **Stateless Session Lifecycle, Model Mapping, Tools & Streaming:**
   - **Strictly Stateless Per-Request ACP Sessions (Per `egm-zoom-out` & `egm-design` #5):** Always execute `session/new` -> `session/set_model` -> `session/prompt` -> `session/close`. Do **not** implement an LRU session cache or `prompt_cache_key` matching (prevents cross-symbol context leak under `parallel_asset_analysis: true`).
   - **Model & Effort Normalization:** Support all `agy.exe` v1.5.9 models (`gemini-4-hydrogen-{low,medium,high,xhigh}`, `gemini-4-argon-{low,medium,high}`, `gemini-pro-orchestrator-g1-pro`, `gemini-3.8-flash-{low,medium,high}`, `claude-sonnet-5-5-{low,medium,high}`, `claude-opus-5-5-{low,medium,high}`, `gpt-oss-120b-medium`). Apply via `session/set_model`.
   - **Multimodal & Tool Calling:** Convert OpenAI `image_url` (`data:<mime>;base64,<data>`) to ACP `{"type": "image", "mimeType": mime, "data": b64}`. Skip tool directive injection and tool parsing when `tool_choice == "none"`.
   - **Safe Streaming vs Tools (`egm-design` #3 & `egm-implementation-readiness` #6):**
     - When `tools` are absent (or `tool_choice == "none"`) and `stream=True`: defer HTTP `200` headers until the first valid `agent_message_chunk` / `agent_thought_chunk` (or completion) arrives so pre-output `429`/`403`/`504` errors still return proper HTTP status codes; emit `agent_thought_chunk` strictly under `delta.reasoning_content` and `agent_message_chunk` under `delta.content`, followed by usage chunk and `[DONE]`.
     - When `tools` are active: collect the full turn response before emitting SSE/JSON so raw ```` ```tool_call ```` blocks never leak into `delta.content`, and emit clean OpenAI `tool_calls` payloads.
   - **Normalized Token Usage:** Extract both camelCase (`inputTokens`, `outputTokens`, `cachedReadTokens`, `thoughtTokens`) and snake_case (`input_tokens`, `output_tokens`, `cache_read_tokens`, `thinking_tokens`).

4. **Bounded Concurrency, Anti-Ban Pacing, Disconnect Polling & Process-Verified Cleanup (Decision 2B):**
   - **Queueing & Hot-Path Wait Budget:** Protect execution with bounded semaphores (`MAX_CONCURRENT_SESSIONS` = 2 default, `MAX_QUEUE_DEPTH` = 4 default) plus minimum inter-request spacing (`1.5s` + `0–0.5s` random jitter) so concurrent calls do not burst `agy.exe`. Default semaphore acquisition wait budget is `ANTIGRAVITY_BUSY_WAIT_SEC` (`120.0s`, clamped `[0.5, 240.0]`), while `AntigravityProvider` injects `X-Monika-Busy-Wait-Sec: 5` on latency-sensitive hot-path roles so execution-critical calls fail over rapidly to `fallback_1` (`openrouter` / `gemini` API key) if the bridge stays busy.
   - **Active Client Disconnect Polling:** Poll socket health every `0.25s` during queue acquisition and during `session/prompt` streaming (`_is_client_disconnected()`); if the client disconnects, immediately release semaphores or issue `session/cancel` (`session/close`) so orphaned requests cannot wedge the bridge.
   - **PID Command-Line Verification:** Before terminating a stale `.bridge.pid` process during recovery, `_is_antigravity_bridge_pid()` inspects `proc.cmdline()` to confirm it belongs to `antigravity_bridge_server`.
   - **Strict Error Classification Alignment (`provider_failover_classifier.py`):**
     - Bridge `429` (queue busy / cooldown / `RESOURCE_EXHAUSTED`): return HTTP `429` with `Retry-After` and body `"Model rate limit: Antigravity bridge busy or quota cooldown active"` — **strictly free of `RPM`/`TPM`/`retryDelay` substrings** so `classify_error()` always returns `FailoverReason.RATE_LIMIT_MODEL` (immediately failing over across all 7 roles without a 71.25s `TRANSIENT_RATE_LIMIT` stall!).
     - Bridge `401` (`UNAUTHENTICATED`): return HTTP `401` (`"401 unauthorized: Antigravity CLI session unauthenticated"` → `AUTH_PERMANENT`).
     - Bridge `403` (`PERMISSION_DENIED` / disabled account): arm read-only auth-halt latch (only cleared via `POST /v1/auth/verify` or bridge restart) and return HTTP `403` (`"403 permission denied: Antigravity account lacks entitlement or access"` → `MODEL_ENTITLEMENT`, blacklisted for 1800s in `FallbackClientWrapper`).
     - Bridge `504` (`DEADLINE_EXCEEDED` / timeout): cancel ACP session and return HTTP `504`.
   - **Read-Only `/v1/health` (No Synthetic `/v1/chat/completions` Ping):** `/v1/health` returns JSON `{"status": "healthy"|"degraded", "healthy": bool, "authenticated": bool, "tier": str|None, "agy_path": str, "version": "2.0.0", "transport": "acp", "cooldown_remaining": float}`. Remove the synthetic `"ping"` fast-path in `POST /v1/chat/completions`.

---

### 3.2 Monika Auth, Providers, Factory, Startup & CLI (`src/monika/`)

1. **`src/monika/infrastructure/auth/antigravity_bridge.py` & `auth/__init__.py`:**
   - Remove all OAuth PKCE spoofing, hardcoded `ANTIGRAVITY_CLIENT_ID`/`SECRET`, `OAuthCallbackHandler`, multi-account pooling, and duplicated `_antigravity_cross_process_lock`.
   - Export clean helpers: `DEFAULT_ANTIGRAVITY_PROXY_URL`, `find_agy_binary()`, `get_antigravity_home()`, `get_antigravity_bridge_token()`, `is_antigravity_installed()`, `is_antigravity_needed_in_settings()`, `check_antigravity_bridge_health()` (normalizes base URL ending in `/v1` or root to probe `/v1/health` cleanly and returns `running`, `healthy`, `authenticated`, `tier`, `status_code`, `proxy_url`, `message`), and `ensure_antigravity_bridge_running()` (protected by `oauth_store.cross_process_auth_lock("antigravity_bridge_spawn")`, passes `ANTIGRAVITY_PORT` matching `proxy_url`, and checks bridge version compatibility).
2. **`src/monika/infrastructure/providers/antigravity_provider.py` [NEW] & `provider_registry.py`:**
   - Add `AntigravityProvider(OpenAIProvider)` subclassing `OpenAIProvider`:
     - Sets `self.provider_name = "antigravity"`, `supports_non_streaming = False`, `_prompt_cache_key_supported = False`, and injects the local bridge bearer token automatically when available.
     - Overrides `_get_provider_name()` → `"antigravity"`.
     - Because `is_subclass_provider` is `True`, all upstream `429`/`403`/`401`/`502`/`504`/timeout exceptions propagate cleanly to `FallbackClientWrapper` without modifying plain `OpenAIProvider` behavior (`test_openai_402_prompt_tokens_exceeded_fail_fast` preserved).
   - In `OpenAIProvider.__init__` and `set_api_key`: honor explicit `max_retries` kwarg (do not fallback to `providers["openai"]` when `target_prov != "openai"`; normalize `"agy"` → `"antigravity"`), and in `classify_json()` re-raise upstream HTTP/timeout/auth/rate-limit exceptions immediately when `is_subclass_provider` instead of sleeping 1s.
   - In `OpenAIProvider._UNSUPPORTED_PROMPT_CACHE_PROVIDERS`: add `"antigravity"`, `"agy"`.
   - In `ProviderRegistry._create_antigravity()`: **zero synchronous blocking HTTP/sleep/subprocess calls on the event loop**! Directly return `AntigravityProvider(..., max_retries=0, base_url=base_url)` (if `EndpointBlackhole.is_blackholed("antigravity")`, return `None` or let `FallbackClientWrapper` skip; never fall back to `GeminiProvider(api_key=ya29.*)`).
3. **`src/monika/infrastructure/providers/gemini_provider.py`:**
   - Remove all references to `resolve_antigravity_access_token()`, `mark_antigravity_account_cooldown()`, and `ya29.` bearer handling.
4. **`src/monika/infrastructure/providers/fallback_wrapper.py` & `capabilities.py` & `capabilities_catalog.py` & `llm_factory.py`:**
   - `fallback_wrapper.py`: blacklist `MODEL_ENTITLEMENT` for 1800s on permanent provider/account entitlement denial (`L995-1002`), and apply short cooldown if `_create_and_configure_slot_client` returns `None`.
   - `capabilities.py`: in `map_effort_for_model()`, add `clean_prov in ("antigravity", "agy")` keeping `xhigh`/`max` → `"xhigh"` when `"hydrogen"` in `clean_model`, else `"high"`. Standardize `("antigravity", "agy")` checks across `openai_provider.py`.
   - `capabilities_catalog.py` & `pricing.py`: add `gemini-4-hydrogen` (and effort suffix normalization / `FREE_TIER_MODELS` coverage so `test_pricing_audit.py` passes with zero warnings).
   - `llm_factory.py`: split `("antigravity", "agy")` into its own `_is_model_compatible_with_provider()` branch allowing `gemini`, `claude`/`sonnet`/`opus`, `gpt-oss`, or `cat.get("provider") in ("antigravity", "agy")`.
5. **`src/monika/application/agent/startup_checks.py`, `daemon_ctrl.py`, `doctor.py`, `auth_ctrl.py`, `parser.py`:**
   - `startup_checks.py` & `daemon_ctrl.py`: run `ensure_antigravity_bridge_running()` off the event loop via `await asyncio.to_thread(...)`; verify `antigravity` in `StartupChecker._check_api_keys()` via `check_antigravity_bridge_health()` (honest `authenticated`/`healthy`/`tier` check instead of pinging OpenRouter via `gemini-3.8-flash`).
   - `doctor.py`: add non-intrusive `find_agy_binary()` check under `check_credentials()`.
   - `auth_ctrl.py` & `parser.py`: remove `--tier`/`--email`/`--all` pooling UX (`"agy"` kept as alias), unlink `gemini` from Antigravity login, display `agy.exe` + `/v1/health` status + legacy vault warning in `show_auth_status()`, run `agy acp --login` in `_login_antigravity()`, and clear legacy tokens via `clear_oauth_accounts("antigravity")` in `logout_provider("antigravity")`.
6. **`config/settings.yaml`, `config/settings.example.yaml`, `.env.example`, `PRD.md`, `docs/architecture/OVERVIEW.md`, `pseudo_tool_parser.py`:**
   - `config/settings.yaml`: keep all 7 Antigravity roles (`stage1_fundamental`, `stage2_per_asset_primary`, `stage2_per_asset_secondary`, `stage2_session_trigger`, `debate_judge`, `news_digest`, `news_digest_macro_overview`), fix duplicate `stage1_fundamental.fallback_2` provider (`antigravity` -> `gemini`), set `antigravity.max_retries: 0`, `timeout_seconds: 600`, `streaming.enabled: true` with explicit streaming timeouts (`idle_timeout_seconds: 120`, `first_chunk_timeout_seconds: 180`, `safety_timeout_seconds: 600`), and mirror in `settings.example.yaml` (`reasoning: true`, `reasoning_effort: true`).
   - `.env.example`: document `ANTIGRAVITY_PROXY_URL`, `ANTIGRAVITY_PORT`, `ANTIGRAVITY_CLI_PATH` and remove `ANTIGRAVITY_CLIENT_ID`/`ANTIGRAVITY_CLIENT_SECRET`.
   - `pseudo_tool_parser.py`: include `tool_call` in markdown fence pattern `r"```(?:tool_call|json)?\s*([\s\S]*?)\s*```"`.
   - `PRD.md` & `docs/architecture/OVERVIEW.md`: document official ACP stdio bridge, isolated `--gemini-dir`, strict permission denial, and zero OAuth spoofing.
