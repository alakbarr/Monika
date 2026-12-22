"""Wave 15G tests closing exact residual gaps in interfaces/cli/wizard/runner.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.core.config import atomic_writer as aw_mod
from monika.core.config import env_file_manager as efm_mod
from monika.core.models import store as store_mod
from monika.core import paths as paths_mod
from monika.interfaces.cli.wizard import runner as run_mod


def test_wizard_runner_udmc_extra_provider_and_exception(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers runner.py: 214-219 (extra provider from ModelCatalogStore + caught RuntimeError)
    monkeypatch.setattr(run_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(run_mod, "get_missing_setup_items", lambda: {})
    monkeypatch.setattr(run_mod, "step_broker", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod, "step_db", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod, "step_llm", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod, "step_risk", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod, "step_paper", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod, "step_telegram", lambda **kw: (7, {}))
    monkeypatch.setattr(run_mod.Prompt, "ask", lambda *_a, **_k: "1")
    monkeypatch.setattr(aw_mod.AtomicConfigWriter, "update_in_place", staticmethod(lambda *_a, **_k: None))
    monkeypatch.setattr(efm_mod.EnvFileManager, "get_active_env_path", staticmethod(lambda: tmp_path / ".env"))
    monkeypatch.setattr(efm_mod.EnvFileManager, "update_env_values", staticmethod(lambda *_a, **_k: True))
    monkeypatch.setattr(paths_mod, "get_repo_root", lambda: tmp_path)
    monkeypatch.setenv("EXTRA_UDMC_KEY", "secret-val")

    pspec = SimpleNamespace(enabled=True, api_key_env="EXTRA_UDMC_KEY", display_name="ExtraLLM")
    fake_store = SimpleNamespace(get_snapshot=lambda: SimpleNamespace(provider_index={"extra": pspec}))
    monkeypatch.setattr(store_mod.ModelCatalogStore, "get_instance", classmethod(lambda _cls: fake_store))

    wiz = run_mod.SetupWizard(settings_path=str(tmp_path / "settings.yaml"))
    assert wiz.run_wizard(section="llm", quick=False) is True

    # Exception branch (216-219)
    def _boom(_cls: object) -> object:
        raise RuntimeError("catalog offline")

    monkeypatch.setattr(store_mod.ModelCatalogStore, "get_instance", classmethod(_boom))
    assert wiz.run_wizard(section="llm", quick=False) is True
