"""Unit tests for shared UDMC provider config, credentials, streaming, and async closer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from monika.core.models.schema import ModelCatalogDocument, ModelSpec, ProviderSpec, StreamingConfigSpec
from monika.core.models.store import ModelCatalogStore
from monika.infrastructure.providers.base.config_resolver import (
    _PENDING_CLOSE_TASKS,
    resolve_catalog_api_key,
    resolve_catalog_model_spec,
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
    resolve_provider_stream_config,
    resolve_streaming_enabled,
    schedule_async_client_close,
)


def _setup_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelCatalogStore:
    doc = ModelCatalogDocument(
        providers={
            "anthropic": ProviderSpec(
                id="anthropic",
                display_name="Anthropic",
                base_url="https://api.anthropic.com",
                api_key_env="ANTHROPIC_API_KEY",
                streaming=StreamingConfigSpec(enabled=True, idle_timeout_seconds=90.0),
            ),
            "ninerouter": ProviderSpec(
                id="ninerouter",
                display_name="9Router",
                base_url="http://127.0.0.1:20128/v1",
                allow_local_endpoint=True,
                model_aliases={"claude-sonnet": "kr/claude-sonnet"},
            ),
        },
        models={
            "claude-sonnet": ModelSpec(
                id="claude-sonnet",
                provider="anthropic",
                wire_model="claude-sonnet-4-5",
            )
        },
    )
    m_path = tmp_path / "models.yaml"
    m_path.write_text(yaml.safe_dump(doc.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    store = ModelCatalogStore(models_path=m_path, seed_path=tmp_path / "seed.yaml")
    monkeypatch.setattr(ModelCatalogStore, "get_instance", classmethod(lambda cls: store))
    return store


def test_provider_runtime_config_and_key_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_store(tmp_path, monkeypatch)

    # Candidate resolution skips empty strings & merges dict overrides
    cfg = resolve_provider_runtime_config(
        {
            "llm": {
                "providers": {
                    "ninerouter": {
                        "streaming": {"idle_timeout_seconds": 42.0},
                        "extra_map": {"k": "v"},
                        "timeout_seconds": 77,
                    },
                    "9router": "not-a-mapping",
                },
                "9router": {
                    "extra_map": {"k2": "v2"},
                    "custom_scalar": "ok",
                },
            }
        },
        "9router",
        "",
        "claude-agent",
    )
    assert cfg["streaming"]["idle_timeout_seconds"] == 42.0
    assert cfg["extra_map"] == {"k": "v", "k2": "v2"}
    assert cfg["timeout_seconds"] == 77
    assert cfg["custom_scalar"] == "ok"

    # Unknown provider & non-mapping settings branches
    assert resolve_provider_runtime_config(None, "unknown_prov") == {}
    assert resolve_provider_runtime_config({"llm": "bad"}, "unknown_prov") == {}
    assert resolve_provider_runtime_config({"llm": {"providers": "bad"}}, "unknown_prov") == {}

    # API key precedence: explicit -> vault/env -> cfg["api_key"] -> None
    assert resolve_catalog_api_key("anthropic", explicit_key="  sk-direct  ") == "sk-direct"

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  sk-from-env  ")
    with patch("monika.infrastructure.providers.base.config_resolver.vault.get_secret", return_value=None):
        assert resolve_catalog_api_key("anthropic", explicit_key="  ") == "sk-from-env"

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with patch("monika.infrastructure.providers.base.config_resolver.vault.get_secret", return_value=None):
        assert (
            resolve_catalog_api_key(
                "anthropic",
                settings={"llm": {"anthropic": {"api_key": "  sk-cfg  "}}},
                fallback_envs=("ANTHROPIC_API_KEY", "ALT_KEY"),
            )
            == "sk-cfg"
        )
        assert (
            resolve_catalog_api_key(
                "anthropic",
                settings={"llm": {"anthropic": {"api_key": "   "}}},
            )
            is None
        )


def test_model_spec_wire_and_streaming_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_store(tmp_path, monkeypatch)

    assert resolve_catalog_model_spec("   ") is None
    spec = resolve_catalog_model_spec("claude-sonnet")
    assert spec is not None and spec.wire_model == "claude-sonnet-4-5"

    assert resolve_catalog_wire_model("ninerouter", "claude-sonnet") == "kr/claude-sonnet"
    assert resolve_catalog_wire_model("unknown", "", default_model="fallback-m") == "fallback-m"

    sc = resolve_provider_stream_config(
        {"llm": {"anthropic": {"streaming": {"first_chunk_timeout_seconds": 55.0}}}},
        "anthropic",
    )
    assert sc.idle_timeout == 90.0
    assert sc.first_chunk_timeout == 55.0

    # Non-mapping streaming override falls back safely to defaults
    sc_bad = resolve_provider_stream_config(
        {"llm": {"unknown": {"streaming": "not-a-dict"}}},
        "unknown",
        default_idle=11.0,
    )
    assert sc_bad.idle_timeout == 11.0

    # Streaming enabled precedence
    assert resolve_streaming_enabled(None, "anthropic") is False
    assert (
        resolve_streaming_enabled({"llm": {"providers": {"anthropic": {"streaming": {"enabled": False}}}}}, "anthropic")
        is False
    )
    assert (
        resolve_streaming_enabled(
            {"llm": {"providers": {"anthropic": "not-dict"}, "anthropic": {"streaming": {"enabled": False}}}},
            "anthropic",
        )
        is False
    )
    assert resolve_streaming_enabled({}, "anthropic") is False
    assert resolve_streaming_enabled({"llm": {"other": 1}}, "anthropic") is True
    assert resolve_streaming_enabled({"llm": {"unknown": {"streaming": "bad"}}}, "unknown") is True


def test_schedule_async_client_close_edge_cases() -> None:
    # No-op cases without event loop
    schedule_async_client_close(None)
    schedule_async_client_close(SimpleNamespace(close="not-callable"))
    schedule_async_client_close(SimpleNamespace(close=lambda: None))

    async def _run() -> None:
        closed = False

        async def _ok_close() -> None:
            nonlocal closed
            closed = True

        async def _boom_close() -> None:
            raise RuntimeError("boom")

        async def _slow_close() -> None:
            await asyncio.sleep(10)

        def _sync_raise() -> None:
            raise ValueError("sync fail")

        schedule_async_client_close(SimpleNamespace(close=lambda: None))
        schedule_async_client_close(SimpleNamespace(close=_sync_raise))
        schedule_async_client_close(SimpleNamespace(close=_ok_close))
        schedule_async_client_close(SimpleNamespace(close=_boom_close))
        schedule_async_client_close(SimpleNamespace(close=_slow_close))

        await asyncio.sleep(0.05)
        for pending in list(_PENDING_CLOSE_TASKS):
            pending.cancel()
        if _PENDING_CLOSE_TASKS:
            await asyncio.gather(*list(_PENDING_CLOSE_TASKS), return_exceptions=True)

        assert closed is True
        assert len(_PENDING_CLOSE_TASKS) == 0

    asyncio.run(_run())
