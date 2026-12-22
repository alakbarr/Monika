"""Wave 16C tests closing exact residual gaps in _cppi_sizing_hook.py and _sizing_core.py."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.domain.risk import _cppi_sizing_hook as cppi_mod
from monika.domain.risk import _sizing_core as sc_mod


@pytest.mark.asyncio
async def test_cppi_sizing_hook_vix3m_term_structure_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _cppi_sizing_hook.py: 250->266, 255->266, 257->259, 260->266, 274->277
    from monika.domain import ports as ports_mod
    from monika.domain.risk import selective_vix_shield as svs_mod

    monkeypatch.setattr(cppi_mod, "apply_readonly_cppi_sizing", AsyncMock(return_value=(1.0, 2.0, {})))
    monkeypatch.setattr(svs_mod, "evaluate_selective_vix_shield", lambda **_k: (1.0, "ok"))

    base_kw: dict[str, object] = {
        "sizer": SimpleNamespace(),
        "session": SimpleNamespace(),
        "symbol": "US500",
        "direction": "buy",
        "entry_price": 5000.0,
        "account_equity": 10000.0,
        "risk_pct": 1.0,
        "base_risk_pct": 1.0,
        "risk_ceiling": 2.0,
        "risk_cfg": {"selective_vix_shield": {"enabled": True}},
        "settings_dict": {},
        "as_of": None,
        "is_paper": True,
        "is_backtest_run": False,
        "enforce_ceiling": True,
        "deterministic_quant": True,
        "source_strategy_id": "index_ibs_pullback",
        "vix_level": None,
        "vix3m_level": None,
        "vix3m_trading_days_age": None,
    }
    # Case 1: repo is None (255->266) and shield_mult == 1.0 (274->277)
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: None)
    r1 = await cppi_mod.resolve_session_risk_and_cppi(**base_kw)
    assert r1[0] == 1.0

    # Case 2: repo returns (db_vix=None, db_vix3m=20.0, db_age=1) with eff_vix already set and eff_age already set
    fake_repo = SimpleNamespace(get_recent_vix_term_structure=AsyncMock(return_value=(None, 20.0, 1)))
    monkeypatch.setattr(ports_mod, "get_default_risk_data_provider", lambda **_k: fake_repo)
    r2 = await cppi_mod.resolve_session_risk_and_cppi(**{**base_kw, "vix_level": 18.0, "vix3m_trading_days_age": 0})
    assert r2[0] == 1.0

    # Case 3: eff_vix3m already provided (250->266)
    r3 = await cppi_mod.resolve_session_risk_and_cppi(**{**base_kw, "vix3m_level": 21.0})
    assert r3[0] == 1.0


@pytest.mark.asyncio
async def test_sizing_core_ceiling_clamp_and_notional_cap_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers _sizing_core.py: 395 (risk_pct clamped to risk_ceiling), 721-722 (capped_lots >= recommended_lots fail-closed)
    monkeypatch.setattr(
        sc_mod,
        "apply_dynamic_session_risk_multipliers_with_ceiling",
        AsyncMock(return_value=(3.0, 1.5, True, 1.0)),
    )
    risk_pct, applied, mult = await sc_mod.apply_dynamic_session_risk_multipliers()
    assert risk_pct == 1.5 and applied is True and mult == 1.0

    # Test 721-722 via calculate_core_sizing with max_notional_exposure_multiple forcing capped_lots == recommended_lots
    class _Result:
        def __init__(self, *args: object, **kw: object) -> None:
            self.args = args
            self.rejection_reasons = list(args[-1]) if args and isinstance(args[-1], list) else []
            self.__dict__.update(kw)

        def summary(self) -> str:
            return ""

    sizer = SimpleNamespace(
        settings={"trading": {"risk": {"max_leverage": 0.001, "min_margin_level_pct": 200.0}}},
        _risk_cfg=lambda: {"max_leverage": 0.001, "min_margin_level_pct": 200.0},
        _resolve_max_risk_cap=lambda _c: 10000.0,
        _round_lots=lambda raw, step: 0.5,
        _get_symbol_spec=lambda _s: {
            "contract_size": 100000.0,
            "volume_step": 0.01,
            "volume_min": 0.01,
            "volume_max": 100.0,
            "tick_size": 0.00001,
            "tick_value": 1.0,
            "spread": 0.0,
            "stops_level": 0,
            "point": 0.00001,
        },
        _get_currency_conversion_rate=lambda *_a, **_k: 1.0,
        _resolve_pip_info=lambda _s: (0.0001, 10.0),
    )
    from monika.domain.risk.instruments.instruments import get_instrument_spec

    spec = get_instrument_spec("EURUSD")
    assert spec is not None
    res = sc_mod.calculate_core_sizing(
        sizer,
        _Result,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0990,
        take_profit=1.1200,
        account_equity=1000.0,
        risk_pct=10.0,
        spec=spec,
    )
    assert any("leverage cap" in r.lower() for r in res.rejection_reasons)
