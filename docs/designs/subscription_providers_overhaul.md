# Subscription LLM Providers Overhaul Specification

> **Status:** `Approved` (Owner-Confirmed 2026-11-13)
> **Scope:** ChatGPT Plus/Pro (`codex`), OpenCode Go/Go Plus/Teams/Zen (`opencode` / `opencode_go`), Claude Pro/Max/Ultra (`claude_agent`)
> **Safety Anchor:** Strictly preserves Mechanical Fortress (`RiskGate`), fail-closed auth/budget boundaries, and non-blocking `/api/v1/kill` responsiveness (`PRD.md`, `AGENTS.md` §1).

## 1. Confirmed Design Decisions

1. **Claude Subscription Delivery (Decision 1 — Option A):** Add `claude-agent-sdk>=0.2.181` to `pyproject.toml` and `requirements.txt` (imported lazily inside `ClaudeAgentProvider` methods) and implement `ClaudeAgentProvider` alongside Codex and OpenCode.
2. **Budget Governor Policy (Decision 2 — Option A):** Treat `codex`, `claude_agent`, OpenCode `plan="go"`, and explicit free models (`beam-free`, `longcat-2.5-free`, `iceman-contributor-free`) as `is_paid=False, cost_estimate=0.0` (shadow telemetry via logs/metrics only). OpenCode `plan="zen"` / `"auto"` fails closed as `is_paid=True` and logs exact `usage.cost` when `billing_source == "balance"`.
3. **Contract Test Updates (Decision 3 — Option A):** Update outdated legacy contract tests (`test_multitier_subscription_routing.py`, `test_opencode_provider.py`, `test_codex_provider.py`) in a dedicated `test:` commit while retaining safe aliases (`gemini-4-argon-contributor`, `claude-haiku-5.5`, `muse-spark-1.3`) and keeping `test_pricing_audit.py` and `test_env_example_parity.py` green.
4. **Hot-Path Availability for `claude_agent` (Decision 4 — Option B):** Permit `claude_agent` across all roles including `HOT_PATH_ROLES`, backed by strictly async non-blocking subprocess execution, per-call timeout guards, deterministic `finally` child PID-tree cleanup (`taskkill /F /T` / recursive terminate), `CircuitBreaker` failover, and non-blocking latency warning telemetry on fast roles.

## 2. Subsystem Contracts

- **Key Isolation & Cross-Process Auth Locks:**
  - `OpenAIProvider` exposes `_allow_openai_env_fallback` so `CodexProvider` and `OpenCodeProvider` never leak `OPENAI_API_KEY`.
  - `AnthropicProvider` is reserved for Console `ANTHROPIC_API_KEY`; `oauth_store.is_token_expiring()` fails closed (`True` on missing/unparseable expiry); `oauth_store` & `claude_rate_limiter` use event-loop-safe `WeakKeyDictionary` async locks + OS advisory file locks (`msvcrt.locking` / `fcntl.flock`); `CodexCredentials(access_token, account_id, source)` extracts `chatgpt_account_id` from JWT/metadata and enforces 8-day `last_refresh` limits without mutating `~/.codex/auth.json`.
  - `credential_vault` uses PID/UUID unique `.tmp` files, bypasses stale `_mem_store` on mutable OAuth keys, and registers raw tokens + `oc_sk_` / JWT patterns.
- **Codex (`responses_protocol.py` + `CodexProvider(BaseLLMClient)`):**
  - `POST https://chatgpt.com/backend-api/codex/responses` via `streaming_request`, strict payload whitelist, forced `stream=True`, `store=False`, non-empty `instructions`, `\p{...}` regex stripping, zero forbidden params (`temperature`, `max_tokens`, etc.), strict SSE EOF guard (`IncompleteStreamError`), `429 resets_at` & disguised SSE overload handling.
- **OpenCode (`OpenCodeProvider(BaseLLMClient)`):**
  - 30-model live Go/Go Plus capability registry + Zen routing across 4 dialects (`chat-completions`, `responses`, `messages`, `generate-content`) delegating to existing `streaming_request`, `responses_protocol`, `anthropic.AsyncAnthropic`, and `gemini_protocol`.
  - Enforces non-generic `User-Agent`, dynamic `x-opencode-session: ses_...`, parameter/tool_choice/structured_output clamping, `403` `MODEL_ENTITLEMENT` mapping, and `llm_factory` `"luna"` routing fix.
- **Claude Agent (`ClaudeAgentProvider(BaseLLMClient)`):**
  - Minimal explicit `env` allowlist (strips `ANTHROPIC_API_KEY` & all broker/DB/Vault secrets), clean temp `cwd`, `setting_sources=[]`, `tools=[]`, `disallowed_tools` covering all built-ins, `strict_mcp_config=True`, `can_use_tool` restricted to `mcp__monika__*`, streaming stdin input, `max_turns=1` MCP bridge, truncation preservation (`stop_reason`), and deterministic PID-tree cleanup.
