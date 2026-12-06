"""Comprehensive 100% coverage & behavioral tests for P4-B Custom Indicator Fortress DB, Services, API & Tool."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any, Optional

from httpx import ASGITransport, AsyncClient
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.analysis.tools.domain.custom_indicator_manager_tool import (
    ManageCustomIndicatorInput,
    execute_manage_custom_indicator,
    handle_manage_custom_indicator,
)
from monika.application.bootstrap import ensure_infra_ports_registered, resolve_port
from monika.application.services import custom_indicator_service as ci_svc_mod
from monika.application.services.custom_indicator_service import (
    CustomIndicatorService,
    generate_mql5_indicator_source,
    normalize_indicator_slug,
    normalize_render_mode,
)
from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.application.services.market_workspace_service import MarketWorkspaceService
from monika.application.services.workspace_chart.presets import normalize_chart_workspace_config
from monika.core.config import settings as settings_mod
from monika.core.security.api_route_policy import API_CLASS_MUTATE_HITL, API_CLASS_READ_SAFE, classify_api_route
from monika.core.security.tool_classification import HITL_TOOL_EXECUTION_ALLOWLIST, classify_extended_hitl_tool
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.custom_indicators import CustomIndicator
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.custom_indicator_store_repository import (
    SqlAlchemyCustomIndicatorRepository,
)
from monika.interfaces.dashboard.api import app
from monika.interfaces.dashboard.routes import common as common_mod


def _make_ohlcv_rows(n: int = 240, *, trend: bool = True) -> list[dict[str, Any]]:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    for i in range(n):
        c = 1.05 + 0.004 * i if trend else 1.08 + 0.002 * float(np.sin(i / 2.5))
        rows.append(
            {
                "timestamp": (base + timedelta(hours=i)).isoformat(),
                "open": c - 0.001,
                "high": c + 0.002,
                "low": c - 0.002,
                "close": c,
                "volume": 1000.0 + i * 3.0,
            }
        )
    return rows


class _StubMarketStore:
    def __init__(self, rows: Optional[list[dict[str, Any]]] = None, *, boom: bool = False) -> None:
        self._rows = rows or []
        self._boom = boom

    async def list_ohlcv_bars(
        self, symbol: str, timeframe: str, *, limit: int = 320, tx_opener: object = None
    ) -> list[dict[str, Any]]:
        _ = symbol, timeframe, tx_opener
        if self._boom:
            raise RuntimeError("market db down")
        return list(self._rows[:limit])


@pytest.mark.asyncio
async def test_repository_service_strategy_gate_and_workspace_evaluation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_infra_ports_registered()
    db_file = tmp_path / "p4b_repo.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "get_session", session_factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", session_factory)

    try:
        # Helper unit assertions
        assert normalize_indicator_slug("  My-Custom Signal!! ") == "my_custom_signal"
        assert normalize_indicator_slug("!!!") == "custom_ind"
        assert normalize_render_mode("probability_band") == "probability_band"
        assert normalize_render_mode("invalid_mode") == "oscillator"

        mql_prob = generate_mql5_indicator_source(
            {
                "slug": "prob_sig",
                "name": 'Prob "Sig"',
                "render_mode": "probability_band",
                "wilson_lcb": 0.84,
                "brier_score": 0.11,
                "ece": 0.03,
                "validation_status": "validated",
                "honest_feasibility_stop": False,
            }
        )
        assert "indicator_separate_window" in mql_prob and "ExtUpperBuffer" in mql_prob
        mql_ov = generate_mql5_indicator_source(
            {"slug": "ov_line", "name": "Ov", "render_mode": "overlay", "wilson_lcb": True}
        )
        assert "indicator_chart_window" in mql_ov and "N/A" in mql_ov

        # Direct repository CRUD & edge cases (corrupt JSON, bool/nan floats)
        repo = SqlAlchemyCustomIndicatorRepository()
        assert await repo.get_indicator_by_slug("") is None
        assert await repo.update_indicator("missing", {"name": "X"}) is None
        assert await repo.delete_indicator("missing") is False

        raw_created = await repo.create_indicator(
            {
                "slug": "repo_raw",
                "name": "Repo Raw",
                "description": None,
                "render_mode": "oscillator",
                "default_params": {"w": 10},
                "python_code": "def compute(df):\n    return df['close']",
                "mql5_code": None,
                "validation_status": "unvalidated",
                "validation_report": None,
                "wilson_lcb": True,
                "brier_score": "nan",
                "ece": "not-a-float",
            }
        )
        assert raw_created["wilson_lcb"] is None and raw_created["brier_score"] is None and raw_created["ece"] is None
        # Corrupt JSON column edge in DB
        async with session_factory() as s:
            db_row = (
                await s.execute(select(CustomIndicator).where(CustomIndicator.id == raw_created["id"]))
            ).scalar_one()
            db_row.default_params_json = "{broken-json"
            await s.commit()
        fetched_corrupt = await repo.get_indicator(str(raw_created["id"]))
        assert fetched_corrupt is not None and fetched_corrupt["default_params"] == {}

        # Update all fields including clearing optional fields + active_only filter
        updated_raw = await repo.update_indicator(
            str(raw_created["id"]),
            {
                "name": "Repo Raw V2",
                "slug": "repo_raw_v2",
                "description": "Desc",
                "render_mode": "overlay",
                "default_params": None,
                "python_code": "def compute(df):\n    return df['close']",
                "mql5_code": "// mql5",
                "validation_status": "validated",
                "validation_report": {"ok": True},
                "wilson_lcb": 0.88,
                "brier_score": 0.08,
                "ece": 0.02,
                "honest_feasibility_stop": False,
                "is_active": False,
            },
        )
        assert updated_raw is not None and updated_raw["wilson_lcb"] == 0.88
        sparse_upd = await repo.update_indicator(str(raw_created["id"]), {})
        assert sparse_upd is not None
        assert len(await repo.list_indicators(active_only=True)) == 0
        assert len(await repo.list_indicators(active_only=False)) == 1
        assert await repo.delete_indicator(str(raw_created["id"])) is True

        # Service validate_indicator branches
        bad_ast = await CustomIndicatorService.validate_indicator(
            python_code="import os\ndef compute(df): return df['close']"
        )
        assert bad_ast.validation_status == "rejected"

        # DB failure & missing OHLCV fail closed
        orig_resolve = ci_svc_mod.resolve_port
        with monkeypatch.context() as mp:
            mp.setattr(
                ci_svc_mod,
                "resolve_port",
                lambda name, proto: (
                    _StubMarketStore(boom=True) if name == "service_market_store" else orig_resolve(name, proto)
                ),
            )
            no_db_rep = await CustomIndicatorService.validate_indicator(
                python_code="def compute(df): return df['close'].rolling(3).mean()"
            )
            assert no_db_rep.validation_status == "rejected" and "fail-closed" in no_db_rep.reason
            created_db_err = await CustomIndicatorService.create_indicator(
                {
                    "name": "Db Load Skipped",
                    "python_code": "def compute(df): return df['close'].rolling(3).mean()",
                },
                use_confined_sandbox=False,
            )
            assert created_db_err["validation_status"] == "unvalidated"

        # Inline ohlcv_rows without timestamp column covers _rows_to_ohlcv_df(ts_col is None)
        no_ts_rows = [{"open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 100.0} for _ in range(85)]
        no_ts_rep = await CustomIndicatorService.validate_indicator(
            python_code="def compute(df): return df['close'].rolling(3).mean()",
            ohlcv_rows=no_ts_rows,
            use_confined_sandbox=False,
        )
        assert no_ts_rep.honest_feasibility_stop is True

        # Confined sandbox failure caught cleanly in validate_indicator
        async def _raise_confined(*_a: Any, **_kw: Any) -> dict[str, np.ndarray]:
            raise TimeoutError("confined boom")

        with monkeypatch.context() as mp:
            mp.setattr(ci_svc_mod, "run_quant_fortress_confined", _raise_confined)
            trend_rows = _make_ohlcv_rows(240, trend=True)
            conf_fail = await CustomIndicatorService.validate_indicator(
                python_code="def compute(df): return df['close'].rolling(3).mean()",
                ohlcv_rows=trend_rows,
                use_confined_sandbox=True,
            )
            assert conf_fail.validation_status == "rejected" and "confined boom" in conf_fail.reason

        mkt_store = resolve_port("service_market_store", ServiceMarketStorePort)
        stub_rows: list[dict[str, Any]] = list(trend_rows)

        async def _fake_list_ohlcv(
            symbol: str, timeframe: str, *, limit: int = 320, **_kw: Any
        ) -> list[dict[str, Any]]:
            _ = symbol, timeframe
            return stub_rows[:limit]

        with monkeypatch.context() as mp_mkt:
            mp_mkt.setattr(mkt_store, "list_ohlcv_bars", _fake_list_ohlcv)

            # Service validate via DB market rows (both confined=True & confined=False)
            causal_prob_code = (
                "def compute(df):\n"
                "    p = (df['close'] > df['close'].rolling(3).mean()).fillna(True).astype(float)\n"
                "    return {'prob_up': p, 'upper': p * 0.0 + 0.8, 'lower': p * 0.0 + 0.2}\n"
            )
            rep_db = await CustomIndicatorService.validate_indicator(
                python_code=causal_prob_code,
                render_mode="probability_band",
                symbol="EURUSD",
                timeframe="H1",
                horizon_bars=2,
                target_accuracy=0.80,
                use_confined_sandbox=True,
            )
            assert rep_db.validation_status == "validated" and rep_db.honest_feasibility_stop is False

            rep_fresh = await CustomIndicatorService.validate_indicator(
                python_code=causal_prob_code,
                render_mode="probability_band",
                ohlcv_rows=trend_rows,
                horizon_bars=2,
                target_accuracy=0.80,
                use_confined_sandbox=False,
            )
            assert rep_fresh.validation_status == "validated"

            # create_indicator fail-closed on AST, lookahead, duplicate slug & success paths
            with pytest.raises(ValueError, match="rejected"):
                await CustomIndicatorService.create_indicator(
                    {"name": "Bad", "python_code": "def compute(df): return df['close'].shift(-1)"}
                )
            with pytest.raises(ValueError, match="Quantitative Fortress"):
                await CustomIndicatorService.create_indicator(
                    {
                        "name": "LeakHL",
                        "python_code": "def compute(df): return df['close'] / df['high'].max()",
                        "render_mode": "oscillator",
                    },
                    use_confined_sandbox=False,
                )

            created_valid = await CustomIndicatorService.create_indicator(
                {
                    "name": "Monotonic Prob Band",
                    "render_mode": "probability_band",
                    "python_code": causal_prob_code,
                    "horizon_bars": 2,
                    "target_accuracy": 0.80,
                },
                use_confined_sandbox=False,
            )
            assert created_valid["validation_status"] == "validated"
            assert await CustomIndicatorService.get_indicator(str(created_valid["slug"])) is not None

            with pytest.raises(ValueError, match="sudah terdaftar"):
                await CustomIndicatorService.create_indicator(
                    {
                        "name": "Monotonic Prob Band",
                        "python_code": causal_prob_code,
                    },
                    use_confined_sandbox=False,
                )

            # Create Honest Feasibility Stop indicator (flat 0.5 prob on alternating/noisy bars)
            noisy_rows = _make_ohlcv_rows(240, trend=False)
            stop_ind = await CustomIndicatorService.create_indicator(
                {
                    "name": "Weak Alternating Signal",
                    "render_mode": "probability_band",
                    "python_code": "def compute(df): return {'prob_up': df['close'] * 0.0 + 0.5}\n",
                    "horizon_bars": 5,
                    "target_accuracy": 0.85,
                },
                ohlcv_rows=noisy_rows,
                use_confined_sandbox=False,
            )
            assert stop_ind["validation_status"] == "feasibility_stop" and stop_ind["honest_feasibility_stop"] is True

            # Short/unavailable DB path creates 'unvalidated' via smoke check (both sandbox=True & False)
            stub_rows.clear()
            unval_confined = await CustomIndicatorService.create_indicator(
                {
                    "name": "Smoke Confined",
                    "python_code": "def compute(df): return df['close'].rolling(3).mean()\n",
                },
                use_confined_sandbox=True,
            )
            unval_fresh = await CustomIndicatorService.create_indicator(
                {
                    "name": "Smoke Fresh",
                    "python_code": "def compute(df): return df['close'].rolling(3).mean()\n",
                },
                use_confined_sandbox=False,
            )
            assert (
                unval_confined["validation_status"] == "unvalidated"
                and unval_fresh["validation_status"] == "unvalidated"
            )

            # Rejected indicator inserted in repo directly for gate + workspace skip tests
            rej_row = await repo.create_indicator(
                {
                    "slug": "forced_rej",
                    "name": "Forced Rej",
                    "render_mode": "oscillator",
                    "python_code": "def compute(df): return df['close']",
                    "validation_status": "rejected",
                    "is_active": True,
                }
            )
            inact_row = await repo.create_indicator(
                {
                    "slug": "forced_inactive",
                    "name": "Forced Inactive",
                    "render_mode": "oscillator",
                    "python_code": "def compute(df): return df['close']",
                    "validation_status": "validated",
                    "is_active": False,
                }
            )
            nan_ind = await repo.create_indicator(
                {
                    "slug": "nan_ind",
                    "name": "NaN Ind",
                    "render_mode": "oscillator",
                    "python_code": "import numpy as np\ndef compute(df): return np.full(len(df), np.nan)\n",
                    "validation_status": "validated",
                    "is_active": True,
                }
            )
            boom_ind = await repo.create_indicator(
                {
                    "slug": "runtime_boom",
                    "name": "Runtime Boom",
                    "render_mode": "oscillator",
                    "python_code": "def compute(df): return 1.0 / (df['close'] * 0.0) if False else df['nonexistent_col']\n",
                    "validation_status": "validated",
                    "is_active": True,
                }
            )

            # Strategy Activation Gate fail-closed checks
            await CustomIndicatorService.assert_indicators_strategy_eligible(["", str(created_valid["id"])])
            for bad_ref in ("nonexistent_ind", str(stop_ind["id"]), str(unval_fresh["id"]), str(rej_row["id"])):
                with pytest.raises(ValueError):
                    await CustomIndicatorService.assert_indicators_strategy_eligible([bad_ref])

            # CustomStrategyService create_strategy & update_strategy enforce gate (top-level & visual_rules)
            blocked_top = await CustomStrategyService.create_strategy(
                {
                    "name": "Blocked Strat Top",
                    "mode": "python",
                    "python_code": "def evaluate(b, i): return None",
                    "custom_indicator_ids": [str(stop_ind["id"])],
                }
            )
            assert blocked_top["last_validation_status"] == "invalid"
            assert "honest_feasibility_stop" in str(blocked_top["last_validation_error"])

            allowed_vr = await CustomStrategyService.create_strategy(
                {
                    "name": "Allowed Strat",
                    "mode": "python",
                    "python_code": "def evaluate(b, i): return None",
                    "visual_rules": {"custom_indicator_ids": [str(created_valid["id"])]},
                }
            )
            assert allowed_vr["last_validation_status"] == "valid"

            invalid_syntax = await CustomStrategyService.create_strategy(
                {"name": "Syntax Err Strat", "mode": "python", "python_code": "def evaluate(b, i:"}
            )
            assert invalid_syntax["last_validation_status"] == "invalid"

            blocked_upd = await CustomStrategyService.update_strategy(
                str(allowed_vr["id"]),
                {
                    "name": "Blocked Upd",
                    "mode": "python",
                    "python_code": "def evaluate(b, i): return None",
                    "visual_rules": {"custom_indicator_ids": [str(rej_row["id"])]},
                },
            )
            assert blocked_upd is not None and blocked_upd["last_validation_status"] == "invalid"

            # update_indicator branches: missing, metadata only, rejected code, valid code
            assert await CustomIndicatorService.update_indicator("missing_id", {"name": "Nope"}) is None
            meta_upd = await CustomIndicatorService.update_indicator(str(created_valid["id"]), {"name": "Renamed Prob"})
            assert meta_upd is not None and meta_upd["name"] == "Renamed Prob"
            with pytest.raises(ValueError, match="Quantitative Fortress"):
                await CustomIndicatorService.update_indicator(
                    str(created_valid["id"]),
                    {"python_code": "def compute(df): return df['close'].shift(-1)"},
                    ohlcv_rows=trend_rows,
                    use_confined_sandbox=False,
                )
            code_upd = await CustomIndicatorService.update_indicator(
                str(created_valid["id"]),
                {"python_code": causal_prob_code, "horizon_bars": 2},
                ohlcv_rows=trend_rows,
                use_confined_sandbox=False,
            )
            assert code_upd is not None and code_upd["validation_status"] == "validated"

            # Preset normalization & evaluate_workspace_custom_indicators branches
            norm_bad = normalize_chart_workspace_config({"custom_indicators": "not-a-list"})
            assert norm_bad["custom_indicators"] == []
            norm_items = normalize_chart_workspace_config(
                {
                    "custom_indicators": [
                        "bad",
                        {"id": "", "slug": ""},
                        {"id": "dup", "slug": "dup", "render_mode": "overlay", "enabled": True, "color": "#112233"},
                        {"id": "dup", "slug": "dup", "enabled": False},
                        {"id": "bad_mode", "slug": "bm", "render_mode": "weird", "enabled": True},
                    ]
                }
            )
            assert (
                len(norm_items["custom_indicators"]) == 2 and norm_items["custom_indicators"][0]["color"] == "#112233"
            )

            df_eval = pd.DataFrame(trend_rows[:100])
            df_eval.index = pd.DatetimeIndex(pd.to_datetime(df_eval["timestamp"], utc=True))
            assert await CustomIndicatorService.evaluate_workspace_custom_indicators(
                df_eval, {"custom_indicators": "bad"}
            ) == ({}, {})
            assert await CustomIndicatorService.evaluate_workspace_custom_indicators(
                df_eval, {"custom_indicators": [{"id": "x", "enabled": False}]}
            ) == ({}, {})

            ws_series, ws_summary = await CustomIndicatorService.evaluate_workspace_custom_indicators(
                df_eval,
                {
                    "custom_indicators": [
                        {"id": "", "enabled": True},
                        {"id": "missing_ws", "enabled": True},
                        {"id": str(inact_row["id"]), "enabled": True},
                        {"id": str(rej_row["id"]), "enabled": True},
                        {"id": str(boom_ind["id"]), "enabled": True},
                        {"id": str(nan_ind["id"]), "enabled": True},
                        {"id": str(created_valid["id"]), "enabled": True},
                    ]
                },
            )
            assert f"custom_{created_valid['slug']}" in ws_series
            assert f"custom_{created_valid['slug']}__upper" in ws_series
            assert f"custom_{created_valid['slug']}__lower" in ws_series
            assert ws_summary["CUSTOM_NAN_IND"]["latest"] is None

            # Full MarketWorkspaceService.get_chart_workspace integration path
            await MarketWorkspaceService.save_chart_config(
                scope="global",
                symbol=None,
                config={
                    "preset_id": "smc_institutional",
                    "custom_indicators": [
                        {"id": str(created_valid["id"]), "slug": str(created_valid["slug"]), "enabled": True}
                    ],
                },
                session=None,
            )

            async def _fake_get_ohlcv(sym: str, *, timeframe: str, count: int) -> pd.DataFrame:
                _ = sym, timeframe, count
                df_mt5 = df_eval.copy()
                df_mt5["time"] = df_mt5.index
                return df_mt5

            fake_mt5 = type("_Mt5", (), {"get_ohlcv": staticmethod(_fake_get_ohlcv)})()
            ws_bundle = await MarketWorkspaceService.get_chart_workspace(
                symbol="EURUSD", timeframe="H1", count=100, mt5_client=fake_mt5, session_factory=session_factory
            )
            assert f"custom_{created_valid['slug']}" in ws_bundle["indicator_series"]
            await CustomIndicatorService.delete_indicator(str(created_valid["id"]))
            # Deleted custom indicator returns empty series/summary on next workspace evaluation
            ws_after_delete = await MarketWorkspaceService.get_chart_workspace(
                symbol="EURUSD", timeframe="H1", count=100, mt5_client=fake_mt5, session_factory=session_factory
            )
            assert f"custom_{created_valid['slug']}" not in ws_after_delete["indicator_series"]
    finally:
        await engine.dispose()

    # Exercise idempotent upgrade/downgrade branches on 0008_custom_indicators directly
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import sqlalchemy as sa

    mig_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0008_custom_indicators.py"
    )
    spec = importlib.util.spec_from_file_location("m0008_cov", mig_path)
    assert spec is not None and spec.loader is not None
    mig0008: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig0008)

    sync_eng = sa.create_engine(f"sqlite:///{(tmp_path / 'mig0008_idem.db').as_posix()}")
    try:
        pg_bind = type(
            "_PgBind",
            (),
            {
                "dialect": type("_PgDialect", (), {"name": "postgresql"})(),
                "execute": staticmethod(
                    lambda *_a, **_kw: type(
                        "_Res", (), {"fetchall": staticmethod(lambda: [("ix_custom_indicators_slug",), (None,)])}
                    )()
                ),
            },
        )()
        assert mig0008._list_indexes_raw(pg_bind, "custom_indicators") == {"ix_custom_indicators_slug"}

        with sync_eng.begin() as sconn:
            with Operations.context(MigrationContext.configure(sconn)):
                mig0008.downgrade()
                mig0008.upgrade()
                mig0008.upgrade()
                mig0008.downgrade()
                mig0008.downgrade()
    finally:
        sync_eng.dispose()


@pytest.mark.asyncio
async def test_api_routes_security_policy_and_agent_tool_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_infra_ports_registered()
    common_mod._dependencies.clear()
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "settings.yaml"
    cfg_path.write_text("trading:\n  mode: paper\n", encoding="utf-8")
    monkeypatch.setattr(common_mod, "_get_settings_path", lambda: cfg_path)
    monkeypatch.setenv("MONIKA_CONFIG_PATH", str(cfg_path))
    settings_mod.reset_lkg_settings_cache()
    monkeypatch.setenv("DASHBOARD_API_KEYS", "viewer:vw-key-1,operator:op-key-1")

    db_file = tmp_path / "p4b_api.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "get_session", session_factory)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", session_factory)

    mkt_store = resolve_port("service_market_store", ServiceMarketStorePort)
    api_rows: list[dict[str, Any]] = []

    async def _api_list_ohlcv(symbol: str, timeframe: str, *, limit: int = 320, **_kw: Any) -> list[dict[str, Any]]:
        _ = symbol, timeframe
        return api_rows[:limit]

    monkeypatch.setattr(mkt_store, "list_ohlcv_bars", _api_list_ohlcv)
    try:
        # Policy classification checks
        assert classify_api_route("GET", "/api/v1/market/custom-indicators").policy_class == API_CLASS_READ_SAFE
        assert (
            classify_api_route("GET", "/api/v1/market/custom-indicators/ind_1/export-mql5").policy_class
            == API_CLASS_READ_SAFE
        )
        assert classify_api_route("POST", "/api/v1/market/custom-indicators").policy_class == API_CLASS_MUTATE_HITL
        assert (
            classify_api_route("POST", "/api/v1/market/custom-indicators/validate").policy_class
            == API_CLASS_MUTATE_HITL
        )
        assert classify_api_route("PUT", "/api/v1/market/custom-indicators/ind_1").policy_class == API_CLASS_MUTATE_HITL
        assert (
            classify_api_route("DELETE", "/api/v1/market/custom-indicators/ind_1").policy_class == API_CLASS_MUTATE_HITL
        )

        # HITL classification checks
        assert "manage_custom_indicator" in HITL_TOOL_EXECUTION_ALLOWLIST
        assert classify_extended_hitl_tool("manage_custom_indicator", {"action": "create"})[0] == "hitl_tool_execution"
        assert classify_extended_hitl_tool("manage_custom_indicator", {"action": "update"})[0] == "hitl_tool_execution"
        assert classify_extended_hitl_tool("manage_custom_indicator", {"action": "delete"})[0] == "hitl_tool_execution"
        assert classify_extended_hitl_tool("manage_custom_indicator", {"action": "list"}) == (None, None)

        rows = _make_ohlcv_rows(200, trend=True)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            vw_hdr = {"Authorization": "Bearer vw-key-1"}
            op_hdr = {"Authorization": "Bearer op-key-1"}

            assert (await ac.get("/api/v1/market/custom-indicators", headers=vw_hdr)).json() == {"indicators": []}
            assert (
                await ac.post(
                    "/api/v1/market/custom-indicators",
                    headers=vw_hdr,
                    json={"name": "X", "python_code": "def compute(df): return df['close']"},
                )
            ).status_code in (401, 403)

            val_resp = await ac.post(
                "/api/v1/market/custom-indicators/validate",
                headers=op_hdr,
                json={
                    "python_code": "def compute(df): return (df['close'] > df['close'].rolling(3).mean()).fillna(True).astype(float)",
                    "render_mode": "probability_band",
                    "horizon_bars": 2,
                    "ohlcv_rows": rows,
                },
            )
            assert val_resp.status_code == 200 and val_resp.json()["validation_status"] == "validated"

            bad_create = await ac.post(
                "/api/v1/market/custom-indicators",
                headers=op_hdr,
                json={"name": "Evil", "python_code": "import os\ndef compute(df): return df['close']"},
            )
            assert bad_create.status_code == 400

            good_create = await ac.post(
                "/api/v1/market/custom-indicators",
                headers=op_hdr,
                json={
                    "name": "API Causal Osc",
                    "render_mode": "oscillator",
                    "python_code": "def compute(df): return df['close'].rolling(5).mean()",
                },
            )
            assert good_create.status_code == 200
            ind_id = good_create.json()["indicator"]["id"]

            assert (await ac.get(f"/api/v1/market/custom-indicators/{ind_id}", headers=vw_hdr)).status_code == 200
            assert (await ac.get("/api/v1/market/custom-indicators/missing", headers=vw_hdr)).status_code == 404

            assert (
                await ac.put(
                    f"/api/v1/market/custom-indicators/{ind_id}",
                    headers=op_hdr,
                    json={"name": "EvilUpd", "python_code": "import os\ndef compute(df): return df['close']"},
                )
            ).status_code == 400
            upd_ok = await ac.put(
                f"/api/v1/market/custom-indicators/{ind_id}",
                headers=op_hdr,
                json={
                    "name": "API Causal Osc V2",
                    "python_code": "def compute(df): return df['close'].rolling(5).mean()",
                },
            )
            assert (
                upd_ok.status_code == 400
            )  # no historical OHLCV DB rows -> fail-closed when code updated without ohlcv_rows
            api_rows[:] = rows
            upd_ok2 = await ac.put(
                f"/api/v1/market/custom-indicators/{ind_id}",
                headers=op_hdr,
                json={
                    "name": "API Causal Osc V2",
                    "render_mode": "probability_band",
                    "python_code": "def compute(df): return (df['close'] > df['close'].rolling(3).mean()).fillna(True).astype(float)",
                    "horizon_bars": 2,
                },
            )
            assert upd_ok2.status_code == 200 and upd_ok2.json()["status"] == "success"
            assert (
                await ac.put(
                    "/api/v1/market/custom-indicators/missing",
                    headers=op_hdr,
                    json={"name": "Nope", "python_code": "def compute(df): return df['close']"},
                )
            ).status_code == 404

            exp_ok = await ac.get(f"/api/v1/market/custom-indicators/{ind_id}/export-mql5", headers=vw_hdr)
            assert exp_ok.status_code == 200 and exp_ok.json()["filename"] == "api_causal_osc.mq5"
            assert (
                await ac.get("/api/v1/market/custom-indicators/missing/export-mql5", headers=vw_hdr)
            ).status_code == 404

            assert (await ac.delete(f"/api/v1/market/custom-indicators/{ind_id}", headers=op_hdr)).status_code == 200
            assert (await ac.delete(f"/api/v1/market/custom-indicators/{ind_id}", headers=op_hdr)).status_code == 404

        # Tool manage_custom_indicator end-to-end coverage
        assert (await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="validate"))).get(
            "status"
        ) == "ERROR"
        assert (await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="create"))).get(
            "status"
        ) == "ERROR"
        assert (await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="get"))).get(
            "status"
        ) == "ERROR"
        assert (
            await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="get", indicator_id="none"))
        ).get("status") == "ERROR"
        assert (
            await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="export_mql5", indicator_id="none"))
        ).get("status") == "ERROR"
        assert (
            await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="delete", indicator_id="none"))
        ).get("status") == "ERROR"
        assert (
            await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="update", indicator_id="none"))
        ).get("status") == "ERROR"

        rej_tool = await execute_manage_custom_indicator(
            ManageCustomIndicatorInput(
                action="create", name="RejTool", python_code="import os\ndef compute(df): return df['close']"
            )
        )
        assert rej_tool["status"] == "REJECTED"

        ok_tool_raw = await handle_manage_custom_indicator(
            ManageCustomIndicatorInput(
                action="create",
                name="Agent Indicator",
                python_code="def compute(df): return df['close'].rolling(4).mean()",
            )
        )
        ok_tool = json.loads(ok_tool_raw)
        assert ok_tool["status"] == "SUCCESS"
        tool_id = ok_tool["indicator"]["id"]

        assert (await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="list")))["count"] == 1
        assert (
            await execute_manage_custom_indicator(
                ManageCustomIndicatorInput(
                    action="validate", python_code="import os\ndef compute(df): return df['close']"
                )
            )
        )["status"] == "SUCCESS"
        assert (await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="get", indicator_id=tool_id)))[
            "status"
        ] == "SUCCESS"
        assert (
            await execute_manage_custom_indicator(
                ManageCustomIndicatorInput(action="export_mql5", indicator_id=tool_id)
            )
        )["filename"] == "agent_indicator.mq5"
        assert (
            await execute_manage_custom_indicator(
                ManageCustomIndicatorInput(
                    action="update",
                    indicator_id=tool_id,
                    name="Agent Indicator V2",
                    description="Updated",
                    default_params={"window": 5},
                )
            )
        )["status"] == "SUCCESS"
        assert (
            await execute_manage_custom_indicator(
                ManageCustomIndicatorInput(
                    action="update",
                    indicator_id=tool_id,
                    python_code="import os\ndef compute(df): return df['close']",
                )
            )
        )["status"] == "REJECTED"
        assert (
            await execute_manage_custom_indicator(ManageCustomIndicatorInput(action="delete", indicator_id=tool_id))
        )["deleted"] is True
    finally:
        settings_mod.reset_lkg_settings_cache()
        await engine.dispose()
