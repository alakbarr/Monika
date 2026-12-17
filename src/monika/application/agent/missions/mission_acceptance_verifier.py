"""Deterministic 8-Point Statistical Proof Gate and multi-archetype mission verifiers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any

import numpy as np

from monika.application.backtest.statistical_tests import (
    benjamini_hochberg_adjusted_p,
    deflated_sharpe_ratio,
)
from monika.application.backtest.weekly_consistency import compute_weekly_and_robustness_metrics
from monika.core.config.custom_strategy_profiles import (
    StatisticalCertification,
    compute_certification_hmac,
)
from monika.domain.ports.mission_store_port import MissionAcceptanceCriteria
from monika.domain.risk._approval_models import _resolve_mandate_secret

_FORBIDDEN_PLACEHOLDERS: tuple[str, ...] = ("TODO", "TBD", "PLACEHOLDER")
_TEXT_SUFFIXES: frozenset[str] = frozenset({".md", ".txt", ".rst", ".csv", ".json", ".html"})


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of deterministic mission acceptance verification."""

    passed: bool
    failed_gates: list[str]
    scorecard_lines_id: list[str]
    certification: StatisticalCertification | None = None
    metrics_summary: dict[str, Any] = field(default_factory=dict)


def _cap_finite(value: float, ceiling: float = 999.0) -> float:
    if math.isinf(value):
        return ceiling if value > 0 else 0.0
    return max(0.0, float(value))


