# ==============================================================================
# File: infrastructure/database/legacy_runtime_importer.py
# ==============================================================================

"""One-time, idempotent, read-only importer migrating legacy SQLite/JSON runtime files into canonical DB."""

from __future__ import annotations

from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Optional

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from monika.core.paths import get_data_dir, get_state_dir
from monika.infrastructure.database.models import (
    CronDelivery,
    CronJob,
    Mission,
    MissionEvent,
    OutboxDelivery,
    RepairLedger,
    SessionWalBlob,
    SessionWalEntry,
    SharedTask,
    SubagentRun,
    SystemConfig,
    TaskHistory,
    TurnJournalEntry,
    WebhookNonce,
)
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Database.LegacyRuntimeImporter")

_IMPORT_MARKER_KEY = "legacy_runtime_stores_imported_v1"
_CANONICAL_TABLES = (
    "system_config",
    "cron_jobs",
    "outbox_deliveries",
    "repair_ledger",
    "turn_journals",
    "shared_tasks",
    "task_history",
    "missions",
    "mission_events",
    "cron_deliveries",
    "session_wal_entries",
    "session_wal_blobs",
    "subagent_runs",
    "webhook_nonces",
)


def _open_readonly_sqlite(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.is_file():
        return None
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as exc:
        logger.debug("Skipping legacy DB %s (%s)", db_path, exc)
        return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?;",
        (table_name,),
    ).fetchone()
    return row is not None


def _import_cron_db(sess: Session, path: Path) -> int:
    conn = _open_readonly_sqlite(path)
    if conn is None:
        return 0
    imported = 0
    try:
        with closing(conn):
            if _table_exists(conn, "cron_jobs"):
                for r in conn.execute("SELECT * FROM cron_jobs").fetchall():
                    d = dict(r)
                    jid = str(d.get("job_id") or "")
                    if not jid or sess.get(CronJob, jid) is not None:
                        continue
                    sess.add(
                        CronJob(
                            job_id=jid,
                            name=str(d.get("name") or jid),
                            schedule_expression=str(d.get("schedule_expression") or ""),
                            prompt=str(d.get("prompt") or ""),
                            target_delivery=str(d.get("target_delivery") or "session"),
                            target_destination=d.get("target_destination"),
                            workdir=d.get("workdir"),
                            monitor_script=d.get("monitor_script"),
                            last_monitor_hash=d.get("last_monitor_hash"),
                            next_run_at=float(d.get("next_run_at") or 0.0),
                            last_run_at=float(d["last_run_at"]) if d.get("last_run_at") is not None else None,
                            last_exit_code=int(d["last_exit_code"]) if d.get("last_exit_code") is not None else None,
                            last_output=d.get("last_output"),
                            is_active=1 if d.get("is_active") is None else int(d["is_active"]),
                            no_agent=int(d.get("no_agent") or 0),
                            pending_slot=int(d.get("pending_slot") or 0),
                            timeout_seconds=float(d.get("timeout_seconds") or 300.0),
                            metadata_json=d.get("metadata_json"),
                        )
                    )
                    imported += 1
            if _table_exists(conn, "outbox_deliveries"):
                for r in conn.execute("SELECT * FROM outbox_deliveries").fetchall():
                    d = dict(r)
                    did = str(d.get("delivery_id") or "")
                    if not did or sess.get(OutboxDelivery, did) is not None:
                        continue
                    sess.add(
                        OutboxDelivery(
                            delivery_id=did,
                            job_id=str(d.get("job_id") or ""),
                            channel=str(d.get("channel") or "session"),
                            destination=d.get("destination"),
                            payload=str(d.get("payload") or ""),
                            status=str(d.get("status") or "PENDING"),
                            lease_expires_at=float(d.get("lease_expires_at") or 0.0),
                            created_at=float(d.get("created_at") or 0.0),
                            updated_at=float(d.get("updated_at") or 0.0),
                            retry_count=int(d.get("retry_count") or 0),
                            error_message=d.get("error_message"),
                        )
                    )
                    imported += 1
    except Exception as exc:
        logger.warning("Legacy cron DB import error (%s): %s", path, exc)
    return imported


