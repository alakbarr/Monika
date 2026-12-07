# Settings UI & UX Studio Overhaul (v2 — Security-Hardened)

> **Status**: Implemented | **Date**: 2026-12-07 | **Author**: Antigravity Core
> **Primary Subsystems**: `core/config`, `application/services`, `interfaces/dashboard`, `frontend`

## 1. Objective & Design Principles

Transform Monika's Settings workspace (`VI. Settings`) into a clean, minimalist, searchable, Swiss Editorial configuration studio covering **100% of user-configurable `settings.yaml`** and **all safe operational `.env` credentials** directly in the Web UI, while removing developer clutter (**Raw YAML Viewer** and **LLM Task Roles Snapshot** in Trade & Risk) and preserving all `AGENTS.md §1` Mechanical Fortress and fail-closed safety invariants.

## 2. Architecture & Security Invariants

1. **7-Tab Settings Studio**:
   - `Trade & Risk` (`settings_trade_risk`): 8 left-rail structured sections (`Strategy & Profiles`, `Risk Management`, `Asset Universe & Spreads`, `Auto-Execute & Protection`, `Broker & Execution`, `Paper Trading`, `Schedule & Cadence`, `Indicators & Backtest`).
   - `Engine & Data` (`settings_engine_data`, NEW): 6 left-rail structured sections (`AI Pipeline & Quality`, `Evolution & Benchmark`, `Data Quality & Scrapers`, `TimesFM Forecasting`, `Notifications & Workspace`, `Security, Harness & System`).
   - `LLM` (`settings_llm`): 5-view segmented switcher (`All Sections`, `Providers`, `Task Routing`, `Model Catalog`, `Runtime & Cache`), hydrated `fallback_1` from backend `AgentRoleMetaItem`, `Thinking` dropdown, batch `Apply N Role Change(s)`, clean Provider Editor Modal, and full-width untruncated Model Catalog Table.
   - `Budget` (`settings_budget`): 2-view toggle (`Controls & Rate Limiters` vs `Usage & Cost Ledger`), Trading/General cost buckets, Per-Cycle budget, 7-field Provider Rate Limiters, and visual Quota Pool progress bars.
   - `Plugins & MCP` (`settings_plugins_mcp`): Global MCP settings (`mcp.enabled`, `mcp.client.timeout_seconds`), Add/Edit MCP Server Modal, 2-step delete confirmation, and Plugin Config Drawer wired to `GET /api/v1/config/plugins/{plugin_id}/schema`.
   - `Credential` (`settings_credential`): Categorized `.env` Credential Vault (`credential_catalog.py`) with browser-autofill hardening (`autoComplete="new-password"`, `data-lpignore="true"`), local draft eye toggle, multi-key pool textarea (`*_API_KEYS`), sticky Save bar, 2-step delete confirmation, `.json` cookie file loader, and transparent **Host-Protected (Read-Only Status)** view.
   - `App` (`settings_app`): Visual Alabaster Light / Graphite Dark theme preview cards, Clock, Tactile Audio, Workspace Identity & CLI Theme, and plain-language Session Access & Safe Mode (Emergency Halt permanently enabled).
2. **Declarative Typed Settings Engine + Automated Schema Parity Contract**:
   - `SettingsConfigContext` loads `settings.yaml` once, tracks cross-tab dirty state, maps HTTP 422 redacted `validation_errors` directly to field cards, powers `GlobalSettingsSearch` (`/`), and surfaces an elevated `StickySaveBar` above the bottom dock.
   - `tests/unit/interfaces/dashboard/test_settings_ux_overhaul.py::test_frontend_settings_catalog_covers_all_trading_agent_config_leaves` programmatically verifies 100% parity against `TradingAgentConfig.model_json_schema()`.
3. **Defense-in-Depth Security Boundaries (Goldfish `egm-design` Audited)**:
   - **SSRF & Secret Exfiltration**: `*_BASE_URL`, `*_PROXY_URL`, `*_PROXY`, `EXECUTION_SERVICE_URL`, `MT5_GATEWAY_URL`, `trading.timesfm.sidecar_url`, and `execution.remote_gateway_url` are host-locked; `DISCORD_WEBHOOK_URL` and `SLACK_WEBHOOK_URL` enforce strict HTTPS domain allowlists in `validate_credential_value()`.
   - **Trust Anchors & Filesystem Paths**: `MONIKA_ORDER_SIGNING_SECRET`, `MONIKA_MANDATE_*`, `MONIKA_AUDIT_SECRET`, `ACP_AUTH_TOKEN`, `POSTGRES_*`, `OBSIDIAN_VAULT_PATH`, `EXCEL_JOURNAL_PATH`, `MT5_PATH`, `GOOGLE_APPLICATION_CREDENTIALS`, and `security.owner_principal_id` remain host-protected read-only (`********`, zero last-4 suffix leak).
   - **FR-5.3 Paper Graduation Gate**: `force_live_override`, `min_trades_for_live`, `min_win_rate_for_live`, `min_paper_trades_before_live`, `min_paper_win_rate_pct`, and `MT5_EXPECTED_TRADE_MODE` are non-mutable from Web UI (displayed read-only in Paper Trading).
   - **Map-Deletion Persistence Fix**: `ConfigManagementService._apply_replace_map_paths()` replaces configured leaf map paths atomically (and prunes legacy top-level `risk` keys) so deleting a per-symbol spread/limit rule persists across reload.