def verify_strategy_8_point_proof(
    profile_id: str,
    verified_run_id: str,
    mission_id: str | None,
    strategy_code_hashes: Mapping[str, str],
    dataset_hash: str,
    data_source: str,
    is_pf: float,
    oos_trades: Sequence[object],
    n_trials_total: int,
    n_distinct_families: int,
    exploration_trial_srs: Sequence[float],
    exploration_p_values: Sequence[float],
    holdout_peeks: int,
    cscv_pbo: float,
    stressed_2x_pf: float,
    plateau_min_pf: float,
    boundary_leakage: bool,
    rt_cost_ratio_max: float,
    criteria: MissionAcceptanceCriteria,
    *,
    active_secret: bytes | None = None,
    key_id: str | None = None,
) -> VerificationResult:
    """Evaluate all 8 institutional statistical proof gates and sign certification on pass."""
    m = compute_weekly_and_robustness_metrics(oos_trades)
    if m.insufficient_sample:
        return VerificationResult(
            passed=False,
            failed_gates=["P1_INSUFFICIENT_SAMPLE"],
            scorecard_lines_id=["❌ P1 Integritas Data & Biaya: Data trade OOS tidak valid atau tidak mencukupi."],
            certification=None,
            metrics_summary={"insufficient_sample": True},
        )

    n_eff = max(1, n_distinct_families, int(math.ceil(max(1, n_trials_total) / 3.0)))
    h0_floor = 1.0 / math.sqrt(max(2, m.n_trades))
    finite_srs = [float(x) for x in exploration_trial_srs if math.isfinite(x) and -0.5 <= x <= 1.0]
    emp_std = float(np.std(finite_srs, ddof=1)) if len(finite_srs) >= 2 else 0.0
    sr_std = max(emp_std, h0_floor)
    dsr = deflated_sharpe_ratio(
        observed_sr=m.per_trade_sr,
        n_trials=n_eff,
        n_obs=m.n_trades,
        skew=m.skew,
        excess_kurt=m.excess_kurt,
        sr_std=sr_std,
    )

    p_values_all = [float(p) if math.isfinite(p) else 1.0 for p in exploration_p_values] + [m.weekly_p_value]
    fdr_q = benjamini_hochberg_adjusted_p(p_values_all)[-1]
    is_to_oos_ratio = _cap_finite(m.profit_factor) / max(1e-9, _cap_finite(is_pf))

    p1_ok = (
        (not boundary_leakage)
        and (m.total_weeks >= criteria.min_oos_weeks)
        and (m.n_trades >= criteria.min_oos_trades)
        and (rt_cost_ratio_max <= criteria.max_rt_cost_ratio)
    )
    p2_ok = (dsr >= criteria.min_dsr) and (fdr_q < criteria.max_fdr_q)
    p3_ok = (cscv_pbo <= criteria.max_cscv_pbo) and (is_to_oos_ratio >= criteria.min_is_to_oos_pf_ratio)
    p4_ok = (
        (m.pf_lcb_95 > criteria.min_pf_lcb_95)
        and (m.weekly_p_value < criteria.max_weekly_p_value)
        and (m.trimmed_profit_factor > criteria.min_jackknife_pf)
        and (m.trimmed_net_return_pct > 0.0)
    )
    p5_ok = (
        (m.profit_factor >= criteria.min_oos_profit_factor)
        and (m.avg_trades_per_week >= criteria.min_trades_per_week)
        and (m.profitable_weeks_pct >= criteria.min_profitable_weeks_pct)
        and (m.worst_week_pnl_pct >= -criteria.max_weekly_drawdown_pct)
        and (m.max_consecutive_losing_weeks <= criteria.max_consecutive_losing_weeks)
    )
    p6_ok = (m.mc_var95_dd <= criteria.max_drawdown_pct) and (m.risk_of_ruin_prob < criteria.max_risk_of_ruin_prob)
    p7_ok = (stressed_2x_pf >= criteria.min_stressed_2x_pf) and (plateau_min_pf >= criteria.min_plateau_pf)
    single_sym_fail = (
        m.n_symbols > 1
        and m.max_single_symbol_share > criteria.max_single_symbol_share
        and m.other_symbols_net_negative
    )
    p8_ok = (
        (m.first_half_pf >= criteria.min_half_oos_pf)
        and (m.second_half_pf >= criteria.min_half_oos_pf)
        and (not single_sym_fail)
    )

    gates: list[tuple[str, bool, str]] = [
        (
            "P1",
            p1_ok,
            f"{'✅' if p1_ok else '❌'} P1 Integritas Data & Biaya: {m.total_weeks} minggu, "
            f"{m.n_trades} trade, leakage={boundary_leakage}, biaya={rt_cost_ratio_max:.2f}",
        ),
        (
            "P2",
            p2_ok,
            f"{'✅' if p2_ok else '❌'} P2 Anti-Data-Mining: DSR={dsr:.3f}, FDR-q={fdr_q:.4f}, n_eff={n_eff}",
        ),
        (
            "P3",
            p3_ok,
            f"{'✅' if p3_ok else '❌'} P3 Anti-Overfitting: CSCV PBO={cscv_pbo:.2f}, rasio OOS/IS PF={is_to_oos_ratio:.2f}",
        ),
        (
            "P4",
            p4_ok,
            f"{'✅' if p4_ok else '❌'} P4 Signifikansi & Outlier: PF LCB95={m.pf_lcb_95:.2f}, "
            f"p={m.weekly_p_value:.4f}, Jackknife PF={m.trimmed_profit_factor:.2f}",
        ),
        (
            "P5",
            p5_ok,
            f"{'✅' if p5_ok else '❌'} P5 Konsistensi Mingguan: PF={m.profit_factor:.2f}, "
            f"{m.avg_trades_per_week:.1f}/minggu, profit {m.profitable_weeks_pct:.1f}%, "
            f"streak rugi={m.max_consecutive_losing_weeks}",
        ),
        (
            "P6",
            p6_ok,
            f"{'✅' if p6_ok else '❌'} P6 Risiko Monte Carlo: VaR95 DD={m.mc_var95_dd:.2f}%, "
            f"RoR={m.risk_of_ruin_prob:.4f}",
        ),
        (
            "P7",
            p7_ok,
            f"{'✅' if p7_ok else '❌'} P7 Stress 2x & Plateau: Stress PF={stressed_2x_pf:.2f}, "
            f"Plateau PF={plateau_min_pf:.2f}",
        ),
        (
            "P8",
            p8_ok,
            f"{'✅' if p8_ok else '❌'} P8 Stabilitas Rezim & Simbol: H1 PF={m.first_half_pf:.2f}, "
            f"H2 PF={m.second_half_pf:.2f}, dominasi={m.max_single_symbol_share:.2f}",
        ),
    ]

    failed_gates = [gid for gid, ok, _ in gates if not ok]
    scorecard_lines_id = [line for _, _, line in gates]
    metrics_summary: dict[str, Any] = {
        "oos_pf": _cap_finite(m.profit_factor),
        "is_pf": _cap_finite(is_pf),
        "oos_pf_lcb_95": _cap_finite(m.pf_lcb_95),
        "dsr": dsr,
        "fdr_q_value": fdr_q,
        "cscv_pbo": cscv_pbo,
        "weekly_p_value": m.weekly_p_value,
        "jackknife_trimmed_pf": _cap_finite(m.trimmed_profit_factor),
        "stressed_2x_pf": _cap_finite(stressed_2x_pf),
        "plateau_min_pf": _cap_finite(plateau_min_pf),
        "oos_first_half_pf": _cap_finite(m.first_half_pf),
        "oos_second_half_pf": _cap_finite(m.second_half_pf),
        "max_single_symbol_share": m.max_single_symbol_share,
        "mc_var95_dd": m.mc_var95_dd,
        "mc_var99_dd": m.mc_var99_dd,
        "risk_of_ruin_prob": m.risk_of_ruin_prob,
        "oos_weeks": m.total_weeks,
        "oos_trades": m.n_trades,
        "oos_trades_per_week": m.avg_trades_per_week,
        "profitable_weeks_pct": m.profitable_weeks_pct,
        "worst_week_pnl_pct": m.worst_week_pnl_pct,
        "max_consecutive_losing_weeks": m.max_consecutive_losing_weeks,
    }

    if failed_gates:
        return VerificationResult(
            passed=False,
            failed_gates=failed_gates,
            scorecard_lines_id=scorecard_lines_id,
            certification=None,
            metrics_summary=metrics_summary,
        )

    resolved_secret, _, resolved_key_id = _resolve_mandate_secret()
    secret_bytes = active_secret if active_secret is not None else resolved_secret
    cert_key_id = key_id if key_id is not None else resolved_key_id

    cert_fields: dict[str, Any] = {
        "verified_run_id": verified_run_id,
        "mission_id": mission_id,
        "key_id": cert_key_id,
        "certification_hmac": "0" * 64,
        "strategy_code_hashes": dict(strategy_code_hashes),
        "dataset_hash": dataset_hash,
        "data_source": data_source,
        "n_trials_total": max(1, n_trials_total),
        "n_effective_trials": n_eff,
        "holdout_peeks": max(1, min(15, holdout_peeks)),
        "is_pf": metrics_summary["is_pf"],
        "oos_pf": metrics_summary["oos_pf"],
        "oos_pf_lcb_95": metrics_summary["oos_pf_lcb_95"],
        "dsr": max(0.0, min(1.0, dsr)),
        "fdr_q_value": max(0.0, min(1.0, fdr_q)),
        "cscv_pbo": max(0.0, min(1.0, cscv_pbo)),
        "jackknife_trimmed_pf": metrics_summary["jackknife_trimmed_pf"],
        "stressed_2x_pf": metrics_summary["stressed_2x_pf"],
        "plateau_min_pf": metrics_summary["plateau_min_pf"],
        "oos_first_half_pf": metrics_summary["oos_first_half_pf"],
        "oos_second_half_pf": metrics_summary["oos_second_half_pf"],
        "max_single_symbol_share": max(0.0, min(1.0, m.max_single_symbol_share)),
        "mc_var95_dd": max(0.0, min(100.0, m.mc_var95_dd)),
        "mc_var99_dd": max(0.0, min(100.0, m.mc_var99_dd)),
        "risk_of_ruin_prob": max(0.0, min(1.0, m.risk_of_ruin_prob)),
        "oos_weeks": max(1, m.total_weeks),
        "oos_trades": max(1, m.n_trades),
        "oos_trades_per_week": max(0.0, m.avg_trades_per_week),
        "profitable_weeks_pct": max(0.0, min(100.0, m.profitable_weeks_pct)),
        "worst_week_pnl_pct": max(-100.0, min(1000.0, m.worst_week_pnl_pct)),
        "max_consecutive_losing_weeks": max(0, m.max_consecutive_losing_weeks),
        "all_8_gates_passed": True,
        "scorecard_lines_id": scorecard_lines_id,
    }
    cert_fields["certification_hmac"] = compute_certification_hmac(profile_id, cert_fields, secret_bytes)
    certification = StatisticalCertification.model_validate(cert_fields)

    return VerificationResult(
        passed=True,
        failed_gates=[],
        scorecard_lines_id=scorecard_lines_id,
        certification=certification,
        metrics_summary=metrics_summary,
    )


