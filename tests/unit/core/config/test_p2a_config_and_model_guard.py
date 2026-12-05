from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import yaml

from monika.application.analysis.tools.definitions._system_extended import UPDATE_CONFIG_PARAMETER_TOOL
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.definitions.system import EXECUTE_ANALYSIS_CODE
from monika.application.analysis.tools.handlers import model_config_tools as mc_tools
from monika.application.analysis.tools.handlers import system_info as si_mod
from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.core.config import key_validator as kv
from monika.core.config.model_role_compatibility import (
    determine_model_class,
    load_static_capabilities_catalog,
    normalize_model_identifier,
    resolve_effective_thinking,
    resolve_semantic_target_roles,
    validate_model_role_compatibility,
)
from monika.core.security.tool_classification import HITL_TOOL_EXECUTION_ALLOWLIST, classify_extended_hitl_tool
from monika.infrastructure.adapters.model_provider_adapter import InfrastructureModelProviderAdapter
from monika.infrastructure.providers.capabilities_catalog import MODEL_CAPABILITIES
from monika.interfaces.dashboard.rbac import Role
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import config_models as cm_mod


def _seed_p2a_yaml(path: Path) -> Path:
    data = {
        "paper_trading": {"enabled": True},
        "trading": {
            "risk": {
                "risk_percent_per_trade": 1.0,
                "dynamic_risk_scaling": True,
                "dynamic_risk_max_pct": 1.0,
                "ai_council_risk_percent_per_trade": 1.5,
                "max_portfolio_heat_pct": 4.0,
                "max_daily_drawdown_percent": 4.0,
            }
        },
        "llm": {
            "providers": {
                "anthropic": {"enabled": True},
                "gemini": {"enabled": True},
                "openai": {"enabled": True},
            },
            "model_catalog": {
                "gemini-4-hydrogen": {"provider": "gemini", "supports_tool_calling": True, "supports_vision": True},
                "claude-opus-5.5": {"provider": "anthropic", "supports_tool_calling": True, "supports_vision": True},
                "gemini-decision-1": {
                    "provider": "gemini",
                    "supports_tool_calling": False,
                    "supports_native_decisions": True,
                },
                "whisper-large-v3": {"provider": "openai", "supports_tool_calling": False},
            },
            "task_roles": {
                "chat_medium": {
                    "primary": "gemini-4-hydrogen",
                    "provider": "gemini",
                    "max_tokens": 8192,
                    "thinking": "medium",
                },
                "chat_deep": {
                    "primary": "gemini-4-hydrogen",
                    "provider": "gemini",
                    "max_tokens": 16384,
                    "thinking": "high",
                },
                "stage1_fundamental": {
                    "primary": "gemini-4-hydrogen",
                    "provider": "gemini",
                    "max_tokens": 2048,
                    "thinking": "medium",
                },
                "decision_news_realtime": {"primary": "gemini-decision-1", "max_tokens": 1024, "thinking": "none"},
            },
        },
    }
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _make_admin_app() -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_admin(request, call_next):
        request.state.role = Role.ADMIN
        request.state.user_id = "dash_admin"
        return await call_next(request)

    app.include_router(config_mod.router)
    app.include_router(cm_mod.router)
    return app


