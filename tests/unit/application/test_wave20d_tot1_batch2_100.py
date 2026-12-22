"""Wave 20D tests closing clean tot=1 branch gaps across analytics, config, domain, infra, and cli."""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import numpy as np
import pandas as pd
import pytest

from monika.application.analytics import chart_generator as cg_mod
from monika.core.config import schemas as cfg_schemas_mod
from monika.domain.indicators.smc import advanced as smc_adv_mod
from monika.domain.risk import _timesfm_sizing as tfm_sz_mod
from monika.infrastructure.data_ingestion.scrapers.macro import _cb_decision_scorer as cb_mod
from monika.infrastructure.database.repositories import service_dashboard_intel_repository as sdir_mod
from monika.infrastructure.llm.rate_limiting import http_retry as hr_mod
from monika.infrastructure.ml.timesfm import sota_pipeline as sp_mod
from monika.infrastructure.providers.opencode import alt_transports as at_mod
from monika.interfaces.cli.chat import commands as cli_cmd_mod


def test_chart_generator_equity_curve_no_save_to_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers chart_generator.py: 217->228 (save_to_disk=False skips disk write)
    from monika.core.native import rust_bridge as rb_mod

    monkeypatch.setattr(rb_mod, "render_equity_png_f64", lambda *_a, **_k: None)
    records = [
        {"time": "2026-09-01", "equity": 1000.0},
        {"time": "2026-09-02", "equity": 1050.0},
    ]
    buf, saved = cg_mod.generate_equity_curve_chart(records, save_to_disk=False)
    assert buf.getvalue() and saved is None


def test_schemas_autonomous_orchestrator_none() -> None:
    # Covers core/config/schemas.py: 243->245
    cfg = cfg_schemas_mod.TradingAgentConfig(autonomous_orchestrator=None)
    assert cfg.autonomous_orchestrator is None


@pytest.mark.asyncio
async def test_http_retry_context_patched_aiohttp_clientsession(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers http_retry.py: 295 (else branch when aiohttp.ClientSession is patched)
    class _FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    class _FakeSession:
        def __init__(self, **_k) -> None:
            pass

        def request(self, *_a, **_k):
            return _FakeResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    monkeypatch.setattr(
        hr_mod.HttpClientFactory,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_session=AsyncMock(return_value=_FakeSession()))),
    )
    async with hr_mod._http_request_context(
        None,
        aiohttp.ClientTimeout(total=5),
        "GET",
        "http://127.0.0.1/test",
        {},
    ) as resp:
        assert resp.status == 200


def test_smc_advanced_cluster_below_min_touches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers smc/advanced.py: 227->218 (len(hits)+1 < min_touches skips pool append)
    from monika.core.native import rust_bridge as rb_mod

    monkeypatch.setattr(rb_mod, "detect_equal_levels_f64", lambda *_a, **_k: None)
    prices = np.array([1.1000, 1.1000, 1.2000], dtype=float)
    tols = np.array([0.001, 0.001, 0.001], dtype=float)
    times = ["t1", "t2", "t3"]
    pools = smc_adv_mod._cluster_equal_levels(
        prices=prices,
        tols=tols,
        times=times,
        label="EQH",
        min_touches=3,
        pip_factor=10000.0,
    )
    assert pools == []


def test_cb_decision_scorer_negation_without_reversal_prob(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _cb_decision_scorer.py: 134->136 (neg_flag True, p_rev is None)
    monkeypatch.setattr(cb_mod, "extract_binary_prob", lambda *_a, **_k: None)
    score, stance, tags = cb_mod._compute_cb_stance_score(
        {"policy_stance": "hawkish", "has_policy_reversal_or_negation": True},
        "FED",
    )
    assert "policy_negation_detected" in tags
    assert not any("negation_reversal" in t for t in tags)
    assert stance in ("hawkish", "neutral", "dovish") and (score is None or -1.0 <= score <= 1.0)


@pytest.mark.asyncio
async def test_timesfm_sizing_3frame_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _timesfm_sizing.py: 94->162
    from monika.domain.risk import timesfm_math as tm_mod

    monkeypatch.setattr(tm_mod, "evaluate_strategy_timesfm_sizing", lambda **_k: None)
    risk_pct, ceil = await tfm_sz_mod.apply_timesfm_sizing_multiplier(
        session=SimpleNamespace(),
        symbol="AAPL.US",
        direction="buy",
        entry_price=150.0,
        risk_pct=1.0,
        risk_ceiling=2.0,
        risk_cfg={"timesfm_sizing": {}},
        settings_dict={},
        as_of=datetime(2026, 9, 1, tzinfo=timezone.utc),
        enforce_ceiling=False,
        source_strategy_id="connors_rsi2_equity",
        timesfm_meta={"3frame": {"ok": True}},
    )
    assert risk_pct == 1.0 and ceil == 2.0


@pytest.mark.asyncio
async def test_service_dashboard_intel_repo_null_reeval_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers service_dashboard_intel_repository.py: 76->78
    row = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        decision="wait",
        confidence=0.5,
        generated_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        stop_loss=None,
        take_profit=None,
        rationale="r",
        reevaluation_trigger="null",
        confluence_score=None,
        priced_in_score=None,
        entry_zone=None,
        invalidation=None,
        decision_source="edge",
        risk_multiplier=1.0,
        source_strategy_id=None,
    )

    class _FakeRes:
        def scalars(self):
            return SimpleNamespace(all=lambda: [row])

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _fake_open_tx(**_k):
        yield SimpleNamespace(execute=AsyncMock(return_value=_FakeRes()))

    monkeypatch.setattr(sdir_mod, "_open_tx", _fake_open_tx)
    repo = sdir_mod.SqlAlchemyServiceDashboardIntelRepository()
    out = await repo.list_analyses(limit=1)
    assert len(out) == 1 and out[0]["reevaluation_trigger"] is None