def verify_deliverable_mission(
    deliverable_paths: Sequence[str | Path],
    criteria: MissionAcceptanceCriteria,
    *,
    verified_sources_count: int = 0,
) -> VerificationResult:
    """Verify deep-research deliverables for existence, extensions, placeholders, sections, and sources."""
    failed_gates: list[str] = []
    scorecard: list[str] = []
    paths = [Path(p) for p in deliverable_paths]

    existing_paths: list[Path] = []
    missing_or_empty = False
    for path in paths:
        if path.is_file() and path.stat().st_size > 0:
            existing_paths.append(path)
        else:
            missing_or_empty = True

    files_ok = len(paths) > 0 and not missing_or_empty
    if not files_ok:
        failed_gates.append("DELIVERABLE_FILES")
    scorecard.append(
        f"{'✅' if files_ok else '❌'} Kelengkapan Berkas: {len(existing_paths)}/{len(paths)} file valid & tidak kosong"
    )

    present_exts = {p.suffix.lower() for p in existing_paths}
    missing_exts = [ext for ext in criteria.required_deliverable_extensions if ext.lower() not in present_exts]
    ext_ok = len(missing_exts) == 0
    if not ext_ok:
        failed_gates.append("DELIVERABLE_EXTENSIONS")
    scorecard.append(f"{'✅' if ext_ok else '❌'} Ekstensi Wajib: {'Lengkap' if ext_ok else ', '.join(missing_exts)}")

    combined_text_parts: list[str] = []
    for p in existing_paths:
        if p.suffix.lower() in _TEXT_SUFFIXES:
            combined_text_parts.append(p.read_text(encoding="utf-8", errors="replace"))
    combined_text = "\n".join(combined_text_parts)
    upper_text = combined_text.upper()

    found_placeholders = [ph for ph in _FORBIDDEN_PLACEHOLDERS if ph in upper_text]
    placeholder_ok = len(found_placeholders) == 0
    if not placeholder_ok:
        failed_gates.append("DELIVERABLE_PLACEHOLDERS")
    scorecard.append(
        f"{'✅' if placeholder_ok else '❌'} Kebersihan Placeholder: "
        f"{'Bebas TODO/TBD/PLACEHOLDER' if placeholder_ok else ', '.join(found_placeholders)}"
    )

    missing_sections = [sec for sec in criteria.required_sections if sec.lower() not in combined_text.lower()]
    sections_ok = len(missing_sections) == 0
    if not sections_ok:
        failed_gates.append("DELIVERABLE_SECTIONS")
    scorecard.append(
        f"{'✅' if sections_ok else '❌'} Bagian Wajib: {'Lengkap' if sections_ok else ', '.join(missing_sections)}"
    )

    sources_ok = verified_sources_count >= criteria.min_verified_sources
    if not sources_ok:
        failed_gates.append("DELIVERABLE_SOURCES")
    scorecard.append(
        f"{'✅' if sources_ok else '❌'} Sumber Terverifikasi: {verified_sources_count}/{criteria.min_verified_sources}"
    )

    return VerificationResult(
        passed=len(failed_gates) == 0,
        failed_gates=failed_gates,
        scorecard_lines_id=scorecard,
        certification=None,
        metrics_summary={
            "deliverable_count": len(existing_paths),
            "verified_sources_count": verified_sources_count,
        },
    )