def test_key_canonicalization_and_coupled_risk_guard() -> None:
    assert kv.canonicalize_config_key("") == ""
    assert kv.canonicalize_config_key("risk.risk_per_trade") == "trading.risk.risk_percent_per_trade"
    assert kv.canonicalize_config_key("risk.max_daily_drawdown_pct") == "trading.risk.max_daily_drawdown_percent"
    assert kv.canonicalize_config_key("trading.risk.max_open_trades") == "trading.risk.max_concurrent_positions"
    assert kv.canonicalize_config_key("trading.cost_mode") == "trading.cost_mode"
    assert kv.validate_config_key("trading.risk.risk_percent_per_trade") is None
    assert kv.validate_config_key("risk.risk_percent_per_trade") is None
    assert kv.cast_config_scalar("true") is True
    assert kv.cast_config_scalar("false") is False
    assert kv.cast_config_scalar("3") == 3
    assert kv.cast_config_scalar("2.0") == 2.0
    assert kv.cast_config_scalar("hello") == "hello"

    base = {
        "risk": {"ai_risk_multiplier": 1.0},
        "trading": {
            "risk": {
                "risk_percent_per_trade": 1.0,
                "dynamic_risk_scaling": True,
                "dynamic_risk_min_pct": 0.25,
                "dynamic_risk_max_pct": 1.0,
                "ai_council_risk_percent_per_trade": 1.5,
                "max_portfolio_heat_pct": 4.0,
                "max_daily_drawdown_percent": 4.0,
            }
        },
    }
    res_ok = kv.validate_merged_config_update("risk.risk_per_trade", "2.0", base_settings=base)
    assert res_ok["ok"] is True
    assert res_ok["canonical_key"] == "trading.risk.risk_percent_per_trade"
    assert res_ok["value"] == 2.0
    warnings = res_ok["coupling"]["warnings"]
    assert any("dynamic_risk_max_pct" in w for w in warnings)
    assert any("ai_council_risk_percent_per_trade" in w for w in warnings)
    assert any("max_portfolio_heat_pct" in w for w in warnings)
    assert any("max_daily_drawdown_percent" in w for w in warnings)
    assert res_ok["coupling"]["requires_red_hitl_warning"] is True
    assert "HIGH-RISK" in res_ok["coupling"]["hitl_warning"]

    assert kv.validate_merged_config_update("unknown_bad_sec.x", "1")["ok"] is False
    assert kv.validate_merged_config_update("trading.risk.risk_percent_per_trade", "nan")["ok"] is False
    assert kv.validate_merged_config_update("trading.risk.bogus_field_xyz", "1.0")["ok"] is False

    # Hard conflicts: single-trade risk > daily DD or portfolio heat, or min > max
    assert (
        kv.validate_merged_config_update("trading.risk.risk_percent_per_trade", "4.5", base_settings=base)["ok"]
        is False
    )
    tight_dd = copy.deepcopy(base)
    tight_dd["trading"]["risk"]["max_portfolio_heat_pct"] = 5.0
    assert (
        kv.validate_merged_config_update("trading.risk.risk_percent_per_trade", "4.5", base_settings=tight_dd)["ok"]
        is False
    )
    min_gt_max = copy.deepcopy(base)
    min_gt_max["trading"]["risk"]["dynamic_risk_max_pct"] = 0.5
    assert (
        kv.validate_merged_config_update("trading.risk.dynamic_risk_min_pct", "0.8", base_settings=min_gt_max)["ok"]
        is False
    )

    non_risk = kv.validate_merged_config_update("trading.cost_mode", "ecn", base_settings={"trading": "bad_scalar"})
    assert non_risk["ok"] is True and non_risk["coupling"]["requires_red_hitl_warning"] is False
    assert non_risk["coupling"]["hitl_warning"] is None
    kv._assign_dot_key({}, "", 1)

    no_caps_base = {
        "trading": {
            "risk": {
                "risk_percent_per_trade": None,
                "dynamic_risk_scaling": False,
                "dynamic_risk_min_pct": "bad",
                "max_portfolio_heat_pct": None,
                "max_daily_drawdown_percent": None,
            }
        }
    }
    res_none_rpt = kv.detect_coupled_risk_constraints(no_caps_base, "trading.risk.risk_percent_per_trade", "bad")
    assert res_none_rpt["warnings"] == []
    res_dyn_off = kv.detect_coupled_risk_constraints(
        {
            "trading": {
                "risk": {
                    "dynamic_risk_scaling": False,
                    "max_portfolio_heat_pct": None,
                    "max_daily_drawdown_percent": None,
                }
            }
        },
        "trading.risk.risk_percent_per_trade",
        "2.0",
    )
    assert res_dyn_off["hard_conflicts"] == []
    assert kv._build_effective_risk_view({"trading": {"cost_mode": "ecn"}}) == {}
    nested_dict_target: dict = {"trading": {"risk": {"x": 1}}}
    kv._assign_dot_key(nested_dict_target, "trading.risk.y", 2)
    assert nested_dict_target["trading"]["risk"]["y"] == 2


