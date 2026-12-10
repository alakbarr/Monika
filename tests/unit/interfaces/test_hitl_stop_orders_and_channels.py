"""Hermetic unit tests for Wave 3 HITL stop orders, profile activation/rollback, Telegram /missions, and CLI missions."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat.action_execution import ActionExecutionComponent
from monika.application.agent.chat.action_state import ActionStateComponent
from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.agent.missions.mission_service import (
    clear_autonomous_mission_service,
)
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.application.analysis.tools.definitions.trading import PROPOSE_ACTION
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
    save_custom_profile,
)
from monika.core.config.operator_commands import CLI_COMMAND_SPECS, DEFAULT_COMMAND_SPECS
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.container import clear_container_singleton, get_container
from monika.domain.ports.mission_store_port import (
    ExperimentTrialRecord,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)
from monika.interfaces.cli import missions_cmd
from monika.interfaces.telegram.controllers.admin_missions import (
    build_mission_approval_keyboard,
    build_mission_decision_keyboard,
    handle_mission_callback,
    handle_missions_command,
    handle_profile_rollback_command,
    render_mission_status_text,
    render_profile_approval_card,
)
from monika.interfaces.telegram.controllers.callback_dispatch import handle_callback_query


class _FakeMissionStore:
    def __init__(self) -> None:
        self.missions: dict[str, MissionRecord] = {}
        self.pareto: dict[str, list[ExperimentTrialRecord]] = {}
        self.approvals: dict[str, MissionApprovalRecord] = {}
        self.steering: list[tuple[str, str, str]] = []

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        self.missions[record.mission_id] = record
        return record

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        return self.missions.get(mission_id)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        return None

    async def list_missions(self, *, statuses: Any = None, limit: int = 25) -> list[MissionRecord]:
        return list(self.missions.values())[:limit]

    async def list_recoverable_missions(self) -> list[MissionRecord]:
        return []

    async def update_mission_state(self, mission_id: str, **kwargs: Any) -> MissionRecord | None:
        m = self.missions.get(mission_id)
        if m is None:
            return None
        if kwargs.get("status") is not None:
            m.status = kwargs["status"]
        return m

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
    ) -> MissionRecord | None:
        m = self.missions.get(mission_id)
        if m is None:
            return None
        m.budget = replace(
            m.budget,
            max_waves=m.budget.max_waves + extra_waves,
            max_wall_clock_hours=m.budget.max_wall_clock_hours + extra_hours,
            max_paid_cost_usd=m.budget.max_paid_cost_usd + extra_paid_cost_usd,
        )
        return m

    async def record_wave(self, wave: Any) -> None:
        return None

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[Any]:
        return []

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]:
        return True, 1

    async def list_experiments(
        self, mission_id: str, *, stage: str | None = None, limit: int = 50
    ) -> list[ExperimentTrialRecord]:
        return []

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[ExperimentTrialRecord]:
        return self.pareto.get(mission_id, [])[:limit]

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        return True, 1, 5

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        self.steering.append((mission_id, instruction, actor))
        return len(self.steering)

    async def pop_pending_steering_events(self, mission_id: str) -> list[Any]:
        return []

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        self.approvals[approval.approval_id] = approval
        return approval

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None:
        return self.approvals.get(approval_id)

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]:
        return [a for a in self.approvals.values() if a.status == "PENDING"]

    async def resolve_approval(
        self, approval_id: str, *, status: str, resolved_by: str, resolution_note: str = ""
    ) -> MissionApprovalRecord | None:
        ap = self.approvals.get(approval_id)
        if ap is None:
            return None
        ap.status = status
        ap.resolved_by = resolved_by
        ap.resolution_note = resolution_note
        return ap


class _ChatHarness(ActionStateComponent, ActionExecutionComponent):
    def __init__(self, settings: dict[str, Any], *, is_admin: bool = True) -> None:
        self.settings = settings
        self.is_admin = is_admin
        self.user_id = 999
        self._pending_actions: dict[str, PendingAction] = {}
        self._session_approvals: dict[str, Any] = {}
        self._proposals_paused = False
        self._consecutive_denials = 0
        self.guardrail_controller = SimpleNamespace(
            validate_tool_call=lambda **_kw: SimpleNamespace(allowed=True, guard_name="ok", reason="")
        )
        self.execution_service = None

    def _instrument_executor(self, _executor: Any) -> None:
        return None


def _make_custom_profile(
    tmp_path: Path, secret: bytes = b"test_secret_key_1234567890", *, tamper: bool = False
) -> CustomStrategyProfileSpec:
    cert_kwargs: dict[str, Any] = dict(
        verified_run_id="run_wave3_001",
        mission_id="msn_test_1",
        key_id="k1",
        certification_hmac="0" * 64,
        strategy_code_hashes={"custom_xau_brk": "a" * 64},
        dataset_hash="b" * 32,
        data_source="mt5_local_db",
        n_trials_total=50,
        n_effective_trials=20,
        holdout_peeks=1,
        is_pf=2.4,
        oos_pf=2.2,
        oos_pf_lcb_95=1.45,
        dsr=0.97,
        fdr_q_value=0.02,
        cscv_pbo=0.18,
        jackknife_trimmed_pf=1.65,
        stressed_2x_pf=1.55,
        plateau_min_pf=1.40,
        oos_first_half_pf=1.35,
        oos_second_half_pf=1.45,
        max_single_symbol_share=0.45,
        mc_var95_dd=8.5,
        mc_var99_dd=11.0,
        risk_of_ruin_prob=0.002,
        oos_weeks=20,
        oos_trades=220,
        oos_trades_per_week=14.0,
        profitable_weeks_pct=72.0,
        worst_week_pnl_pct=-3.5,
        max_consecutive_losing_weeks=2,
        all_8_gates_passed=True,
    )
    cert = StatisticalCertification(**cert_kwargs)
    hmac_hex = "0" * 64 if tamper else compute_certification_hmac("custom_wave3_test", cert, secret)
    signed_cert = StatisticalCertification(**{**cert_kwargs, "certification_hmac": hmac_hex})
    spec = CustomStrategyProfileSpec(
        profile_id="custom_wave3_test",
        label="Custom Wave3 Test",
        short_name="Wave3",
        description="Test custom profile",
        decision_mode="quant_profile",
        ai_engine="classic_confluence",
        expected_trades_per_year="700",
        expected_win_rate_pct="72.0%",
        expected_cagr_pct="85.0%",
        expected_max_dd_pct="8.5%",
        custom_strategy_ids=["custom_xau_brk"],
        asset_universe=["XAUUSD"],
        risk={"risk_percent_per_trade": 1.0, "max_daily_drawdown_percent": 3.0, "max_weekly_drawdown_percent": 6.0},
        strategies={"custom_xau_brk": {"enabled": True}},
        statistical_certification=signed_cert,
    )
    save_custom_profile(spec, path=tmp_path / "custom_profiles.json")
    return spec


@pytest.fixture(autouse=True)
def _clean_singletons() -> Any:
    clear_autonomous_mission_service()
    StrategyDecayMonitor.reset()
    yield
    clear_autonomous_mission_service()
    StrategyDecayMonitor.reset()
    clear_container_singleton("mission_store_port")
    clear_container_singleton("evidence_store_factory")


def test_trading_tool_definition_and_operator_commands_ssot() -> None:
    fn = PROPOSE_ACTION["input_schema"]["properties"]
    assert "activate_strategy_profile" in fn["action_type"]["enum"]
    assert "rollback_strategy_profile" in fn["action_type"]["enum"]
    desc = fn["params"]["description"]
    for ot in ("buy_stop", "sell_stop", "buy_limit", "sell_limit", "market"):
        assert ot in desc

    tg_names = {s.name for s in DEFAULT_COMMAND_SPECS}
    cli_names = {s.name for s in CLI_COMMAND_SPECS}
    assert "missions" in tg_names
    assert "missions" in cli_names
    prof = next(s for s in DEFAULT_COMMAND_SPECS if s.name == "profile")
    assert "rollback" in prof.help_text.lower()
    strat_cli = next(s for s in CLI_COMMAND_SPECS if s.name == "strategy")
    assert "rollback" in strat_cli.subcommands


def test_action_state_profile_proposals_and_admin_gate() -> None:
    non_admin = _ChatHarness({}, is_admin=False)
    assert (
        non_admin._create_pending_action({"action_type": "activate_strategy_profile", "params": {"profile_id": "a"}})
        is None
    )
    assert non_admin._create_pending_action({"action_type": "rollback_strategy_profile", "params": {}}) is None

    admin = _ChatHarness({}, is_admin=True)
    act = admin._create_pending_action(
        {
            "action_type": "activate_strategy_profile",
            "params": {
                "profile_id": "custom_wave3_test",
                "target_mode": "LIVE",
                "open_positions_count": 2,
                "floating_pnl": 125.5,
                "scorecard": {
                    "oos_pf": 2.2,
                    "trades_per_week": 14,
                    "profitable_weeks_pct": 72,
                    "max_drawdown_pct": 8.5,
                    "dsr": 0.97,
                    "fdr_q": 0.02,
                    "cscv_pbo": 0.18,
                },
            },
        }
    )
    assert act is not None
    assert "custom_wave3_test" in act.description
    assert "LIVE — FR-5.3 Graduated" in act.description
    assert "Posisi Aktif: 2" in act.description
    assert "125.50" in act.description
    assert "8-Point Statistical Scorecard" in act.description

    rb = admin._create_pending_action(
        {"action_type": "rollback_strategy_profile", "params": {"previous_profile_id": "ai_only"}}
    )
    assert rb is not None
    assert "ai_only" in rb.description


@pytest.mark.asyncio
async def test_stop_order_fail_closed_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _ChatHarness({"trading": {"paper_trading": {"enabled": True}}}, is_admin=True)
    fake_svc = SimpleNamespace(
        _get_current_price=AsyncMock(return_value=(2500.0, False, None)),
        execute_analysis=AsyncMock(
            return_value=SimpleNamespace(
                executed=True, symbol="XAUUSD", decision="buy", executed_lots=0.1, executed_price=2510.0, mt5_ticket=101
            )
        ),
    )
    harness.execution_service = fake_svc

    class _FakeTx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: Any) -> None:
            return None

    fake_store = SimpleNamespace(
        open_tx=lambda: _FakeTx(),
        create_manual_order_analysis=AsyncMock(return_value=SimpleNamespace()),
    )
    fake_exec_cls = MagicMock()
    fake_exec_cls.return_value._validate_manual_order_structural = AsyncMock(return_value=[])
    fake_runtime = SimpleNamespace(record_trade_to_workspace=AsyncMock(return_value="ok"))

    from monika.application.agent.chat import action_execution as action_exec_mod

    monkeypatch.setattr(action_exec_mod, "_get_chat_store", lambda: fake_store)
    monkeypatch.setattr(action_exec_mod, "get_session", lambda: _FakeTx())
    monkeypatch.setattr(action_exec_mod, "_get_chat_runtime", lambda: fake_runtime)
    with patch("monika.application.analysis.tools.tool_executor.ToolExecutor", fake_exec_cls):
        missing = await harness._execute_action(
            PendingAction(
                "a1", "place_order", {"symbol": "XAUUSD", "direction": "buy", "order_type": "buy_stop"}, "desc"
            )
        )
        assert "[GAGAL]" in missing and "entry_price" in missing

        bad_buy_stop = await harness._execute_action(
            PendingAction(
                "a2",
                "place_order",
                {"symbol": "XAUUSD", "direction": "buy", "order_type": "buy_stop", "entry_price": 2490.0},
                "desc",
            )
        )
        assert "[GAGAL]" in bad_buy_stop and "Buy Stop" in bad_buy_stop

        bad_sell_stop = await harness._execute_action(
            PendingAction(
                "a3",
                "place_order",
                {"symbol": "XAUUSD", "direction": "sell", "order_type": "sell_stop", "entry_price": 2510.0},
                "desc",
            )
        )
        assert "[GAGAL]" in bad_sell_stop and "Sell Stop" in bad_sell_stop

        ok_buy_stop = await harness._execute_action(
            PendingAction(
                "a4",
                "place_order",
                {"symbol": "XAUUSD", "direction": "buy", "order_type": "buy_stop", "entry_price": 2510.0},
                "desc",
            )
        )
        assert "[OK]" in ok_buy_stop


@pytest.mark.asyncio
async def test_execute_activate_and_rollback_profile_hermetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.chat import action_execution as action_exec_mod
    from monika.domain.risk._approval_models import configure_mandate_secret

    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  paper_trading:\n    enabled: false\n", encoding="utf-8"
    )
    _make_custom_profile(tmp_path, secret=b"test_secret_key_1234567890", tamper=False)

    ev_store = MagicMock()
    get_container().set_port("evidence_store_factory", lambda: ev_store)

    class _FakeTx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: Any) -> None:
            return None

    harness = _ChatHarness({"trading": {"paper_trading": {"enabled": False}}}, is_admin=True)
    harness.execution_service = SimpleNamespace()
    configure_mandate_secret(b"test_secret_key_1234567890")
    monkeypatch.setattr(action_exec_mod, "_get_chat_store", lambda: SimpleNamespace(open_tx=lambda: _FakeTx()))
    monkeypatch.setattr(action_exec_mod, "get_session", lambda: _FakeTx())
    try:
        with (
            patch(
                "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
                return_value=tmp_path / "custom_profiles.json",
            ),
            patch("monika.core.config.settings.resolve_config_path", return_value=cfg_path),
            patch(
                "monika.application.services.config_management_service.ConfigManagementService.check_paper_graduation",
                new=AsyncMock(return_value=SimpleNamespace(passed=True)),
            ),
            patch(
                "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
                return_value=True,
            ),
            patch("monika.domain.ports.risk_ports.get_default_evidence_store", return_value=ev_store),
        ):
            res = await harness._execute_action(
                PendingAction("p1", "activate_strategy_profile", {"profile_id": "custom_wave3_test"}, "act")
            )
            assert "[OK]" in res and "LIVE" in res
            health = StrategyDecayMonitor.get_instance().peek_health("custom_xau_brk")
            assert health is not None and health.is_incubation_passed is True
            ev_store.record_evidence.assert_called_once()

            rb = await harness._execute_action(PendingAction("p2", "rollback_strategy_profile", {}, "rb"))
            assert "[OK]" in rb and "penta_multi_asset" in rb

        # Tampered HMAC fails closed
        _make_custom_profile(tmp_path, tamper=True)
        with patch(
            "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
            return_value=tmp_path / "custom_profiles.json",
        ):
            bad = await harness._execute_action(
                PendingAction("p3", "activate_strategy_profile", {"profile_id": "custom_wave3_test"}, "bad")
            )
            assert "[GAGAL]" in bad and "HMAC" in bad
    finally:
        configure_mandate_secret(None)


@pytest.mark.asyncio
async def test_telegram_missions_callbacks_and_commands_full_coverage(tmp_path: Path) -> None:
    store = _FakeMissionStore()
    get_container().register("mission_store_port", store)

    m_run = MissionRecord(
        "msn_1",
        "Cari strategi XAU",
        "h1",
        MissionArchetype.STRATEGY_DISCOVERY,
        MissionStatus.RUNNING,
        "tg",
        "1",
        current_wave=2,
        best_score=1.8,
        paid_cost_usd=0.5,
        winning_profile_id="custom_wave3_test",
        budget=MissionBudgetPolicy(max_waves=10),
    )
    m_done = MissionRecord(
        "msn_2", "Selesai", "h2", MissionArchetype.STRATEGY_DISCOVERY, MissionStatus.COMPLETED, "tg", "1"
    )
    m_fail = MissionRecord("msn_3", "Gagal", "h3", MissionArchetype.STRATEGY_DISCOVERY, MissionStatus.FAILED, "tg", "1")
    store.missions.update({"msn_1": m_run, "msn_2": m_done, "msn_3": m_fail})
    store.pareto["msn_1"] = [
        ExperimentTrialRecord(
            "msn_1",
            2,
            "abcdef1234",
            "sealed_holdout",
            ["s1"],
            ["XAUUSD"],
            "H1",
            1.8,
            oos_pf=2.2,
            trades_per_week=14.0,
            max_drawdown_pct=8.5,
            passed_gate=True,
        )
    ]

    ap_live = MissionApprovalRecord(
        "ap_1",
        "msn_1",
        "activate_strategy_profile",
        "custom_wave3_test",
        "LIVE",
        "PENDING",
        {"floating_pnl": -12.0, "scorecard": {"oos_pf": 2.2, "all_8_gates_passed": False}},
    )
    ap_rb = MissionApprovalRecord("ap_2", "msn_1", "rollback_strategy_profile", "penta_multi_asset", "PAPER", "PENDING")
    ap_bad_prof = MissionApprovalRecord(
        "ap_3", "msn_1", "activate_strategy_profile", "nonexistent_prof", "PAPER", "PENDING"
    )
    store.approvals.update({"ap_1": ap_live, "ap_2": ap_rb, "ap_3": ap_bad_prof})

    assert "✅" in render_mission_status_text(m_done, [])
    assert "❌" in render_mission_status_text(m_fail, [])
    assert "⚠️" in render_mission_status_text(m_run, store.pareto["msn_1"])
    assert "🔴 LIVE" in render_profile_approval_card(ap_live, open_positions_count=1)
    assert "🛡️ PAPER" in render_profile_approval_card(ap_rb)
    assert build_mission_decision_keyboard("msn_1").inline_keyboard[0][0].callback_data == "mission:extend:msn_1"
    assert build_mission_approval_keyboard("ap_1").inline_keyboard[0][0].callback_data == "mission:approve:ap_1"

    bot_admin = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": True}}},
        _is_authorized=lambda _u: True,
        _is_admin=lambda _u: True,
        _reject_unauthorized=AsyncMock(),
    )
    bot_user = SimpleNamespace(
        settings={}, _is_authorized=lambda _u: True, _is_admin=lambda _u: False, _reject_unauthorized=AsyncMock()
    )
    query = SimpleNamespace(answer=AsyncMock(), edit_message_text=AsyncMock(), data="mission:detail:msn_1")
    upd = SimpleNamespace(
        effective_user=SimpleNamespace(id=42), callback_query=query, effective_message=None, message=None
    )

    assert await handle_mission_callback(bot_admin, upd, query, 42, "other:1") is False
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:bad") is True
    assert await handle_mission_callback(bot_user, upd, query, 42, "mission:approve:ap_1") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:detail:ap_1") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:detail:msn_1") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:detail:missing") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:unknown:x") is True

    # Simulate daemon restart before callback dispatch
    clear_autonomous_mission_service()
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  paper_trading:\n    enabled: true\n", encoding="utf-8"
    )
    _make_custom_profile(tmp_path, secret=b"test_secret_key_1234567890", tamper=False)
    ev_store = MagicMock()
    get_container().set_port("evidence_store_factory", lambda: ev_store)

    from monika.domain.risk._approval_models import configure_mandate_secret

    configure_mandate_secret(b"test_secret_key_1234567890")
    try:
        with (
            patch(
                "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
                return_value=tmp_path / "custom_profiles.json",
            ),
            patch("monika.core.config.settings.resolve_config_path", return_value=cfg_path),
            patch(
                "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
                return_value=True,
            ),
        ):
            await handle_callback_query(bot_admin, upd, SimpleNamespace())
            query.data = "mission:approve:ap_1"
            await handle_callback_query(bot_admin, upd, SimpleNamespace())
            assert store.approvals["ap_1"].status == "APPROVED"

            assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:approve:ap_1") is True
            assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:approve:ap_3") is True
            assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:approve:ap_2") is True

        # Built-in profile approval with bot.settings=None and ev_store=None (covers non-custom & None branches)
        bot_no_cfg = SimpleNamespace(settings=None, _is_authorized=lambda _u: True, _is_admin=lambda _u: True)
        store.approvals["ap_builtin"] = MissionApprovalRecord(
            "ap_builtin", "msn_1", "activate_strategy_profile", "penta_multi_asset", "PAPER", "PENDING"
        )
        store.approvals["ap_rb_nocfg"] = MissionApprovalRecord(
            "ap_rb_nocfg", "msn_1", "rollback_strategy_profile", "penta_multi_asset", "PAPER", "PENDING"
        )
        store.approvals["ap_no_ev"] = MissionApprovalRecord(
            "ap_no_ev", "msn_1", "activate_strategy_profile", "custom_wave3_test", "PAPER", "PENDING"
        )
        with (
            patch(
                "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
                return_value=tmp_path / "custom_profiles.json",
            ),
            patch("monika.core.config.settings.resolve_config_path", return_value=cfg_path),
            patch(
                "monika.interfaces.telegram.controllers.admin_missions.get_default_evidence_store", return_value=None
            ),
            patch(
                "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
                return_value=True,
            ),
        ):
            assert await handle_mission_callback(bot_no_cfg, upd, query, 42, "mission:approve:ap_builtin") is True
            assert await handle_mission_callback(bot_no_cfg, upd, query, 42, "mission:approve:ap_rb_nocfg") is True
            assert await handle_mission_callback(bot_no_cfg, upd, query, 42, "mission:approve:ap_no_ev") is True

        # Tampered & missing custom spec branches
        _make_custom_profile(tmp_path, tamper=True)
        ap_tamper = MissionApprovalRecord(
            "ap_t", "msn_1", "activate_strategy_profile", "custom_wave3_test", "PAPER", "PENDING"
        )
        store.approvals["ap_t"] = ap_tamper
        with patch(
            "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
            return_value=tmp_path / "custom_profiles.json",
        ):
            assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:approve:ap_t") is True
    finally:
        configure_mandate_secret(None)

    with (
        patch(
            "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
            return_value=tmp_path / "empty_custom.json",
        ),
        patch.object(
            StrategyProfileService,
            "get_profile",
            return_value=SimpleNamespace(profile_id="custom_missing", is_custom=True),
        ),
    ):
        assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:approve:ap_t") is True

    # Reject, extend, stop
    store.approvals["ap_r"] = MissionApprovalRecord(
        "ap_r", "msn_1", "activate_strategy_profile", "penta_multi_asset", "PAPER", "PENDING"
    )
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:reject:ap_r") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:reject:ap_r") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:extend:msn_1") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:extend:missing") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:stop:msn_1") is True
    assert await handle_mission_callback(bot_admin, upd, query, 42, "mission:stop:missing") is True

    # Command handlers
    msg = SimpleNamespace(reply_text=AsyncMock())
    u_cmd = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(id=7))
    u_no_msg = SimpleNamespace(effective_message=None, effective_user=None)
    bot_unauth = SimpleNamespace(_is_authorized=lambda _u: False, _reject_unauthorized=AsyncMock())

    await handle_missions_command(bot_admin, u_no_msg, SimpleNamespace(args=[]))
    await handle_missions_command(bot_unauth, u_cmd, SimpleNamespace(args=[]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=[]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["status"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["status", "missing"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["status", "msn_2"]))
    await handle_missions_command(bot_user, u_cmd, SimpleNamespace(args=["pause", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["steer", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["steer", "msn_1", "fokus", "XAU"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["pause", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["resume", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["extend", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["cancel", "msn_1"]))
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["bogus", "msn_1"]))

    store.missions.clear()
    await handle_missions_command(bot_admin, u_cmd, SimpleNamespace(args=["list"]))

    await handle_profile_rollback_command(bot_admin, u_no_msg, SimpleNamespace())
    await handle_profile_rollback_command(bot_unauth, u_cmd, SimpleNamespace())
    await handle_profile_rollback_command(bot_user, u_cmd, SimpleNamespace())
    with (
        patch(
            "monika.core.config.custom_strategy_profiles.get_custom_profiles_path",
            return_value=tmp_path / "custom_profiles.json",
        ),
        patch("monika.core.config.settings.resolve_config_path", return_value=cfg_path),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
            return_value=True,
        ),
    ):
        await handle_profile_rollback_command(bot_admin, u_cmd, SimpleNamespace())
        await handle_profile_rollback_command(bot_no_cfg, u_cmd, SimpleNamespace())


@pytest.mark.asyncio
async def test_cli_missions_cmd_and_import_boundary(tmp_path: Path) -> None:
    src_text = Path(missions_cmd.__file__).read_text(encoding="utf-8")
    assert "telegram" not in src_text

    store = _FakeMissionStore()
    get_container().register("mission_store_port", store)
    m = MissionRecord(
        "msn_cli", "CLI test", "hc", MissionArchetype.STRATEGY_DISCOVERY, MissionStatus.RUNNING, "cli", "0"
    )
    store.missions["msn_cli"] = m
    store.pareto["msn_cli"] = []

    assert len(await missions_cmd.run_missions_list()) == 1
    assert (await missions_cmd.run_mission_status("missing")) == (None, [])
    found, pareto = await missions_cmd.run_mission_status("msn_cli")
    assert found is not None and pareto == []
    assert await missions_cmd.run_mission_steer("msn_cli", "tighten DD") == 1
    ext = await missions_cmd.run_mission_extend("msn_cli", extra_waves=4)
    assert ext is not None and ext.budget.max_waves == 16
    canc = await missions_cmd.run_mission_cancel("msn_cli")
    assert canc is not None and canc.status == MissionStatus.CANCELLED

    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        "trading:\n  strategy_profile: custom_wave3_test\n  previous_strategy_profile: penta_multi_asset\n",
        encoding="utf-8",
    )
    with patch(
        "monika.application.services.config_management_service.ConfigManagementService.reload_runtime_components",
        return_value=True,
    ):
        prev_pid, written, reloaded = await missions_cmd.run_profile_rollback(target_path=cfg_path)
        assert prev_pid == "penta_multi_asset" and written == cfg_path and reloaded is True

    import argparse

    sub = missions_cmd.MissionsSubcommand()
    root_parser = argparse.ArgumentParser()
    subparsers = root_parser.add_subparsers(dest="cmd")
    sub.register_subparser(subparsers)
    assert await sub.execute(root_parser.parse_args(["missions", "list"])) == 0
    assert await sub.execute(root_parser.parse_args(["missions", "status", "msn_cli"])) == 0
    assert await sub.execute(root_parser.parse_args(["missions", "status", "missing"])) == 1
    assert await sub.execute(root_parser.parse_args(["missions", "steer", "msn_cli", "go"])) == 0
    assert await sub.execute(root_parser.parse_args(["missions", "extend", "msn_cli", "--waves", "4"])) == 0
    assert await sub.execute(root_parser.parse_args(["missions", "extend", "missing"])) == 1
    assert await sub.execute(root_parser.parse_args(["missions", "cancel", "msn_cli"])) == 0
    assert await sub.execute(root_parser.parse_args(["missions", "cancel", "missing"])) == 1
    assert await sub.execute(argparse.Namespace(missions_action="unknown")) == 2
