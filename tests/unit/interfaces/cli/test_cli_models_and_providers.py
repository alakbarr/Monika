"""Unit & integration tests for CLI models/providers, ProfileManager, Wizard probes, and Chat REPL aliases."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import aiohttp
import pytest
import yaml
from rich.console import Console

from monika.core.models.schema import (
    CapabilitiesSpec,
    DiscoveredCatalogDocument,
    DiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    PricingSpec,
    ProviderDiscoveryRecord,
    ProviderSpec,
)
from monika.core.models.store import ModelCatalogStore
from monika.interfaces.cli.chat.commands import _load_model_aliases
from monika.interfaces.cli.commands import models_ctrl
from monika.interfaces.cli.commands.parser import parse_args
from monika.interfaces.cli.profile_manager import ProfileManager
from monika.interfaces.cli.wizard import probes as wizard_probes


def _seed_isolated_catalog(tmp_path: Path) -> tuple[Path, Path]:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    settings_path = cfg_dir / "settings.yaml"
    models_path = cfg_dir / "models.yaml"
    discovery_path = cfg_dir / "discovered_catalog.json"

    doc = ModelCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderSpec(
                id="openrouter",
                display_name="OpenRouter",
                kind="router",
                protocol="openai_chat",
                enabled=True,
                base_url="https://openrouter.ai/api/v1",
                auth_mode="api_key",
                api_key_env="OPENROUTER_API_KEY",
            ),
            "mistral": ProviderSpec(
                id="mistral",
                display_name="Mistral Custom",
                kind="direct",
                protocol="openai_chat",
                enabled=True,
                base_url="https://api.mistral.ai/v1",
                auth_mode="api_key",
                api_key_env="MISTRAL_API_KEY",
            ),
            "empty_prov": ProviderSpec(
                id="empty_prov",
                display_name="Empty Active Provider",
                kind="direct",
                protocol="openai_chat",
                enabled=True,
                base_url="https://api.empty.example/v1",
                auth_mode="api_key",
                api_key_env="EMPTY_PROV_API_KEY",
            ),
        },
        models={
            "deepseek/deepseek-r1:free": ModelSpec(
                id="deepseek/deepseek-r1:free",
                provider="openrouter",
                wire_model="deepseek/deepseek-r1:free",
                display_name="DeepSeek R1 Free",
                aliases=["dsr1"],
                cost_tier="free",
                tier1_corroborated=True,
                capabilities=CapabilitiesSpec(context_window=65536, max_output_tokens=8192),
                pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                status="active",
                tags=["deep", "free"],
            ),
            "mistral-small-latest": ModelSpec(
                id="mistral-small-latest",
                provider="mistral",
                wire_model="mistral-small-latest",
                display_name="Mistral Small",
                cost_tier="cheap",
                capabilities=CapabilitiesSpec(context_window=32768, max_output_tokens=8192),
                pricing=PricingSpec(is_free=False, input_per_1m=0.1, output_per_1m=0.3),
                status="active",
                tags=["fast"],
            ),
            "obsolete-model": ModelSpec(
                id="obsolete-model",
                provider="openrouter",
                wire_model="obsolete-model",
                status="deprecated",
                tags=["medium"],
            ),
        },
    )
    disc_doc = DiscoveredCatalogDocument(
        schema_version=1,
        providers={
            "openrouter": ProviderDiscoveryRecord(
                status="ok",
                models=[
                    DiscoveredModelEntry(
                        id="deepseek/deepseek-r1:free",
                        provider="openrouter",
                        wire_model="deepseek/deepseek-r1:free",
                        pricing=PricingSpec(is_free=True, free_tier_eligible=True, billing_mode="free"),
                    )
                ],
            )
        },
    )
    models_path.write_text(
        yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8"
    )
    discovery_path.write_text(
        json.dumps(disc_doc.model_dump(mode="json", exclude_none=True), indent=2), encoding="utf-8"
    )
    settings_path.write_text(
        yaml.safe_dump(
            {
                "llm": {
                    "task_roles": {
                        "chat_fast": {"primary": "mistral-small-latest", "max_tokens": 8192},
                        "chat_medium": {"primary": "obsolete-model", "max_tokens": 8192},
                        "chat_deep": {"primary": "deepseek/deepseek-r1:free", "max_tokens": 8192},
                    }
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return settings_path, models_path


@pytest.fixture
def isolated_udmc(tmp_path: Path) -> tuple[Path, Path]:
    settings_path, models_path = _seed_isolated_catalog(tmp_path)
    store = ModelCatalogStore.get_instance()
    store.configure_paths(
        models_path=models_path,
        seed_path=models_path,
        discovery_path=tmp_path / "config" / "discovered_catalog.json",
    )
    store.reload_active()
    store.reload_discovery()
    try:
        yield settings_path, models_path
    finally:
        store.clear_path_overrides()
        store.reload_active()


class _FakeHttpResp:
    def __init__(self, status: int, body: Any = None, *, raw_text: str = "", bad_json: bool = False) -> None:
        self.status = status
        self._body = body
        self._raw_text = raw_text
        self._bad_json = bad_json

    async def json(self) -> Any:
        if self._bad_json:
            raise ValueError("invalid json")
        return self._body

    async def text(self) -> str:
        return self._raw_text

    async def __aenter__(self) -> _FakeHttpResp:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


def _patch_aiohttp(monkeypatch: pytest.MonkeyPatch, responder: Any) -> None:
    class _FakeSession:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        def request(self, method: str, url: str, json: Any = None) -> _FakeHttpResp:
            res = responder(method, url, json)
            if isinstance(res, BaseException):
                raise res
            return res

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", _FakeSession)


def _patch_console(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    buf = io.StringIO()
    con = Console(file=buf, force_terminal=False, width=120)
    monkeypatch.setattr(models_ctrl.cli_main, "get_console", lambda: con)
    return buf


@pytest.mark.asyncio
async def test_cli_models_and_providers_parser_and_online_paths(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_udmc: tuple[Path, Path],
) -> None:
    settings_path, _ = isolated_udmc
    _patch_console(monkeypatch)
    monkeypatch.setattr(models_ctrl, "silence_cli_console_logs", lambda: None)

    parsed_list = parse_args(
        ["models", "list", "--provider", "openrouter", "--tag", "free", "--status", "active", "-q", "r1", "--json"]
    )
    assert parsed_list.command == "models" and parsed_list.models_action == "list"
    assert (
        parse_args(["providers", "add", "my_router", "--kind", "router", "--protocol", "openai_chat"]).providers_action
        == "add"
    )

    def ok_api(method: str, url: str, body: Any) -> _FakeHttpResp:
        if "/config/models?" in url or url.endswith("/config/models") and method == "GET":
            return _FakeHttpResp(
                200,
                {
                    "models": [
                        {
                            "id": "deepseek/deepseek-r1:free",
                            "provider": "openrouter",
                            "capabilities": {"context_window": 65536},
                            "pricing": {"is_free": True},
                            "status": "active",
                        }
                    ]
                },
            )
        if method in ("POST", "PUT", "DELETE") and "/config/models" in url and not url.endswith(("/discover", "/test")):
            return _FakeHttpResp(200, {"status": "success"})
        if url.endswith("/config/models/discover"):
            return _FakeHttpResp(200, {"providers": {"openrouter": {"models": [{"id": "m1"}]}}})
        if url.endswith("/config/models/test"):
            return _FakeHttpResp(200, {"ok": True, "latency_ms": 42})
        if "/config/task-roles/" in url:
            return _FakeHttpResp(200, {"status": "success"})
        if url.endswith("/config/providers") and method == "GET":
            return _FakeHttpResp(
                200,
                {
                    "providers": [
                        {
                            "id": "openrouter",
                            "kind": "router",
                            "protocol": "openai_chat",
                            "model_count": 2,
                            "enabled": True,
                        }
                    ]
                },
            )
        if "/config/providers/" in url and url.endswith("/test"):
            return _FakeHttpResp(200, {"ok": True, "probe_status": "ok"})
        return _FakeHttpResp(200, {"status": "success"})

    _patch_aiohttp(monkeypatch, ok_api)
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "list", "--provider", "openrouter", "--json", "--config", str(settings_path)])
        )
        == 0
    )
    assert "deepseek/deepseek-r1:free" in json.loads(capsys.readouterr().out)["models"][0]["id"]

    assert (
        await models_ctrl._cmd_models(
            parse_args(
                [
                    "models",
                    "add",
                    "new-m",
                    "--provider",
                    "openrouter",
                    "--wire-model",
                    "org/new-m",
                    "--name",
                    "NewM",
                    "--ctx",
                    "32768",
                    "--max-out",
                    "4096",
                    "--input-cost",
                    "1.0",
                    "--output-cost",
                    "2.0",
                    "--free",
                    "--thinking",
                    "high",
                    "--tags",
                    "fast,coding",
                    "--aliases",
                    "nm",
                    "--base-url",
                    "https://openrouter.ai/api/v1",
                    "--api-key-env",
                    "OPENROUTER_API_KEY",
                ]
            )
        )
        == 0
    )
    assert await models_ctrl._cmd_models(parse_args(["models", "edit", "new-m", "--paid", "--deprecated"])) == 0
    assert await models_ctrl._cmd_models(parse_args(["models", "edit", "new-m", "--active"])) == 0
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "remove", "new-m", "--replace-with", "deepseek/deepseek-r1:free"])
        )
        == 0
    )
    assert await models_ctrl._cmd_models(parse_args(["models", "sync", "--provider", "openrouter"])) == 0
    assert await models_ctrl._cmd_models(parse_args(["models", "test", "new-m"])) == 0
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "assign", "chat_fast", "deepseek/deepseek-r1:free", "--slot", "primary"])
        )
        == 0
    )
    assert await models_ctrl._cmd_providers(parse_args(["providers", "list"])) == 0
    assert (
        await models_ctrl._cmd_providers(
            parse_args(
                [
                    "providers",
                    "add",
                    "xprov",
                    "--kind",
                    "router",
                    "--protocol",
                    "openai_chat",
                    "--base-url",
                    "https://example.com/v1",
                    "--api-key-env",
                    "X_API_KEY",
                    "--discovery-url",
                    "https://example.com/v1/models",
                    "--allow-local",
                    "--disabled",
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_providers(parse_args(["providers", "edit", "xprov", "--name", "XProv", "--enabled"]))
        == 0
    )
    assert await models_ctrl._cmd_providers(parse_args(["providers", "remove", "xprov", "--force-cascade"])) == 0
    assert await models_ctrl._cmd_providers(parse_args(["providers", "test", "openrouter"])) == 0

    def fail_api(method: str, url: str, body: Any) -> _FakeHttpResp:
        if url.endswith("/config/models/test"):
            return _FakeHttpResp(200, {"ok": False, "latency_ms": 99})
        return _FakeHttpResp(409, bad_json=True, raw_text="conflict error text")

    _patch_aiohttp(monkeypatch, fail_api)
    assert await models_ctrl._cmd_models(parse_args(["models", "add", "bad", "--provider", "openrouter"])) == 1
    assert await models_ctrl._cmd_models(parse_args(["models", "remove", "bad"])) == 1
    assert await models_ctrl._cmd_models(parse_args(["models", "sync"])) == 1
    assert await models_ctrl._cmd_models(parse_args(["models", "test", "bad"])) == 1
    assert await models_ctrl._cmd_models(parse_args(["models", "assign", "chat_fast", "bad"])) == 1
    assert await models_ctrl._cmd_providers(parse_args(["providers", "add", "p1"])) == 1
    assert await models_ctrl._cmd_providers(parse_args(["providers", "remove", "p1"])) == 1
    assert await models_ctrl._cmd_providers(parse_args(["providers", "test", "p1"])) == 1


@pytest.mark.asyncio
async def test_cli_models_and_providers_offline_fallback_and_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    isolated_udmc: tuple[Path, Path],
) -> None:
    settings_path, _ = isolated_udmc
    buf = _patch_console(monkeypatch)
    monkeypatch.setattr(models_ctrl, "silence_cli_console_logs", lambda: None)
    _patch_aiohttp(monkeypatch, lambda m, u, b: aiohttp.ClientError("daemon offline"))

    assert (
        models_ctrl._build_model_upsert_payload(SimpleNamespace(default_thinking="none", paid=True), model_id="m")[
            "reasoning"
        ]["supported"]
        is False
    )
    assert await models_ctrl._cmd_models(parse_args(["models", "list", "--config", str(settings_path)])) == 0
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "show", "deepseek/deepseek-r1:free", "--config", str(settings_path), "--json"])
        )
        == 0
    )
    capsys.readouterr()
    assert (
        await models_ctrl._cmd_models(parse_args(["models", "show", "missing-id", "--config", str(settings_path)])) == 1
    )

    assert (
        await models_ctrl._cmd_models(
            parse_args(
                [
                    "models",
                    "add",
                    "cli-new-model",
                    "--provider",
                    "openrouter",
                    "--name",
                    "CLI New",
                    "--ctx",
                    "64000",
                    "--max-out",
                    "4096",
                    "--input-cost",
                    "0.2",
                    "--output-cost",
                    "0.8",
                    "--tags",
                    "medium",
                    "--aliases",
                    "cnm",
                    "--thinking",
                    "low",
                    "--base-url",
                    "https://openrouter.ai/api/v1",
                    "--api-key-env",
                    "OPENROUTER_API_KEY",
                    "--cost-tier",
                    "cheap",
                    "--config",
                    str(settings_path),
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "edit", "cli-new-model", "--deprecated", "--config", str(settings_path)])
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "edit", "cli-new-model", "--active", "--config", str(settings_path)])
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(parse_args(["models", "edit", "nonexistent", "--config", str(settings_path)]))
        == 1
    )

    # Conflict on bound model, then atomic replace-with
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "remove", "obsolete-model", "--config", str(settings_path)])
        )
        == 1
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(
                [
                    "models",
                    "remove",
                    "obsolete-model",
                    "--replace-with",
                    "cli-new-model",
                    "--config",
                    str(settings_path),
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(
                ["models", "assign", "chat_fast", "cli-new-model", "--slot", "primary", "--config", str(settings_path)]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "assign", "chat_fast", "missing", "--config", str(settings_path)])
        )
        == 1
    )

    async def _disc_all(*, provider_ids: Any = None, include_cli: bool = True, timeout: float = 15.0) -> dict[str, Any]:
        from monika.domain.ports.model_discovery_port import ProviderDiscoveryResult

        return {"openrouter": ProviderDiscoveryResult(provider_id="openrouter", status="ok", models=[])}

    async def _probe(model_id: str, *, provider_id: Any = None, timeout: float = 15.0) -> Any:
        from monika.domain.ports.model_discovery_port import ModelProbeResult

        ok = model_id != "fail-probe"
        return ModelProbeResult(
            ok=ok,
            model_id=model_id,
            provider_id="openrouter",
            wire_model=model_id,
            latency_ms=11,
            error=None if ok else "boom",
        )

    monkeypatch.setattr(models_ctrl, "ensure_infra_ports_registered", lambda: None)
    monkeypatch.setattr(models_ctrl.ModelCatalogService, "probe_model_live", staticmethod(_probe))
    fake_disc_mod = models_ctrl.ModelCatalogService
    orig_sync = fake_disc_mod.sync_providers
    monkeypatch.setattr(
        fake_disc_mod,
        "sync_providers",
        classmethod(lambda cls, **kw: orig_sync(discovery_port=SimpleNamespace(discover_all=_disc_all), **kw)),
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "sync", "--provider", "openrouter", "--config", str(settings_path)])
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(parse_args(["models", "test", "cli-new-model", "--config", str(settings_path)]))
        == 0
    )
    assert (
        await models_ctrl._cmd_models(parse_args(["models", "test", "fail-probe", "--config", str(settings_path)])) == 1
    )
    assert await models_ctrl._cmd_models(SimpleNamespace(models_action="bogus")) == 2

    # Offline providers list/add/edit/remove/test
    assert await models_ctrl._cmd_providers(parse_args(["providers", "list", "--config", str(settings_path)])) == 0
    assert (
        await models_ctrl._cmd_providers(
            parse_args(
                [
                    "providers",
                    "add",
                    "local_ollama",
                    "--kind",
                    "local",
                    "--protocol",
                    "openai_chat",
                    "--auth-mode",
                    "none",
                    "--base-url",
                    "http://127.0.0.1:11434/v1",
                    "--allow-local",
                    "--config",
                    str(settings_path),
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(
                [
                    "providers",
                    "edit",
                    "local_ollama",
                    "--name",
                    "Local Ollama 2",
                    "--disabled",
                    "--config",
                    str(settings_path),
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(["providers", "edit", "no_such_prov", "--config", str(settings_path)])
        )
        == 1
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(["providers", "test", "openrouter", "--config", str(settings_path)])
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(["providers", "test", "no_such_prov", "--config", str(settings_path)])
        )
        == 1
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(["providers", "remove", "local_ollama", "--force-cascade", "--config", str(settings_path)])
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_providers(
            parse_args(["providers", "remove", "no_such_prov", "--config", str(settings_path)])
        )
        == 1
    )
    assert await models_ctrl._cmd_providers(SimpleNamespace(providers_action="bogus")) == 2
    assert buf.getvalue() != ""
    assert models_ctrl._split_csv("") == []
    assert "pricing" not in models_ctrl._build_model_upsert_payload(SimpleNamespace(), model_id="m_empty")
    assert (
        models_ctrl._build_provider_payload(SimpleNamespace(display_name="Explicit Prov"), provider_id="exp")[
            "display_name"
        ]
        == "Explicit Prov"
    )
    assert (
        models_ctrl._build_provider_payload(
            SimpleNamespace(display_name=None),
            provider_id="p_saved",
            existing={"id": "p_saved", "display_name": "Saved"},
        )["display_name"]
        == "Saved"
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(
                [
                    "models",
                    "add",
                    "cli-free-wire",
                    "--provider",
                    "openrouter",
                    "--wire-model",
                    "org/cli-free-wire",
                    "--free",
                    "--tags",
                    "",
                    "--config",
                    str(settings_path),
                ]
            )
        )
        == 0
    )
    assert (
        await models_ctrl._cmd_models(
            parse_args(["models", "edit", "cli-free-wire", "--name", "Renamed Only", "--config", str(settings_path)])
        )
        == 0
    )

    # Test non-list router payload fallback in _try_api_request + separate store sibling resolution
    _patch_aiohttp(monkeypatch, lambda m, u, b: _FakeHttpResp(200, ["list_item"]))
    reached, code, data = await models_ctrl._try_api_request(
        SimpleNamespace(url="http://localhost:8000", token="t"), "GET", "/x"
    )
    assert reached and code == 200 and data == {"data": ["list_item"]}
    alt_cfg = settings_path.parent.parent / "alt" / "settings.yaml"
    alt_cfg.parent.mkdir(parents=True, exist_ok=True)
    s_alt, p_alt = models_ctrl._resolve_store_and_settings(SimpleNamespace(config=str(alt_cfg)))
    assert p_alt == alt_cfg.resolve() and s_alt is not ModelCatalogStore.get_instance()
    default_store, _ = models_ctrl._resolve_store_and_settings(SimpleNamespace(config=None))
    assert default_store is not None


def test_profile_manager_wizard_probes_and_repl_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_udmc: tuple[Path, Path],
) -> None:
    settings_path, models_path = isolated_udmc
    repo_root = tmp_path

    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: str(repo_root))
    monkeypatch.setattr("monika.core.models.store.ModelCatalogStore.resolve_active_path", lambda self: models_path)
    pm = ProfileManager(root_dir=str(repo_root / "profiles"))

    pdir = pm.create_profile("alpha")
    assert (Path(pdir) / "models.yaml").is_file()
    pdir2 = pm.create_profile("beta", clone_from="alpha")
    assert (Path(pdir2) / "models.yaml").is_file()

    infos = pm.list_profiles()
    assert any(p.name == "alpha" and p.has_models for p in infos)

    assert pm.get_models_catalog_path_for_active() is None
    pm.set_active_profile("alpha")
    assert Path(pm.get_models_catalog_path_for_active() or "").name == "models.yaml"
    (Path(pdir) / "models.yaml").unlink()
    assert pm.get_models_catalog_path_for_active() is None

    zip_out = tmp_path / "default_export.zip"
    pm.export_profile("default", str(zip_out))
    with ZipFile(zip_out) as zf:
        assert "models.yaml" in zf.namelist()

    # Wizard probes: dynamic MISTRAL_API_KEY makes llm healthy & tests OpenAI-compat provider
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-mistral-valid")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///test.db")
    assert wizard_probes.get_missing_setup_items()["llm"] is False

    import openai as openai_mod

    called: list[dict[str, Any]] = []

    class _FakeOpenAI:
        def __init__(self, **kw: Any) -> None:
            called.append(kw)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **ckw: called.append(ckw)))

    monkeypatch.setattr(openai_mod, "OpenAI", _FakeOpenAI)
    assert wizard_probes.test_llm_connection("mistral", "sk-mistral-valid") is True
    assert any(item.get("model") == "mistral-small-latest" for item in called)
    assert wizard_probes.test_llm_connection("nonexistent_provider", "k") is False

    # Dynamic UDMC provider enabled with no active models fails closed cleanly + store exception fallback
    assert wizard_probes.test_llm_connection("empty_prov", "sk-empty") is False
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.core.models.store.ModelCatalogStore.get_instance",
            lambda: (_ for _ in ()).throw(RuntimeError("store_err")),
        )
        assert wizard_probes.get_missing_setup_items()["llm"] is True

    # Chat REPL _load_model_aliases derives dynamically from UDMC
    aliases = _load_model_aliases()
    assert "fast" in aliases
    assert aliases.get("dsr1") == "deepseek/deepseek-r1:free"
