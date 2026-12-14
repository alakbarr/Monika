"""SQLite WAL-backed durable repository implementing MissionStorePort."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import TypeVar

from monika.core.paths import get_data_dir
from monika.domain.ports.mission_store_port import (
    ACTIVE_MISSION_STATUSES,
    RECOVERABLE_MISSION_STATUSES,
    ExperimentTrialRecord,
    MissionAcceptanceCriteria,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionWaveRecord,
)

_T = TypeVar("_T")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY, goal TEXT NOT NULL, goal_hash TEXT NOT NULL, archetype TEXT NOT NULL,
    status TEXT NOT NULL, origin_channel TEXT NOT NULL, origin_chat_id TEXT NOT NULL, criteria_json TEXT NOT NULL,
    budget_json TEXT NOT NULL, current_wave INTEGER NOT NULL DEFAULT 0, no_improvement_waves INTEGER NOT NULL DEFAULT 0,
    total_exploration_trials INTEGER NOT NULL DEFAULT 0, holdout_audit_count INTEGER NOT NULL DEFAULT 0,
    best_score REAL NOT NULL DEFAULT 0.0, paid_cost_usd REAL NOT NULL DEFAULT 0.0, free_tier_tokens INTEGER NOT NULL DEFAULT 0,
    winning_profile_id TEXT, deliverable_paths_json TEXT NOT NULL DEFAULT '[]', summary_text TEXT NOT NULL DEFAULT '',
    last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_goal_hash ON missions(goal_hash);
CREATE INDEX IF NOT EXISTS idx_missions_status ON missions(status);
CREATE TABLE IF NOT EXISTS mission_waves (
    id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    wave_number INTEGER NOT NULL, status TEXT NOT NULL, summary TEXT NOT NULL, best_score_after REAL NOT NULL DEFAULT 0.0,
    trials_added INTEGER NOT NULL DEFAULT 0, paid_cost_usd REAL NOT NULL DEFAULT 0.0, free_tier_tokens INTEGER NOT NULL DEFAULT 0,
    elapsed_seconds REAL NOT NULL DEFAULT 0.0, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
    evaluation_json TEXT NOT NULL DEFAULT '{}', snapshot_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_mission_waves_mission ON mission_waves(mission_id, wave_number);
CREATE TABLE IF NOT EXISTS mission_experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    wave_number INTEGER NOT NULL, param_hash TEXT NOT NULL, stage TEXT NOT NULL, strategy_ids_json TEXT NOT NULL,
    symbols_json TEXT NOT NULL, timeframe TEXT NOT NULL, score REAL NOT NULL, is_pf REAL NOT NULL DEFAULT 0.0,
    val_pf REAL NOT NULL DEFAULT 0.0, oos_pf REAL, trades_per_week REAL NOT NULL DEFAULT 0.0,
    profitable_weeks_pct REAL NOT NULL DEFAULT 0.0, max_drawdown_pct REAL NOT NULL DEFAULT 0.0,
    per_trade_sr REAL NOT NULL DEFAULT 0.0, weekly_p_value REAL NOT NULL DEFAULT 1.0, passed_gate INTEGER NOT NULL DEFAULT 0,
    failure_reasons_json TEXT NOT NULL DEFAULT '[]', metrics_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
    UNIQUE(mission_id, param_hash)
);
CREATE INDEX IF NOT EXISTS idx_mission_experiments_mission ON mission_experiments(mission_id, stage);
CREATE TABLE IF NOT EXISTS mission_steering_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    instruction TEXT NOT NULL, actor TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mission_steering_pending ON mission_steering_events(mission_id, consumed);
CREATE TABLE IF NOT EXISTS mission_approvals (
    approval_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL REFERENCES missions(mission_id) ON DELETE CASCADE,
    action_type TEXT NOT NULL, profile_id TEXT NOT NULL, target_mode TEXT NOT NULL, status TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}', hmac_signature TEXT NOT NULL DEFAULT '', resolved_by TEXT,
    resolution_note TEXT, created_at TEXT NOT NULL, resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_mission_approvals_status ON mission_approvals(status, mission_id);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_mission(row: sqlite3.Row) -> MissionRecord:
    return MissionRecord(
        mission_id=str(row["mission_id"]),
        goal=str(row["goal"]),
        goal_hash=str(row["goal_hash"]),
        archetype=MissionArchetype(str(row["archetype"])),
        status=MissionStatus(str(row["status"])),
        origin_channel=str(row["origin_channel"]),
        origin_chat_id=str(row["origin_chat_id"]),
        criteria=MissionAcceptanceCriteria.from_dict(json.loads(str(row["criteria_json"]))),
        budget=MissionBudgetPolicy.from_dict(json.loads(str(row["budget_json"]))),
        current_wave=int(row["current_wave"]),
        no_improvement_waves=int(row["no_improvement_waves"]),
        total_exploration_trials=int(row["total_exploration_trials"]),
        holdout_audit_count=int(row["holdout_audit_count"]),
        best_score=float(row["best_score"]),
        paid_cost_usd=float(row["paid_cost_usd"]),
        free_tier_tokens=int(row["free_tier_tokens"]),
        winning_profile_id=str(row["winning_profile_id"]) if row["winning_profile_id"] is not None else None,
        deliverable_paths=[str(p) for p in json.loads(str(row["deliverable_paths_json"]))],
        summary_text=str(row["summary_text"]),
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_wave(row: sqlite3.Row) -> MissionWaveRecord:
    keys = set(row.keys())
    raw_eval = str(row["evaluation_json"]) if "evaluation_json" in keys and row["evaluation_json"] is not None else "{}"
    try:
        parsed_eval = json.loads(raw_eval)
        eval_dict = dict(parsed_eval) if isinstance(parsed_eval, dict) else {}
    except json.JSONDecodeError:
        eval_dict = {}
    snap_raw = row["snapshot_id"] if "snapshot_id" in keys else None
    return MissionWaveRecord(
        mission_id=str(row["mission_id"]),
        wave_number=int(row["wave_number"]),
        status=str(row["status"]),
        summary=str(row["summary"]),
        best_score_after=float(row["best_score_after"]),
        trials_added=int(row["trials_added"]),
        paid_cost_usd=float(row["paid_cost_usd"]),
        free_tier_tokens=int(row["free_tier_tokens"]),
        elapsed_seconds=float(row["elapsed_seconds"]),
        started_at=str(row["started_at"]),
        finished_at=str(row["finished_at"]),
        evaluation_json=eval_dict,
        snapshot_id=str(snap_raw) if snap_raw is not None else None,
    )


def _row_to_experiment(row: sqlite3.Row) -> ExperimentTrialRecord:
    return ExperimentTrialRecord(
        mission_id=str(row["mission_id"]),
        wave_number=int(row["wave_number"]),
        param_hash=str(row["param_hash"]),
        stage=str(row["stage"]),
        strategy_ids=[str(s) for s in json.loads(str(row["strategy_ids_json"]))],
        symbols=[str(s) for s in json.loads(str(row["symbols_json"]))],
        timeframe=str(row["timeframe"]),
        score=float(row["score"]),
        is_pf=float(row["is_pf"]),
        val_pf=float(row["val_pf"]),
        oos_pf=float(row["oos_pf"]) if row["oos_pf"] is not None else None,
        trades_per_week=float(row["trades_per_week"]),
        profitable_weeks_pct=float(row["profitable_weeks_pct"]),
        max_drawdown_pct=float(row["max_drawdown_pct"]),
        per_trade_sr=float(row["per_trade_sr"]),
        weekly_p_value=float(row["weekly_p_value"]),
        passed_gate=bool(row["passed_gate"]),
        failure_reasons=[str(r) for r in json.loads(str(row["failure_reasons_json"]))],
        metrics_json=dict(json.loads(str(row["metrics_json"]))),
        created_at=str(row["created_at"]),
    )


def _row_to_approval(row: sqlite3.Row) -> MissionApprovalRecord:
    return MissionApprovalRecord(
        approval_id=str(row["approval_id"]),
        mission_id=str(row["mission_id"]),
        action_type=str(row["action_type"]),
        profile_id=str(row["profile_id"]),
        target_mode=str(row["target_mode"]),
        status=str(row["status"]),
        payload=dict(json.loads(str(row["payload_json"]))),
        hmac_signature=str(row["hmac_signature"]),
        resolved_by=str(row["resolved_by"]) if row["resolved_by"] is not None else None,
        resolution_note=str(row["resolution_note"]) if row["resolution_note"] is not None else None,
        created_at=str(row["created_at"]),
        resolved_at=str(row["resolved_at"]) if row["resolved_at"] is not None else None,
    )


class SQLiteMissionStoreRepo:
    """Thread-safe SQLite WAL persistence repository implementing MissionStorePort."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._db_path = Path(db_path) if db_path is not None else get_data_dir() / "missions" / "missions.db"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    conn.executescript(_SCHEMA_SQL)
                    self._ensure_wave_columns(conn)
            finally:
                conn.close()

    @staticmethod
    def _ensure_wave_columns(conn: sqlite3.Connection) -> None:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(mission_waves)").fetchall()}
        if "evaluation_json" not in cols:
            conn.execute("ALTER TABLE mission_waves ADD COLUMN evaluation_json TEXT NOT NULL DEFAULT '{}'")
        if "snapshot_id" not in cols:
            conn.execute("ALTER TABLE mission_waves ADD COLUMN snapshot_id TEXT")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=3.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=3000; PRAGMA foreign_keys=ON;"
        )
        return conn

    def _exec_sync(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    return fn(conn)
            finally:
                conn.close()

    async def _run(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        return await asyncio.to_thread(self._exec_sync, fn)

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        d = record.to_dict()
        d["criteria_json"] = json.dumps(d.pop("criteria"))
        d["budget_json"] = json.dumps(d.pop("budget"))
        d["deliverable_paths_json"] = json.dumps(d.pop("deliverable_paths"))
        sql = (
            "INSERT INTO missions (mission_id, goal, goal_hash, archetype, status, origin_channel, origin_chat_id,"
            " criteria_json, budget_json, current_wave, no_improvement_waves, total_exploration_trials,"
            " holdout_audit_count, best_score, paid_cost_usd, free_tier_tokens, winning_profile_id,"
            " deliverable_paths_json, summary_text, last_error, created_at, updated_at)"
            " VALUES (:mission_id, :goal, :goal_hash, :archetype, :status, :origin_channel, :origin_chat_id,"
            " :criteria_json, :budget_json, :current_wave, :no_improvement_waves, :total_exploration_trials,"
            " :holdout_audit_count, :best_score, :paid_cost_usd, :free_tier_tokens, :winning_profile_id,"
            " :deliverable_paths_json, :summary_text, :last_error, :created_at, :updated_at)"
        )
        return await self._run(lambda c: (c.execute(sql, d), record)[1])

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        def _op(conn: sqlite3.Connection) -> MissionRecord | None:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            return _row_to_mission(row) if row is not None else None

        return await self._run(_op)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        active_vals = tuple(s.value for s in sorted(ACTIVE_MISSION_STATUSES, key=lambda x: x.value))
        placeholders = ",".join("?" for _ in active_vals)

        def _op(conn: sqlite3.Connection) -> MissionRecord | None:
            row = conn.execute(
                f"SELECT * FROM missions WHERE goal_hash = ? AND status IN ({placeholders}) ORDER BY created_at DESC LIMIT 1",
                (goal_hash, *active_vals),
            ).fetchone()
            return _row_to_mission(row) if row is not None else None

        return await self._run(_op)

    async def list_missions(
        self, *, statuses: Sequence[MissionStatus] | None = None, limit: int = 25
    ) -> list[MissionRecord]:
        if statuses is not None and len(statuses) == 0:
            return []

        def _op(conn: sqlite3.Connection) -> list[MissionRecord]:
            if statuses is None:
                rows = conn.execute(
                    "SELECT * FROM missions ORDER BY created_at DESC, mission_id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                vals = [s.value for s in statuses]
                ph = ",".join("?" for _ in vals)
                rows = conn.execute(
                    f"SELECT * FROM missions WHERE status IN ({ph}) ORDER BY created_at DESC, mission_id DESC LIMIT ?",
                    (*vals, limit),
                ).fetchall()
            return [_row_to_mission(r) for r in rows]

        return await self._run(_op)

    async def list_recoverable_missions(self) -> list[MissionRecord]:
        recoverable = tuple(s.value for s in sorted(RECOVERABLE_MISSION_STATUSES, key=lambda x: x.value))
        ph = ",".join("?" for _ in recoverable)
        return await self._run(
            lambda c: [
                _row_to_mission(r)
                for r in c.execute(
                    f"SELECT * FROM missions WHERE status IN ({ph}) ORDER BY created_at ASC, mission_id ASC",
                    recoverable,
                ).fetchall()
            ]
        )

    async def update_mission_state(
        self,
        mission_id: str,
        *,
        status: MissionStatus | None = None,
        current_wave: int | None = None,
        no_improvement_waves: int | None = None,
        best_score: float | None = None,
        paid_cost_usd_delta: float = 0.0,
        free_tier_tokens_delta: int = 0,
        winning_profile_id: str | None = None,
        deliverable_paths: Sequence[str] | None = None,
        summary_text: str | None = None,
        last_error: str | None = None,
    ) -> MissionRecord | None:
        def _op(conn: sqlite3.Connection) -> MissionRecord | None:
            clauses: list[str] = ["updated_at = ?"]
            params: list[object] = [_utc_now_iso()]
            direct_fields: tuple[tuple[str, object | None], ...] = (
                ("status = ?", status.value if status is not None else None),
                ("current_wave = ?", current_wave),
                ("no_improvement_waves = ?", no_improvement_waves),
                ("best_score = ?", best_score),
                ("winning_profile_id = ?", winning_profile_id),
                (
                    "deliverable_paths_json = ?",
                    json.dumps(list(deliverable_paths)) if deliverable_paths is not None else None,
                ),
                ("summary_text = ?", summary_text),
                ("last_error = ?", last_error),
            )
            for sql_frag, val in direct_fields:
                if val is not None:
                    clauses.append(sql_frag)
                    params.append(val)
            if paid_cost_usd_delta != 0.0:
                clauses.append("paid_cost_usd = paid_cost_usd + ?")
                params.append(paid_cost_usd_delta)
            if free_tier_tokens_delta != 0:
                clauses.append("free_tier_tokens = free_tier_tokens + ?")
                params.append(free_tier_tokens_delta)
            params.append(mission_id)
            cur = conn.execute(f"UPDATE missions SET {', '.join(clauses)} WHERE mission_id = ?", params)
            if cur.rowcount == 0:
                return None
            return _row_to_mission(
                conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            )

        return await self._run(_op)

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
    ) -> MissionRecord | None:
        def _op(conn: sqlite3.Connection) -> MissionRecord | None:
            row = conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            if row is None:
                return None
            current = MissionBudgetPolicy.from_dict(json.loads(str(row["budget_json"])))
            extended = MissionBudgetPolicy(
                max_waves=min(100, current.max_waves + max(0, extra_waves)),
                max_wall_clock_hours=min(48.0, current.max_wall_clock_hours + max(0.0, extra_hours)),
                max_paid_cost_usd=min(100.0, current.max_paid_cost_usd + max(0.0, extra_paid_cost_usd)),
                max_no_improvement_waves=current.max_no_improvement_waves,
                max_holdout_audits=min(15, current.max_holdout_audits + max(0, extra_holdout_audits)),
                wave_timeout_seconds=current.wave_timeout_seconds,
            )
            new_status = (
                MissionStatus.QUEUED.value
                if str(row["status"]) == MissionStatus.AWAITING_OPERATOR_DECISION.value
                else str(row["status"])
            )
            conn.execute(
                "UPDATE missions SET budget_json = ?, no_improvement_waves = 0, status = ?, updated_at = ? WHERE mission_id = ?",
                (json.dumps(extended.to_dict()), new_status, _utc_now_iso(), mission_id),
            )
            return _row_to_mission(
                conn.execute("SELECT * FROM missions WHERE mission_id = ?", (mission_id,)).fetchone()
            )

        return await self._run(_op)

    async def record_wave(self, wave: MissionWaveRecord) -> None:
        payload = asdict(wave)
        payload["evaluation_json"] = json.dumps(payload.get("evaluation_json") or {}, default=str)
        sql = (
            "INSERT INTO mission_waves (mission_id, wave_number, status, summary, best_score_after,"
            " trials_added, paid_cost_usd, free_tier_tokens, elapsed_seconds, started_at, finished_at,"
            " evaluation_json, snapshot_id)"
            " VALUES (:mission_id, :wave_number, :status, :summary, :best_score_after,"
            " :trials_added, :paid_cost_usd, :free_tier_tokens, :elapsed_seconds, :started_at, :finished_at,"
            " :evaluation_json, :snapshot_id)"
        )
        await self._run(lambda c: c.execute(sql, payload))

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[MissionWaveRecord]:
        return await self._run(
            lambda c: [
                _row_to_wave(r)
                for r in c.execute(
                    "SELECT * FROM mission_waves WHERE mission_id = ? ORDER BY wave_number ASC, id ASC LIMIT ?",
                    (mission_id, limit),
                ).fetchall()
            ]
        )

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]:
        d = asdict(trial)
        d["strategy_ids_json"] = json.dumps(d.pop("strategy_ids"))
        d["symbols_json"] = json.dumps(d.pop("symbols"))
        d["failure_reasons_json"] = json.dumps(d.pop("failure_reasons"))
        d["metrics_json"] = json.dumps(d["metrics_json"])
        d["passed_gate"] = 1 if trial.passed_gate else 0
        sql = (
            "INSERT INTO mission_experiments (mission_id, wave_number, param_hash, stage, strategy_ids_json,"
            " symbols_json, timeframe, score, is_pf, val_pf, oos_pf, trades_per_week, profitable_weeks_pct,"
            " max_drawdown_pct, per_trade_sr, weekly_p_value, passed_gate, failure_reasons_json,"
            " metrics_json, created_at) VALUES (:mission_id, :wave_number, :param_hash, :stage, :strategy_ids_json,"
            " :symbols_json, :timeframe, :score, :is_pf, :val_pf, :oos_pf, :trades_per_week, :profitable_weeks_pct,"
            " :max_drawdown_pct, :per_trade_sr, :weekly_p_value, :passed_gate, :failure_reasons_json,"
            " :metrics_json, :created_at)"
        )

        def _op(conn: sqlite3.Connection) -> tuple[bool, int]:
            try:
                conn.execute(sql, d)
            except sqlite3.IntegrityError:
                row = conn.execute(
                    "SELECT total_exploration_trials FROM missions WHERE mission_id = ?", (trial.mission_id,)
                ).fetchone()
                return (False, int(row["total_exploration_trials"]) if row is not None else 0)
            if trial.stage == "explore":
                conn.execute(
                    "UPDATE missions SET total_exploration_trials = total_exploration_trials + 1, updated_at = ? WHERE mission_id = ?",
                    (_utc_now_iso(), trial.mission_id),
                )
            row = conn.execute(
                "SELECT total_exploration_trials FROM missions WHERE mission_id = ?", (trial.mission_id,)
            ).fetchone()
            return (True, int(row["total_exploration_trials"]))

        return await self._run(_op)

    async def list_experiments(
        self, mission_id: str, *, stage: str | None = None, limit: int = 50
    ) -> list[ExperimentTrialRecord]:
        def _op(conn: sqlite3.Connection) -> list[ExperimentTrialRecord]:
            if stage is None:
                rows = conn.execute(
                    "SELECT * FROM mission_experiments WHERE mission_id = ? ORDER BY id ASC LIMIT ?",
                    (mission_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM mission_experiments WHERE mission_id = ? AND stage = ? ORDER BY id ASC LIMIT ?",
                    (mission_id, stage, limit),
                ).fetchall()
            return [_row_to_experiment(r) for r in rows]

        return await self._run(_op)

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[ExperimentTrialRecord]:
        sql = (
            "SELECT * FROM mission_experiments WHERE mission_id = ?"
            " ORDER BY passed_gate DESC, COALESCE(oos_pf, val_pf, is_pf) DESC, score DESC, max_drawdown_pct ASC LIMIT ?"
        )
        return await self._run(
            lambda c: [_row_to_experiment(r) for r in c.execute(sql, (mission_id, limit)).fetchall()]
        )

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        def _op(conn: sqlite3.Connection) -> tuple[bool, int, int]:
            row = conn.execute(
                "SELECT holdout_audit_count, budget_json FROM missions WHERE mission_id = ?", (mission_id,)
            ).fetchone()
            if row is None:
                return (False, 0, 0)
            current = int(row["holdout_audit_count"])
            max_allowed = MissionBudgetPolicy.from_dict(json.loads(str(row["budget_json"]))).max_holdout_audits
            if current >= max_allowed:
                return (False, current, max_allowed)
            new_count = current + 1
            conn.execute(
                "UPDATE missions SET holdout_audit_count = ?, updated_at = ? WHERE mission_id = ?",
                (new_count, _utc_now_iso(), mission_id),
            )
            return (True, new_count, max_allowed)

        return await self._run(_op)

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        def _op(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO mission_steering_events (mission_id, instruction, actor, consumed, created_at) VALUES (?,?,?,0,?)",
                (mission_id, instruction, actor, _utc_now_iso()),
            )
            return int(cur.lastrowid or 0)

        return await self._run(_op)

    async def pop_pending_steering_events(self, mission_id: str) -> list[MissionSteeringEvent]:
        def _op(conn: sqlite3.Connection) -> list[MissionSteeringEvent]:
            rows = conn.execute(
                "SELECT * FROM mission_steering_events WHERE mission_id = ? AND consumed = 0 ORDER BY event_id ASC",
                (mission_id,),
            ).fetchall()
            if not rows:
                return []
            ids = [int(r["event_id"]) for r in rows]
            ph = ",".join("?" for _ in ids)
            conn.execute(f"UPDATE mission_steering_events SET consumed = 1 WHERE event_id IN ({ph})", ids)
            return [
                MissionSteeringEvent(
                    event_id=int(r["event_id"]),
                    mission_id=str(r["mission_id"]),
                    instruction=str(r["instruction"]),
                    actor=str(r["actor"]),
                    consumed=True,
                    created_at=str(r["created_at"]),
                )
                for r in rows
            ]

        return await self._run(_op)

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        d = asdict(approval)
        d["payload_json"] = json.dumps(d.pop("payload"))
        sql = (
            "INSERT INTO mission_approvals (approval_id, mission_id, action_type, profile_id, target_mode,"
            " status, payload_json, hmac_signature, resolved_by, resolution_note, created_at, resolved_at)"
            " VALUES (:approval_id, :mission_id, :action_type, :profile_id, :target_mode,"
            " :status, :payload_json, :hmac_signature, :resolved_by, :resolution_note, :created_at, :resolved_at)"
        )
        return await self._run(lambda c: (c.execute(sql, d), approval)[1])

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None:
        def _op(conn: sqlite3.Connection) -> MissionApprovalRecord | None:
            row = conn.execute("SELECT * FROM mission_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            return _row_to_approval(row) if row is not None else None

        return await self._run(_op)

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]:
        def _op(conn: sqlite3.Connection) -> list[MissionApprovalRecord]:
            if mission_id is None:
                rows = conn.execute(
                    "SELECT * FROM mission_approvals WHERE status = 'PENDING' ORDER BY created_at ASC, approval_id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM mission_approvals WHERE status = 'PENDING' AND mission_id = ? ORDER BY created_at ASC, approval_id ASC",
                    (mission_id,),
                ).fetchall()
            return [_row_to_approval(r) for r in rows]

        return await self._run(_op)

    async def resolve_approval(
        self, approval_id: str, *, status: str, resolved_by: str, resolution_note: str = ""
    ) -> MissionApprovalRecord | None:
        def _op(conn: sqlite3.Connection) -> MissionApprovalRecord | None:
            cur = conn.execute(
                "UPDATE mission_approvals SET status = ?, resolved_by = ?, resolution_note = ?, resolved_at = ? WHERE approval_id = ?",
                (status, resolved_by, resolution_note, _utc_now_iso(), approval_id),
            )
            if cur.rowcount == 0:
                return None
            return _row_to_approval(
                conn.execute("SELECT * FROM mission_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            )

        return await self._run(_op)


__all__ = ["SQLiteMissionStoreRepo"]
