"""Wave 16C tests closing exact residual gaps in _schemas_trading.py and settings.py."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from monika.core import paths as paths_mod
from monika.core.config import _schemas_trading as st_mod
from monika.core.config import catalog_materializer as cm_mod
from monika.core.config import settings as set_mod
from monika.core.models import store as store_mod


def test_schemas_trading_strategy_min_rr_overrides_empty_and_out_of_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _schemas_trading.py: 228->241 (empty dict), 235-237 (out-of-range RR raises ValueError)
    from monika.core.risk import ev_rr_policy as erp_mod

    cfg_empty = st_mod.RiskConfig(strategy_min_rr_overrides={})
    assert cfg_empty.strategy_min_rr_overrides == {}

    monkeypatch.setattr(erp_mod, "EV_RR_ALLOWED_STRATEGIES", frozenset({"connors_rsi2_equity"}))
    with pytest.raises(ValidationError, match="strategy_min_rr_overrides"):
        st_mod.RiskConfig(strategy_min_rr_overrides={"connors_rsi2_equity": 999.0})


def test_settings_isolated_fallback_and_v4_materializer_branches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers settings.py: 69 (isolated_runtime without seed settings.example.yaml),
    # 565->571 (materialize returns False), 567-568 (materialize raises RuntimeError)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    monkeypatch.setattr(paths_mod, "is_packaged_runtime", lambda: True)
    monkeypatch.setattr(set_mod, "get_config_dir", lambda: cfg_dir)
    monkeypatch.setattr(set_mod, "get_config_seed_dir", lambda: seed_dir)
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path))
    resolved = set_mod.resolve_config_path()
    assert resolved.endswith("settings.example.yaml")

    # v4 settings file triggering materialize_models_catalog -> False (565->571) and RuntimeError (567-568)
    v4_yaml = tmp_path / "v4_settings.yaml"
    v4_yaml.write_text(
        "_config_version: 4\n"
        "paper_trading:\n"
        "  enabled: true\n"
        "  initial_balance: 10000\n"
        "llm:\n"
        "  providers:\n"
        "    gemini:\n"
        "      enabled: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cm_mod, "materialize_models_catalog", lambda _p: False)
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: SimpleNamespace(reload_active=lambda: None)),
    )
    loaded1 = set_mod.load_settings(str(v4_yaml))
    assert isinstance(loaded1, dict)

    def _boom(_p: object) -> bool:
        raise RuntimeError("mat fail")

    monkeypatch.setattr(cm_mod, "materialize_models_catalog", _boom)
    loaded2 = set_mod.load_settings(str(v4_yaml))
    assert isinstance(loaded2, dict)
