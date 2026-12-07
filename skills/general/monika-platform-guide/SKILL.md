---
name: monika-platform-guide
description: Authoritative index and self-diagnosis router for Monika's live runtime config, Clean Architecture, operator surfaces (Telegram, CLI, Web Dashboard, FastAPI), and Mechanical Fortress governance.
---

# Monika Platform Guide (Modular Self-Awareness Router)

**Never guess** live settings, endpoints, UI tabs, CLI commands, or risk values from memory. Use Monika's live introspection primitives first:

1. **Live Config, Strategy Profiles & Runtime Health**:
   - Call `inspect_monika_runtime` (`section="all" | "config" | "strategy_profiles" | "providers" | "risk" | "mt5"`) to inspect active effective values, allowed config keys (`validate_config_key`), and provider failover status.
   - Call `inspect_ai_catalog`, `ground_ai_model`, `sync_provider_models` (plus `web_search` / `read_url` for official provider docs) before proposing HITL-gated catalog updates (`register_ai_model`, `remove_ai_model`, `manage_ai_provider`, `switch_agent_model`). Free billing (`cost_tier='free'`) is strictly server-verified against Tier-1 discovery records and local/private endpoints are SSRF-blocked.
2. **Operator Surfaces (Telegram, CLI, Web Dashboard & REST API)**:
   - Call `list_operator_commands(surface="all" | "telegram" | "cli" | "dashboard" | "api", query=...)` to inspect verified commands (e.g. `/macro_weekly`, `/calendar`, `monika doctor`), the 30 Web Dashboard tabs across Workspaces I-VII, and `/api/v1/*` resource surfaces filtered by RBAC.
   - Call `monika_api(action="discover", search=...)` to query exact live OpenAPI GET/POST endpoints before invoking or recommending REST calls.
   - Call `search_tools` / `describe_tool` to locate deferred domain tools dynamically instead of guessing unmounted tool names.
3. **Architecture & Docs Lookup**:
   - Call `search_system_docs` across `PRD.md`, `AGENTS.md`, `INDEX.md`, `STRUCTURE.md`, and `docs/designs/` before answering deep codebase structure questions.
4. **Proactive Condition & Event Rules**:
   - Use `create_price_alert` for price levels, `create_indicator_alert` for built-in or `custom:<slug>` sandboxed indicators (`above`, `below`, `cross_above`, `cross_below`), and `schedule_event_rule` for pre/post-event protections (`block_new_entries`, `tighten_sl_to_be`, `close_exposed`, `propose_reanalysis`).

## Modular Reference Modules

Load only the specific reference document under `skills/general/monika-platform-guide/references/` needed for the question:

- **`references/architecture-map.md`**: Clean Architecture layer boundaries (`core -> domain -> application -> infrastructure -> interfaces`), Two-Stage Decision Router & `CapabilityPackRegistry`, `TriggerChecker`, Custom Indicator Fortress, and `LlmMissionWaveExecutor`.
- **`references/surfaces-and-capabilities.md`**: Web Dashboard Workspaces I-VII (all 30 tabs), FastAPI REST `/api/v1/*` & `/ws/*` groups, Telegram `/` & CLI `monika` command entrypoints, and `monika_api` gateway rules.
- **`references/troubleshooting-playbooks.md`**: Closed-loop 10-class tool self-diagnosis & remediation matrix, MT5 `10030` fill-mode probing, snapshot-diff order reconciliation, and EA heartbeat checks.
- **`references/safety-and-governance.md`**: Mechanical Fortress limits (`1.50:1` R:R baseline + calibrated EV exception, `4.0%` daily drawdown pause, `15.0%` max account drawdown kill switch), fail-closed rounding/validation, HITL gates, and OS/AST sandboxes.
