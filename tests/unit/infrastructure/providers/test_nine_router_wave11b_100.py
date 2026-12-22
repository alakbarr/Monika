"""Wave 11B tests closing edge coverage gaps in nine_router_provider.py."""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

from monika.infrastructure.providers import nine_router_provider as nr_mod


def test_nine_router_provider_alias_and_win32_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    assert nr_mod.normalize_9router_model_name("") == ""
    assert nr_mod.normalize_9router_model_name("9router/   ") == ""

    # Empty target free-check (161) and catalog free id check (166)
    prov = nr_mod.NineRouterProvider(api_key="k", model="")
    monkeypatch.setattr(nr_mod, "resolve_catalog_model_spec", lambda *_a, **_k: None)
    assert prov.is_model_free("") is False
    with monkeypatch.context() as mp:
        mp.setattr(nr_mod, "get_9router_free_model_ids", lambda: frozenset({"free-one"}))
        assert prov.is_model_free("free-one") is True

    # Catalog snapshot with alias hit and wire_model (70->75, 73, 80)
    snap = SimpleNamespace(
        provider_index={
            "ninerouter": SimpleNamespace(
                model_aliases={"myalias": "wire-target"},
            )
        },
        model_index={
            "bareid": SimpleNamespace(provider="ninerouter", wire_model="wire-bare"),
        },
        document=SimpleNamespace(
            models={
                "m1": SimpleNamespace(
                    provider="ninerouter",
                    provider_wire_models={},
                    pricing=SimpleNamespace(is_free=True),
                    wire_model="wire-free",
                )
            }
        ),
    )
    monkeypatch.setattr(nr_mod.ModelCatalogStore, "get_instance", lambda: SimpleNamespace(get_snapshot=lambda: snap))
    assert nr_mod.normalize_9router_model_name("myalias") == "wire-target"
    assert nr_mod.normalize_9router_model_name("bareid") == "wire-bare"
    assert "wire-free" in nr_mod.get_9router_free_model_ids()

    # os.name == "nt" spawn branch (290-292)
    import shutil

    popen_calls: list[list[str]] = []
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(shutil, "which", lambda _cmd: "9router.exe")
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **_kw: popen_calls.append(list(cmd)) or SimpleNamespace(pid=1))
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    assert nr_mod._spawn_9router_process() is True
    assert len(popen_calls) == 1
