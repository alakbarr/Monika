# ==============================================================================
# File: application/analysis/tools/definitions/_model_catalog.py
# ==============================================================================

"""Tool schema definitions for Unified Dynamic Model & Provider Catalog (UDMC) operations."""

from __future__ import annotations

from monika.application.analysis.tools.definitions.base import _tool

INSPECT_AI_CATALOG_TOOL = _tool(
    name="inspect_ai_catalog",
    description=(
        "Inspect Monika's live Unified Dynamic Model & Provider Catalog (UDMC): configured Direct Providers, "
        "Routers (e.g. OpenRouter, 9Router), and Harnesses (OpenCode, Antigravity, Codex, Claude Agent), "
        "active models, role assignments, router matrices, and live discovery snapshots."
    ),
    properties={
        "section": {
            "type": "string",
            "enum": ["all", "providers", "models", "discovery", "role_matrix"],
            "description": "Catalog section to inspect (defaults to 'all').",
        },
        "provider": {
            "type": "string",
            "description": "Optional provider ID filter (e.g. 'openrouter', 'opencode', 'antigravity', 'gemini').",
        },
        "query": {
            "type": "string",
            "description": "Optional substring filter matching model ID, wire_model, display_name, or alias.",
        },
        "status": {
            "type": "string",
            "enum": ["all", "active", "deprecated", "unavailable_upstream"],
            "description": "Optional model status filter (defaults to 'all').",
        },
        "only_enabled": {
            "type": "boolean",
            "description": "When True, return only active models belonging to enabled providers.",
        },
        "limit": {
            "type": "integer",
            "description": "Maximum number of model entries returned (1-200, default 50).",
        },
    },
    required=[],
)


GROUND_AI_MODEL_TOOL = _tool(
    name="ground_ai_model",
    description=(
        "Ground an AI model candidate before registration using Monika's live catalog, official provider "
        "discovery endpoints, and optional verified documentation URLs. Computes server-side Tier-1 free-tier "
        "corroboration and reports missing specifications so you can run web_search/read_url if needed."
    ),
    properties={
        "model_id": {
            "type": "string",
            "description": "Model ID, alias, or wire model identifier (e.g. 'deepseek/deepseek-r1:free').",
        },
        "provider": {
            "type": "string",
            "description": "Optional provider/router/harness hint (e.g. 'openrouter', 'opencode', 'antigravity').",
        },
        "live_probe": {
            "type": "boolean",
            "description": "Whether to trigger official provider discovery sync if not yet cached locally (default True).",
        },
        "grounding_urls": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional public HTTPS documentation URLs consulted via web_search/read_url.",
        },
    },
    required=["model_id"],
)


SYNC_PROVIDER_MODELS_TOOL = _tool(
    name="sync_provider_models",
    description=(
        "Synchronize discovered model lists from configured providers, routers (OpenRouter/9Router), "
        "and CLI harnesses (OpenCode/Antigravity) into models.discovered.yaml and return added/removed diffs."
    ),
    properties={
        "providers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional list of provider IDs to sync (syncs all discovery-enabled providers if omitted).",
        },
        "include_cli": {
            "type": "boolean",
            "description": "Include CLI harnesses such as opencode/antigravity when enabled (default True).",
        },
        "timeout_seconds": {
            "type": "number",
            "description": "Per-provider discovery timeout in seconds (1.0-30.0, default 15.0).",
        },
    },
    required=[],
)


REGISTER_AI_MODEL_TOOL = _tool(
    name="register_ai_model",
    description=(
        "HITL-gated Admin operation to register or update an AI model in config/models.yaml with hot-reload "
        "and optional immediate role assignment. Free-tier status is strictly server-verified against official "
        "provider discovery data; always ground specifications via ground_ai_model / web_search first."
    ),
    properties={
        "model_id": {"type": "string", "description": "Canonical model identifier in Monika's catalog."},
        "provider": {"type": "string", "description": "Provider/router/harness ID (must exist in catalog)."},
        "wire_model": {
            "type": "string",
            "description": "Exact upstream model ID expected by the provider/router/harness API.",
        },
        "display_name": {"type": "string", "description": "Human-friendly label for UI/Telegram/CLI."},
        "aliases": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional shorthand aliases for switching or routing.",
        },
        "cost_tier": {
            "type": "string",
            "enum": ["free", "cheap", "balanced", "premium", "subscription"],
            "description": "Economics tier ('free' requires server-verified Tier-1 discovery corroboration).",
        },
        "status": {
            "type": "string",
            "enum": ["active", "deprecated", "unavailable_upstream"],
            "description": "Lifecycle status (defaults to 'active').",
        },
        "tags": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional classification tags (e.g. ['coding', 'fast', 'reasoning']).",
        },
        "grounding_urls": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Public HTTPS reference URLs documenting model specs/pricing.",
        },
        "capabilities": {
            "type": "object",
            "description": (
                "Technical capability map: model_class ('decision'|'generation'|'transcription'), context_window, "
                "max_output_tokens, supports_tool_calling, supports_structured_output, supports_json_mode, "
                "supports_streaming, supports_vision, supports_audio, supports_caching, prompt_tier, "
                "effort_suffix_mode, wire_dialect."
            ),
        },
        "reasoning": {
            "type": "object",
            "description": "Reasoning spec map: supported (bool), style ('none'|'effort'|'budget'|'toggle'), supported_efforts, default_effort.",
        },
        "pricing": {
            "type": "object",
            "description": "Pricing spec map: is_free, billing_mode, input_per_1m, output_per_1m, cached_read_per_1m, note.",
        },
        "rate_limits": {
            "type": "object",
            "description": "Optional rate limit overrides: rpm, tpm, rpd, min_delay_seconds.",
        },
        "base_url": {
            "type": "string",
            "description": "Optional public HTTPS endpoint override for this specific model.",
        },
        "protocol": {
            "type": "string",
            "enum": [
                "openai_chat",
                "openai_responses",
                "anthropic_messages",
                "google_gemini",
                "opencode_harness",
                "antigravity_acp",
                "claude_agent_cli",
                "typesafe_decisions",
            ],
            "description": "Optional protocol driver override.",
        },
        "assign_roles": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional task role(s) or semantic aliases (e.g. ['chat_medium', 'chat_deep']) to assign immediately.",
        },
        "slot": {
            "type": "string",
            "enum": ["primary", "fallback", "fallback_1", "fallback_2", "fallback_3", "fallback_4"],
            "description": "Role slot when assign_roles is provided (defaults to 'primary').",
        },
        "thinking": {
            "type": "string",
            "enum": ["none", "minimal", "low", "medium", "high", "max"],
            "description": "Optional thinking level when assigning roles.",
        },
        "reason": {"type": "string", "description": "Operator audit rationale for this model change."},
    },
    required=["model_id", "provider", "reason"],
)