def _import_cron_json(sess: Session, path: Path) -> int:
    if not path.is_file():
        return 0
    imported = 0
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            return 0
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or sess.get(CronJob, name) is not None:
                continue
            sess.add(
                CronJob(
                    job_id=name,
                    name=name,
                    schedule_expression=str(item.get("cron_expression") or "0 * * * *"),
                    prompt=str(item.get("instruction") or ""),
                    target_delivery=str(item.get("target_delivery") or "telegram"),
                    target_destination=item.get("target_delivery"),
                    next_run_at=float(item.get("created_at") or 0.0),
                    last_run_at=float(item["last_run_at"]) if item.get("last_run_at") is not None else None,
                    is_active=1 if item.get("enabled", True) else 0,
                    metadata_json=json.dumps(
                        {
                            "timezone": item.get("timezone", "Asia/Jakarta"),
                            "description": item.get("description", ""),
                            "launch_mission": bool(item.get("launch_mission", False)),
                        }
                    ),
                )
            )
            imported += 1
    except Exception as exc:
        logger.warning("Legacy cron JSON import error (%s): %s", path, exc)
    return imported


def _import_missions_db(sess: Session, path: Path) -> int:
    conn = _open_readonly_sqlite(path)
    if conn is None:
        return 0
    imported = 0
    try:
        with closing(conn):
            if _table_exists(conn, "missions"):
                for r in conn.execute("SELECT * FROM missions").fetchall():
                    d = dict(r)
                    mid = str(d.get("mission_id") or "")
                    if not mid or sess.get(Mission, mid) is not None:
                        continue
                    sess.add(
                        Mission(
                            mission_id=mid,
                            goal=str(d.get("goal") or ""),
                            goal_hash=str(d.get("goal_hash") or ""),
                            archetype=str(d.get("archetype") or "general_autonomous"),
                            status=str(d.get("status") or "QUEUED"),
                            origin_channel=str(d.get("origin_channel") or "telegram"),
                            origin_chat_id=str(d.get("origin_chat_id") or "default"),
                            criteria_json=str(d.get("criteria_json") or "{}"),
                            budget_json=str(d.get("budget_json") or "{}"),
                            current_wave=int(d.get("current_wave") or 0),
                            no_improvement_waves=int(d.get("no_improvement_waves") or 0),
                            total_exploration_trials=int(d.get("total_exploration_trials") or 0),
                            holdout_audit_count=int(d.get("holdout_audit_count") or 0),
                            best_score=float(d.get("best_score") or 0.0),
                            paid_cost_usd=float(d.get("paid_cost_usd") or 0.0),
                            free_tier_tokens=int(d.get("free_tier_tokens") or 0),
                            winning_profile_id=d.get("winning_profile_id"),
                            deliverable_paths_json=str(d.get("deliverable_paths_json") or "[]"),
                            summary_text=str(d.get("summary_text") or ""),
                            last_error=d.get("last_error"),
                            created_at=str(d.get("created_at") or ""),
                            updated_at=str(d.get("updated_at") or ""),
                        )
                    )
                    imported += 1
            for tbl, kind, key_col in (
                ("mission_waves", "wave", None),
                ("mission_experiments", "experiment", "param_hash"),
                ("mission_steering_events", "steering", None),
                ("mission_approvals", "approval", "approval_id"),
            ):
                if not _table_exists(conn, tbl):
                    continue
                if tbl == "mission_waves":
                    rows_cur = conn.execute("SELECT * FROM mission_waves")
                elif tbl == "mission_experiments":
                    rows_cur = conn.execute("SELECT * FROM mission_experiments")
                elif tbl == "mission_steering_events":
                    rows_cur = conn.execute("SELECT * FROM mission_steering_events")
                else:
                    rows_cur = conn.execute("SELECT * FROM mission_approvals")
                for r in rows_cur.fetchall():
                    d = dict(r)
                    mid = str(d.get("mission_id") or "")
                    if not mid or sess.get(Mission, mid) is None:
                        continue
                    ev_key = str(d.get(key_col)) if key_col and d.get(key_col) is not None else None
                    sess.add(
                        MissionEvent(
                            mission_id=mid,
                            event_kind=kind,
                            event_key=ev_key,
                            wave_number=d.get("wave_number"),
                            stage=d.get("stage"),
                            status=d.get("status"),
                            consumed=int(d.get("consumed") or 0),
                            passed_gate=int(d.get("passed_gate") or 0),
                            sort_score=float(d["score"]) if d.get("score") is not None else d.get("best_score_after"),
                            drawdown_pct=float(d["max_drawdown_pct"])
                            if d.get("max_drawdown_pct") is not None
                            else None,
                            payload_json=json.dumps(d, default=str),
                            created_at=str(d.get("created_at") or d.get("started_at") or ""),
                        )
                    )
                    imported += 1
    except Exception as exc:
        logger.warning("Legacy missions DB import error (%s): %s", path, exc)
    return imported


