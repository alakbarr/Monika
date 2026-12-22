"""Wave 20C tests closing high-confidence tot=1 branch gaps across application, domain, infra, and cli."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.missions import mission_service as ms_mod
from monika.application.analysis.tools import _process_checkpoints as pc_mod
from monika.application.analysis.tools.domain import code_search_tool as cst_mod
from monika.application.analysis.tools.domain import doc_index_tool as dit_mod
from monika.application.evals import mast_telemetry as mt_mod
from monika.domain.risk import position_math as pm_mod
from monika.infrastructure.ml.timesfm import calibration as cal_mod
from monika.infrastructure.providers import nine_router_provider as nrp_mod


@pytest.mark.asyncio
async def test_mission_service_recover_skips_missing_updated_at() -> None:
    # Covers mission_service.py: 249->264
    fake_mission = SimpleNamespace(
        mission_id="m1",
        updated_at=None,
        created_at=None,
        budget=SimpleNamespace(max_wall_clock_hours=1.0),
    )
    fake_store = SimpleNamespace(
        list_recoverable_missions=AsyncMock(return_value=[fake_mission]),
        update_mission_state=AsyncMock(),
    )
    svc = ms_mod.AutonomousMissionService.__new__(ms_mod.AutonomousMissionService)
    svc._store = fake_store
    svc._running_tasks = {}
    svc._max_concurrent_missions = 2
    svc._prune_finished_tasks = lambda: None
    svc._launch_task = lambda _mid: None
    out = await svc.recover_interrupted_missions(auto_launch=False)
    assert out == [fake_mission]


def test_process_checkpoints_explicit_pid_exists(tmp_path: Path) -> None:
    # Covers _process_checkpoints.py: 56->60
    cp_path = tmp_path / "cp.json"
    cp_path.write_text(json.dumps({"s1": {"pid": 123, "is_running": True, "exit_code": None}}), encoding="utf-8")

    class _Entry:
        def __init__(self, pid: int, is_running: bool, exit_code=None) -> None:
            self.pid = pid
            self.is_running = is_running
            self.exit_code = exit_code

    loaded = pc_mod.load_process_checkpoints(
        str(cp_path), _Entry, {"pid", "is_running", "exit_code"}, pid_exists=lambda _p: True
    )
    assert loaded["s1"].is_running is True


@pytest.mark.asyncio
async def test_code_search_parse_absolute_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers code_search_tool.py: 368->370
    import asyncio
    import shutil

    abs_file = (tmp_path / "foo.py").resolve()
    abs_file.write_text("x = 1\n", encoding="utf-8")
    raw = (
        json.dumps(
            {
                "type": "match",
                "data": {"path": {"text": str(abs_file)}, "line_number": 1, "lines": {"text": "x = 1\n"}},
            }
        )
        + "\n"
    ).encode("utf-8")

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return raw, b""

    monkeypatch.setattr(shutil, "which", lambda _n: "rg")
    monkeypatch.setattr(cst_mod, "_resolve_safe_search_root", lambda _b: tmp_path)
    monkeypatch.setattr(cst_mod, "_is_blocked_search_path", lambda *_a: False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=_FakeProc()))
    matches = await cst_mod._search_with_ripgrep("x", str(tmp_path), None, 10, 0, False)
    assert matches is not None and len(matches) == 1 and matches[0]["line_number"] == 1


def test_doc_index_score_sections_zero_body_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers doc_index_tool.py: 167->161
    from monika.core.native import rust_bridge as rb_mod

    monkeypatch.setattr(rb_mod, "score_sections_utf8", lambda *_a: None)
    out = dit_mod._score_markdown_sections("alpha.md", "# h\nnothing here\n", ["alpha"])
    assert len(out) == 1 and out[0]["score"] > 0.0


@pytest.mark.asyncio
async def test_mast_telemetry_unknown_mode_code_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mast_telemetry.py: 233->231
    from monika.domain.ports import runtime_ports as rp_mod

    fake_cli = SimpleNamespace(classify_json=AsyncMock(return_value={"sig_0": "UNKNOWN_CODE"}))
    monkeypatch.setattr(rp_mod, "resolve_native_decision_client", lambda **_k: fake_cli)
    out = await mt_mod.classify_harness_signals_batch_async(
        ["zzzzqqq unrelated anomaly"],
        settings={},
    )
    assert len(out) == 1


def test_position_math_non_finite_usd_falls_back() -> None:
    # Covers position_math.py: 340->345 (high-precision Decimal quantizes >1.8e308 -> float inf -> falls through)
    import decimal

    with decimal.localcontext() as ctx:
        ctx.prec = 450
        res = pm_mod.compute_paper_position_pnl_usd(
            direction="buy",
            pnl_pct=1e200,
            initial_balance=1e200,
            entry_price=None,
            exit_price=None,
            volume=None,
            pip_size=None,
            pip_value_per_lot=None,
        )
    assert res is None


@pytest.mark.asyncio
async def test_timesfm_calibration_load_non_dict_json() -> None:
    # Covers calibration.py: 340->346 (parsed JSON is list, not dict -> returns defaults)
    sess = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: "[1, 2, 3]")))
    out = await cal_mod.load_calibration_state(sess, "EURUSD", "H1")
    assert out["s_lo"] == 1.0 and out["s_hi"] == 1.0


def test_nine_router_resolve_wire_model_no_alias_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers nine_router_provider.py: 70->75
    fake_snap = SimpleNamespace(
        provider_index={},
        model_index={},
    )
    monkeypatch.setattr(
        nrp_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_snapshot=lambda: fake_snap)),
    )
    assert nrp_mod.normalize_9router_model_name("custom-model") == "custom-model"


@pytest.mark.asyncio
async def test_cppi_nav_sync_live_no_read_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cppi_nav_sync.py: 82->85
    from monika.application.scheduler import cppi_nav_sync as cns_mod
    from monika.core.container import ServiceContainer
    from monika.domain import ports as domain_ports_mod
    from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort

    @asynccontextmanager
    async def _tx(*, read_only: bool = False):
        yield SimpleNamespace()

    fake_store = MagicMock(spec=SchedulerCycleStorePort)
    fake_store.open_tx = _tx
    c = ServiceContainer.get_instance()
    had, prev = (
        c.has("scheduler_cycle_store"),
        c.get("scheduler_cycle_store") if c.has("scheduler_cycle_store") else None,
    )
    c.register_instance("scheduler_cycle_store", fake_store)
    monkeypatch.setattr(domain_ports_mod, "get_default_risk_data_provider", lambda **_k: None)
    monkeypatch.setattr(cns_mod, "_fetch_live_balance_deals", AsyncMock(return_value=[]))
    try:
        out = await cns_mod.refresh_cppi_nav_state(
            is_paper=False,
            mt5_client=SimpleNamespace(),
            now_utc=datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
    finally:
        if had and prev is not None:
            c.register_instance("scheduler_cycle_store", prev)
    assert out is None
