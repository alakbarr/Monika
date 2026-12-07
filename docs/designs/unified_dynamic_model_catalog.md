# Unified Dynamic Model & Provider Catalog (UDMC) Architecture

> **Status:** `Implemented` | **Primary Authoritative Subsystems:** `core/models`, `application/services`, `infrastructure/providers`, `interfaces/{dashboard,cli,telegram,gateway}`, `frontend/src/components/panels/settings/llm`

---

## 1. Purpose & Problem Statement

AI providers, routers (`OpenRouter`, `9Router`), and agent harnesses (`OpenCode`, `Antigravity`, `Codex`, `Claude Agent`) release, deprecate, rename, and re-price models weekly. Previously, static provider/model tables scattered across config files, frontend dropdowns, CLI helpers, and Telegram handlers required code edits for routine model churn.

The **Unified Dynamic Model & Provider Catalog (UDMC)** replaces all hardcoded model/provider tables with a single hot-reloadable configuration and discovery system enabling **24/7 zero-downtime** additions, updates, live probing, discovery synchronization, and atomic safe deletions across **Web Dashboard Studio**, **CLI**, **Telegram**, **Gateway**, and **HITL-gated AI Chat Tools**.

---

## 2. Canonical Storage & Thread-Safe Hot-Reload

- **`config/models.yaml`** (seeded from `config/models.seed.yaml`): Authoritative catalog of `ProviderSpec` (`direct`, `router`, `harness`) and `ModelSpec` entries (protocol driver, wire model ID, aliases, technical `capabilities`, `reasoning` effort/budget metadata, `pricing` economics, `rate_limits`, `status`, `source`, `grounding_urls`, and `tier1_corroborated`).
- **`config/models.discovered.yaml`**: Persisted discovery snapshot synchronized from live provider `/models` endpoints and CLI harness queries (`opencode models --verbose`, `agy` profile bridges) without altering active routing until explicitly imported or promoted.
- **`ModelCatalogStore` (`src/monika/core/models/store.py`)**: Thread-safe, `mtime`/digest-checked atomic snapshot store protected by `config_file_lock` (`AtomicConfigWriter`), supporting pub/sub topic invalidation (`"active"`, `"discovery"`, `"settings"`) so `LLMFactory`, `ChatAgent` tier clients, rate-limiter registries, Gateway `/v1/models`, CLI chat aliases, and Telegram bots hot-reload live without process restarts.

---

## 3. Non-Negotiable Security & Economics Invariants

1. **SSRF Fortress (`allow_local_endpoint`)**: External/AI-submitted URLs and runtime updates strictly enforce `validate_provider_url_syntax(..., allow_local_endpoint=False)`, blocking loopback, link-local metadata (`169.254.169.254`), RFC1918 private subnets, non-HTTP(S) schemes, and embedded credentials. Tool schemas exposed to LLMs (`register_ai_model`, `manage_ai_provider`) never expose `allow_local_endpoint`.
2. **Tier-1 Free-Tier Anti-Spoofing (`tier1_corroborated`)**: AI callers (`caller_is_llm=True`) cannot self-declare `free` billing or `tier1_corroborated=True`; `ModelCatalogService` computes `tier1_corroborated` strictly from persisted official `discovered` records, failing closed on spoof attempts.
3. **Fail-Closed Referential Integrity**: Deleting a model referenced anywhere inside `settings.yaml` `llm.task_roles` (`primary` or `fallback*`) fails closed (`409 Conflict` / `CatalogConflictError`) unless an active compatible `replace_with` target is supplied for atomic migration. Deleting a provider fails closed if it still owns models unless `force_cascade=True` removes unbound models cleanly.
4. **Role Compatibility & Headroom Guard**: Assigning a model to any role runs `validate_model_role_compatibility` (decision vs. generation vs. transcription class, tool-calling requirements, reasoning thinking levels, and `validate_role_token_headroom`).
5. **HITL Approval & Read-Only Subagent Isolation**: Mutating AI chat tools (`register_ai_model`, `remove_ai_model`, `manage_ai_provider`, `switch_agent_model`) are admin-only, classified in `HITL_TOOL_EXECUTION_ALLOWLIST`, excluded from read-only deep-research subagents and autonomous cron runs, verified post-turn via `StopGateContext`, and rendered with bounded Security & Economics diff previews (`format_model_catalog_hitl_description`).

---

## 4. Multi-Surface Architecture & Wiring

| Surface | Entry Points & Capabilities |
| :--- | :--- |
| **Web Dashboard & REST/WS** | `GET/POST/DELETE /api/v1/config/models*`, `/api/v1/config/providers*`, `PATCH /api/v1/config/llm/task-roles` (`config_models.py`, `_config_models_ops.py`); React Model & Provider Studio (`SettingsLlmPanel`, `ModelsTable`, `ProvidersModal`, `DiscoveryDrawer`, `ReplaceDeleteModal`, `TestResultsDrawer`) broadcasting `model_catalog_updated`, `model_discovery_synced`, `config_updated` |
| **CLI** | `monika models {list,show,add,edit,remove,sync,test,assign}` & `monika providers {list,add,edit,remove,test}` (`parser_models.py`, `models_ctrl.py`) online-first via FastAPI Gateway with offline `ModelCatalogService` fallback, plus dynamic chat REPL aliases (`chat/commands.py`), onboarding probes (`wizard/probes.py`), and profile catalog portability (`profile_manager.py`) |
| **Telegram** | `/model [list\|show\|add\|edit\|remove\|sync\|test\|set\|reset]` & `/provider [list\|add\|edit\|remove\|test]` (`admin_models.py`), `mdl:t:` tokenized >64B inline keyboard callbacks (`callback_plugins_models.py`), live hot-reload subscription in `TelegramBot` |
| **AI Chat Grounding & HITL** | `model_catalog_management` `CapabilityPack` + pre-truncation EN/ID entity anchors (`web_search`, `read_url`, `inspect_ai_catalog`, `ground_ai_model`, `sync_provider_models`, `register_ai_model`, `remove_ai_model`, `manage_ai_provider`, `switch_agent_model`) |
| **Gateway** | `GET /v1/models` live capability list synchronized with active UDMC snapshot |
