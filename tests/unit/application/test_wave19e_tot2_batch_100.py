"""Wave 19E tests closing exact tot=2 gaps in post_edit_diagnostics, cognitive_strategy_auditor, doctor probes/checks, and sandboxed_agent_evals."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent.harness import post_edit_diagnostics as ped_mod
from monika.application.analysis.council import cognitive_strategy_auditor as csa_mod
from monika.application.diagnostics import _doctor_runtime_probes as drp_mod
from monika.application.diagnostics import doctor as doc_mod
from monika.application.evals import sandboxed_agent_evals as sae_mod
from monika.core import paths as paths_mod


def test_post_edit_diagnostics_local_ruff_binary_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers post_edit_diagnostics.py: 172 (return shutil.which("ruff") when local ruff absent)
    fake_exe = tmp_path / "python"
    fake_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(ped_mod.sys, "executable", str(fake_exe))
    monkeypatch.setattr(ped_mod.shutil, "which", lambda _name: "/usr/bin/ruff")
    assert ped_mod._resolve_ruff_binary(None, is_windows=False) == "/usr/bin/ruff"


def test_doctor_ea_heartbeat_sys_candidate_and_live_warn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers _doctor_runtime_probes.py: 163 (sys_cand.exists() returns sys_cand)
    # Covers doctor.py: 293 (is_paper=False records WARN)
    hb = tmp_path / "ea_heartbeat.txt"
    hb.write_text("magic=1", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "get_default_mt5_common_dir", lambda: tmp_path)
    assert drp_mod._resolve_ea_heartbeat_path({}) == hb

    records: list[tuple[str, str, str, str]] = []
    d = doc_mod.SystemDoctor.__new__(doc_mod.SystemDoctor)
    d._record = lambda cat, key, status, msg: records.append((cat, key, status, msg))
    d.check_configuration({"trading": {"paper_trading": {"enabled": False}}, "llm": {"task_roles": {}}})
    assert any(r[1] == "paper_trading" and r[2] == "WARN" for r in records)


@pytest.mark.asyncio
async def test_cognitive_strategy_auditor_track1_none_vetoes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cognitive_strategy_auditor.py: 477 (return t1_res when non-None and within 09:38 ET cutoff)
    from monika.application.analysis.council import _track1_decision_cascade as t1_mod

    fake_cli = SimpleNamespace(
        model_name="fake-dec",
        supports_native_decisions=True,
        classify_json=AsyncMock(
            return_value={
                "_noul_probs": {
                    "has_corporate_poison": 0.05,
                    "has_earnings_shock_conflict": 0.05,
                    "has_systemic_crash_veto": 0.05,
                    "needs_system2_debate": 0.05,
                    "has_short_squeeze_catalyst": 0.05,
                    "contains_prompt_manipulation": 0.05,
                },
                "setup_quality": 2.5,
                "_score_spread_confidences": {"setup_quality": 0.9},
            }
        ),
    )
    monkeypatch.setattr(t1_mod, "resolve_native_decision_client", lambda **_k: fake_cli)
    as_of_ok = datetime(2026, 8, 3, 13, 31, tzinfo=timezone.utc)
    monkeypatch.setattr(csa_mod.clock, "now", lambda: as_of_ok)
    out = await csa_mod._enforce_e8_track1_fail_closed(
        candidate={"symbol": "AAPL.US", "strategy_id": "equity_gap_fade_bear_short", "direction": "sell"},
        settings={"llm": {"decision_ensemble": {"enabled": False}}},
        model_gateway=SimpleNamespace(resolve_client_with_fallback=lambda *_a, **_k: None),
        macro_brief=None,
        telemetry=None,
        sizing_mode="standard",
        recent_symbol_news=None,
        manifest={},
        as_of=as_of_ok,
    )
    assert out.get("track") == "track1_text" and out.get("approved") is True


@pytest.mark.asyncio
async def test_sandboxed_agent_evals_mast_batch_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers sandboxed_agent_evals.py: 609 (mast_res.passed and len(sem_modes) != 2)
    monkeypatch.setattr(sae_mod, "evaluate_mast_regression_gate", lambda: sae_mod.AuditResult("m", "d", True, "ok"))
    monkeypatch.setattr(sae_mod, "classify_harness_signals_batch_async", AsyncMock(return_value=["only_one"]))
    monkeypatch.setattr(sae_mod, "run_empirical_probes_1_to_28", lambda: [])
    rep = await sae_mod.run_sandboxed_agent_evals()
    assert rep.mast_gate_result.passed is False and "MAST batch mismatch" in rep.mast_gate_result.detail
