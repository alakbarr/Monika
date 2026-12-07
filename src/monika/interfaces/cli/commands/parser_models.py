# ==============================================================================
# File: interfaces/cli/commands/parser_models.py
# ==============================================================================

"""CLI Subparser Registrations for `monika models` and `monika providers`."""

from __future__ import annotations

from typing import Any


def register_models_subparsers(subparsers: Any, default_api_url: str) -> None:
    """Register `models` and `providers` subcommands on the root parser."""
    models_parser = subparsers.add_parser(
        "models",
        help="Manage unified AI model catalog (list, show, add, edit, remove, sync, test, assign)",
    )
    models_sub = models_parser.add_subparsers(dest="models_action", help="Model catalog actions")

    p_list = models_sub.add_parser("list", help="List configured AI models")
    p_list.add_argument("--provider", type=str, default=None, help="Filter by provider ID")
    p_list.add_argument("--tag", type=str, default=None, help="Filter by tag")
    p_list.add_argument("--status", type=str, choices=["active", "deprecated", "unavailable_upstream"], default=None)
    p_list.add_argument("-q", "--query", dest="models_query", type=str, default=None, help="Search query")

    p_show = models_sub.add_parser("show", help="Show detailed specification for a model")
    p_show.add_argument("model_id", type=str, help="Canonical model ID")

    p_add = models_sub.add_parser("add", help="Register a new AI model into models.yaml")
    p_add.add_argument("model_id", type=str, help="Canonical model ID")
    p_add.add_argument("--provider", required=True, type=str, help="Target provider/router/harness ID")
    p_add.add_argument("--wire-model", type=str, default=None, help="Upstream wire model identifier")
    p_add.add_argument("--name", "--display-name", dest="display_name", type=str, default=None)
    p_add.add_argument("--ctx", "--context-window", dest="context_window", type=int, default=128000)
    p_add.add_argument("--max-out", "--max-output-tokens", dest="max_output_tokens", type=int, default=8192)
    p_add.add_argument("--input-cost", dest="input_per_1m", type=float, default=0.0)
    p_add.add_argument("--output-cost", dest="output_per_1m", type=float, default=0.0)
    p_add.add_argument("--free", action="store_true", default=False)
    p_add.add_argument("--thinking", dest="default_thinking", type=str, default=None)
    p_add.add_argument("--tags", type=str, default=None, help="Comma-separated tags")
    p_add.add_argument("--aliases", type=str, default=None, help="Comma-separated aliases")
    p_add.add_argument("--base-url", type=str, default=None)
    p_add.add_argument("--api-key-env", type=str, default=None)
    p_add.add_argument("--cost-tier", type=str, default="balanced")

    p_edit = models_sub.add_parser("edit", help="Edit fields of an existing catalog model")
    p_edit.add_argument("model_id", type=str, help="Existing model ID")
    p_edit.add_argument("--provider", type=str, default=None)
    p_edit.add_argument("--wire-model", type=str, default=None)
    p_edit.add_argument("--name", "--display-name", dest="display_name", type=str, default=None)
    p_edit.add_argument("--ctx", "--context-window", dest="context_window", type=int, default=None)
    p_edit.add_argument("--max-out", "--max-output-tokens", dest="max_output_tokens", type=int, default=None)
    p_edit.add_argument("--input-cost", dest="input_per_1m", type=float, default=None)
    p_edit.add_argument("--output-cost", dest="output_per_1m", type=float, default=None)
    p_edit.add_argument("--free", action="store_true", default=None)
    p_edit.add_argument("--paid", action="store_true", default=False)
    p_edit.add_argument("--deprecated", action="store_true", default=False)
    p_edit.add_argument("--active", action="store_true", default=False)
    p_edit.add_argument("--thinking", dest="default_thinking", type=str, default=None)
    p_edit.add_argument("--tags", type=str, default=None)
    p_edit.add_argument("--aliases", type=str, default=None)
    p_edit.add_argument("--base-url", type=str, default=None)
    p_edit.add_argument("--api-key-env", type=str, default=None)
    p_edit.add_argument("--cost-tier", type=str, default=None)

    p_rm = models_sub.add_parser("remove", help="Remove a model from catalog (atomic replace supported)")
    p_rm.add_argument("model_id", type=str, help="Model ID to remove")
    p_rm.add_argument("--replace-with", type=str, default=None, help="Replacement model ID for active roles")

    p_sync = models_sub.add_parser("sync", help="Trigger live upstream model discovery across providers")
    p_sync.add_argument("--provider", action="append", dest="providers", default=None, help="Provider ID (repeatable)")
    p_sync.add_argument("--timeout", type=float, default=20.0)

    p_test = models_sub.add_parser("test", help="Probe live connectivity and inference for a model")
    p_test.add_argument("model_id", type=str, help="Target model ID")
    p_test.add_argument("--timeout", type=float, default=15.0)

    p_assign = models_sub.add_parser("assign", help="Assign a model to a task role slot and hot-reload")
    p_assign.add_argument("role", type=str, help="Target task role (e.g. chat_fast)")
    p_assign.add_argument("model_id", type=str, help="Catalog model ID")
    p_assign.add_argument(
        "--slot", type=str, default="primary", choices=["primary", "fallback_1", "fallback_2", "fallback_3"]
    )

    for subp in (p_list, p_show, p_add, p_edit, p_rm, p_sync, p_test, p_assign):
        subp.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
        subp.add_argument("--token", type=str, default=None, help="Dashboard API key")
        subp.add_argument("--config", type=str, default=None, help="Optional custom path to settings.yaml")
        subp.add_argument("--json", action="store_true", default=False, help="Output machine-readable JSON")

    models_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    models_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    models_parser.add_argument("--config", type=str, default=None, help="Optional custom path to settings.yaml")

    providers_parser = subparsers.add_parser(
        "providers",
        help="Manage dynamic AI providers, routers, and harnesses (list, add, edit, remove, test)",
    )
    prov_sub = providers_parser.add_subparsers(dest="providers_action", help="Provider actions")

    pr_list = prov_sub.add_parser("list", help="List configured providers, routers, and harnesses")
    pr_list.add_argument("--include-disabled", action="store_true", default=True)

    pr_add = prov_sub.add_parser("add", help="Add or upsert a provider, router, or harness")
    pr_add.add_argument("provider_id", type=str, help="Provider identifier (e.g. vllm_lan)")
    pr_add.add_argument("--name", dest="display_name", type=str, default=None)
    pr_add.add_argument("--kind", type=str, default="direct", choices=["direct", "router", "harness", "local"])
    pr_add.add_argument("--protocol", type=str, default="openai_chat")
    pr_add.add_argument("--auth-mode", type=str, default="api_key")
    pr_add.add_argument("--base-url", type=str, default=None)
    pr_add.add_argument("--api-key-env", type=str, default=None)
    pr_add.add_argument("--discovery-url", type=str, default=None)
    pr_add.add_argument("--allow-local", action="store_true", default=False)
    pr_add.add_argument("--disabled", action="store_true", default=False)

    pr_edit = prov_sub.add_parser("edit", help="Edit an existing provider/router/harness")
    pr_edit.add_argument("provider_id", type=str, help="Provider ID to update")
    pr_edit.add_argument("--name", dest="display_name", type=str, default=None)
    pr_edit.add_argument("--kind", type=str, default=None, choices=["direct", "router", "harness", "local"])
    pr_edit.add_argument("--protocol", type=str, default=None)
    pr_edit.add_argument("--auth-mode", type=str, default=None)
    pr_edit.add_argument("--base-url", type=str, default=None)
    pr_edit.add_argument("--api-key-env", type=str, default=None)
    pr_edit.add_argument("--discovery-url", type=str, default=None)
    pr_edit.add_argument("--allow-local", action="store_true", default=None)
    pr_edit.add_argument("--enabled", action="store_true", default=False)
    pr_edit.add_argument("--disabled", action="store_true", default=False)

    pr_rm = prov_sub.add_parser("remove", help="Remove a provider from models.yaml")
    pr_rm.add_argument("provider_id", type=str, help="Provider ID to remove")
    pr_rm.add_argument("--force-cascade", action="store_true", default=False)

    pr_test = prov_sub.add_parser("test", help="Probe provider discovery endpoint / CLI harness")
    pr_test.add_argument("provider_id", type=str, help="Provider ID to probe")
    pr_test.add_argument("--timeout", type=float, default=15.0)

    for subp in (pr_list, pr_add, pr_edit, pr_rm, pr_test):
        subp.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
        subp.add_argument("--token", type=str, default=None, help="Dashboard API key")
        subp.add_argument("--config", type=str, default=None, help="Optional custom path to settings.yaml")
        subp.add_argument("--json", action="store_true", default=False, help="Output machine-readable JSON")

    providers_parser.add_argument("--url", type=str, default=default_api_url, help="Dashboard API base URL")
    providers_parser.add_argument("--token", type=str, default=None, help="Dashboard API key")
    providers_parser.add_argument("--config", type=str, default=None, help="Optional custom path to settings.yaml")
