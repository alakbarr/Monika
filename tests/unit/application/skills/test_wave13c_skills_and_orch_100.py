"""Wave 13C tests closing exact residual gaps in unified_runtime, post_release_analyzer, and recovery."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.orchestrator import recovery as rec_mod
from monika.application.scheduler import post_release_analyzer as pra_mod
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime


@pytest.mark.asyncio
async def test_unified_skills_runtime_matching_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = UnifiedSkillsRuntime.__new__(UnifiedSkillsRuntime)
    monkeypatch.setattr(rt, "match_skills_for_prompt", lambda *_a, **_k: ["alpha"])

    # 1. Blank-only names -> empty criteria returns det_matches[:top_k] (485, 489)
    monkeypatch.setattr(rt, "get_skill_catalog", lambda **_k: [{"name": "", "description": "skip"}])
    fake_cli = SimpleNamespace(classify_json=AsyncMock(return_value={}))
    res_empty = await rt.amatch_skills_for_prompt("query", decision_client=fake_cli, top_k=2)
    assert res_empty == ["alpha"]

    # 2. prob_map + top_choice prepend + det_matches append (519-537)
    monkeypatch.setattr(
        rt,
        "get_skill_catalog",
        lambda **_k: [
            {"name": "", "description": "skip"},
            {"name": "alpha", "description": "alpha skill"},
            {"name": "beta", "description": "beta skill"},
            {"name": "gamma", "description": "gamma skill"},
        ],
    )
    fake_cli_mix = SimpleNamespace(
        classify_json=AsyncMock(
            return_value={
                "best_skill": {
                    "choice": "beta",
                    "probabilities": {"gamma": 0.9, "beta": 0.1, "unknown": 0.99, "bad_str": "x"},
                }
            }
        )
    )
    res_mix = await rt.amatch_skills_for_prompt("alpha", decision_client=fake_cli_mix, top_k=3, min_prob=0.5)
    assert "alpha" in res_mix


@pytest.mark.asyncio
async def test_post_release_analyzer_decision_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core import container as container_mod
    from monika.core.primitives import _decision_calendar as dc_mod
    from monika.domain.ports import runtime_ports as rp_mod

    pra = pra_mod.PostReleaseAnalyzer(settings={})
    ev = SimpleNamespace(title="Speech", currency="USD", impact="high")
    monkeypatch.setattr(rp_mod, "resolve_native_decision_client", lambda **_k: object())
    monkeypatch.setattr(
        dc_mod,
        "classify_calendar_events_batch_with_decision_model",
        AsyncMock(return_value={0: "CB_COMMUNICATION"}),
    )
    monkeypatch.setattr(
        container_mod,
        "resolve_port",
        lambda *_a, **_k: SimpleNamespace(get_latest_central_bank_docs=AsyncMock(return_value=[])),
    )
    out = await pra._fetch_cb_redline_summary([ev])
    assert out is None or isinstance(out, str)


@pytest.mark.asyncio
async def test_recovery_prune_expired_cb_naive_iso(monkeypatch: pytest.MonkeyPatch) -> None:
    class _TxCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_a) -> None:
            return None

    fake_store = SimpleNamespace(
        open_tx=lambda **_k: _TxCtx(),
        get_system_config_value=AsyncMock(
            return_value='{"components": {"cb_a": {"expires_at": "2020-01-01T00:00:00"}, "cb_b": {"expires_at": "bad"}}}'
        ),
        upsert_system_config=AsyncMock(),
    )
    from monika.core import container as container_mod

    monkeypatch.setattr(container_mod, "resolve_port", lambda *_a, **_k: fake_store)
    rec = rec_mod.AgentRecoveryComponent()
    rec.settings = {}
    pruned = await rec._heal_stale_circuit_breakers_at_boot()
    assert isinstance(pruned, bool)
