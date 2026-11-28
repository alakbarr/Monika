# OpenCode v2 Dual-Transport Architecture & Keyless Free-Tier Integration

> **Status:** Implemented | **Date:** 2026-11-29
> **Scope:** `src/monika/infrastructure/providers/opencode/`, `LLMFactory`, `ProviderRegistry`, `pricing.py`, `provider_failover_classifier.py`, `ProfileApplicator`, `Doctor`, `CLI Auth`, `Orchestrator Shutdown`.

---

## 1. Problem Statement & Official OpenCode v2 Protocol Constraints

OpenCode v2 (`@opencode/cli >= 2.0`) enforces a strict boundary between **Free Tier chat models** and **Cloud HTTP inference**:

1. **Free Tier chat models (`opencode/*` free models) require running inside official OpenCode (`opencode acp`)** — direct HTTP calls to `https://opencode.ai/inference/openai/v1/chat/completions` fail with `HTTP 429 FreeUsageLimitError` / `403` even with an API key.
2. **System One decision free model (`jev-1.13-free`)** is served directly via keyless HTTP `POST https://opencode.ai/inference/systemone/v1/systemone` (`cost: 0`, `usage.opencode.billing_source: "free"`).
3. **Cloud HTTP Console/Zen root** moved to `https://opencode.ai/inference` (the legacy `/inference/zen` path returns `HTTP 404`); Go subscription remains at `https://opencode.ai/inference/go`.
4. **Usage & Billing Telemetry** uses nested `usage.opencode.{billing_source, list_cost, allowance, tokens}` across OpenAI, Anthropic, Gemini, and System One dialects.

## 2. Dual-Transport Architecture

`OpenCodeProvider` automatically routes requests across three transports (`transport: auto | acp | http`):

- **Local ACP Transport (`acp_worker.py`, `acp_transport.py`, `acp_sandbox.py`, `acp_mcp_bridge.py`):**
  - Selected automatically when `transport="acp"`, or in `transport="auto"` for official `opencode.ai` free-tier chat models or when `OPENCODE_API_KEY` is absent.
  - Maintains a persistent multiplexed `opencode acp` worker (`N=4` concurrent sessions, `max_requests=250` recycle, `OPENCODE_DB=":memory:"`, minimal OS env allowlist stripped of all Monika secrets).
  - Resolves Windows npm shims (`opencode.cmd` / `opencode.ps1`) directly to the native `@opencode/cli/bin/opencode.exe` binary.
- **Direct System One Transport (`dispatch_systemone`):**
  - Handles `jev-1.13-free` (keyless), `jev-1.14`, `gemini-decision-1`, and `gpt-6-luna-decision` inside `classify_json()` using `monika.core.primitives.decision_primitives`.
- **Cloud HTTP 4-Dialect Transport (`chat-completions`, `responses`, `messages`, `generate-content`):**
  - Used for authenticated Go/Console models, custom proxies, or `transport="http"`.
  - Preserves Gemini `thinking_text`, `thoughtsTokenCount`, `thoughtSignature`, Anthropic `cache_creation_input_tokens`, and nested `usage.opencode` telemetry.

## 3. 3-Rule ACP Security Sandbox (Fail-Closed Against Prompt Injection)

Every ACP session runs inside an isolated temp directory containing project-precedence `.opencode/opencode.jsonc`:

```json
{
  "permissions": [
    { "action": "*", "resource": "*", "effect": "ask" },
    { "action": "execute", "resource": "*", "effect": "deny" },
    { "action": "monika_*", "resource": "*", "effect": "allow" }
  ]
}
```

- Rule 1 (`* -> ask`) preserves OpenCode Free Tier eligibility while routing every built-in tool call (`bash`, `read`, `edit`, `webfetch`) to the ACP client permission callback.
- Rule 2 (`execute -> deny`) disables Code Mode JS wrapping so Monika's MCP tools surface directly as first-class JSON tool schemas.
- Rule 3 (`monika_* -> allow`, present only on tool-calling turns) permits calling Monika's authenticated per-turn loopback HTTP MCP bridge (`127.0.0.1:0/mcp/<turn_id>` with `Authorization: Bearer <nonce>` validated via `hmac.compare_digest`).
- **Unconditional Reject Invariant:** `OpenCodeACPWorker._handle_server_request` unconditionally replies `optionId: "reject"` to 100% of `session/request_permission` requests (zero allow-listing on tool text).

## 4. Privacy & Budget Governance

- **Zero Data Retention (`zdr_only`):** Default `zdr_only: false` allows all 11 live free models while prioritizing ZDR models (`opencode/deepseek-v4.1-flash-free`, `opencode/hy4-flash-free`) in catalogs and docs. Enabling `zdr_only: true` fails closed (`HTTP 403`) on non-ZDR models.
- **Budget Pause Compatibility:** `pricing.is_paid_model()` and `provider_resolver.is_model_paid()` classify all OpenCode free models and Go subscription calls as `is_paid=False`, ensuring zero false blocks during Budget Pause.
- **Failover Precision:** `provider_failover_classifier.py` classifies `FreeUsageLimitError` / `provider.free-limit` / `EntitlementError` / `blocked by zdr_only` as `FailoverReason.MODEL_ENTITLEMENT`, `provider.invalid-request ... Model is unavailable` as `MODEL_NOT_FOUND`, and `MissingSessionID` as `INVALID_REQUEST`.
