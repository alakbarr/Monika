# Antigravity ACP v3 — Mandatory Isolated Multi-Profile Bridge & Protocol Hardening

> **Status:** `Implemented` | **Supersedes / Extends:** [antigravity_bridge_acp_hardening.md](antigravity_bridge_acp_hardening.md), [hybrid_8asset_profile_b_and_parallel_acp.md](hybrid_8asset_profile_b_and_parallel_acp.md)
> **Safety Anchor:** Strictly preserves Mechanical Fortress (`RiskGate`), paper-trading governance, `/api/v1/kill` responsiveness, zero OS keyring mutation, zero private-endpoint token scraping/impersonation, and zero automated `oauth-personal` quota rotation (`PRD.md` §FR-6.3, `AGENTS.md` §1).

---

## 1. Architecture Summary

1. **Mandatory `isolated_file` Storage (`antigravity_spec.py` + `antigravity_profiles.py`):**
   - Every Antigravity profile — including `default` — enforces `storage_mode: isolated_file` under `DATA_DIR/run/antigravity/profiles/<sha256[:16]>/antigravity-acp`, paired with `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`, `AGY_CLI_DISABLE_AUTO_UPDATE=true`, short `agy-tmp/<sha256[:12]>` Windows `MAX_PATH`-safe temp dirs, Windows `icacls` / POSIX `0o700`/`0o600` hardening, and anti-symlink/NTFS junction verification.
   - Supports all four official ACP auth methods: `oauth-personal`, `oauth-business`, `gemini-api-key`, and `agent-platform`.
2. **Multiplexed Single-Port Loopback Bridge (`acp_pool.py` + `acp_server.py` v3.0.0):**
   - `ProfileWorkerPool` lazily instantiates per-profile `BridgeState` and `AntigravityACPWorker` instances behind `127.0.0.1:8877`, routed via `X-Monika-Antigravity-Profile` and guarded against stale pre-v3 bridges via `X-Monika-Bridge-Version: 3.0.0`.
3. **Protocol Hardening & Silent-Error Inspection (`acp_worker.py` + `acp_profiles.py`):**
   - Negotiates ACP `protocolVersion: 2` (with automatic `1` fallback) and `session/set_config_option` (`session/set_model` fallback), enforces empty `hooks.json`/`mcp_config.json` profile hygiene, intercepts non-JSON stdout/stderr auth banners immediately as `401`, aborts fail-closed on unexpected `tool_call` or client requests (`502`), fixes Windows kill-before-pipe-close order, and inspects ephemeral `conversations/<sid>.db` read-only (`step_type=17`) before pruning.
4. **Canonical Routing, Persistent Headers & Financial/ToS Guardrails:**
   - Single canonical syntax `antigravity@<profile>:<model>`, persistent `AsyncOpenAI(default_headers=...)` across token rotations and `generate_content` / `run_tool_agent` / `classify_json`, per-profile `BackendIdentity` isolation, paid accounting (`pricing.py`) for `gemini-api-key` and `agent-platform`, and `LLMConfig` fail-closed rejection of `oauth-personal` -> `oauth-personal` failover.
5. **CLI & Read-Only Dashboard Status:**
   - `monika auth status|login|logout antigravity --profile <id>`, `GET /api/v1/antigravity/profiles` (`Role.VIEWER`), and read-only card in `SystemPanel.tsx`.