def test_cli_chat_load_model_aliases_empty_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cli/chat/commands.py: 106->103
    from monika.core.config import settings as cfg_set_mod
    from monika.core.models import candidates as mc_mod
    from monika.core.models import resolver as mr_mod
    from monika.core.models import store as model_store_mod

    monkeypatch.setattr(cfg_set_mod, "load_settings", lambda: {"llm": {"task_roles": {}}})
    fake_snap = SimpleNamespace(
        document=SimpleNamespace(models={}),
        model_index={},
        active_version=1,
        settings_version=1,
    )
    monkeypatch.setattr(
        model_store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_snapshot=lambda: fake_snap)),
    )
    monkeypatch.setattr(mr_mod, "build_router_matrix", lambda _s: {})
    monkeypatch.setattr(mc_mod, "get_tier_models", lambda _k: [])
    aliases = cli_cmd_mod._load_model_aliases()
    assert aliases["auto"] == "auto"


def test_migration_0012_upgrade_skips_existing_index(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 0012_autonomous_orchestration_control_plane.py: 166->165
    mig_path = Path(
        "src/monika/infrastructure/database/migrations/versions/0012_autonomous_orchestration_control_plane.py"
    )
    spec = importlib.util.spec_from_file_location("monika_mig_0012_w20d", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    created_idx: list[str] = []
    full_tables = set(mod._TABLE_ORDER)
    full_indexes = {tbl: {idx_name for idx_name, _cols, _u in mod._TABLE_INDEXES[tbl]} for tbl in mod._TABLE_ORDER}
    monkeypatch.setattr(mod, "_inspect_state", lambda: (full_tables, full_indexes, False))
    monkeypatch.setattr(mod.op, "create_index", lambda name, *_a, **_k: created_idx.append(name))
    mod.upgrade()
    assert created_idx == []


@pytest.mark.asyncio
async def test_timesfm_sota_pipeline_short_common_benchmark(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers timesfm/sota_pipeline.py: 524->546 (len(common) < 30 falls back to univariate)
    idx_eq = pd.date_range("2026-01-01", periods=50, freq="D", tz="UTC")
    idx_spx = pd.date_range("2026-02-10", periods=10, freq="D", tz="UTC")
    spx_rows = [(t, float(5000 + i)) for i, t in enumerate(idx_spx)]
    eq_rows = [(t, float(100 + i)) for i, t in enumerate(idx_eq)]

    class _Res:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    exec_iter = iter([_Res(spx_rows), _Res(eq_rows)])
    sess = SimpleNamespace(execute=AsyncMock(side_effect=lambda *_a, **_k: next(exec_iter)))
    monkeypatch.setattr(sp_mod, "is_sidecar_circuit_open", lambda _u: False)
    monkeypatch.setattr(sp_mod, "_is_benchmark_series_fresh", lambda *_a: True)

    fake_engine = SimpleNamespace(
        enabled=True,
        mode="sidecar",
        sidecar_url="http://127.0.0.1:8002",
        sidecar_timeout=2.0,
        trigger_autospawn_async=lambda: None,
    )
    now_dt = datetime(2026, 2, 20, 14, 0, tzinfo=timezone.utc)
    cand = {
        "symbol": "AAPL.US",
        "strategy_id": "connors_rsi2_equity",
        "entry_price": 151.0,
        "stop_loss": 145.0,
        "atr": 2.0,
    }
    out = await sp_mod.evaluate_equity_candidates_3frame_batch(
        fake_engine,
        sess,
        [cand],
        batch_predict_fn=AsyncMock(return_value=[]),
        benchmark_live_quote=(5060.0, now_dt),
        as_of=now_dt,
    )
    assert out == {}


@pytest.mark.asyncio
async def test_opencode_alt_transports_zero_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers alt_transports.py: 403->411 (eff_pace == 0.0 skips pacing sleep)
    from monika.infrastructure.network import http_client_factory as cf_mod

    class _Resp:
        status = 200

        async def json(self):
            return {"answers": {}}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    class _Sess:
        def post(self, *_a, **_k):
            return _Resp()

    monkeypatch.setattr(
        cf_mod.HttpClientFactory,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_session=AsyncMock(return_value=_Sess()))),
    )
    prov = SimpleNamespace(
        api_key="k",
        base_root="http://127.0.0.1:8000",
        model="m",
        model_spec=SimpleNamespace(is_free=True),
        pacing_seconds=0.0,
        _default_headers=lambda: {},
        _touch_watchdog=lambda: None,
    )
    out = await at_mod.dispatch_systemone(
        prov,
        state={},
        questions={},
        pacing_seconds=0.0,
        timeout=5.0,
    )
    assert out is not None