REMOVE_AI_MODEL_TOOL = _tool(
    name="remove_ai_model",
    description=(
        "HITL-gated Admin operation to safely delete an obsolete AI model from config/models.yaml. "
        "Fails closed if active task_roles still reference the model unless 'replace_with' is provided "
        "to atomically migrate all references and hot-reload the runtime."
    ),
    properties={
        "model_id": {"type": "string", "description": "Model identifier to remove."},
        "replace_with": {
            "type": "string",
            "description": "Cataloged active replacement model ID if task_roles currently reference model_id.",
        },
        "reason": {"type": "string", "description": "Operator audit rationale for removing the model."},
    },
    required=["model_id", "reason"],
)


MANAGE_AI_PROVIDER_TOOL = _tool(
    name="manage_ai_provider",
    description=(
        "HITL-gated Admin operation to upsert, enable, disable, or delete an AI provider, router, or harness "
        "in config/models.yaml. Public HTTPS endpoints are SSRF-validated (private/loopback endpoints are rejected)."
    ),
    properties={
        "action": {
            "type": "string",
            "enum": ["upsert", "enable", "disable", "delete"],
            "description": "Provider lifecycle action.",
        },
        "provider_id": {"type": "string", "description": "Lowercase provider/router/harness identifier."},
        "display_name": {"type": "string", "description": "Display name for UI/CLI/Telegram."},
        "kind": {
            "type": "string",
            "enum": ["direct", "router", "harness", "local"],
            "description": "Provider architecture category.",
        },
        "protocol": {
            "type": "string",
            "enum": [
                "openai_chat",
                "openai_responses",
                "anthropic_messages",
                "google_gemini",
                "opencode_harness",
                "antigravity_acp",
                "claude_agent_cli",
                "typesafe_decisions",
            ],
            "description": "Transport protocol driver.",
        },
        "api_style": {"type": "string", "description": "API wire style label (e.g. 'openai_compatible')."},
        "base_url": {"type": "string", "description": "Public HTTPS base URL (optional for harness protocols)."},
        "auth_mode": {
            "type": "string",
            "enum": ["api_key", "oauth_bridge", "oauth", "cli_subscription", "cli_harness", "none"],
            "description": "Authentication strategy.",
        },
        "api_key_env": {"type": "string", "description": "Primary environment variable holding API key."},
        "fallback_api_key_envs": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Fallback API key environment variable names.",
        },
        "probe_model": {"type": "string", "description": "Lightweight model ID used for health/connectivity checks."},
        "discovery": {
            "type": "object",
            "description": "Discovery settings map (mode, models_endpoint, auto_sync_ttl_seconds).",
        },
        "rate_limits": {
            "type": "object",
            "description": "Default provider transport rate limits (rpm, tpm, rpd, min_delay_seconds).",
        },
        "prefixes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Routing prefixes handled by this provider.",
        },
        "force_cascade": {
            "type": "boolean",
            "description": "When action='delete', cascade delete unbound models belonging to this provider (still fails closed if bound in task_roles).",
        },
        "reason": {"type": "string", "description": "Operator audit rationale."},
    },
    required=["action", "provider_id", "reason"],
)


__all__ = [
    "GROUND_AI_MODEL_TOOL",
    "INSPECT_AI_CATALOG_TOOL",
    "MANAGE_AI_PROVIDER_TOOL",
    "REGISTER_AI_MODEL_TOOL",
    "REMOVE_AI_MODEL_TOOL",
    "SYNC_PROVIDER_MODELS_TOOL",
]