def test_model_role_compatibility_and_vision_catalog() -> None:
    assert normalize_model_identifier("") == ("", "", "")
    assert normalize_model_identifier("openrouter/anthropic/claude-opus-5.5:thinking") == (
        "openrouter/anthropic/claude-opus-5.5:thinking",
        "claude-opus-5.5",
        "openrouter",
    )
    assert normalize_model_identifier("antigravity@work:gemini-4-hydrogen")[:2] == (
        "antigravity@work:gemini-4-hydrogen",
        "gemini-4-hydrogen",
    )
    assert normalize_model_identifier("agy/gemini-4-neon")[:2] == ("agy/gemini-4-neon", "gemini-4-neon")
    assert normalize_model_identifier("kr/claude-sonnet-4.5@fast")[1] == "claude-sonnet-4.5"

    assert resolve_semantic_target_roles("") == []
    assert resolve_semantic_target_roles("modelmu") == ["chat_medium", "chat_deep"]
    assert resolve_semantic_target_roles("agen fundamental") == ["stage1_fundamental"]
    assert resolve_semantic_target_roles("chat_fast") == ["chat_fast"]
    assert resolve_semantic_target_roles("invalid_role_999") == []

    static_cat = load_static_capabilities_catalog()
    assert "gemini-4-hydrogen" in static_cat
    assert determine_model_class("gemini-decision-1", static_cat["gemini-decision-1"]) == "decision"
    assert determine_model_class("whisper-large-v3", static_cat["whisper-large-v3"]) == "transcription"
    assert determine_model_class("text-embedding-3-large", {}) == "embedding"
    assert determine_model_class("claude-opus-5.5", static_cat["claude-opus-5.5"]) == "generation"

    assert MODEL_CAPABILITIES["claude-opus-5.5"].supports_vision is True
    assert MODEL_CAPABILITIES["gemini-4-hydrogen"].supports_vision is True
    adapter = InfrastructureModelProviderAdapter()
    assert adapter.get_model_capabilities("claude-opus-5.5").supports_vision is True

    # Fail-closed checks
    assert validate_model_role_compatibility("claude-opus-5.5", "bad_role").reason_code == "unknown_role"
    assert validate_model_role_compatibility("", "chat_medium").reason_code == "empty_model"
    assert validate_model_role_compatibility("nonexistent-model-z", "chat_medium").reason_code == "uncataloged_model"
    assert (
        validate_model_role_compatibility(
            "text-embedding-3-small",
            "chat_medium",
            static_catalog={"text-embedding-3-small": {"model_class": "embedding"}},
        ).reason_code
        == "class_mismatch_embedding"
    )
    assert (
        validate_model_role_compatibility("whisper-large-v3", "chat_deep").reason_code
        == "class_mismatch_transcription_model"
    )
    assert (
        validate_model_role_compatibility("claude-opus-5.5", "voice_transcription").reason_code
        == "class_mismatch_transcription_role"
    )
    assert (
        validate_model_role_compatibility("gemini-decision-1", "chat_medium").reason_code
        == "class_mismatch_decision_to_generation"
    )
    assert (
        validate_model_role_compatibility("claude-opus-5.5", "decision_news_realtime", slot="primary").reason_code
        == "class_mismatch_generation_to_decision"
    )
    assert validate_model_role_compatibility("deepseek-r1", "chat_medium").reason_code == "missing_tool_calling"

    # Valid checks + vendor normalization
    ok_chat = validate_model_role_compatibility("openrouter/anthropic/claude-opus-5.5", "chat_medium")
    assert ok_chat.ok is True and ok_chat.supports_vision is True and ok_chat.model_class == "generation"
    assert validate_model_role_compatibility("whisper-large-v3", "voice_transcription").ok is True
    assert validate_model_role_compatibility("gemini-3.8-flash", "voice_transcription").ok is True
    assert validate_model_role_compatibility("gemini-decision-1", "decision_news_realtime").ok is True

    assert resolve_effective_thinking("chat_medium", requested_thinking="high") == "high"
    assert resolve_effective_thinking("chat_medium", requested_thinking="invalid_level") == "medium"
    assert resolve_effective_thinking("chat_medium", existing_role_cfg={"thinking": {"primary": "low"}}) == "low"
    assert resolve_effective_thinking("chat_medium", existing_role_cfg={"thinking": {"fallback_1": "low"}}) == "medium"
    assert resolve_effective_thinking("chat_medium", model_caps={"default_thinking": "minimal"}) == "minimal"
    assert resolve_effective_thinking("chat_fast") == "none"
    assert resolve_effective_thinking("chat_medium") == "medium"

    assert normalize_model_identifier("antigravity@profile-only")[:2] == ("antigravity@profile-only", "antigravity")
    with_runtime_entry = {
        "llm": {
            "model_catalog": {
                "bad": "not-a-dict",
                "alias-key": {"provider": "openai", "model_name": "mapped-model", "supports_tool_calling": True},
            }
        }
    }
    assert validate_model_role_compatibility("mapped-model", "chat_medium", settings=with_runtime_entry).ok is True
    assert validate_model_role_compatibility("unknown-but-allowed", "chat_medium", allow_uncataloged=True).ok is True
    assert (
        validate_model_role_compatibility(
            "custom-only-name",
            "chat_medium",
            static_catalog={"google/custom-only-name": {"model_class": "generation"}},
        ).ok
        is True
    )