def verify_general_checklist_mission(
    completed_checks: Mapping[str, str],
    criteria: MissionAcceptanceCriteria,
) -> VerificationResult:
    """Verify that every required checklist item has non-empty evidence."""
    failed_gates: list[str] = []
    scorecard: list[str] = []
    checks = list(criteria.required_checks)

    if not checks:
        has_any = any(str(v).strip() for v in completed_checks.values())
        if not has_any:
            failed_gates.append("CHECKLIST_EMPTY")
        scorecard.append(
            f"{'✅' if has_any else '❌'} Checklist Umum: {'Bukti tersedia' if has_any else 'Belum ada bukti eksekusi'}"
        )
        return VerificationResult(
            passed=has_any,
            failed_gates=failed_gates,
            scorecard_lines_id=scorecard,
            metrics_summary={"checked_count": len(completed_checks)},
        )

    for item in checks:
        evidence = str(completed_checks.get(item, "")).strip()
        ok = bool(evidence)
        if not ok:
            failed_gates.append(f"CHECK_{item}")
        scorecard.append(f"{'✅' if ok else '❌'} {item}: {evidence if ok else 'Belum ada bukti'}")

    return VerificationResult(
        passed=len(failed_gates) == 0,
        failed_gates=failed_gates,
        scorecard_lines_id=scorecard,
        metrics_summary={"checked_count": len(checks) - len(failed_gates), "total_checks": len(checks)},
    )


