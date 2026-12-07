"""Tests for canonical Antigravity multi-profile specs, parsers, and ToS policies."""

from __future__ import annotations

import pytest

from monika.core.config._schemas_trading import LLMConfig
from monika.core.config.antigravity_spec import (
    AntigravityProfileConfig,
    base_provider_name,
    canonical_antigravity_provider,
    is_antigravity_provider,
    parse_antigravity_provider_spec,
    resolve_configured_antigravity_profiles,
    validate_profile_id,
)


def test_profile_id_and_provider_spec_parsing() -> None:
    assert validate_profile_id("  Work_1 ") == "work_1"
    with pytest.raises(ValueError, match="Invalid Antigravity profile ID"):
        validate_profile_id("../escape")

    assert parse_antigravity_provider_spec("antigravity") == ("antigravity", "default")
    assert parse_antigravity_provider_spec("agy") == ("agy", "default")
    assert parse_antigravity_provider_spec("antigravity@enterprise") == ("antigravity", "enterprise")
    assert parse_antigravity_provider_spec("agy@vertex") == ("antigravity", "vertex")
    assert parse_antigravity_provider_spec("openrouter") == ("openrouter", None)
    assert parse_antigravity_provider_spec(None) == ("", None)  # type: ignore[arg-type]

    assert base_provider_name("antigravity@enterprise") == "antigravity"
    assert base_provider_name("agy") == "antigravity"
    assert base_provider_name("gemini") == "gemini"

    assert is_antigravity_provider("agy@work") is True
    assert is_antigravity_provider("gemini") is False

    assert canonical_antigravity_provider(None) == "antigravity"
    assert canonical_antigravity_provider("default") == "antigravity"
    assert canonical_antigravity_provider("vertex") == "antigravity@vertex"


def test_profile_config_validation_and_secret_guard() -> None:
    prof = AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="ANTIGRAVITY_GEMINI_API_KEY")
    assert prof["auth_method"] == "gemini-api-key"
    assert prof.get("storage_mode") == "isolated_file"

    # Rejects os_keyring
    with pytest.raises(ValueError):
        AntigravityProfileConfig.model_validate({"storage_mode": "os_keyring"})

    # Rejects literal secret or non-allowlisted env var
    with pytest.raises(ValueError, match="literal secret"):
        AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="AIzaSyFakeKey123")
    with pytest.raises(ValueError, match="must match"):
        AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="MT5_PASSWORD")
    with pytest.raises(ValueError, match="forbidden"):
        AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="GOOGLE_APPLICATION_CREDENTIALS")
    with pytest.raises(ValueError, match="requires 'api_key_env'"):
        AntigravityProfileConfig(auth_method="gemini-api-key", api_key_env="  ")
    with pytest.raises(ValueError, match="oauth-business"):
        AntigravityProfileConfig(auth_method="oauth-business", gcp_project="proj")
    with pytest.raises(ValueError, match="agent-platform"):
        AntigravityProfileConfig(auth_method="agent-platform")