def _import_misc_sqlite(sess: Session, data_dir: Path, state_dir: Path) -> int:
    imported = 0
    tj_conn = _open_readonly_sqlite(data_dir / "journals" / "turn_journal.db")
    if tj_conn is not None:
        with closing(tj_conn):
            if _table_exists(tj_conn, "journal_entries"):
                for r in tj_conn.execute("SELECT * FROM journal_entries").fetchall():
                    d = dict(r)
                    sess.add(
                        TurnJournalEntry(
                            turn_id=str(d.get("turn_id") or ""),
                            session_id=str(d.get("session_id") or ""),
                            sequence_num=int(d.get("sequence_num") or 1),
                            event_type=str(d.get("event_type") or "EVENT"),
                            payload=str(d.get("payload") or "{}"),
                            created_at=float(d.get("created_at") or 0.0),
                        )
                    )
                    imported += 1
            if _table_exists(tj_conn, "reconciliation_locks"):
                for r in tj_conn.execute("SELECT * FROM reconciliation_locks").fetchall():
                    d = dict(r)
                    sid = str(d.get("session_id") or "")
                    sess.add(
                        TurnJournalEntry(
                            turn_id=f"__reconcile__:{sid}",
                            session_id=sid,
                            sequence_num=0,
                            event_type="RECONCILIATION_LOCK",
                            payload=json.dumps({"cleared_at": d.get("cleared_at"), "evidence": d.get("evidence")}),
                            lock_active=int(d.get("active") or 0),
                            lock_reason=str(d.get("reason") or ""),
                            created_at=float(d.get("created_at") or 0.0),
                        )
                    )
                    imported += 1

    tb_conn = _open_readonly_sqlite(data_dir / "task_board" / "shared_tasks.db")
    if tb_conn is not None:
        with closing(tb_conn):
            if _table_exists(tb_conn, "board_tasks"):
                for r in tb_conn.execute("SELECT * FROM board_tasks").fetchall():
                    d = dict(r)
                    pk = (
                        str(d.get("session_id") or "default"),
                        str(d.get("team_id") or "default"),
                        str(d.get("task_id") or ""),
                    )
                    if not pk[2] or sess.get(SharedTask, pk) is not None:
                        continue
                    sess.add(
                        SharedTask(
                            session_id=pk[0],
                            team_id=pk[1],
                            task_id=pk[2],
                            title=str(d.get("title") or ""),
                            description=str(d.get("description") or ""),
                            status=str(d.get("status") or "todo"),
                            owner_agent_id=d.get("owner_agent_id"),
                            revision=int(d.get("revision") or 1),
                            dependencies=str(d.get("dependencies") or "[]"),
                            write_scope_paths=str(d.get("write_scope_paths") or "[]"),
                            lease_expires_at=d.get("lease_expires_at"),
                            result_summary=d.get("result_summary"),
                            created_at=float(d.get("created_at") or 0.0),
                            updated_at=float(d.get("updated_at") or 0.0),
                        )
                    )
                    imported += 1
            if _table_exists(tb_conn, "task_history"):
                for r in tb_conn.execute("SELECT * FROM task_history").fetchall():
                    d = dict(r)
                    sess.add(
                        TaskHistory(
                            session_id="default",
                            team_id="default",
                            task_id=str(d.get("task_id") or ""),
                            actor_agent_id=d.get("actor_agent_id"),
                            from_status=d.get("from_status"),
                            to_status=str(d.get("to_status") or "todo"),
                            revision=int(d.get("revision") or 1),
                            action_details=d.get("action_details"),
                            timestamp=float(d.get("timestamp") or 0.0),
                        )
                    )
                    imported += 1

    hs_conn = _open_readonly_sqlite(state_dir / "harness_state.db")
    if hs_conn is not None:
        with closing(hs_conn):
            if _table_exists(hs_conn, "subagent_runs"):
                for r in hs_conn.execute("SELECT * FROM subagent_runs").fetchall():
                    d = dict(r)
                    rid = str(d.get("run_id") or "")
                    if not rid or sess.get(SubagentRun, rid) is not None:
                        continue
                    sess.add(
                        SubagentRun(
                            run_id=rid,
                            parent_session_id=str(d.get("parent_session_id") or "default"),
                            role_name=str(d.get("role_name") or ""),
                            depth=int(d.get("depth") or 0),
                            status=str(d.get("status") or "completed"),
                            created_at=str(d.get("created_at") or ""),
                            updated_at=str(d.get("updated_at") or ""),
                            result_summary=d.get("result_summary"),
                            error=d.get("error"),
                        )
                    )
                    imported += 1
            if _table_exists(hs_conn, "cron_deliveries"):
                for r in hs_conn.execute("SELECT * FROM cron_deliveries").fetchall():
                    d = dict(r)
                    did = str(d.get("delivery_id") or "")
                    if not did or sess.get(CronDelivery, did) is not None:
                        continue
                    sess.add(
                        CronDelivery(
                            delivery_id=did,
                            job_id=str(d.get("job_id") or ""),
                            target_session_id=str(d.get("target_session_id") or "default"),
                            payload_json=str(d.get("payload_json") or "{}"),
                            status=str(d.get("status") or "pending"),
                            created_at=str(d.get("created_at") or ""),
                            delivered_at=d.get("delivered_at"),
                        )
                    )
                    imported += 1

    wn_conn = _open_readonly_sqlite(data_dir / "webhook_nonces.db")
    if wn_conn is not None:
        with closing(wn_conn):
            if _table_exists(wn_conn, "webhook_nonces"):
                for r in wn_conn.execute("SELECT * FROM webhook_nonces").fetchall():
                    d = dict(r)
                    nonce = str(d.get("nonce") or "")
                    if nonce and sess.get(WebhookNonce, nonce) is None:
                        sess.add(WebhookNonce(nonce=nonce, seen_at=float(d.get("seen_at") or 0.0)))
                        imported += 1

    for cand in (state_dir / "session_db.sqlite", data_dir / "session_db.sqlite"):
        s_conn = _open_readonly_sqlite(cand)
        if s_conn is None:
            continue
        with closing(s_conn):
            if _table_exists(s_conn, "sessions"):
                for r in s_conn.execute("SELECT * FROM sessions").fetchall():
                    d = dict(r)
                    meta = {
                        "title": d.get("title", "Session"),
                        "parent_session_id": d.get("parent_session_id"),
                        "root_session_id": d.get("root_session_id"),
                        "end_reason": d.get("end_reason"),
                        "total_tokens": d.get("total_tokens", 0),
                        "metadata_json": d.get("metadata_json", "{}"),
                    }
                    sess.add(
                        SessionWalEntry(
                            entry_kind="session",
                            session_id=str(d.get("session_id") or ""),
                            turn_ordinal=0,
                            sequence_order=0.0,
                            payload_json=json.dumps(meta),
                            created_at=float(d.get("created_at") or 0.0),
                            updated_at=float(d.get("updated_at") or 0.0),
                        )
                    )
                    imported += 1
            if _table_exists(s_conn, "session_messages"):
                for idx, r in enumerate(
                    s_conn.execute("SELECT * FROM session_messages ORDER BY row_id ASC").fetchall(), 1
                ):
                    d = dict(r)
                    sess.add(
                        SessionWalEntry(
                            entry_kind="message",
                            session_id=str(d.get("session_id") or ""),
                            turn_ordinal=int(d.get("turn_ordinal") or 1),
                            sequence_order=float(idx),
                            role=d.get("role"),
                            content=d.get("content"),
                            carrier_marker=d.get("carrier_marker"),
                            active=1 if d.get("active") is None else int(d["active"]),
                            is_error=0,
                            has_side_effects=0,
                            created_at=float(d.get("created_at") or 0.0),
                        )
                    )
                    imported += 1
            if _table_exists(s_conn, "tool_records"):
                for r in s_conn.execute("SELECT * FROM tool_records ORDER BY id ASC").fetchall():
                    d = dict(r)
                    sess.add(
                        SessionWalEntry(
                            entry_kind="tool_record",
                            session_id=str(d.get("session_id") or ""),
                            turn_ordinal=int(d.get("turn_ordinal") or 1),
                            sequence_order=0.0,
                            tool_name=d.get("tool_name"),
                            payload_json=d.get("arguments_json"),
                            content=d.get("output_text"),
                            active=1,
                            is_error=int(d.get("is_error") or 0),
                            has_side_effects=int(d.get("has_side_effects") or 0),
                            created_at=float(d.get("created_at") or 0.0),
                        )
                    )
                    imported += 1
            if _table_exists(s_conn, "repair_ledger"):
                for r in s_conn.execute("SELECT * FROM repair_ledger").fetchall():
                    d = dict(r)
                    sess.add(
                        RepairLedger(
                            session_id=d.get("session_id"),
                            issue_type=str(d.get("issue_type") or "LEGACY"),
                            action_taken=str(d.get("action_taken") or ""),
                            status=str(d.get("status") or "RESOLVED"),
                            details_json=d.get("details_json"),
                            created_at=float(d.get("created_at") or 0.0),
                        )
                    )
                    imported += 1
        break

    for ck_cand in (state_dir / "checkpoints.sqlite", data_dir / "checkpoints.sqlite"):
        c_conn = _open_readonly_sqlite(ck_cand)
        if c_conn is None:
            continue
        with closing(c_conn):
            if _table_exists(c_conn, "checkpoints"):
                for r in c_conn.execute("SELECT * FROM checkpoints").fetchall():
                    d = dict(r)
                    sess.add(
                        SessionWalBlob(
                            record_kind="checkpoint",
                            thread_id=str(d.get("thread_id") or ""),
                            checkpoint_ns=str(d.get("checkpoint_ns") or ""),
                            checkpoint_id=str(d.get("checkpoint_id") or ""),
                            parent_checkpoint_id=d.get("parent_checkpoint_id"),
                            task_id="",
                            idx=0,
                            channel=None,
                            data_type=str(d.get("checkpoint_type") or "json"),
                            data_blob=bytes(d.get("checkpoint_blob") or b""),
                            metadata_type=d.get("metadata_type"),
                            metadata_blob=bytes(d.get("metadata_blob") or b"")
                            if d.get("metadata_blob") is not None
                            else None,
                            created_at=0.0,
                        )
                    )
                    imported += 1
            if _table_exists(c_conn, "writes"):
                for r in c_conn.execute("SELECT * FROM writes").fetchall():
                    d = dict(r)
                    sess.add(
                        SessionWalBlob(
                            record_kind="write",
                            thread_id=str(d.get("thread_id") or ""),
                            checkpoint_ns=str(d.get("checkpoint_ns") or ""),
                            checkpoint_id=str(d.get("checkpoint_id") or ""),
                            parent_checkpoint_id=None,
                            task_id=str(d.get("task_id") or ""),
                            idx=int(d.get("idx") or 0),
                            channel=d.get("channel"),
                            data_type=str(d.get("value_type") or "json"),
                            data_blob=bytes(d.get("value_blob") or b""),
                            metadata_type=None,
                            metadata_blob=None,
                            created_at=0.0,
                        )
                    )
                    imported += 1
        break

    return imported


