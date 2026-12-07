"""Unit tests for lossless legacy catalog materialization (`catalog_materializer.py`)."""

from __future__ import annotations

from pathlib import Path

import yaml

from monika.core.config.catalog_materializer import materialize_models_catalog
from monika.core.models.schema import ModelCatalogDocument
from monika.core.paths import get_models_seed_path


def test_catalog_materializer_edge_cases_and_idempotency(tmp_path: Path) -> None:
    # 1. Missing settings file
    assert materialize_models_catalog(tmp_path / "missing.yaml") is False

    # 2. Non-dict YAML root
    list_cfg = tmp_path / "list.yaml"
    list_cfg.write_text("- item\n", encoding="utf-8")
    assert materialize_models_catalog(list_cfg) is False

    # 3. Already catalog-backed config with no legacy keys
    cur_cfg = tmp_path / "current.yaml"
    cur_cfg.write_text("_config_version: 5\nllm:\n  discovery:\n    enabled: true\n", encoding="utf-8")
    assert materialize_models_catalog(cur_cfg) is False


def test_catalog_materializer_extracts_providers_models_and_preserves_bak(tmp_path: Path) -> None:
    s_path = tmp_path / "settings.yaml"
    m_path = tmp_path / "models.yaml"
    legacy_payload = {
        "_config_version": 4,
        "paper_trading": {"enabled": True},
        "llm": {
            "providers": {
                "bad-provider": "not-a-dict",
                "9router": {"enabled": False},
                "my_local": {"base_url": "http://127.0.0.1:11434/v1", "timeout_seconds": 60},
                "antigravity": {
                    "profiles": {
                        "default": {"auth_method": "oauth-personal"},
                        "work": {"auth_method": "oauth-business", "gcp_project": "p1", "gcp_location": "us"},
                    }
                },
            },
            "model_catalog": {
                "bad-model": "not-a-dict",
                "orphan-model": {"provider": "unknown_prov"},
                "kr/claude-sonnet-4.5": {"provider": "9router"},
                "claude-opus-5.5": {"provider": "openrouter", "context_window": 256000},
                "custom-free-local": {
                    "provider": "my_local",
                    "model_name": "qwen-custom",
                    "custom": True,
                    "api_key_env": "MY_LOCAL_API_KEY",
                    "cost_tier": "free",
                    "supports_tool_calling": False,
                    "rate_limits": {"rpm": 30, "ignored_extra": 1},
                },
                "bad-env-model": {
                    "provider": "my_local",
                    "api_key_env": "NOT_ALLOWED_NAME",
                },
            },
            "task_roles": {"chat_fast": {"primary": "gemini-3.5-flash-lite"}},
        },
    }
    s_path.write_text(yaml.safe_dump(legacy_payload, sort_keys=False), encoding="utf-8")

    # First run bootstraps from seed_path
    assert materialize_models_catalog(s_path, models_path=m_path, seed_path=get_models_seed_path()) is True
    assert (tmp_path / "settings.yaml.legacy.bak").is_file()
    assert m_path.is_file()
    assert (tmp_path / "models.yaml.good").is_file()

    migrated_s = yaml.safe_load(s_path.read_text(encoding="utf-8"))
    assert migrated_s["_config_version"] == 5
    assert "providers" not in migrated_s["llm"]
    assert "model_catalog" not in migrated_s["llm"]

    doc = ModelCatalogDocument.model_validate(yaml.safe_load(m_path.read_text(encoding="utf-8")))
    assert doc.providers["ninerouter"].enabled is False
    assert doc.providers["my_local"].allow_local_endpoint is True
    assert "work" in doc.providers["antigravity"].profiles
    assert doc.models["custom-free-local"].wire_model == "qwen-custom"
    assert doc.models["custom-free-local"].source == "user"
    assert doc.models["custom-free-local"].api_key_env == "MY_LOCAL_API_KEY"
    assert doc.models["custom-free-local"].pricing.is_free is True
    assert doc.models["custom-free-local"].rate_limits.rpm == 30
    assert doc.models["bad-env-model"].api_key_env is None
    assert "orphan-model" not in doc.models

    # Second run is idempotent
    assert materialize_models_catalog(s_path, models_path=m_path, seed_path=get_models_seed_path()) is False

    # Merging over existing m_path when bak already exists, plus fallback without seed file
    s2 = tmp_path / "settings2.yaml"
    s2.write_text(yaml.safe_dump({"_config_version": 4, "paper_trading": {"enabled": True}}, sort_keys=False))
    assert materialize_models_catalog(s2, models_path=m_path, seed_path=tmp_path / "no_seed.yaml") is True
    # Re-run on s2 with legacy key when settings2.yaml.legacy.bak already exists -> preserves existing backup
    s2.write_text(
        yaml.safe_dump({"_config_version": 4, "llm": {"providers": {}, "model_catalog": {}}}, sort_keys=False)
    )
    assert materialize_models_catalog(s2, models_path=m_path, seed_path=tmp_path / "no_seed.yaml") is True

    # Empty fallback when neither m_path nor seed exists + non-dict llm guard branch
    s3 = tmp_path / "settings3.yaml"
    s3.write_text(yaml.safe_dump({"_config_version": 4, "llm": "not-dict"}, sort_keys=False))
    m3 = tmp_path / "models3.yaml"
    assert materialize_models_catalog(s3, models_path=m3, seed_path=tmp_path / "no_seed.yaml") is True
    doc3 = ModelCatalogDocument.model_validate(yaml.safe_load(m3.read_text(encoding="utf-8")))
    assert doc3.models == {}