def test_resolve_profiles_and_tos_guardrails() -> None:
    with pytest.raises(ValueError, match="must be a mapping"):
        resolve_configured_antigravity_profiles({"providers": {"antigravity": {"profiles": []}}})

    profiles = resolve_configured_antigravity_profiles(
        {
            "providers": {
                "antigravity": {
                    "profiles": {
                        "enterprise": {
                            "auth_method": "oauth-business",
                            "gcp_project": "p1",
                            "gcp_location": "global",
                        }
                    }
                }
            }
        }
    )
    assert list(profiles.keys()) == ["default", "enterprise"]
    assert profiles["default"].storage_mode == "isolated_file"

    # Allows same-profile multi-model fallback and cross-tier fallback via direct policy check + v5 ModelCatalogStore
    from monika.core.config.antigravity_spec import validate_antigravity_role_policies, validate_profile_id
    from monika.core.models.schema import AntigravityProfileSpec, ModelCatalogDocument, ProviderSpec
    from monika.core.models.store import ModelCatalogStore

    validate_antigravity_role_policies(
        {
            "providers": {
                "antigravity": {
                    "profiles": {
                        "default": {"auth_method": "oauth-personal"},
                        "vertex": {"auth_method": "agent-platform", "gcp_project": "p1", "gcp_location": "us"},
                    }
                }
            },
            "task_roles": {
                "stage1": {
                    "primary": "antigravity:gemini-4-hydrogen",
                    "fallback_1": "antigravity:gemini-3.8-flash",
                    "fallback_2": "antigravity@vertex:gemini-4-hydrogen",
                }
            },
        }
    )

    doc_v5 = ModelCatalogDocument(
        providers={
            "antigravity": ProviderSpec(
                id="antigravity",
                display_name="Antigravity",
                kind="harness",
                profiles={
                    "default": AntigravityProfileSpec(auth_method="oauth-personal"),
                    "vertex": AntigravityProfileSpec(auth_method="agent-platform", gcp_project="p1", gcp_location="us"),
                    "p1": AntigravityProfileSpec(auth_method="oauth-personal"),
                    "p2": AntigravityProfileSpec(auth_method="oauth-personal"),
                },
            )
        }
    )
    import tempfile
    import yaml as pyyaml
    from pathlib import Path
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as td:
        m_file = Path(td) / "models.yaml"
        m_file.write_text(pyyaml.safe_dump(doc_v5.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
        v5_store = ModelCatalogStore(models_path=m_file, seed_path=Path(td) / "seed.yaml")
        with patch.object(ModelCatalogStore, "get_instance", classmethod(lambda cls: v5_store)):
            cfg_ok = LLMConfig.model_validate(
                {
                    "task_roles": {
                        "stage1": {
                            "primary": "antigravity:gemini-4-hydrogen",
                            "fallback_1": "antigravity:gemini-3.8-flash",
                            "fallback_2": "antigravity@vertex:gemini-4-hydrogen",
                        }
                    }
                }
            )
            assert cfg_ok.task_roles is not None

            # Rejects undefined profile
            with pytest.raises(ValueError, match="undefined Antigravity profile"):
                LLMConfig.model_validate(
                    {
                        "task_roles": {
                            "stage1": {"primary": "antigravity@missing:gemini-3.8-flash"},
                        }
                    }
                )

            # Rejects oauth-personal -> oauth-personal across distinct v5 store profiles
            with pytest.raises(ValueError, match="distinct 'oauth-personal'"):
                LLMConfig.model_validate(
                    {
                        "task_roles": {
                            "stage1": {
                                "primary": "antigravity:gemini-4-hydrogen",
                                "fallback_1": "antigravity@p2/gemini-3.8-flash",
                            }
                        }
                    }
                )

            # Rejects via provider dict / fallbacks list
            with pytest.raises(ValueError, match="distinct 'oauth-personal'"):
                LLMConfig.model_validate(
                    {
                        "task_roles": {
                            "stage1": {
                                "primary": "gemini-4-hydrogen",
                                "provider": {"primary": "antigravity@p1", "fallback": "antigravity@p2"},
                                "fallback": ["gemini-3.8-flash"],
                            }
                        }
                    }
                )

    # Edge-case branches: empty profile id, non-mapping task_roles/catalog/role_cfg, string role provider, catalog, default_provider

    with pytest.raises(ValueError, match="Invalid Antigravity profile ID"):
        validate_profile_id("")
    with pytest.raises(ValueError, match="Invalid Antigravity profile ID"):
        validate_profile_id("   ")
    cfg_none_env = AntigravityProfileConfig(auth_method="oauth-personal", api_key_env=None)
    assert cfg_none_env.api_key_env is None

    validate_antigravity_role_policies({"task_roles": "invalid"})
    validate_antigravity_role_policies(
        {
            "default_provider": "antigravity",
            "model_catalog": "invalid",
            "task_roles": {
                "bad_role": "not-a-dict",
                "mixed_role": {
                    "provider": "antigravity",
                    "fallback": "openai:gpt-5",
                    "fallbacks": ["", "openrouter/foo", "gemini-3.8-flash"],
                },
            },
        }
    )
    validate_antigravity_role_policies(
        {
            "default_provider": "openai",
            "model_catalog": {"gemini-3.8-flash": {"provider": "antigravity"}, "bad-cat": "not-a-dict"},
            "task_roles": {
                "cat_role": {"primary": "gemini-3.8-flash"},
                "def_role": {"primary": "unlisted-model", "provider": {"fallback_1": "openai"}},
                "bad_cat_role": {"primary": "bad-cat"},
            },
        }
    )