def run_one_time_legacy_runtime_import(engine: Optional[Engine] = None) -> dict[str, Any]:
    """Import legacy SQLite/JSON runtime stores read-only into canonical DB once."""
    eng = engine or get_sync_engine()
    ensure_tables_sync(eng, _CANONICAL_TABLES)
    factory = create_sync_session_factory(eng)
    data_dir = get_data_dir()
    state_dir = get_state_dir()

    with factory() as sess:
        from sqlalchemy import select

        marker = sess.execute(select(SystemConfig).where(SystemConfig.key == _IMPORT_MARKER_KEY)).scalar_one_or_none()
        if marker is not None:
            return {"skipped": True, "imported": 0}

        total = 0
        total += _import_cron_db(sess, data_dir / "universal_cron.db")
        total += _import_cron_json(sess, data_dir / "cron_schedules.json")
        total += _import_missions_db(sess, data_dir / "missions" / "missions.db")
        total += _import_misc_sqlite(sess, data_dir, state_dir)
        sess.add(SystemConfig(key=_IMPORT_MARKER_KEY, value=str(total)))
        sess.commit()
        if total > 0:
            logger.info("[LegacyRuntimeImporter] Imported %d legacy runtime records into canonical DB.", total)
        return {"skipped": False, "imported": total}


__all__ = ["run_one_time_legacy_runtime_import"]
