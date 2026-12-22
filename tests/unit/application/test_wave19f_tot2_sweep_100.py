"""Wave 19F tests closing tot=2 gaps in trade_trajectory_logger, cron_outbox, compaction summary, and antigravity_provider."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.benchmark import trade_trajectory_logger as ttl_mod
from monika.application.scheduler import cron_outbox as co_mod
from monika.infrastructure.llm.compaction import summary as sum_mod
from monika.infrastructure.providers import antigravity_provider as agp_mod


def test_trade_trajectory_logger_file_lock_roundtrip(tmp_path: Path) -> None:
    # Covers trade_trajectory_logger.py: 55, 72 (win32 msvcrt lock/unlock seek(pos))
    p = tmp_path / "traj.jsonl"
    p.write_text("line1\n", encoding="utf-8")
    with p.open("r+", encoding="utf-8") as fh:
        fh.read(3)
        with ttl_mod.file_lock(fh):
            assert fh.tell() == 3


def test_cron_outbox_evaluate_due_jobs_uses_dispatch_executor() -> None:
    # Covers cron_outbox.py: 86 (self._engine._dispatch_executor.submit(...))
    submitted: list[tuple[object, object]] = []
    fake_dto = SimpleNamespace(
        job_id="j1",
        name="n1",
        schedule_expression="@hourly",
        prompt="hi",
        target_delivery="session",
        target_destination=None,
        workdir=None,
        monitor_script=None,
        last_monitor_hash=None,
        next_run_at=1.0,
        last_run_at=None,
        last_exit_code=None,
        last_output=None,
        is_active=True,
        no_agent=False,
        pending_slot=False,
        timeout_seconds=300.0,
        created_at=1.0,
        updated_at=1.0,
        metadata_json="{}",
    )
    fake_store = SimpleNamespace(claim_due_jobs=lambda **_k: ([fake_dto], []))
    fake_exec = SimpleNamespace(submit=lambda fn, job: submitted.append((fn, job)))
    eng = SimpleNamespace(
        _lock=threading.Lock(),
        _get_store=lambda: fake_store,
        db_path=Path("unused.db"),
        misfire_grace_seconds=60.0,
        _dispatch_executor=fake_exec,
        _dispatch_job=lambda _j: None,
    )
    mgr = co_mod.CronOutboxManager(eng)
    mgr.evaluate_due_jobs(async_dispatch=True)
    assert len(submitted) == 1


@pytest.mark.asyncio
async def test_compaction_summary_returns_messages_on_degenerate_split(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers compaction/summary.py: 473 (split_idx <= 1 or split_idx >= len(non_sys) -> return messages)
    monkeypatch.setattr(sum_mod, "snap_tool_boundary", lambda *_a, **_k: 1)
    msgs = [{"role": "user", "content": f"m{i}"} for i in range(6)]
    out = await sum_mod.run_compact_with_summary_model(
        msgs,
        resolved_profile="trading",
        cfg={},
        system_prompt="",
        tools=[],
        active_client=SimpleNamespace(generate=AsyncMock(return_value="summary")),
    )
    assert out is msgs


def test_antigravity_provider_reads_max_concurrent_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers antigravity_provider.py: 106 (raw_conc is None -> os.environ.get("ANTIGRAVITY_MAX_CONCURRENT", 2))
    monkeypatch.setenv("ANTIGRAVITY_MAX_CONCURRENT", "3")
    monkeypatch.setattr(agp_mod, "resolve_provider_runtime_config", lambda *_a, **_k: {})
    monkeypatch.setattr(
        agp_mod.OpenAIProvider,
        "__init__",
        lambda self, **_k: setattr(self, "_base_ok", True),
    )
    prov = agp_mod.AntigravityProvider(model="gemini-4-helium", settings={})
    assert prov._max_concurrent == 3 and datetime.now(timezone.utc).year >= 2026