def test_static_catalog_missing_or_malformed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.core.config.model_role_compatibility as mrc_mod

    mrc_mod.load_static_capabilities_catalog.cache_clear()
    try:
        monkeypatch.setattr(mrc_mod, "get_repo_root", lambda: tmp_path)
        assert mrc_mod.load_static_capabilities_catalog() == {}

        bad_json = tmp_path / "src" / "monika" / "infrastructure" / "providers" / "capabilities_catalog.json"
        bad_json.parent.mkdir(parents=True, exist_ok=True)
        bad_json.write_text('{"models": "not-a-dict"}', encoding="utf-8")
        mrc_mod.load_static_capabilities_catalog.cache_clear()
        assert mrc_mod.load_static_capabilities_catalog() == {}
    finally:
        mrc_mod.load_static_capabilities_catalog.cache_clear()


@pytest.mark.asyncio
async def test_switch_agent_model_and_update_config_handlers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = _seed_p2a_yaml(tmp_path / "settings.yaml")
    exec_obj = SimpleNamespace(
        settings_path=str(settings_path),
        settings=yaml.safe_load(settings_path.read_text(encoding="utf-8")),
        is_admin=True,
        reload_llm_settings=MagicMock(),
    )

    with (
        patch.object(mc_tools, "broadcast_live_event", new_callable=AsyncMock) as bcast_mock,
        patch.object(mc_tools.ConfigManagementService, "reload_runtime_components", return_value=True) as reload_mock,
    ):
        # Non-admin fail-closed
        non_admin = SimpleNamespace(is_admin=False)
        assert (await mc_tools.handle_switch_agent_model({"model_id": "claude-opus-5.5"}, executor=non_admin))[
            "status"
        ] == "REJECTED"
        assert (
            await si_mod.handle_update_config_parameter(
                {"key": "trading.risk.risk_percent_per_trade", "value": "2.0"}, executor=non_admin
            )
        )["status"] == "REJECTED"

        # Invalid args & mismatch rejections
        assert (await mc_tools.handle_switch_agent_model({}, executor=exec_obj))["status"] == "ERROR"
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "no_such_role"}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "thinking": 123}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        mismatch = await mc_tools.handle_switch_agent_model(
            {"model_id": "gemini-decision-1", "target": "chat_medium"},
            executor=exec_obj,
        )
        assert mismatch["status"] == "REJECTED"
        assert mismatch["reason_code"] == "class_mismatch_decision_to_generation"

        # Valid switch using semantic alias "modelmu"
        switched = await mc_tools.handle_switch_agent_model(
            {"model_id": "claude-opus-5.5", "target": "modelmu", "thinking": "high"},
            executor=exec_obj,
        )
        assert switched["status"] == "SUCCESS", switched
        assert switched["updated_roles"] == ["chat_medium", "chat_deep"]
        assert switched["reloaded"] is True
        exec_obj.reload_llm_settings.assert_called_once()
        reload_mock.assert_called()
        bcast_mock.assert_awaited()

        # Auto-catalog new custom model requires provider
        no_prov = await mc_tools.handle_switch_agent_model(
            {"model_id": "brand-new-custom", "target": "chat_fast", "auto_catalog": True},
            executor=exec_obj,
        )
        assert no_prov["reason_code"] == "missing_provider"
        with_prov = await mc_tools.handle_switch_agent_model(
            {"model_id": "brand-new-custom", "target": "chat_fast", "auto_catalog": True, "provider": "openai"},
            executor=exec_obj,
        )
        assert with_prov["status"] == "SUCCESS"

        # Headroom rejection when caller explicitly constrains max_tokens below thinking headroom
        bad_hr = await mc_tools.handle_switch_agent_model(
            {"model_id": "claude-opus-5.5", "target": ["stage1_fundamental"], "thinking": "high", "max_tokens": 2048},
            executor=exec_obj,
        )
        assert bad_hr["status"] == "REJECTED" and bad_hr["reason_code"] == "headroom_error"

        schema_err_exec = SimpleNamespace(
            settings_path=str(tmp_path / "missing_rel.yaml"),
            settings={"llm": {"task_roles": {"chat_medium": {"temperature": 99.0}}}},
            is_admin=True,
        )
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_medium"}, executor=schema_err_exec
            )
        )["reason_code"] == "schema_validation_error"

        handler = mc_tools.SwitchAgentModelHandler()
        h_res = await handler.execute(
            {"model_id": "claude-opus-5.5", "target": ["chat_medium", "chat_medium"]}, session=None, executor=exec_obj
        )
        assert h_res["status"] == "SUCCESS"
        default_res = await mc_tools.handle_switch_agent_model({"model_id": "claude-opus-5.5"}, executor=exec_obj)
        assert default_res["updated_roles"] == ["chat_medium", "chat_deep"]
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_fast", "auto_catalog": True},
                executor=exec_obj,
            )
        )["status"] == "SUCCESS"
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "openrouter/openai/brand-new-2", "target": "chat_fast", "auto_catalog": True},
                executor=exec_obj,
            )
        )["status"] == "SUCCESS"
        assert mc_tools._extract_tier_models({"llm": {"task_roles": "bad"}}) == {}
        assert mc_tools._resolve_settings_yaml_path(None).name == "settings.yaml"
        assert mc_tools._resolve_settings_yaml_path(SimpleNamespace(settings_path="config/settings.yaml")).is_absolute()

        monkeypatch.setattr(mc_tools, "get_config_dir", lambda: tmp_path)
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_fast"}, executor=None
            )
        )["status"] == "SUCCESS"
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_fast"},
                executor=SimpleNamespace(settings_path=str(settings_path), settings="bad_scalar", is_admin=True),
            )
        )["status"] == "SUCCESS"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": "2.0"},
                executor=None,
            )
        )["status"] == "SUCCESS"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": True}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": "abc"}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": "inf"}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": "4.0"}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.risk.risk_percent_per_trade", "value": "0.01"}, executor=exec_obj
            )
        )["status"] == "REJECTED"

        non_dict_exec = SimpleNamespace(
            settings_path=str(tmp_path / "fresh.yaml"),
            settings={"llm": "not-dict"},
            is_admin=True,
        )
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_fast"},
                executor=non_dict_exec,
            )
        )["status"] == "SUCCESS"

        exec_bad_sub = SimpleNamespace(
            settings_path=str(tmp_path / "fresh2.yaml"),
            settings={"llm": {"model_catalog": "bad", "task_roles": "bad"}},
            is_admin=True,
        )
        assert (
            await mc_tools.handle_switch_agent_model(
                {"model_id": "claude-opus-5.5", "target": "chat_fast"},
                executor=exec_bad_sub,
            )
        )["status"] == "SUCCESS"

        # update_config_parameter canonicalizes risk.* -> trading.risk.* & returns 4 coupled warnings
        upd = await si_mod.handle_update_config_parameter(
            {"key": "risk.risk_per_trade", "value": "2.0", "reason": "test resize"},
            executor=exec_obj,
        )
        assert upd["status"] == "SUCCESS"
        assert upd["key"] == "trading.risk.risk_percent_per_trade"
        assert upd["value"] == 2.0
        assert upd["hitl_warning"] is not None
        assert any("dynamic_risk_max_pct" in w for w in upd["coupled_risk_constraints"])
        assert (
            await si_mod.handle_update_config_parameter(
                {"key": "paper_trading.enabled", "value": "false"}, executor=exec_obj
            )
        )["status"] == "REJECTED"
        assert (await si_mod.handle_update_config_parameter({}, executor=exec_obj))["status"] == "ERROR"
        assert (await si_mod.handle_update_config_parameter({"key": "trading.cost_mode"}, executor=exec_obj))[
            "status"
        ] == "ERROR"
        monkeypatch.setattr(mc_tools.AtomicConfigWriter, "update_setting", lambda self, k, v: False)
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.cost_mode", "value": "ecn"},
                executor=SimpleNamespace(settings_path=str(settings_path), is_admin=True),
            )
        )["status"] == "FAILED"
        monkeypatch.setattr(
            mc_tools.AtomicConfigWriter,
            "update_setting",
            MagicMock(side_effect=OSError("disk error")),
        )
        assert (
            await mc_tools.execute_validated_config_update(
                {"key": "trading.cost_mode", "value": "ecn"}, executor=exec_obj
            )
        )["status"] == "ERROR"

    assert "switch_agent_model" in HITL_TOOL_EXECUTION_ALLOWLIST
    assert (
        classify_extended_hitl_tool("switch_agent_model", {"model_id": "claude-opus-5.5"})[0] == "hitl_tool_execution"
    )


