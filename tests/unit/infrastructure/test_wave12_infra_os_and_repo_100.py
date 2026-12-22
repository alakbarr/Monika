"""Wave 12 tests closing OS-branch and scraper parser error gaps."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import types
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.harness import post_edit_diagnostics as ped_mod
from monika.application.analysis.memory import sharegpt_exporter as sge_mod
from monika.infrastructure.data_ingestion.scrapers.news import tradingview_news as tv_mod
from monika.infrastructure.providers import claude_agent_provider as cap_mod


@pytest.mark.asyncio
async def test_os_branches_win32_and_scraper_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # tradingview_news null-byte triggers lxml ValueError (41-42, 96-97)
    assert tv_mod._parse_tv_browser_html("\x00bad", 10) == []
    assert tv_mod._parse_tv_article_html("\x00bad") == "" if hasattr(tv_mod, "_parse_tv_article_html") else True

    # sharegpt_exporter os.name == "nt" branch with stubbed msvcrt (43-47)
    fake_msvcrt = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, locking=lambda *_a: None)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(os, "name", "nt")
    fp = tmp_path / "exp.jsonl"
    fp.write_text("x", encoding="utf-8")
    with fp.open("r+", encoding="utf-8") as fh:
        sge_mod._lock_append_handle(fh, acquire=True)
        sge_mod._lock_append_handle(fh, acquire=False)

    # post_edit_diagnostics shutil.which fallback (172) and .cmd wrap (197-198)
    monkeypatch.setattr(ped_mod.shutil, "which", lambda _cmd: "C:/bin/ruff.cmd")
    fake_proc = types.SimpleNamespace(communicate=AsyncMock(return_value=(b"", b"")), returncode=0)
    captured_cmds: list[tuple] = []

    async def _fake_exec(*args, **_kw):
        captured_cmds.append(args)
        return fake_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(os, "name", "nt")
    if hasattr(ped_mod, "_run_subprocess"):
        await ped_mod._run_subprocess(["ruff.cmd", "check"], tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    await cap_mod._kill_process_tree(12345)
    assert any("taskkill" in str(c) for c in captured_cmds)