def verify_coding_or_contract_mission(
    deliverable_paths: Sequence[str | Path],
    criteria: MissionAcceptanceCriteria,
    *,
    completed_checks: Mapping[str, str] | None = None,
    diff_summary: str = "",
    verified_sources_count: int = 0,
) -> VerificationResult:
    """Deterministic acceptance verifier for coding/engineering and structured contract missions."""
    import ast

    failed_gates: list[str] = []
    scorecard: list[str] = []
    checks_map = dict(completed_checks or {})
    paths = [Path(p) for p in deliverable_paths]

    if criteria.workspace_root:
        ws_exists = Path(criteria.workspace_root).is_dir()
        if not ws_exists:
            failed_gates.append("WORKSPACE_MISSING")
        scorecard.append(
            f"{'✅' if ws_exists else '❌'} Workspace: {criteria.workspace_root if ws_exists else 'direktori tidak ditemukan'}"
        )

    valid_files: list[Path] = []
    syntax_errors: list[str] = []
    for path in paths:
        if not path.is_file() or path.stat().st_size <= 0:
            failed_gates.append(f"DELIVERABLE_INVALID:{path}")
            continue
        valid_files.append(path)
        if path.suffix.lower() == ".py":
            try:
                ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
            except SyntaxError as exc:
                syntax_errors.append(f"{path.name}:L{exc.lineno}")

    if paths:
        scorecard.append(
            f"{'✅' if len(valid_files) == len(paths) else '❌'} Berkas: {len(valid_files)}/{len(paths)} valid"
        )
    if syntax_errors:
        failed_gates.append("PYTHON_SYNTAX_ERROR")
        scorecard.append(f"❌ Python AST: error sintaks pada {', '.join(syntax_errors)}")

    if criteria.required_deliverable_extensions or criteria.required_sections or criteria.min_verified_sources > 0:
        deliv_res = verify_deliverable_mission(paths, criteria, verified_sources_count=verified_sources_count)
        for gate in deliv_res.failed_gates:
            if gate not in failed_gates and (gate != "DELIVERABLE_FILES" or paths):
                failed_gates.append(gate)
        scorecard.extend(deliv_res.scorecard_lines_id)

    missing_contracts: list[str] = []
    for item in criteria.contract_items:
        cid = str(item.get("id") or "")
        desc = str(item.get("description") or cid)
        ev = str(checks_map.get(cid) or checks_map.get(desc) or "").strip()
        if not ev:
            missing_contracts.append(cid or desc)
            failed_gates.append(f"CONTRACT_{cid or 'ITEM'}")
    if criteria.contract_items:
        passed_c = len(criteria.contract_items) - len(missing_contracts)
        scorecard.append(
            f"{'✅' if not missing_contracts else '❌'} Kontrak Tugas: {passed_c}/{len(criteria.contract_items)} terverifikasi"
        )

    if criteria.required_checks:
        chk_res = verify_general_checklist_mission(checks_map, criteria)
        failed_gates.extend(g for g in chk_res.failed_gates if g not in failed_gates)
        scorecard.extend(chk_res.scorecard_lines_id)

    has_any_evidence = (
        bool(valid_files) or any(str(v).strip() for v in checks_map.values()) or bool(diff_summary.strip())
    )
    if not has_any_evidence:
        failed_gates.append("NO_VERIFIABLE_EVIDENCE")
        scorecard.append("❌ Bukti Nyata: tidak ada diff workspace, file deliverable, maupun check terverifikasi.")

    return VerificationResult(
        passed=len(failed_gates) == 0,
        failed_gates=failed_gates,
        scorecard_lines_id=scorecard,
        metrics_summary={
            "valid_files": len(valid_files),
            "contract_items_total": len(criteria.contract_items),
            "contract_items_passed": len(criteria.contract_items) - len(missing_contracts),
        },
    )


