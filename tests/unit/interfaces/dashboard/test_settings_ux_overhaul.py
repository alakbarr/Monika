"""Tests for Monika Settings UI & UX overhaul backend APIs, security hardening, and schema parity."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

from monika.application.services.agent_room_service import _extract_role_model_meta
from monika.application.services.config_management_service import (
    ConfigManagementService,
    _apply_replace_map_paths,
    _get_nested_dict_at,
)
from monika.application.services.settings_vault_service import (
    SettingsVaultService,
    _categorize_env_key,
)
from monika.core.config.credential_catalog import (
    CREDENTIAL_ENV_SPECS,
    CREDENTIAL_SPEC_BY_KEY,
    PROTECTED_SPEC_BY_KEY,
    PROTECTED_SYSTEM_ENV_SPECS,
)
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.security import (
    BLOCKED_ENV_VARS,
    MUTABLE_CREDENTIAL_ENV_KEYS,
    validate_credential_value,
    validate_env_mutation,
)
from monika.interfaces.dashboard.ui_bridge_adapter import (
    VALID_DASHBOARD_TABS,
    _TAB_ALIASES,
)


def _extract_schema_leaves(schema: dict[str, Any]) -> set[str]:
    defs = schema.get("$defs", {})

    def _resolve(node: dict[str, Any]) -> dict[str, Any]:
        if "$ref" in node:
            return _resolve(defs[node["$ref"].split("/")[-1]])
        if "anyOf" in node:
            non_null = [n for n in node["anyOf"] if n.get("type") != "null"]
            if len(non_null) == 1:
                return _resolve(non_null[0])
        return node

    leaves: set[str] = set()

    def _walk(node: dict[str, Any], prefix: str) -> None:
        resolved = _resolve(node)
        props = resolved.get("properties")
        if props and isinstance(props, dict):
            for key, sub in props.items():
                path = f"{prefix}.{key}" if prefix else key
                _walk(sub, path)
        elif prefix:
            leaves.add(prefix)

    _walk(schema, "")
    return leaves


def test_credential_catalog_and_security_hardening() -> None:
    mutable_keys = {spec.key for spec in CREDENTIAL_ENV_SPECS}
    protected_keys = {spec.key for spec in PROTECTED_SYSTEM_ENV_SPECS}
    assert mutable_keys == set(MUTABLE_CREDENTIAL_ENV_KEYS)
    assert mutable_keys.isdisjoint(protected_keys)
    assert "MONIKA_ORDER_SIGNING_SECRET" in BLOCKED_ENV_VARS
    assert "OBSIDIAN_VAULT_PATH" in BLOCKED_ENV_VARS
    assert "MT5_EXPECTED_TRADE_MODE" in BLOCKED_ENV_VARS
    assert "MT5_PATH" in PROTECTED_SPEC_BY_KEY
    assert "GEMINI_API_KEY" in CREDENTIAL_SPEC_BY_KEY

    for blocked in (
        "OPENAI_BASE_URL",
        "CUSTOM_PROXY_URL",
        "TELEGRAM_PROXY",
        "OBSIDIAN_VAULT_PATH",
        "MONIKA_ORDER_SIGNING_SECRET",
    ):
        with pytest.raises(ValueError):
            validate_env_mutation(blocked)

    # Control characters rejected
    with pytest.raises(ValueError, match="control characters"):
        validate_credential_value("GEMINI_API_KEY", "abc\ndef")

    # Unknown custom key passes cleanly
    validate_credential_value("MY_CUSTOM_PROVIDER_KEY", "sk-custom-12345")

    # Webhook SSRF allowlist validation
    validate_credential_value("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/123/abc")
    validate_credential_value("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T00/B00/XXX")
    for bad_url in (
        "http://discord.com/api/webhooks/123/abc",
        "https://169.254.169.254/latest/meta-data",
        "https://user:pass@discord.com/api/webhooks/123/abc",
        "https://discord.com/",
        "https://discord.com",
    ):
        with pytest.raises(ValueError, match="valid https:// URL"):
            validate_credential_value("DISCORD_WEBHOOK_URL", bad_url)

    # IBKR integer bounds
    validate_credential_value("IBKR_PORT", "7497")
    with pytest.raises(ValueError, match="IBKR_PORT"):
        validate_credential_value("IBKR_PORT", "not-a-port")
    with pytest.raises(ValueError, match="IBKR_PORT"):
        validate_credential_value("IBKR_PORT", "0")
    with pytest.raises(ValueError, match="IBKR_PORT"):
        validate_credential_value("IBKR_PORT", "70000")

    validate_credential_value("IBKR_CLIENT_ID", "1")
    with pytest.raises(ValueError, match="IBKR_CLIENT_ID"):
        validate_credential_value("IBKR_CLIENT_ID", "bad")
    with pytest.raises(ValueError, match="IBKR_CLIENT_ID"):
        validate_credential_value("IBKR_CLIENT_ID", "-1")
    with pytest.raises(ValueError, match="IBKR_CLIENT_ID"):
        validate_credential_value("IBKR_CLIENT_ID", "1000000")


def test_env_file_manager_masking_and_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert EnvFileManager._mask_secret_preview("") == ""
    assert EnvFileManager._mask_secret_preview("   ") == ""

    # Missing .env file exercises non-existent env_path branch
    missing_env = tmp_path / "does_not_exist.env"
    monkeypatch.delenv("MT5_SERVER", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    res_missing = EnvFileManager.get_masked_key_statuses(
        ["MT5_SERVER", "DATABASE_URL"],
        env_path=str(missing_env),
        unmasked_keys=frozenset({"MT5_SERVER"}),
        full_mask_keys=frozenset({"DATABASE_URL"}),
    )
    assert res_missing["MT5_SERVER"]["is_set"] is False
    assert res_missing["DATABASE_URL"]["masked_preview"] == ""

    # Present .env file: unmasked non-sensitive key & full-masked protected key (zero suffix leak!)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "MT5_SERVER=MetaQuotes-Demo\nDATABASE_URL=postgresql+asyncpg://user:supersecret9999@localhost/db\n",
        encoding="utf-8",
    )
    res_present = EnvFileManager.get_masked_key_statuses(
        ["MT5_SERVER", "DATABASE_URL"],
        env_path=str(env_file),
        unmasked_keys=frozenset({"MT5_SERVER"}),
        full_mask_keys=frozenset({"DATABASE_URL"}),
    )
    assert res_present["MT5_SERVER"]["masked_preview"] == "MetaQuotes-Demo"
    assert res_present["DATABASE_URL"]["masked_preview"] == "********"
    assert "9999" not in res_present["DATABASE_URL"]["masked_preview"]


@pytest.mark.asyncio
async def test_settings_vault_service_catalog_protected_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _categorize_env_key("FRED_API_KEY") == "search_data"
    assert _categorize_env_key("UNKNOWN_CUSTOM_LLM_TOKEN") == "llm"

    missing_settings = tmp_path / "missing_settings.yaml"
    fallback_cfg = {
        "llm": {
            "model_catalog": {
                "custom_good": {"api_key_env": "MY_CUSTOM_AI_KEY"},
                "custom_protected": {"api_key_env": "MT5_PATH"},
                "custom_blocked_suffix": {"api_key_env": "EVIL_BASE_URL"},
            }
        }
    }
    env_file = tmp_path / ".env"
    env_file.write_text(
        "MT5_SERVER=ICMarkets-Demo\nMONIKA_ORDER_SIGNING_SECRET=0123456789abcdef9999\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("MONIKA_ORDER_SIGNING_SECRET", raising=False)
    monkeypatch.delenv("MT5_SERVER", raising=False)

    listed = await SettingsVaultService.list_env_credentials(
        settings_path=missing_settings,
        fallback_settings=fallback_cfg,
        env_path=str(env_file),
    )
    items_by_key = {item["key"]: item for item in listed["items"]}
    assert "MY_CUSTOM_AI_KEY" in items_by_key
    assert "MT5_PATH" not in items_by_key
    assert "EVIL_BASE_URL" not in items_by_key
    assert items_by_key["MT5_SERVER"]["masked_preview"] == "ICMarkets-Demo"
    assert items_by_key["MT5_SERVER"]["is_sensitive"] is False
    assert items_by_key["GEMINI_API_KEY"]["group"] == "Google Gemini"

    protected_by_key = {item["key"]: item for item in listed["protected_items"]}
    assert "MONIKA_ORDER_SIGNING_SECRET" in protected_by_key
    assert protected_by_key["MONIKA_ORDER_SIGNING_SECRET"]["read_only"] is True
    assert protected_by_key["MONIKA_ORDER_SIGNING_SECRET"]["is_set"] is True
    assert protected_by_key["MONIKA_ORDER_SIGNING_SECRET"]["masked_preview"] == "********"

    # Upsert enforces validate_credential_value
    with pytest.raises(ValueError, match="valid https:// URL"):
        await SettingsVaultService.upsert_env_credentials(
            settings_path=missing_settings,
            fallback_settings=fallback_cfg,
            entries={"DISCORD_WEBHOOK_URL": "http://127.0.0.1/steal"},
            env_path=str(env_file),
        )


@pytest.mark.asyncio
async def test_config_management_replace_map_paths_and_legacy_risk_pruning(tmp_path: Path) -> None:
    # Unit coverage for helper edge cases
    assert _get_nested_dict_at({"a": 123}, ("a",)) is None
    assert _get_nested_dict_at({"a": {"b": [1, 2]}}, ("a", "b")) is None
    merged_missing_parent: dict[str, Any] = {}
    _apply_replace_map_paths(
        merged_missing_parent,
        {"execution": {"max_spread_multiplier": {"XAUUSD": 2.0}}},
    )
    assert merged_missing_parent == {}

    # Also test trading.risk path when legacy root risk exists without nested subkey
    merged_with_legacy: dict[str, Any] = {
        "trading": {"risk": {"max_spread_points": {"EURUSD": 25, "XAUUSD": 60}}},
        "risk": {"max_spread_points": {"EURUSD": 25, "XAUUSD": 60}},
    }
    _apply_replace_map_paths(
        merged_with_legacy,
        {"trading": {"risk": {"max_spread_points": {"EURUSD": 25}}}},
    )
    assert merged_with_legacy["trading"]["risk"]["max_spread_points"] == {"EURUSD": 25}
    assert "max_spread_points" not in merged_with_legacy["risk"]

    # Non-dict legacy risk subparent edge case
    merged_legacy_nested_missing: dict[str, Any] = {
        "trading": {"risk": {"flash_crash": {"symbol_rules": {"BTCUSD": {"min_pct": 5.0}}}}},
        "risk": {},
    }
    _apply_replace_map_paths(
        merged_legacy_nested_missing,
        {"trading": {"risk": {"flash_crash": {"symbol_rules": {}}}}},
    )
    assert merged_legacy_nested_missing["trading"]["risk"]["flash_crash"]["symbol_rules"] == {}

    # End-to-end update_settings persists map deletion cleanly
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        yaml.safe_dump(
            {
                "paper_trading": {"enabled": True},
                "execution": {"max_spread_multiplier": {"EURUSD": 2.0, "XAUUSD": 3.0}},
                "trading": {"risk": {"max_spread_points": {"EURUSD": 25, "GBPUSD": 30}}},
                "risk": {"max_spread_points": {"EURUSD": 25, "GBPUSD": 30}},
            }
        ),
        encoding="utf-8",
    )
    await ConfigManagementService.update_settings(
        settings_path=settings_path,
        incoming_settings={
            "paper_trading": {"enabled": True},
            "execution": {"max_spread_multiplier": {"EURUSD": 2.0}},
            "trading": {"risk": {"max_spread_points": {"EURUSD": 25}}},
        },
        reason="Remove XAUUSD spread multiplier and GBPUSD max spread",
        actor="test_admin",
    )
    saved = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert saved["execution"]["max_spread_multiplier"] == {"EURUSD": 2.0}
    assert saved["trading"]["risk"]["max_spread_points"] == {"EURUSD": 25}
    assert "max_spread_points" not in saved.get("risk", {})


@pytest.mark.asyncio
async def test_put_config_settings_returns_redacted_validation_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.interfaces.dashboard.api import app

    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_test_k")
    monkeypatch.chdir(tmp_path)
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump({"paper_trading": {"enabled": True}}), encoding="utf-8")
    monkeypatch.setenv("SETTINGS_PATH", str(settings_path))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.put(
            "/api/v1/config/settings",
            headers={"X-API-Key": "adm_test_k"},
            json={
                "settings": {
                    "paper_trading": {"enabled": True},
                    "trading": {"risk": {"risk_percent_per_trade": -50.0}},
                },
                "reason": "Invalid negative risk test",
            },
        )
    assert resp.status_code == 422
    body = resp.json()
    assert body["status"] == "validation_error"
    assert isinstance(body.get("validation_errors"), list)
    assert len(body["validation_errors"]) >= 1
    assert any("risk_percent_per_trade" in err["path"] for err in body["validation_errors"])


def test_agent_room_extract_role_model_meta_fallbacks() -> None:
    meta = _extract_role_model_meta(
        "macro_analyst",
        {
            "macro_analyst": {
                "primary": "gemini-4-neon",
                "provider": "gemini",
                "fallback_1": "claude-opus-4-6",
                "fallback_2": "claude-opus-4-6",
                "fallback_3": "  ",
                "fallbacks": ["claude-opus-4-6", "gpt-5.4", ""],
                "thinking": "high",
                "temperature": 0.2,
                "max_tokens": 8192,
            }
        },
        catalog={},
    )
    assert meta["primary_model"] == "gemini-4-neon"
    assert meta["fallback_1"] == "claude-opus-4-6"
    assert meta["fallbacks"] == ["claude-opus-4-6", "gpt-5.4"]


def test_ui_bridge_engine_data_tab_and_aliases() -> None:
    assert "settings_engine_data" in VALID_DASHBOARD_TABS
    assert _TAB_ALIASES["engine_data"] == "settings_engine_data"
    assert _TAB_ALIASES["system_settings"] == "settings_engine_data"


def test_frontend_settings_catalog_covers_all_trading_agent_config_leaves() -> None:
    """Contract test: every user-configurable TradingAgentConfig leaf has structured UI coverage."""
    repo_root = Path(__file__).resolve().parents[4]
    catalog_dir = repo_root / "frontend" / "src" / "components" / "panels" / "config"

    catalog_paths: set[str] = set()
    for fname in ("tradeRiskCatalog.ts", "engineDataCatalog.ts"):
        text = (catalog_dir / fname).read_text(encoding="utf-8")
        for match in re.finditer(r"path:\s*\[([^\]]+)\]", text):
            parts = re.findall(r"'([^']+)'", match.group(1))
            if parts:
                catalog_paths.add(".".join(parts))
        for match in re.finditer(r"syncPaths:\s*\[(\[[^\]]+\](?:\s*,\s*\[[^\]]+\])*)\]", text):
            for inner in re.finditer(r"\[([^\]]+)\]", match.group(1)):
                parts = re.findall(r"'([^']+)'", inner.group(1))
                if parts:
                    catalog_paths.add(".".join(parts))

    sfc_text = (catalog_dir / "settingsFieldCatalog.ts").read_text(encoding="utf-8")
    excl_match = re.search(r"INTERNAL_EXCLUDED_PATHS[^=]*=\s*new Set\(\[([\s\S]*?)\]\);", sfc_text)
    assert excl_match is not None, "INTERNAL_EXCLUDED_PATHS must be declared in settingsFieldCatalog.ts"
    excluded_paths = set(re.findall(r"'([^']+)'", excl_match.group(1)))

    # Bespoke sections & dedicated tabs directly rendering these paths
    bespoke_exact = {
        "trading.asset_universe",
        "trading.restricted_assets",
        "execution.max_spread_multiplier",
        "trading.strategy_profile",
        "trading.decision_mode",
        "trading.active_strategies",
        "trading.disabled_strategies",
        "paper_trading.enabled",
        "paper_trading.initial_balance",
        "paper_trading.fill_at",
        "paper_trading.commission_per_lot",
        "paper_trading.commission_per_lot_usd",
        "paper_trading.max_slippage_pips",
        "paper_trading.use_live_spread",
        "paper_trading.default_spread_pips",
        "paper_trading.spread_multipliers",
        "paper_trading.simulate_slippage",
        "paper_trading.slippage_pips",
        "paper_trading.slippage_std_pips",
        "paper_trading.partial_fill_probability",
        "paper_trading.allow_partial_fills",
        "paper_trading.reject_rate",
        "paper_trading.execution_latency_ms",
        "paper_trading.leverage",
        "paper_trading.stop_out_level_pct",
        "paper_trading.margin_call_level_pct",
        "paper_trading.swap_enabled",
        "paper_trading.overnight_swap_long_per_lot",
        "paper_trading.overnight_swap_short_per_lot",
        "paper_trading.consecutive_loss_policy",
        "paper_trading.enable_mark_to_market",
        "paper_trading.reset_on_restart",
        "paper_trading.simulate_news_spikes",
        "paper_trading.require_paper_graduation",
        "trading.paper_trading.enabled",
        "trading.paper_trading.initial_balance",
        "trading.paper_trading.spread_multipliers",
        "trading.paper_trading.max_paper_trade_holding_hours",
        "trading.paper_trading.pause_system_on_daily_sl_limit",
        "trading.paper_trading.realistic_sl_tp_conflict",
        "trading.paper_trading.spread_realistic_multiplier",
        "trading.paper_trading.streak_loss_policy",
        "trading.paper_trading.streak_risk_scale_factor",
        "trading.paper_trading.suspension_hours",
        "trading.paper_trading.tp_detection_method",
    }
    dedicated_prefixes = (
        "llm.cost_tracking.",
        "llm.cycle_budget.",
        "llm.provider_limits",
        "llm.providers",
        "llm.task_roles",
        "llm.task_routing",
        "llm.model_catalog",
        "mcp.client.servers",
        "plugins",
        "ui_preferences",
        # Legacy root aliases synchronized with trading.*
        "risk.",
        "indicators.",
        "timesfm.",
    )

    leaves = _extract_schema_leaves(TradingAgentConfig.model_json_schema())
    missing: list[str] = []
    for leaf in sorted(leaves):
        if leaf in catalog_paths or leaf in excluded_paths or leaf in bespoke_exact:
            continue
        if any(leaf == p.rstrip(".") or leaf.startswith(p) for p in dedicated_prefixes):
            continue
        # Union or dict leaf covered via explicit child paths (e.g. data_retention_days.*)
        if any(cp.startswith(f"{leaf}.") for cp in catalog_paths):
            continue
        # Leaf inside a parent kv_map path in catalog_paths
        parts = leaf.split(".")
        if any(".".join(parts[:i]) in catalog_paths for i in range(1, len(parts))):
            continue
        missing.append(leaf)

    assert missing == [], f"Uncovered TradingAgentConfig leaves in Settings UI catalog: {missing}"
    # Sanity floor: ensure we genuinely mapped hundreds of structured fields
    assert len(catalog_paths) >= 450
    assert os.path.exists(catalog_dir / "settingsFieldCatalog.ts")
