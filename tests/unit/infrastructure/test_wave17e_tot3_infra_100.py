"""Wave 17E tests closing residual tot=3 gaps in adapters, macro queries, repos, http_retry, timesfm calibration/sota, cli aliases, loader, telegram command service, and macro brief scheduler."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from monika.application.scheduler import macro_brief_scheduler as mbs_mod
from monika.application.services import telegram_command_service as tcs_mod
from monika.application.skills import loader as skl_mod
from monika.core import container as container_mod
from monika.infrastructure import adapters as adapters_mod
from monika.infrastructure.database.repositories import _analysis_macro_queries as amq_mod
from monika.infrastructure.database.repositories import paper_tracker_repository as ptr_mod
from monika.infrastructure.llm.rate_limiting import http_retry as hr_mod
from monika.infrastructure.ml.timesfm import calibration as cal_mod
from monika.infrastructure.ml.timesfm import sota_pipeline as sp_mod
from monika.interfaces.cli.chat import commands as cli_cmds_mod


def test_adapters_missing_attr_and_dir() -> None:
    # Covers infrastructure/adapters/__init__.py: 150, 158
    with pytest.raises(AttributeError, match="no attribute"):
        _ = adapters_mod.__getattr__("definitely_not_an_adapter_xyz")
    assert "SqlAlchemyPersistenceAdapter" in adapters_mod.__dir__()


@pytest.mark.asyncio
async def test_analysis_macro_queries_empty_tokens_and_no_as_of() -> None:
    # Covers _analysis_macro_queries.py: 308 (empty tokens), 314->316 (as_of=None)
    repo = SimpleNamespace(
        _session=SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: []),
                )
            )
        )
    )
    out_empty = await amq_mod.get_recent_symbol_news(
        repo, "", since_utc=datetime.now(timezone.utc), as_of=None, limit=5
    )
    assert out_empty == []
    out_none = await amq_mod.get_recent_symbol_news(
        repo, "EURUSD", since_utc=datetime.now(timezone.utc), as_of=None, limit=5
    )
    assert out_none == []


@pytest.mark.asyncio
async def test_paper_tracker_repo_specialist_biases_fallback_select() -> None:
    # Covers paper_tracker_repository.py: 475-476 (session.get returns None -> execute(select(...)))
    row = SimpleNamespace(specialist_biases_json='{"macro":"bull"}')
    sess = SimpleNamespace(
        get=AsyncMock(return_value=None),
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: row)),
    )
    repo = ptr_mod.SqlAlchemyPaperTrackerRepository.__new__(ptr_mod.SqlAlchemyPaperTrackerRepository)
    out = await repo.get_analysis_specialist_biases(99, tx=sess)
    assert out == {"macro": "bull"}


def test_http_retry_decode_public_body_text() -> None:
    # Covers http_retry.py: 181 (response_type == "text")
    assert hr_mod._decode_public_body(b"hello world", "text") == "hello world"


@pytest.mark.asyncio
async def test_timesfm_calibration_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers timesfm/calibration.py: 340->346 (len(hedge_w)!=3), 388->390 (no durbin_watson), 428->435 (non-list entries)
    sess = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(scalar_one_or_none=lambda: json.dumps({"s_lo": 1.0, "hedge_w": [0.5, 0.5]}))
        )
    )
    st = await cal_mod.load_calibration_state(sess, "EURUSD", "H1")
    assert st["hedge_w"] == [0.5, 0.5]

    tracker = cal_mod.CausalExpandingScoreTracker.from_json(json.dumps({"entries": "not-a-list"}))
    assert tracker.prior_scores("2099-01-01") == []

    monkeypatch.setattr(cal_mod, "validate_residual_diagnostics", lambda *_a, **_k: {"ok": True, "white_noise": True})
    updated = cal_mod.evaluate_and_update_calibration_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [1.0]},
        actual_closes=[1.0] * 20,
        predicted_q50s=[1.0] * 20,
        conformal_cfg={"residual_check_min_samples": 10},
    )
    assert "dw" not in updated


def test_timesfm_sota_benchmark_fresh_non_date_timestamp() -> None:
    # Covers timesfm/sota_pipeline.py: 404 (NaT index -> last_d is not date)
    idx = list(pd.date_range("2026-06-01", periods=44, freq="D", tz="UTC")) + [pd.NaT]
    ser = pd.Series([100.0] * 45, index=idx)
    assert sp_mod._is_benchmark_series_fresh(ser, datetime(2026, 7, 16, tzinfo=timezone.utc)) is False


def test_cli_chat_commands_model_aliases_empty_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers interfaces/cli/chat/commands.py: 106->103 (empty tier cands), 108-109 (except OSError/ValueError/RuntimeError)
    from monika.core.models import candidates as cand_mod
    from monika.core.models import store as store_mod

    monkeypatch.setattr(cand_mod, "get_tier_models", lambda _tier: [])
    aliases = cli_cmds_mod._load_model_aliases()
    assert "analyze" in aliases

    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _cls: (_ for _ in ()).throw(RuntimeError("catalog down"))),
    )
    aliases2 = cli_cmds_mod._load_model_aliases()
    assert "research" in aliases2


def test_skills_loader_general_md_collected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers application/skills/loader.py: 286-287 (runtime general/*.md excluding SKILL.md)
    gen_dir = tmp_path / "general"
    gen_dir.mkdir(parents=True)
    (gen_dir / "SKILL.md").write_text("# root", encoding="utf-8")
    (gen_dir / "my_wave17_helper.md").write_text("---\nname: my_wave17_helper\n---\nbody", encoding="utf-8")
    monkeypatch.setattr(skl_mod, "get_runtime_skills_dir", lambda: tmp_path)
    names = skl_mod.list_skills()
    assert "my_wave17_helper" in names


@pytest.mark.asyncio
async def test_telegram_command_service_ledger_empty_and_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers telegram_command_service.py: 458 (empty plain & title), 468->exit (sync return value)
    recorded: list[object] = []
    fake_ledger = SimpleNamespace(record_delivered_message=lambda **kw: recorded.append(kw))
    monkeypatch.setattr(tcs_mod, "resolve_port", lambda *_a, **_k: fake_ledger)
    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: fake_ledger)
    svc = tcs_mod.TelegramCommandService.__new__(tcs_mod.TelegramCommandService)
    await svc.record_outbound_delivery(platform="telegram", recipient_id="1", text="   ")
    assert recorded == []
    await svc.record_outbound_delivery(platform="telegram", recipient_id="1", text="<b>Hi</b>")
    assert len(recorded) == 1


@pytest.mark.asyncio
async def test_macro_brief_scheduler_wait_cancelled_returns_early(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers macro_brief_scheduler.py: 183-184 (wait_cancellable_event returns False -> early return)
    from monika.application.orchestrator import startup_choreography as sc_mod

    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=False))
    sched = mbs_mod.MacroBriefScheduler.__new__(mbs_mod.MacroBriefScheduler)
    sched.times_local = []
    sched.timezone = "UTC"
    sched._startup_delay_seconds = 0.0
    sched._stop_event = asyncio.Event()
    sched._running = True
    sched._initial_scrape_complete = asyncio.Event()
    sched.settings = {}
    sched.is_active_mode = lambda: True
    sched._has_fresh_brief = AsyncMock(return_value=False)
    sched.run_once = AsyncMock()
    await sched.start()
    assert sched.run_once.await_count == 0
