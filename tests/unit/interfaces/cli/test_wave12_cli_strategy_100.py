"""Wave 12 batch 4 tests closing edge coverage gaps in CLI strategy rollback."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.interfaces.cli.subcommands import strategy as strat_cmd


@pytest.mark.asyncio
async def test_cli_strategy_rollback_success_and_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from monika.interfaces.cli import missions_cmd as mc_mod

    args = SimpleNamespace(
        strategy_action="rollback",
        config=str(tmp_path / "settings.yaml"),
    )
    monkeypatch.setattr(mc_mod, "run_profile_rollback", AsyncMock(return_value=("balanced", tmp_path / "s.yaml", True)))
    rc_ok = await strat_cmd.StrategySubcommand().execute(args)
    assert rc_ok == 0

    monkeypatch.setattr(mc_mod, "run_profile_rollback", AsyncMock(side_effect=RuntimeError("no backup")))
    rc_err = await strat_cmd.StrategySubcommand().execute(args)
    assert rc_err == 1