async def verify_coding_or_contract_mission_async(
    deliverable_paths: Sequence[str | Path],
    criteria: MissionAcceptanceCriteria,
    *,
    completed_checks: Mapping[str, str] | None = None,
    diff_summary: str = "",
    verified_sources_count: int = 0,
    verified_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> VerificationResult:
    """Enforce deterministic checks, SSoT VerificationEvidenceLedger proof, and `verification_commands`."""
    base = verify_coding_or_contract_mission(
        deliverable_paths,
        criteria,
        completed_checks=completed_checks,
        diff_summary=diff_summary,
        verified_sources_count=verified_sources_count,
    )
    failed_gates = list(base.failed_gates)
    scorecard = list(base.scorecard_lines_id)
    metrics = dict(base.metrics_summary)

    checks_map = dict(completed_checks or {})
    claims_execution = bool(criteria.contract_items or criteria.required_checks or checks_map)
    if verified_evidence is not None and claims_execution and not criteria.verification_commands:
        passed_records = [
            ev
            for ev in verified_evidence
            if isinstance(ev, Mapping)
            and ev.get("status") == "passed"
            and ev.get("category")
            in {"test_execution", "file_mutation", "execution", "code_syntax", "browser_observation"}
        ]
        if not passed_records:
            failed_gates.append("LEDGER_EVIDENCE_MISSING")
            scorecard.append(
                "❌ VerificationEvidenceLedger: klaim checks/kontrak ditolak karena tidak ada bukti eksekusi nyata berstatus passed."
            )
        metrics["ledger_passed_records"] = len(passed_records)

    ws_root = str(criteria.workspace_root or "").strip()
    if criteria.verification_commands:
        if not ws_root or not await asyncio.to_thread(Path(ws_root).is_dir):
            failed_gates.append("VERIFY_CMD_NO_WORKSPACE")
            scorecard.append(
                "❌ Perintah Verifikasi: workspace_root tidak valid untuk menjalankan verification_commands."
            )
        else:
            from monika.application.analysis.tools.terminal_process_engine import TerminalProcessEngine

            ckpt = Path(ws_root) / ".monika" / "verify_processes.json"
            engine = TerminalProcessEngine(checkpoint_path=str(ckpt))
            cmd_pass_count = 0
            for idx, cmd in enumerate(criteria.verification_commands, start=1):
                clean_cmd = str(cmd or "").strip()
                if not clean_cmd:
                    continue
                res = await asyncio.to_thread(
                    engine.execute,
                    command=clean_cmd,
                    timeout=60,
                    workdir=ws_root,
                    promote_on_timeout=False,
                )
                rc = res.get("exit_code", res.get("returncode"))
                ok = bool(res.get("success", False)) and (rc is None or rc == 0)
                if ok:
                    cmd_pass_count += 1
                    scorecard.append(f"✅ Verify Cmd #{idx}: {clean_cmd[:80]} (exit=0)")
                else:
                    failed_gates.append(f"VERIFY_CMD_FAILED:{idx}")
                    err_snip = str(res.get("error") or res.get("stderr") or res.get("output") or "")[:180]
                    scorecard.append(f"❌ Verify Cmd #{idx} gagal (rc={rc}): {clean_cmd[:60]} -> {err_snip}")
            metrics["verification_commands_passed"] = cmd_pass_count
            metrics["verification_commands_total"] = len(criteria.verification_commands)

    return VerificationResult(
        passed=len(failed_gates) == 0,
        failed_gates=failed_gates,
        scorecard_lines_id=scorecard,
        metrics_summary=metrics,
    )