def test_http_anti_backdoor_and_zero_lie_docstrings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings_path = _seed_p2a_yaml(tmp_path / "settings.yaml")
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(settings_path))
    app = _make_admin_app()

    with (
        patch.object(cm_mod, "broadcast_live_event", new_callable=AsyncMock),
        patch.object(cm_mod, "refresh_active_chat_agents_settings", return_value=1),
        patch.object(config_mod, "reload_runtime_components", return_value=True),
    ):
        client = TestClient(app)
        # Anti-backdoor: PATCH /task-roles rejects decision model on generation role
        res_dec = client.patch("/api/v1/config/task-roles/chat_medium", json={"primary": "gemini-decision-1"})
        assert res_dec.status_code == 422
        assert res_dec.json()["status"] == "compatibility_error"
        assert res_dec.json()["reason_code"] == "class_mismatch_decision_to_generation"

        # Anti-backdoor: PATCH /task-roles rejects whisper on chat role & uncataloged model
        assert (
            client.patch(
                "/api/v1/config/task-roles/stage1_fundamental", json={"primary": "whisper-large-v3"}
            ).status_code
            == 422
        )
        assert (
            client.patch("/api/v1/config/task-roles/chat_medium", json={"primary": "uncataloged-model-x"}).status_code
            == 422
        )
        assert (
            client.patch("/api/v1/config/task-roles/chat_medium", json={"fallback_1": "whisper-large-v3"}).status_code
            == 422
        )
        assert (
            client.patch("/api/v1/config/task-roles/chat_medium", json={"fallbacks": ["whisper-large-v3"]}).status_code
            == 422
        )

        # Valid PATCH succeeds
        ok_res = client.patch("/api/v1/config/task-roles/chat_medium", json={"primary": "claude-opus-5.5"})
        assert ok_res.status_code == 200, ok_res.json()

        # HTTP PUT /config/settings canonicalizes root risk -> trading.risk & surfaces coupled warnings
        put_ok = client.put(
            "/api/v1/config/settings",
            json={"settings": {"risk": {"risk_per_trade": 2.0}}, "reason": "api coupled test"},
        )
        assert put_ok.status_code == 200
        assert any("dynamic_risk_max_pct" in w for w in put_ok.json().get("warnings", []))

    # Zero-Lie Docstring CI checks
    upd_desc = (
        UPDATE_CONFIG_PARAMETER_TOOL["description"] + " " + json.dumps(UPDATE_CONFIG_PARAMETER_TOOL["input_schema"])
    )
    assert "trading.risk.risk_percent_per_trade" in upd_desc
    assert "risk.risk_per_trade" not in upd_desc
    exec_desc = EXECUTE_ANALYSIS_CODE["description"]
    assert "any registered tool" not in exec_desc.lower()
    assert CapabilityPackRegistry.find_ghost_tools({t["name"] for t in OPERATOR_INTERACTIVE_TOOLS}) == []

    # Validate settings.example.yaml task_roles against ModelRoleCompatibility (primary slots)
    example_yaml = yaml.safe_load(Path("config/settings.example.yaml").read_text(encoding="utf-8"))
    example_roles = (example_yaml.get("llm") or {}).get("task_roles") or {}
    for role_name, role_cfg in example_roles.items():
        if not isinstance(role_cfg, dict) or not role_cfg.get("primary"):
            continue
        if role_name == "voice_transcription":
            # settings.example.yaml uses gemini-3.8-flash for voice_transcription (multimodal audio)
            assert validate_model_role_compatibility(
                str(role_cfg["primary"]), role_name, slot="primary", settings=example_yaml
            ).ok
        else:
            compat = validate_model_role_compatibility(
                str(role_cfg["primary"]),
                role_name,
                slot="primary",
                settings=example_yaml,
                allow_uncataloged=True,
            )
            assert compat.ok, f"settings.example.yaml conflict for {role_name}={role_cfg['primary']}: {compat.error}"
