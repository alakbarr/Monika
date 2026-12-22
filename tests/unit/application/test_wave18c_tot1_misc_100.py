"""Wave 18C tests closing exact tot=1 branches in confidence_calibrator, _custom_profile_bridge, profile_applicator, schemas, mt5 primitives, and llmlingua_compressor."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from monika.application.calibration import confidence_calibrator as cc_mod
from monika.core.config import _custom_profile_bridge as cpb_mod
from monika.core.config import profile_applicator as pa_mod
from monika.core.config import schemas as sch_mod
from monika.core.native import rust_bridge
from monika.infrastructure.brokers.mt5 import primitives as mt5_prim_mod
from monika.infrastructure.llm import llmlingua_compressor as llmc_mod


def test_confidence_calibrator_max_iter_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers confidence_calibrator.py: 91->120 (max_iter=0 skips loop)
    monkeypatch.setattr(rust_bridge, "fit_platt_scaling_f64", lambda *_a, **_k: None)
    a, b = cc_mod.fit_platt_scaling([0.1, 0.2, 0.7, 0.8, 0.9], [0, 0, 1, 1, 1], max_iter=0)
    assert a == 0.0 and isinstance(b, float)


def test_custom_profile_bridge_skips_builtin_alias_collision(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _custom_profile_bridge.py: 67->65 (norm_alias in builtin_aliases)
    monkeypatch.setattr(cpb_mod, "load_custom_profiles", lambda: {"my_prof": SimpleNamespace()})
    monkeypatch.setattr(
        cpb_mod,
        "custom_spec_to_profile_spec",
        lambda cspec, _cls: SimpleNamespace(aliases=("taken", "")),
    )
    specs, aliases = cpb_mod.load_custom_profile_map(object, {"taken": "builtin_one"})
    assert "my_prof" in specs and "taken" not in aliases


def test_profile_applicator_model_matches_provider_none_pspec() -> None:
    # Covers profile_applicator.py: 186->191 (pspec is None)
    spec = SimpleNamespace(id="unknown-model-xyz", provider="alpha", provider_wire_models={})
    assert pa_mod._model_matches_provider(spec, "beta", None) is False


def test_config_schemas_validate_empty_orchestrator() -> None:
    # Covers core/config/schemas.py: 243->245 (self.autonomous_orchestrator empty/None)
    cfg = sch_mod.TradingAgentConfig.model_validate({})
    assert cfg is not None


def test_mt5_primitives_is_connected_without_terminal_info(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mt5/primitives.py: 144->148 (terminal_info not callable)
    fake_mt5 = SimpleNamespace(account_info=lambda: SimpleNamespace(login=1, trade_mode=0))
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    assert mt5_prim_mod._is_connected() is True


def test_llmlingua_compressor_cuda_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers llmlingua_compressor.py: 62->78 (torch.cuda.is_available() is False)
    fake_torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(llmc_mod.AdaptiveLLMLinguaCompressor, "_device", None)
    dev = llmc_mod.AdaptiveLLMLinguaCompressor.detect_device()
    assert dev == "cpu"
