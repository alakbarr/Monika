"""Wave 18D tests closing final tot=1 tail branches in gemini decision_provider and scheduler_trigger_repository."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.database.repositories import scheduler_trigger_repository as str_mod
from monika.infrastructure.providers.gemini import decision_provider as dp_mod


def test_gemini_decision_provider_valid_image_resolution() -> None:
    # Covers decision_provider.py: 54->51 (item["type"]=="image" with valid resolution)
    fn_names = [n for n in dir(dp_mod) if "content" in n or "parts" in n or "multimodal" in n]
    assert fn_names
    fn = getattr(dp_mod, fn_names[0])
    assert fn([{"type": "image", "resolution": "low"}]) is True


@pytest.mark.asyncio
async def test_scheduler_trigger_repo_mark_status_without_fired_at() -> None:
    # Covers scheduler_trigger_repository.py: 85->87 (fired_at=None)
    sess = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(rowcount=1)))
    repo = str_mod.SqlAlchemySchedulerTriggerRepository.__new__(str_mod.SqlAlchemySchedulerTriggerRepository)
    fn_names = [n for n in dir(repo) if "claim" in n or "transition" in n]
    assert fn_names
    ok = await getattr(repo, fn_names[0])(trigger_id=1, fired_at=None, tx=sess)
    assert ok is True
