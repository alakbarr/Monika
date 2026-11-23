"""Consolidated initial schema (squashed from 0001..0023).

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-11-24 05:35:00
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _get_existing_tables_and_indexes() -> tuple[set[str], dict[str, set[str]], str, bool]:
    ctx = op.get_context()
    if ctx.as_sql:
        return set(), {}, ctx.dialect.name, True
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    indexes: dict[str, set[str]] = {}
    for tbl in tables:
        indexes[tbl] = {name for idx in insp.get_indexes(tbl) if isinstance(name := idx.get("name"), str)}
    return tables, indexes, bind.dialect.name, False


def upgrade() -> None:
    existing_tables, existing_indexes, dialect_name, offline = _get_existing_tables_and_indexes()

    # Ensure PostgreSQL alembic_version.version_num accepts long future revision IDs (>32 chars).
    if dialect_name == "postgresql" and (offline or "alembic_version" in existing_tables):
        op.alter_column(
            "alembic_version",
            "version_num",
            existing_type=sa.String(length=32),
            type_=sa.String(length=64),
            existing_nullable=False,
        )

    if "activity_log" not in existing_tables:
        op.create_table(
            "activity_log",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("category", sa.String(length=30), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("related_id", sa.Integer(), nullable=True),
            sa.Column("actor", sa.String(length=50), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_activity_log_category_timestamp" not in existing_indexes.get("activity_log", set()):
        op.create_index("ix_activity_log_category_timestamp", "activity_log", ["category", "timestamp"], unique=False)
    if "ix_activity_log_timestamp" not in existing_indexes.get("activity_log", set()):
        op.create_index("ix_activity_log_timestamp", "activity_log", ["timestamp"], unique=False)

    if "agent_sessions" not in existing_tables:
        op.create_table(
            "agent_sessions",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("parent_session_id", sa.String(length=64), nullable=True),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("platform", sa.String(length=32), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=True),
            sa.Column("system_prompt_hash", sa.String(length=64), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=False),
            sa.Column("output_tokens", sa.Integer(), nullable=False),
            sa.Column("cached_tokens", sa.Integer(), nullable=False),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_agent_sess_user_plat" not in existing_indexes.get("agent_sessions", set()):
        op.create_index("idx_agent_sess_user_plat", "agent_sessions", ["user_id", "platform"], unique=False)
    if "ix_agent_sessions_parent_session_id" not in existing_indexes.get("agent_sessions", set()):
        op.create_index("ix_agent_sessions_parent_session_id", "agent_sessions", ["parent_session_id"], unique=False)
    if "ix_agent_sessions_user_id" not in existing_indexes.get("agent_sessions", set()):
        op.create_index("ix_agent_sessions_user_id", "agent_sessions", ["user_id"], unique=False)

    if "backtest_run" not in existing_tables:
        op.create_table(
            "backtest_run",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("mode", sa.String(length=10), nullable=False),
            sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("end_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("step_hours", sa.Integer(), nullable=False),
            sa.Column("initial_equity", sa.Float(), nullable=False),
            sa.Column("final_equity", sa.Float(), nullable=True),
            sa.Column("total_trades", sa.Integer(), nullable=True),
            sa.Column("win_rate", sa.Float(), nullable=True),
            sa.Column("profit_factor", sa.Float(), nullable=True),
            sa.Column("sharpe_ratio", sa.Float(), nullable=True),
            sa.Column("max_drawdown_pct", sa.Float(), nullable=True),
            sa.Column("settings_snapshot", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "bond_yield_data" not in existing_tables:
        op.create_table(
            "bond_yield_data",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("country_tenor", sa.String(length=20), nullable=False),
            sa.Column("date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("yield_percent", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("country_tenor", "date", name="uq_bond_yield_country_date"),
        )
    if "idx_bond_yield_ct_date" not in existing_indexes.get("bond_yield_data", set()):
        op.create_index("idx_bond_yield_ct_date", "bond_yield_data", ["country_tenor", "date"], unique=False)

    if "candidate_lessons" not in existing_tables:
        op.create_table(
            "candidate_lessons",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("lesson_text", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=30), nullable=False),
            sa.Column("proposed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("evaluated_trades_count", sa.Integer(), nullable=False),
            sa.Column("win_rate_delta", sa.Float(), nullable=False),
            sa.Column("sharpe_delta", sa.Float(), nullable=False),
            sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("rejection_reason", sa.String(length=255), nullable=True),
            sa.Column("condition_tags", sa.String(length=255), nullable=True),
            sa.Column("embedding", sa.JSON(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_candidate_lessons_status" not in existing_indexes.get("candidate_lessons", set()):
        op.create_index("ix_candidate_lessons_status", "candidate_lessons", ["status"], unique=False)
    if "ix_candidate_lessons_symbol" not in existing_indexes.get("candidate_lessons", set()):
        op.create_index("ix_candidate_lessons_symbol", "candidate_lessons", ["symbol"], unique=False)

    if "central_bank_documents" not in existing_tables:
        op.create_table(
            "central_bank_documents",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bank", sa.String(length=20), nullable=False),
            sa.Column("doc_type", sa.String(length=30), nullable=False),
            sa.Column("meeting_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("title", sa.String(length=300), nullable=False),
            sa.Column("source_url", sa.String(length=1000), nullable=False),
            sa.Column("full_text", sa.Text(), nullable=False),
            sa.Column("paragraphs_json", sa.Text(), nullable=False),
            sa.Column("hawkish_dovish_score", sa.Float(), nullable=True),
            sa.Column("key_phrases_json", sa.Text(), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("bank", "doc_type", "meeting_date", name="uq_cb_doc_record"),
        )
    if "idx_cb_doc_bank_type_date" not in existing_indexes.get("central_bank_documents", set()):
        op.create_index(
            "idx_cb_doc_bank_type_date", "central_bank_documents", ["bank", "doc_type", "meeting_date"], unique=False
        )
    if "ix_central_bank_documents_bank" not in existing_indexes.get("central_bank_documents", set()):
        op.create_index("ix_central_bank_documents_bank", "central_bank_documents", ["bank"], unique=False)
    if "ix_central_bank_documents_doc_type" not in existing_indexes.get("central_bank_documents", set()):
        op.create_index("ix_central_bank_documents_doc_type", "central_bank_documents", ["doc_type"], unique=False)
    if "ix_central_bank_documents_meeting_date" not in existing_indexes.get("central_bank_documents", set()):
        op.create_index(
            "ix_central_bank_documents_meeting_date", "central_bank_documents", ["meeting_date"], unique=False
        )

    if "central_bank_rate_expectations" not in existing_tables:
        op.create_table(
            "central_bank_rate_expectations",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bank", sa.String(length=20), nullable=False),
            sa.Column("meeting_date", sa.String(length=30), nullable=False),
            sa.Column("current_rate", sa.Float(), nullable=False),
            sa.Column("prob_hike", sa.Float(), nullable=False),
            sa.Column("prob_hold", sa.Float(), nullable=False),
            sa.Column("prob_cut", sa.Float(), nullable=False),
            sa.Column("source", sa.String(length=50), nullable=False),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_cb_rate_exp_bank_date" not in existing_indexes.get("central_bank_rate_expectations", set()):
        op.create_index(
            "idx_cb_rate_exp_bank_date", "central_bank_rate_expectations", ["bank", "meeting_date"], unique=False
        )
    if "ix_central_bank_rate_expectations_bank" not in existing_indexes.get("central_bank_rate_expectations", set()):
        op.create_index(
            "ix_central_bank_rate_expectations_bank", "central_bank_rate_expectations", ["bank"], unique=False
        )

    if "context_spill_blobs" not in existing_tables:
        op.create_table(
            "context_spill_blobs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("blob_id", sa.String(length=64), nullable=False),
            sa.Column("cycle_id", sa.String(length=64), nullable=True),
            sa.Column("tool_name", sa.String(length=100), nullable=False),
            sa.Column("token_count", sa.Integer(), nullable=False),
            sa.Column("payload_text", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_spill_cycle_tool" not in existing_indexes.get("context_spill_blobs", set()):
        op.create_index("idx_spill_cycle_tool", "context_spill_blobs", ["cycle_id", "tool_name"], unique=False)
    if "ix_context_spill_blobs_blob_id" not in existing_indexes.get("context_spill_blobs", set()):
        op.create_index("ix_context_spill_blobs_blob_id", "context_spill_blobs", ["blob_id"], unique=True)
    if "ix_context_spill_blobs_created_at" not in existing_indexes.get("context_spill_blobs", set()):
        op.create_index("ix_context_spill_blobs_created_at", "context_spill_blobs", ["created_at"], unique=False)
    if "ix_context_spill_blobs_cycle_id" not in existing_indexes.get("context_spill_blobs", set()):
        op.create_index("ix_context_spill_blobs_cycle_id", "context_spill_blobs", ["cycle_id"], unique=False)
    if "ix_context_spill_blobs_tool_name" not in existing_indexes.get("context_spill_blobs", set()):
        op.create_index("ix_context_spill_blobs_tool_name", "context_spill_blobs", ["tool_name"], unique=False)

    if "cot_report" not in existing_tables:
        op.create_table(
            "cot_report",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("report_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("market_code", sa.String(length=20), nullable=False),
            sa.Column("dealer_long", sa.Integer(), nullable=False),
            sa.Column("dealer_short", sa.Integer(), nullable=False),
            sa.Column("asset_mgr_long", sa.Integer(), nullable=False),
            sa.Column("asset_mgr_short", sa.Integer(), nullable=False),
            sa.Column("leveraged_long", sa.Integer(), nullable=False),
            sa.Column("leveraged_short", sa.Integer(), nullable=False),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_cot_market_date" not in existing_indexes.get("cot_report", set()):
        op.create_index("idx_cot_market_date", "cot_report", ["market_code", "report_date"], unique=False)
    if "ix_cot_report_market_code" not in existing_indexes.get("cot_report", set()):
        op.create_index("ix_cot_report_market_code", "cot_report", ["market_code"], unique=False)

    if "cron_jobs" not in existing_tables:
        op.create_table(
            "cron_jobs",
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("schedule_expression", sa.String(length=128), nullable=False),
            sa.Column("prompt", sa.Text(), nullable=False),
            sa.Column("target_delivery", sa.String(length=64), nullable=False),
            sa.Column("target_destination", sa.String(length=128), nullable=True),
            sa.Column("workdir", sa.String(length=255), nullable=True),
            sa.Column("monitor_script", sa.Text(), nullable=True),
            sa.Column("last_monitor_hash", sa.String(length=64), nullable=True),
            sa.Column("next_run_at", sa.Float(), nullable=False),
            sa.Column("last_run_at", sa.Float(), nullable=True),
            sa.Column("last_exit_code", sa.Integer(), nullable=True),
            sa.Column("last_output", sa.Text(), nullable=True),
            sa.Column("is_active", sa.Integer(), nullable=False),
            sa.Column("no_agent", sa.Integer(), nullable=False),
            sa.Column("pending_slot", sa.Integer(), nullable=False),
            sa.Column("timeout_seconds", sa.Float(), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("job_id"),
        )
    if "ix_cron_jobs_is_active" not in existing_indexes.get("cron_jobs", set()):
        op.create_index("ix_cron_jobs_is_active", "cron_jobs", ["is_active"], unique=False)
    if "ix_cron_jobs_next_run_at" not in existing_indexes.get("cron_jobs", set()):
        op.create_index("ix_cron_jobs_next_run_at", "cron_jobs", ["next_run_at"], unique=False)

    if "cycle_events" not in existing_tables:
        op.create_table(
            "cycle_events",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("cycle_id", sa.String(length=64), nullable=False),
            sa.Column("sequence", sa.Integer(), nullable=False),
            sa.Column("event_type", sa.String(length=64), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("cycle_id", "sequence", name="uq_cycle_event_seq"),
        )
    if "idx_cycle_event_type" not in existing_indexes.get("cycle_events", set()):
        op.create_index("idx_cycle_event_type", "cycle_events", ["event_type"], unique=False)
    if "ix_cycle_events_cycle_id" not in existing_indexes.get("cycle_events", set()):
        op.create_index("ix_cycle_events_cycle_id", "cycle_events", ["cycle_id"], unique=False)

    if "cycle_performance" not in existing_tables:
        op.create_table(
            "cycle_performance",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("cycle_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("elapsed_seconds", sa.Float(), nullable=True),
            sa.Column("news_scraped", sa.Integer(), nullable=False),
            sa.Column("calendar_scraped", sa.Integer(), nullable=False),
            sa.Column("stage1_success", sa.Boolean(), nullable=False),
            sa.Column("stage1_tokens_in", sa.Integer(), nullable=False),
            sa.Column("stage1_tokens_out", sa.Integer(), nullable=False),
            sa.Column("assets_analyzed", sa.Integer(), nullable=False),
            sa.Column("assets_skipped", sa.Integer(), nullable=False),
            sa.Column("decisions_buy", sa.Integer(), nullable=False),
            sa.Column("decisions_sell", sa.Integer(), nullable=False),
            sa.Column("decisions_wait", sa.Integer(), nullable=False),
            sa.Column("decisions_avoid", sa.Integer(), nullable=False),
            sa.Column("stage2_tokens_in", sa.Integer(), nullable=False),
            sa.Column("stage2_tokens_out", sa.Integer(), nullable=False),
            sa.Column("trades_proposed", sa.Integer(), nullable=False),
            sa.Column("trades_executed", sa.Integer(), nullable=False),
            sa.Column("trades_blocked", sa.Integer(), nullable=False),
            sa.Column("api_cost_usd", sa.Float(), nullable=True),
            sa.Column("health_score", sa.Float(), nullable=True),
            sa.Column("data_completeness_score", sa.Float(), nullable=True),
            sa.Column("tool_success_rate", sa.Float(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_cycle_performance_cycle_at" not in existing_indexes.get("cycle_performance", set()):
        op.create_index("ix_cycle_performance_cycle_at", "cycle_performance", ["cycle_at"], unique=False)

    if "debate_transcripts" not in existing_tables:
        op.create_table(
            "debate_transcripts",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("cycle_id", sa.String(length=64), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("bull_perspective", sa.JSON(), nullable=True),
            sa.Column("bear_perspective", sa.JSON(), nullable=True),
            sa.Column("judge_adjudication", sa.JSON(), nullable=True),
            sa.Column("final_decision", sa.String(length=20), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("confluence_score", sa.Float(), nullable=True),
            sa.Column("risk_multiplier", sa.Float(), nullable=True),
            sa.Column("meta", sa.JSON(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_debate_transcripts_cycle" not in existing_indexes.get("debate_transcripts", set()):
        op.create_index("idx_debate_transcripts_cycle", "debate_transcripts", ["cycle_id"], unique=False)
    if "idx_debate_transcripts_sym_created" not in existing_indexes.get("debate_transcripts", set()):
        op.create_index(
            "idx_debate_transcripts_sym_created", "debate_transcripts", ["symbol", "created_at"], unique=False
        )

    if "decision_memory_backtest" not in existing_tables:
        op.create_table(
            "decision_memory_backtest",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("run_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("decision_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("decision", sa.String(length=10), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("rationale_summary", sa.Text(), nullable=True),
            sa.Column("raw_return", sa.Float(), nullable=True),
            sa.Column("holding_days", sa.Integer(), nullable=True),
            sa.Column("outcome_status", sa.String(length=20), nullable=False),
            sa.Column("reflection", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_decision_memory_backtest_run_id" not in existing_indexes.get("decision_memory_backtest", set()):
        op.create_index("ix_decision_memory_backtest_run_id", "decision_memory_backtest", ["run_id"], unique=False)

    if "delivery_records" not in existing_tables:
        op.create_table(
            "delivery_records",
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("platform", sa.String(length=32), nullable=False),
            sa.Column("recipient_id", sa.String(length=128), nullable=False),
            sa.Column("payload_hash", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("max_attempts", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.Column("updated_at", sa.Float(), nullable=False),
            sa.Column("delivered_at", sa.Float(), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("flood_not_before", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("idempotency_key"),
        )
    if "idx_delivery_flood" not in existing_indexes.get("delivery_records", set()):
        op.create_index("idx_delivery_flood", "delivery_records", ["flood_not_before"], unique=False)
    if "idx_delivery_status" not in existing_indexes.get("delivery_records", set()):
        op.create_index("idx_delivery_status", "delivery_records", ["status"], unique=False)
    if "ix_delivery_records_flood_not_before" not in existing_indexes.get("delivery_records", set()):
        op.create_index("ix_delivery_records_flood_not_before", "delivery_records", ["flood_not_before"], unique=False)
    if "ix_delivery_records_status" not in existing_indexes.get("delivery_records", set()):
        op.create_index("ix_delivery_records_status", "delivery_records", ["status"], unique=False)

    if "dxy_data" not in existing_tables:
        op.create_table(
            "dxy_data",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("date"),
        )

    if "economic_calendar" not in existing_tables:
        op.create_table(
            "economic_calendar",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event_name", sa.String(length=200), nullable=False),
            sa.Column("country", sa.String(length=50), nullable=True),
            sa.Column("currency", sa.String(length=10), nullable=False),
            sa.Column("impact", sa.String(length=10), nullable=False),
            sa.Column("actual", sa.String(length=50), nullable=True),
            sa.Column("forecast", sa.String(length=50), nullable=True),
            sa.Column("previous", sa.String(length=50), nullable=True),
            sa.Column("event_time", sa.DateTime(timezone=True), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("surprise_score", sa.Float(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("currency", "event_name", "event_time", name="uq_calendar_event"),
        )
    if "ix_economic_calendar_currency" not in existing_indexes.get("economic_calendar", set()):
        op.create_index("ix_economic_calendar_currency", "economic_calendar", ["currency"], unique=False)
    if "ix_economic_calendar_event_time" not in existing_indexes.get("economic_calendar", set()):
        op.create_index("ix_economic_calendar_event_time", "economic_calendar", ["event_time"], unique=False)

    if "economic_report_decompositions" not in existing_tables:
        op.create_table(
            "economic_report_decompositions",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("report_type", sa.String(length=30), nullable=False),
            sa.Column("country", sa.String(length=10), nullable=False),
            sa.Column("currency", sa.String(length=10), nullable=False),
            sa.Column("period", sa.String(length=20), nullable=False),
            sa.Column("release_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("component_name", sa.String(length=120), nullable=False),
            sa.Column("category", sa.String(length=50), nullable=False),
            sa.Column("weight_pct", sa.Float(), nullable=True),
            sa.Column("value_actual", sa.Float(), nullable=False),
            sa.Column("value_forecast", sa.Float(), nullable=True),
            sa.Column("value_previous", sa.Float(), nullable=True),
            sa.Column("mom_change", sa.Float(), nullable=True),
            sa.Column("yoy_change", sa.Float(), nullable=True),
            sa.Column("contribution_bps", sa.Float(), nullable=True),
            sa.Column("is_noise", sa.Boolean(), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("report_type", "country", "period", "component_name", name="uq_report_decomp"),
        )
    if "idx_report_lookup" not in existing_indexes.get("economic_report_decompositions", set()):
        op.create_index(
            "idx_report_lookup", "economic_report_decompositions", ["report_type", "currency", "period"], unique=False
        )
    if "ix_economic_report_decompositions_country" not in existing_indexes.get("economic_report_decompositions", set()):
        op.create_index(
            "ix_economic_report_decompositions_country", "economic_report_decompositions", ["country"], unique=False
        )
    if "ix_economic_report_decompositions_currency" not in existing_indexes.get(
        "economic_report_decompositions", set()
    ):
        op.create_index(
            "ix_economic_report_decompositions_currency", "economic_report_decompositions", ["currency"], unique=False
        )
    if "ix_economic_report_decompositions_period" not in existing_indexes.get("economic_report_decompositions", set()):
        op.create_index(
            "ix_economic_report_decompositions_period", "economic_report_decompositions", ["period"], unique=False
        )
    if "ix_economic_report_decompositions_release_date" not in existing_indexes.get(
        "economic_report_decompositions", set()
    ):
        op.create_index(
            "ix_economic_report_decompositions_release_date",
            "economic_report_decompositions",
            ["release_date"],
            unique=False,
        )
    if "ix_economic_report_decompositions_report_type" not in existing_indexes.get(
        "economic_report_decompositions", set()
    ):
        op.create_index(
            "ix_economic_report_decompositions_report_type",
            "economic_report_decompositions",
            ["report_type"],
            unique=False,
        )

    if "equity_drawdown_snapshots" not in existing_tables:
        op.create_table(
            "equity_drawdown_snapshots",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("balance", sa.Float(), nullable=False),
            sa.Column("equity", sa.Float(), nullable=False),
            sa.Column("floating_pnl", sa.Float(), nullable=False),
            sa.Column("margin_level_pct", sa.Float(), nullable=True),
            sa.Column("drawdown_usd", sa.Float(), nullable=False),
            sa.Column("drawdown_pct", sa.Float(), nullable=False),
            sa.Column("peak_equity", sa.Float(), nullable=False),
            sa.Column("open_positions_count", sa.Integer(), nullable=False),
            sa.Column("balance_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("equity_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("floating_pnl_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("drawdown_usd_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("drawdown_pct_num", sa.Numeric(precision=8, scale=4), nullable=True),
            sa.Column("peak_equity_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_equity_snapshot_ts" not in existing_indexes.get("equity_drawdown_snapshots", set()):
        op.create_index("idx_equity_snapshot_ts", "equity_drawdown_snapshots", ["timestamp"], unique=False)
    if "ix_equity_drawdown_snapshots_timestamp" not in existing_indexes.get("equity_drawdown_snapshots", set()):
        op.create_index(
            "ix_equity_drawdown_snapshots_timestamp", "equity_drawdown_snapshots", ["timestamp"], unique=False
        )

    if "fedwatch_probabilities" not in existing_tables:
        op.create_table(
            "fedwatch_probabilities",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("meeting_date", sa.String(length=20), nullable=False),
            sa.Column("probabilities_json", sa.Text(), nullable=False),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "fundamental_briefs" not in existing_tables:
        op.create_table(
            "fundamental_briefs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("content_markdown", sa.Text(), nullable=True),
            sa.Column("structured_json", sa.Text(), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("risk_sentiment", sa.String(length=50), nullable=True),
            sa.Column("debate_bull_thesis", sa.Text(), nullable=True),
            sa.Column("debate_bear_thesis", sa.Text(), nullable=True),
            sa.Column("debate_winner", sa.String(length=20), nullable=True),
            sa.Column("debate_escalation_required", sa.Boolean(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    if "fvg_zones" not in existing_tables:
        op.create_table(
            "fvg_zones",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("gap_high", sa.Float(), nullable=False),
            sa.Column("gap_low", sa.Float(), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("formed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_fvg_sym_tf" not in existing_indexes.get("fvg_zones", set()):
        op.create_index("idx_fvg_sym_tf", "fvg_zones", ["symbol", "timeframe"], unique=False)

    if "harness_experience_records" not in existing_tables:
        op.create_table(
            "harness_experience_records",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("domain_slug", sa.String(length=128), nullable=False),
            sa.Column("run_id", sa.String(length=128), nullable=False),
            sa.Column("cue", sa.Text(), nullable=False),
            sa.Column("lesson", sa.Text(), nullable=False),
            sa.Column("evidence_json", sa.JSON(), nullable=False),
            sa.Column("tree_snapshot", sa.JSON(), nullable=False),
            sa.Column("composite_score", sa.Float(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("domain_slug", "run_id", name="uq_harness_exp_domain_run"),
        )
    if "idx_harness_exp_domain_created" not in existing_indexes.get("harness_experience_records", set()):
        op.create_index(
            "idx_harness_exp_domain_created", "harness_experience_records", ["domain_slug", "created_at"], unique=False
        )
    if "ix_harness_experience_records_domain_slug" not in existing_indexes.get("harness_experience_records", set()):
        op.create_index(
            "ix_harness_experience_records_domain_slug", "harness_experience_records", ["domain_slug"], unique=False
        )

    if "idempotency_in_flight" not in existing_tables:
        op.create_table(
            "idempotency_in_flight",
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("symbol", sa.String(length=32), nullable=False),
            sa.Column("action", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("ticket", sa.BigInteger(), nullable=True),
            sa.Column("nonce", sa.String(length=32), nullable=True),
            sa.Column("payload_hash", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("idempotency_key"),
        )
    if "ix_idempotency_in_flight_expires" not in existing_indexes.get("idempotency_in_flight", set()):
        op.create_index("ix_idempotency_in_flight_expires", "idempotency_in_flight", ["expires_at"], unique=False)
    if "ix_idempotency_in_flight_nonce" not in existing_indexes.get("idempotency_in_flight", set()):
        op.create_index("ix_idempotency_in_flight_nonce", "idempotency_in_flight", ["nonce"], unique=False)

    if "interest_rates" not in existing_tables:
        op.create_table(
            "interest_rates",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("bank", sa.String(length=20), nullable=False),
            sa.Column("rate_percent", sa.Float(), nullable=False),
            sa.Column("effective_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("next_meeting_date", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    if "liquidity_zones" not in existing_tables:
        op.create_table(
            "liquidity_zones",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("zone_high", sa.Float(), nullable=False),
            sa.Column("zone_low", sa.Float(), nullable=False),
            sa.Column("type", sa.String(length=20), nullable=False),
            sa.Column("identified_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_liq_sym_tf" not in existing_indexes.get("liquidity_zones", set()):
        op.create_index("idx_liq_sym_tf", "liquidity_zones", ["symbol", "timeframe"], unique=False)

    if "llm_benchmark_run" not in existing_tables:
        op.create_table(
            "llm_benchmark_run",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("judge_model", sa.String(length=160), nullable=False),
            sa.Column("reference_model", sa.String(length=160), nullable=False),
            sa.Column("tasks_json", sa.Text(), nullable=True),
            sa.Column("models_json", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )

    if "macro_liquidity_credit_metrics" not in existing_tables:
        op.create_table(
            "macro_liquidity_credit_metrics",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("metric_type", sa.String(length=50), nullable=False),
            sa.Column("country", sa.String(length=10), nullable=False),
            sa.Column("record_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("value", sa.Float(), nullable=False),
            sa.Column("previous_value", sa.Float(), nullable=True),
            sa.Column("change_value", sa.Float(), nullable=True),
            sa.Column("unit", sa.String(length=20), nullable=False),
            sa.Column("regime", sa.String(length=30), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("metric_type", "country", "record_date", name="uq_macro_liq_metric"),
        )
    if "idx_liq_lookup" not in existing_indexes.get("macro_liquidity_credit_metrics", set()):
        op.create_index(
            "idx_liq_lookup", "macro_liquidity_credit_metrics", ["metric_type", "record_date"], unique=False
        )
    if "ix_macro_liquidity_credit_metrics_country" not in existing_indexes.get("macro_liquidity_credit_metrics", set()):
        op.create_index(
            "ix_macro_liquidity_credit_metrics_country", "macro_liquidity_credit_metrics", ["country"], unique=False
        )
    if "ix_macro_liquidity_credit_metrics_metric_type" not in existing_indexes.get(
        "macro_liquidity_credit_metrics", set()
    ):
        op.create_index(
            "ix_macro_liquidity_credit_metrics_metric_type",
            "macro_liquidity_credit_metrics",
            ["metric_type"],
            unique=False,
        )
    if "ix_macro_liquidity_credit_metrics_record_date" not in existing_indexes.get(
        "macro_liquidity_credit_metrics", set()
    ):
        op.create_index(
            "ix_macro_liquidity_credit_metrics_record_date",
            "macro_liquidity_credit_metrics",
            ["record_date"],
            unique=False,
        )

    if "market_chronicle" not in existing_tables:
        op.create_table(
            "market_chronicle",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("event_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("category", sa.String(length=30), nullable=False),
            sa.Column("headline", sa.String(length=300), nullable=False),
            sa.Column("narrative", sa.Text(), nullable=True),
            sa.Column("currencies_affected", sa.String(length=100), nullable=True),
            sa.Column("severity", sa.String(length=10), nullable=False),
            sa.Column("source_news_id", sa.Integer(), nullable=True),
            sa.Column("source_brief_id", sa.Integer(), nullable=True),
            sa.Column("is_ongoing", sa.Boolean(), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("search_vector", postgresql.TSVECTOR().with_variant(sa.Text(), "sqlite"), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_chronicle_fts" not in existing_indexes.get("market_chronicle", set()):
        op.create_index(
            "idx_chronicle_fts", "market_chronicle", ["search_vector"], unique=False, postgresql_using="gin"
        )
    if "ix_market_chronicle_event_date" not in existing_indexes.get("market_chronicle", set()):
        op.create_index("ix_market_chronicle_event_date", "market_chronicle", ["event_date"], unique=False)

    if "news_digest" not in existing_tables:
        op.create_table(
            "news_digest",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("period_hours", sa.Integer(), nullable=False),
            sa.Column("digest_text", sa.Text(), nullable=False),
            sa.Column("items_processed", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "news_digest_slices" not in existing_tables:
        op.create_table(
            "news_digest_slices",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("trigger", sa.String(length=20), nullable=False),
            sa.Column("period_hours", sa.Float(), nullable=False),
            sa.Column("items_processed", sa.Integer(), nullable=True),
            sa.Column("breaking_count", sa.Integer(), nullable=False),
            sa.Column("high_count", sa.Integer(), nullable=False),
            sa.Column("currency_sections", sa.Text(), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_news_digest_slices_period" not in existing_indexes.get("news_digest_slices", set()):
        op.create_index(
            "ix_news_digest_slices_period", "news_digest_slices", ["period_start", "period_end"], unique=False
        )
    if "ix_news_digest_slices_period_start" not in existing_indexes.get("news_digest_slices", set()):
        op.create_index("ix_news_digest_slices_period_start", "news_digest_slices", ["period_start"], unique=False)

    if "news_items" not in existing_tables:
        op.create_table(
            "news_items",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("source", sa.String(length=50), nullable=False),
            sa.Column("title", sa.String(length=500), nullable=False),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("url", sa.String(length=1000), nullable=False),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("currency_tags", sa.String(length=100), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("impact", sa.String(length=20), nullable=True),
            sa.Column("sentiment", sa.String(length=255), nullable=True),
            sa.Column("prefilter_flags", sa.String(length=50), nullable=True),
            sa.Column("key_data_point", sa.String(length=300), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_news_source_fetched" not in existing_indexes.get("news_items", set()):
        op.create_index("idx_news_source_fetched", "news_items", ["source", "fetched_at"], unique=False)
    if "idx_news_url" not in existing_indexes.get("news_items", set()):
        op.create_index("idx_news_url", "news_items", ["url"], unique=False)
    if "ix_news_items_source" not in existing_indexes.get("news_items", set()):
        op.create_index("ix_news_items_source", "news_items", ["source"], unique=False)

    if "order_blocks" not in existing_tables:
        op.create_table(
            "order_blocks",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("price_high", sa.Float(), nullable=False),
            sa.Column("price_low", sa.Float(), nullable=False),
            sa.Column("formed_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("mitigated_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_ob_sym_tf" not in existing_indexes.get("order_blocks", set()):
        op.create_index("idx_ob_sym_tf", "order_blocks", ["symbol", "timeframe"], unique=False)

    if "orders_log" not in existing_tables:
        op.create_table(
            "orders_log",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("action", sa.String(length=20), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("params_json", sa.Text(), nullable=True),
            sa.Column("requested_by", sa.String(length=50), nullable=False),
            sa.Column("approved_by", sa.String(length=50), nullable=True),
            sa.Column("result", sa.Text(), nullable=True),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_orders_log_timestamp" not in existing_indexes.get("orders_log", set()):
        op.create_index("ix_orders_log_timestamp", "orders_log", ["timestamp"], unique=False)

    if "outbox_deliveries" not in existing_tables:
        op.create_table(
            "outbox_deliveries",
            sa.Column("delivery_id", sa.String(length=64), nullable=False),
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("channel", sa.String(length=64), nullable=False),
            sa.Column("destination", sa.String(length=128), nullable=True),
            sa.Column("payload", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("lease_expires_at", sa.Float(), nullable=False),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.Column("updated_at", sa.Float(), nullable=False),
            sa.Column("retry_count", sa.Integer(), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("delivery_id"),
        )
    if "idx_outbox_status_lease" not in existing_indexes.get("outbox_deliveries", set()):
        op.create_index("idx_outbox_status_lease", "outbox_deliveries", ["status", "lease_expires_at"], unique=False)
    if "ix_outbox_deliveries_job_id" not in existing_indexes.get("outbox_deliveries", set()):
        op.create_index("ix_outbox_deliveries_job_id", "outbox_deliveries", ["job_id"], unique=False)
    if "ix_outbox_deliveries_lease_expires_at" not in existing_indexes.get("outbox_deliveries", set()):
        op.create_index(
            "ix_outbox_deliveries_lease_expires_at", "outbox_deliveries", ["lease_expires_at"], unique=False
        )
    if "ix_outbox_deliveries_status" not in existing_indexes.get("outbox_deliveries", set()):
        op.create_index("ix_outbox_deliveries_status", "outbox_deliveries", ["status"], unique=False)

    if "pattern_screening_cache" not in existing_tables:
        op.create_table(
            "pattern_screening_cache",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("screened_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("overall_bias", sa.String(length=10), nullable=False),
            sa.Column("confidence", sa.String(length=10), nullable=False),
            sa.Column("consensus_bullish_pct", sa.Float(), nullable=False),
            sa.Column("consensus_bearish_pct", sa.Float(), nullable=False),
            sa.Column("has_timeframe_conflict", sa.Boolean(), nullable=False),
            sa.Column("significant_timeframes_json", sa.Text(), nullable=True),
            sa.Column("per_timeframe_json", sa.Text(), nullable=True),
            sa.Column("full_result_json", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_pattern_cache_sym_at" not in existing_indexes.get("pattern_screening_cache", set()):
        op.create_index("idx_pattern_cache_sym_at", "pattern_screening_cache", ["symbol", "screened_at"], unique=False)
    if "ix_pattern_screening_cache_screened_at" not in existing_indexes.get("pattern_screening_cache", set()):
        op.create_index(
            "ix_pattern_screening_cache_screened_at", "pattern_screening_cache", ["screened_at"], unique=False
        )
    if "ix_pattern_screening_cache_symbol" not in existing_indexes.get("pattern_screening_cache", set()):
        op.create_index("ix_pattern_screening_cache_symbol", "pattern_screening_cache", ["symbol"], unique=False)

    if "playbook_rule_attributions" not in existing_tables:
        op.create_table(
            "playbook_rule_attributions",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("rule_hash", sa.String(length=64), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("rule_text", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=30), nullable=False),
            sa.Column("times_triggered", sa.Integer(), nullable=False),
            sa.Column("wins_count", sa.Integer(), nullable=False),
            sa.Column("losses_count", sa.Integer(), nullable=False),
            sa.Column("total_pnl", sa.Float(), nullable=False),
            sa.Column("win_rate", sa.Float(), nullable=False),
            sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("deprecated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("deprecation_reason", sa.String(length=255), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_playbook_rule_sym_stat" not in existing_indexes.get("playbook_rule_attributions", set()):
        op.create_index("idx_playbook_rule_sym_stat", "playbook_rule_attributions", ["symbol", "status"], unique=False)
    if "ix_playbook_rule_attributions_rule_hash" not in existing_indexes.get("playbook_rule_attributions", set()):
        op.create_index(
            "ix_playbook_rule_attributions_rule_hash", "playbook_rule_attributions", ["rule_hash"], unique=False
        )
    if "ix_playbook_rule_attributions_status" not in existing_indexes.get("playbook_rule_attributions", set()):
        op.create_index("ix_playbook_rule_attributions_status", "playbook_rule_attributions", ["status"], unique=False)
    if "ix_playbook_rule_attributions_symbol" not in existing_indexes.get("playbook_rule_attributions", set()):
        op.create_index("ix_playbook_rule_attributions_symbol", "playbook_rule_attributions", ["symbol"], unique=False)

    if "prescreen_log" not in existing_tables:
        op.create_table(
            "prescreen_log",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("decision", sa.String(length=10), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("price_at_check", sa.Float(), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("price_4h_after", sa.Float(), nullable=True),
            sa.Column("resolved", sa.Boolean(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_prescreen_symbol_time" not in existing_indexes.get("prescreen_log", set()):
        op.create_index("idx_prescreen_symbol_time", "prescreen_log", ["symbol", "checked_at"], unique=False)
    if "ix_prescreen_log_symbol" not in existing_indexes.get("prescreen_log", set()):
        op.create_index("ix_prescreen_log_symbol", "prescreen_log", ["symbol"], unique=False)

    if "price_ohlcv" not in existing_tables:
        op.create_table(
            "price_ohlcv",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("canonical_timestamp", sa.DateTime(timezone=True), nullable=True),
            sa.Column("open", sa.Float(), nullable=False),
            sa.Column("high", sa.Float(), nullable=False),
            sa.Column("low", sa.Float(), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("open_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("high_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("low_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("close_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("volume_num", sa.Numeric(precision=22, scale=4), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("symbol", "timeframe", "timestamp", name="uq_price_sym_tf_ts"),
        )
    if "idx_price_sym_tf_canonical_ts" not in existing_indexes.get("price_ohlcv", set()):
        op.create_index(
            "idx_price_sym_tf_canonical_ts", "price_ohlcv", ["symbol", "timeframe", "canonical_timestamp"], unique=False
        )

    if "price_ohlcv_rejected" not in existing_tables:
        op.create_table(
            "price_ohlcv_rejected",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("original_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("canonical_timestamp", sa.DateTime(timezone=True), nullable=True),
            sa.Column("open", sa.Float(), nullable=False),
            sa.Column("high", sa.Float(), nullable=False),
            sa.Column("low", sa.Float(), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("reason", sa.String(length=255), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "repair_ledger" not in existing_tables:
        op.create_table(
            "repair_ledger",
            sa.Column("repair_id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("session_id", sa.String(length=64), nullable=True),
            sa.Column("issue_type", sa.String(length=64), nullable=False),
            sa.Column("action_taken", sa.String(length=128), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("details_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("repair_id"),
        )
    if "idx_repair_session" not in existing_indexes.get("repair_ledger", set()):
        op.create_index("idx_repair_session", "repair_ledger", ["session_id"], unique=False)
    if "ix_repair_ledger_session_id" not in existing_indexes.get("repair_ledger", set()):
        op.create_index("ix_repair_ledger_session_id", "repair_ledger", ["session_id"], unique=False)

    if "risk_state" not in existing_tables:
        op.create_table(
            "risk_state",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("daily_pnl", sa.Float(), nullable=False),
            sa.Column("current_drawdown", sa.Float(), nullable=False),
            sa.Column("daily_pnl_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("current_drawdown_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("starting_equity", sa.Float(), nullable=True),
            sa.Column("trading_paused", sa.Boolean(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("unpause_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_risk_state_date" not in existing_indexes.get("risk_state", set()):
        op.create_index("ix_risk_state_date", "risk_state", ["date"], unique=False)

    if "scheduled_jobs" not in existing_tables:
        op.create_table(
            "scheduled_jobs",
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("schedule_expr", sa.String(length=128), nullable=True),
            sa.Column("interval_seconds", sa.Float(), nullable=True),
            sa.Column("handler_name", sa.String(length=64), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=True),
            sa.Column("target_platform", sa.String(length=32), nullable=True),
            sa.Column("target_channel", sa.String(length=128), nullable=True),
            sa.Column("last_run", sa.Float(), nullable=True),
            sa.Column("next_run", sa.Float(), nullable=True),
            sa.Column("is_active", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("job_id"),
        )

    if "session_stream_index" not in existing_tables:
        op.create_table(
            "session_stream_index",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("session_id", sa.String(length=64), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("turn_id", sa.String(length=64), nullable=False),
            sa.Column("byte_offset", sa.BigInteger(), nullable=False),
            sa.Column("epoch", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_id", "seq", "epoch", name="uq_session_stream_idx_seq"),
        )
    if "idx_session_stream_idx_sess_seq" not in existing_indexes.get("session_stream_index", set()):
        op.create_index("idx_session_stream_idx_sess_seq", "session_stream_index", ["session_id", "seq"], unique=False)
    if "ix_session_stream_index_session_id" not in existing_indexes.get("session_stream_index", set()):
        op.create_index("ix_session_stream_index_session_id", "session_stream_index", ["session_id"], unique=False)

    if "session_tool_records" not in existing_tables:
        op.create_table(
            "session_tool_records",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("session_id", sa.String(length=64), nullable=False),
            sa.Column("turn_ordinal", sa.Integer(), nullable=False),
            sa.Column("tool_name", sa.String(length=64), nullable=False),
            sa.Column("arguments_json", sa.Text(), nullable=True),
            sa.Column("output_text", sa.Text(), nullable=True),
            sa.Column("is_error", sa.Integer(), nullable=False),
            sa.Column("has_side_effects", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_str_lookup" not in existing_indexes.get("session_tool_records", set()):
        op.create_index("idx_str_lookup", "session_tool_records", ["session_id", "turn_ordinal"], unique=False)
    if "ix_session_tool_records_session_id" not in existing_indexes.get("session_tool_records", set()):
        op.create_index("ix_session_tool_records_session_id", "session_tool_records", ["session_id"], unique=False)

    if "sr_zones" not in existing_tables:
        op.create_table(
            "sr_zones",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("price_high", sa.Float(), nullable=False),
            sa.Column("price_low", sa.Float(), nullable=False),
            sa.Column("strength", sa.Integer(), nullable=False),
            sa.Column("last_touched", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_sr_sym_tf" not in existing_indexes.get("sr_zones", set()):
        op.create_index("idx_sr_sym_tf", "sr_zones", ["symbol", "timeframe"], unique=False)

    if "structure_breaks" not in existing_tables:
        op.create_table(
            "structure_breaks",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("type", sa.String(length=10), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("price", sa.Float(), nullable=False),
            sa.Column("formed_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_sb_sym_tf" not in existing_indexes.get("structure_breaks", set()):
        op.create_index("idx_sb_sym_tf", "structure_breaks", ["symbol", "timeframe"], unique=False)

    if "swing_points" not in existing_tables:
        op.create_table(
            "swing_points",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("type", sa.String(length=10), nullable=False),
            sa.Column("price", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_swing_sym_tf" not in existing_indexes.get("swing_points", set()):
        op.create_index("idx_swing_sym_tf", "swing_points", ["symbol", "timeframe"], unique=False)

    if "system_config" not in existing_tables:
        op.create_table(
            "system_config",
            sa.Column("key", sa.String(length=100), nullable=False),
            sa.Column("value", sa.Text(), nullable=True),
            sa.Column("description", sa.String(length=255), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("key"),
        )

    if "system_prompts" not in existing_tables:
        op.create_table(
            "system_prompts",
            sa.Column("hash", sa.String(length=64), nullable=False),
            sa.Column("prompt", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("hash"),
        )

    if "technical_indicators" not in existing_tables:
        op.create_table(
            "technical_indicators",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("indicator_name", sa.String(length=50), nullable=False),
            sa.Column("value_json", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "symbol", "timeframe", "timestamp", "indicator_name", name="uq_technical_indicators_record"
            ),
        )
    if "idx_indicator_sym_tf_ts" not in existing_indexes.get("technical_indicators", set()):
        op.create_index(
            "idx_indicator_sym_tf_ts",
            "technical_indicators",
            ["symbol", "timeframe", "timestamp", "indicator_name"],
            unique=False,
        )

    if "telegram_conversations" not in existing_tables:
        op.create_table(
            "telegram_conversations",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("telegram_user_id", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=10), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_tg_user_timestamp" not in existing_indexes.get("telegram_conversations", set()):
        op.create_index(
            "idx_tg_user_timestamp", "telegram_conversations", ["telegram_user_id", "timestamp"], unique=False
        )
    if "ix_telegram_conversations_telegram_user_id" not in existing_indexes.get("telegram_conversations", set()):
        op.create_index(
            "ix_telegram_conversations_telegram_user_id", "telegram_conversations", ["telegram_user_id"], unique=False
        )

    if "telegram_topic_bindings" not in existing_tables:
        op.create_table(
            "telegram_topic_bindings",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("chat_id", sa.BigInteger(), nullable=False),
            sa.Column("topic_id", sa.Integer(), nullable=False),
            sa.Column("topic_name", sa.String(length=255), nullable=False),
            sa.Column("session_id", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("chat_id", "topic_id", name="uq_telegram_topic_chat_topic"),
        )
    if "idx_tg_topic_chat_topic" not in existing_indexes.get("telegram_topic_bindings", set()):
        op.create_index("idx_tg_topic_chat_topic", "telegram_topic_bindings", ["chat_id", "topic_id"], unique=False)
    if "ix_telegram_topic_bindings_chat_id" not in existing_indexes.get("telegram_topic_bindings", set()):
        op.create_index("ix_telegram_topic_bindings_chat_id", "telegram_topic_bindings", ["chat_id"], unique=False)
    if "ix_telegram_topic_bindings_session_id" not in existing_indexes.get("telegram_topic_bindings", set()):
        op.create_index("ix_telegram_topic_bindings_session_id", "telegram_topic_bindings", ["session_id"], unique=True)
    if "ix_telegram_topic_bindings_topic_id" not in existing_indexes.get("telegram_topic_bindings", set()):
        op.create_index("ix_telegram_topic_bindings_topic_id", "telegram_topic_bindings", ["topic_id"], unique=False)

    if "timesfm_forecasts" not in existing_tables:
        op.create_table(
            "timesfm_forecasts",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("timeframe", sa.String(length=10), nullable=False),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("horizon_steps", sa.Integer(), nullable=False),
            sa.Column("quantiles_json", sa.Text(), nullable=False),
            sa.Column("expected_range", sa.Float(), nullable=False),
            sa.Column("quantile_skew", sa.Float(), nullable=False),
            sa.Column("volatility_expansion_ratio", sa.Float(), nullable=False),
            sa.Column("reachability_envelope", sa.Text(), nullable=True),
            sa.Column("model_backend", sa.String(length=50), nullable=False),
            sa.Column("is_fallback", sa.Boolean(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_timesfm_sym_time" not in existing_indexes.get("timesfm_forecasts", set()):
        op.create_index(
            "idx_timesfm_sym_time", "timesfm_forecasts", ["symbol", "timeframe", "generated_at"], unique=False
        )
    if "ix_timesfm_forecasts_generated_at" not in existing_indexes.get("timesfm_forecasts", set()):
        op.create_index("ix_timesfm_forecasts_generated_at", "timesfm_forecasts", ["generated_at"], unique=False)
    if "ix_timesfm_forecasts_symbol" not in existing_indexes.get("timesfm_forecasts", set()):
        op.create_index("ix_timesfm_forecasts_symbol", "timesfm_forecasts", ["symbol"], unique=False)

    if "token_usage_log" not in existing_tables:
        op.create_table(
            "token_usage_log",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("provider", sa.String(length=20), nullable=False),
            sa.Column("model_name", sa.String(length=50), nullable=False),
            sa.Column("task_name", sa.String(length=100), nullable=False),
            sa.Column("task_role", sa.String(length=100), nullable=True),
            sa.Column("subsystem", sa.String(length=50), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=True),
            sa.Column("cycle_id", sa.String(length=64), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=False),
            sa.Column("output_tokens", sa.Integer(), nullable=False),
            sa.Column("thinking_tokens", sa.Integer(), nullable=False),
            sa.Column("total_tokens", sa.Integer(), nullable=False),
            sa.Column("cached_tokens", sa.Integer(), nullable=False),
            sa.Column("cache_creation_tokens", sa.Integer(), nullable=False),
            sa.Column("cost_estimate", sa.Float(), nullable=True),
            sa.Column("is_paid", sa.Boolean(), nullable=False),
            sa.Column("cost_source", sa.String(length=32), nullable=True),
            sa.Column("execution_time_ms", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("slot_name", sa.String(length=20), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_token_usage_ts_subsys" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("idx_token_usage_ts_subsys", "token_usage_log", ["timestamp", "subsystem"], unique=False)
    if "ix_token_usage_log_cost_source" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_cost_source", "token_usage_log", ["cost_source"], unique=False)
    if "ix_token_usage_log_cycle_id" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_cycle_id", "token_usage_log", ["cycle_id"], unique=False)
    if "ix_token_usage_log_is_paid" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_is_paid", "token_usage_log", ["is_paid"], unique=False)
    if "ix_token_usage_log_status" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_status", "token_usage_log", ["status"], unique=False)
    if "ix_token_usage_log_subsystem" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_subsystem", "token_usage_log", ["subsystem"], unique=False)
    if "ix_token_usage_log_symbol" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_symbol", "token_usage_log", ["symbol"], unique=False)
    if "ix_token_usage_log_task_role" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_task_role", "token_usage_log", ["task_role"], unique=False)
    if "ix_token_usage_log_thinking_tokens" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_thinking_tokens", "token_usage_log", ["thinking_tokens"], unique=False)
    if "ix_token_usage_log_timestamp" not in existing_indexes.get("token_usage_log", set()):
        op.create_index("ix_token_usage_log_timestamp", "token_usage_log", ["timestamp"], unique=False)

    if "trades" not in existing_tables:
        op.create_table(
            "trades",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("take_profit", sa.Float(), nullable=True),
            sa.Column("stop_loss", sa.Float(), nullable=True),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("pnl", sa.Float(), nullable=True),
            sa.Column("rationale", sa.Text(), nullable=True),
            sa.Column("entry_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("take_profit_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("stop_loss_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("volume_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("pnl_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_trades_id" not in existing_indexes.get("trades", set()):
        op.create_index("ix_trades_id", "trades", ["id"], unique=False)
    if "ix_trades_symbol" not in existing_indexes.get("trades", set()):
        op.create_index("ix_trades_symbol", "trades", ["symbol"], unique=False)

    if "trading_events" not in existing_tables:
        op.create_table(
            "trading_events",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=True),
            sa.Column("event_type", sa.String(length=128), nullable=False),
            sa.Column("correlation_id", sa.String(length=64), nullable=False),
            sa.Column("causation_id", sa.String(length=64), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("actor", sa.String(length=50), nullable=False),
            sa.Column("ts_created", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_trading_events_causation_id" not in existing_indexes.get("trading_events", set()):
        op.create_index("ix_trading_events_causation_id", "trading_events", ["causation_id"], unique=False)
    if "ix_trading_events_correlation_id" not in existing_indexes.get("trading_events", set()):
        op.create_index("ix_trading_events_correlation_id", "trading_events", ["correlation_id"], unique=False)
    if "ix_trading_events_event_type" not in existing_indexes.get("trading_events", set()):
        op.create_index("ix_trading_events_event_type", "trading_events", ["event_type"], unique=False)
    if "ix_trading_events_seq" not in existing_indexes.get("trading_events", set()):
        op.create_index("ix_trading_events_seq", "trading_events", ["seq"], unique=False)
    if "ix_trading_events_ts_created" not in existing_indexes.get("trading_events", set()):
        op.create_index("ix_trading_events_ts_created", "trading_events", ["ts_created"], unique=False)

    if "trading_state_logs" not in existing_tables:
        op.create_table(
            "trading_state_logs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("cycle_id", sa.String(length=64), nullable=False),
            sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("summary_text", sa.Text(), nullable=False),
            sa.Column("state_payload", sa.JSON(), nullable=True),
            sa.Column("search_vector", postgresql.TSVECTOR().with_variant(sa.Text(), "sqlite"), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_tslog_cycle" not in existing_indexes.get("trading_state_logs", set()):
        op.create_index("idx_tslog_cycle", "trading_state_logs", ["cycle_id"], unique=False)
    if "idx_tslog_fts" not in existing_indexes.get("trading_state_logs", set()):
        op.create_index("idx_tslog_fts", "trading_state_logs", ["search_vector"], unique=False, postgresql_using="gin")
    if "ix_trading_state_logs_cycle_id" not in existing_indexes.get("trading_state_logs", set()):
        op.create_index("ix_trading_state_logs_cycle_id", "trading_state_logs", ["cycle_id"], unique=False)
    if "ix_trading_state_logs_recorded_at" not in existing_indexes.get("trading_state_logs", set()):
        op.create_index("ix_trading_state_logs_recorded_at", "trading_state_logs", ["recorded_at"], unique=False)

    if "treasury_yields" not in existing_tables:
        op.create_table(
            "treasury_yields",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("tenor", sa.String(length=32), nullable=False),
            sa.Column("yield_percent", sa.Float(), nullable=False),
            sa.Column("date", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_treasury_tenor_date" not in existing_indexes.get("treasury_yields", set()):
        op.create_index("idx_treasury_tenor_date", "treasury_yields", ["tenor", "date"], unique=False)

    if "user_journal_entries" not in existing_tables:
        op.create_table(
            "user_journal_entries",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=True),
            sa.Column("sentiment_tag", sa.String(length=32), nullable=True),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("ticket_ref", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_user_journal_entries_sentiment_tag" not in existing_indexes.get("user_journal_entries", set()):
        op.create_index(
            "ix_user_journal_entries_sentiment_tag", "user_journal_entries", ["sentiment_tag"], unique=False
        )
    if "ix_user_journal_entries_timestamp" not in existing_indexes.get("user_journal_entries", set()):
        op.create_index("ix_user_journal_entries_timestamp", "user_journal_entries", ["timestamp"], unique=False)
    if "ix_user_journal_entries_user_id" not in existing_indexes.get("user_journal_entries", set()):
        op.create_index("ix_user_journal_entries_user_id", "user_journal_entries", ["user_id"], unique=False)

    if "user_market_intel" not in existing_tables:
        op.create_table(
            "user_market_intel",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("telegram_user_id", sa.String(length=50), nullable=False),
            sa.Column("intel_type", sa.String(length=30), nullable=False),
            sa.Column("title", sa.String(length=300), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("full_content", sa.Text(), nullable=True),
            sa.Column("affected_symbols", sa.String(length=100), nullable=False),
            sa.Column("directive", sa.String(length=30), nullable=False),
            sa.Column("target_cycle", sa.String(length=30), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consumed_by_cycle_id", sa.String(length=64), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_user_market_intel_active_exp" not in existing_indexes.get("user_market_intel", set()):
        op.create_index(
            "ix_user_market_intel_active_exp", "user_market_intel", ["is_active", "expires_at"], unique=False
        )
    if "ix_user_market_intel_expires_at" not in existing_indexes.get("user_market_intel", set()):
        op.create_index("ix_user_market_intel_expires_at", "user_market_intel", ["expires_at"], unique=False)
    if "ix_user_market_intel_is_active" not in existing_indexes.get("user_market_intel", set()):
        op.create_index("ix_user_market_intel_is_active", "user_market_intel", ["is_active"], unique=False)
    if "ix_user_market_intel_telegram_user_id" not in existing_indexes.get("user_market_intel", set()):
        op.create_index(
            "ix_user_market_intel_telegram_user_id", "user_market_intel", ["telegram_user_id"], unique=False
        )

    if "user_preferences" not in existing_tables:
        op.create_table(
            "user_preferences",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("key", sa.String(length=64), nullable=False),
            sa.Column("value_json", sa.Text(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_user_pref_lookup" not in existing_indexes.get("user_preferences", set()):
        op.create_index("idx_user_pref_lookup", "user_preferences", ["user_id", "category", "is_active"], unique=False)
    if "ix_user_preferences_category" not in existing_indexes.get("user_preferences", set()):
        op.create_index("ix_user_preferences_category", "user_preferences", ["category"], unique=False)
    if "ix_user_preferences_user_id" not in existing_indexes.get("user_preferences", set()):
        op.create_index("ix_user_preferences_user_id", "user_preferences", ["user_id"], unique=False)

    if "vix_data" not in existing_tables:
        op.create_table(
            "vix_data",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("date"),
        )

    if "agent_session_messages" not in existing_tables:
        op.create_table(
            "agent_session_messages",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("session_id", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=16), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("active", sa.Integer(), nullable=False),
            sa.Column("compacted", sa.Integer(), nullable=False),
            sa.Column("tool_call_id", sa.String(length=64), nullable=True),
            sa.Column("tool_name", sa.String(length=64), nullable=True),
            sa.Column("carrier_marker", sa.String(length=255), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_asm_sess_active" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("idx_asm_sess_active", "agent_session_messages", ["session_id", "active"], unique=False)
    if "idx_asm_sess_created" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("idx_asm_sess_created", "agent_session_messages", ["session_id", "created_at"], unique=False)
    if "ix_agent_session_messages_active" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("ix_agent_session_messages_active", "agent_session_messages", ["active"], unique=False)
    if "ix_agent_session_messages_compacted" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("ix_agent_session_messages_compacted", "agent_session_messages", ["compacted"], unique=False)
    if "ix_agent_session_messages_created_at" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("ix_agent_session_messages_created_at", "agent_session_messages", ["created_at"], unique=False)
    if "ix_agent_session_messages_session_id" not in existing_indexes.get("agent_session_messages", set()):
        op.create_index("ix_agent_session_messages_session_id", "agent_session_messages", ["session_id"], unique=False)

    if "asset_analysis" not in existing_tables:
        op.create_table(
            "asset_analysis",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("brief_id", sa.Integer(), nullable=True),
            sa.Column("decision", sa.String(length=10), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False),
            sa.Column("entry_zone", sa.Text(), nullable=True),
            sa.Column("stop_loss", sa.Float(), nullable=True),
            sa.Column("take_profit", sa.Float(), nullable=True),
            sa.Column("invalidation", sa.Text(), nullable=True),
            sa.Column("reevaluation_trigger", sa.Text(), nullable=True),
            sa.Column("rationale", sa.Text(), nullable=True),
            sa.Column("priced_in_score", sa.Integer(), nullable=True),
            sa.Column("priced_in_override_justification", sa.Text(), nullable=True),
            sa.Column("confluence_score", sa.Integer(), nullable=True),
            sa.Column("confluence_factors_json", sa.Text(), nullable=True),
            sa.Column("specialist_biases_json", sa.Text(), nullable=True),
            sa.Column("invalidation_price", sa.Float(), nullable=True),
            sa.Column("invalidation_direction", sa.String(length=10), nullable=True),
            sa.Column("execution_status", sa.String(length=20), nullable=True),
            sa.Column("execution_notes", sa.Text(), nullable=True),
            sa.Column("market_regime_at_analysis", sa.String(length=50), nullable=True),
            sa.Column("risk_multiplier", sa.Float(), nullable=True),
            sa.Column("confidence_num", sa.Numeric(precision=8, scale=4), nullable=True),
            sa.Column("stop_loss_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("take_profit_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("invalidation_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("risk_multiplier_num", sa.Numeric(precision=8, scale=4), nullable=True),
            sa.Column("debate_bull_thesis", sa.Text(), nullable=True),
            sa.Column("debate_bear_dissent", sa.Text(), nullable=True),
            sa.Column("debate_verdict", sa.String(length=50), nullable=True),
            sa.Column("debate_reason", sa.Text(), nullable=True),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.Column("arbitration_reason", sa.Text(), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("pair_group_id", sa.String(length=50), nullable=True),
            sa.Column("was_debate_modified", sa.Boolean(), nullable=True),
            sa.Column("was_ssvp_suppressed", sa.Boolean(), nullable=True),
            sa.Column("context_snapshot_id", sa.String(length=64), nullable=True),
            sa.Column("brief_age_at_analysis_hours", sa.Float(), nullable=True),
            sa.Column("ssvp_cds_score_at_analysis", sa.Float(), nullable=True),
            sa.Column("adr_at_analysis", sa.Float(), nullable=True),
            sa.Column("adr_tp_pct_used", sa.Float(), nullable=True),
            sa.Column("adr_sl_pct_used", sa.Float(), nullable=True),
            sa.Column("price_at_analysis", sa.Float(), nullable=True),
            sa.Column("price_4h_after", sa.Float(), nullable=True),
            sa.Column("price_24h_after", sa.Float(), nullable=True),
            sa.Column("direction_correct_4h", sa.Boolean(), nullable=True),
            sa.Column("direction_correct_24h", sa.Boolean(), nullable=True),
            sa.ForeignKeyConstraint(["brief_id"], ["fundamental_briefs.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_analysis_sym_date" not in existing_indexes.get("asset_analysis", set()):
        op.create_index("idx_analysis_sym_date", "asset_analysis", ["symbol", "generated_at"], unique=False)
    if "ix_asset_analysis_brief_id" not in existing_indexes.get("asset_analysis", set()):
        op.create_index("ix_asset_analysis_brief_id", "asset_analysis", ["brief_id"], unique=False)
    if "ix_asset_analysis_pair_group_id" not in existing_indexes.get("asset_analysis", set()):
        op.create_index("ix_asset_analysis_pair_group_id", "asset_analysis", ["pair_group_id"], unique=False)
    if "ix_asset_analysis_source_strategy_id" not in existing_indexes.get("asset_analysis", set()):
        op.create_index("ix_asset_analysis_source_strategy_id", "asset_analysis", ["source_strategy_id"], unique=False)
    if "ix_asset_analysis_symbol" not in existing_indexes.get("asset_analysis", set()):
        op.create_index("ix_asset_analysis_symbol", "asset_analysis", ["symbol"], unique=False)

    if "backtest_trade" not in existing_tables:
        op.create_table(
            "backtest_trade",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("entry_time", sa.DateTime(timezone=True), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("stop_loss", sa.Float(), nullable=False),
            sa.Column("take_profit", sa.Float(), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("confluence_score", sa.Integer(), nullable=True),
            sa.Column("rationale", sa.Text(), nullable=True),
            sa.Column("exit_time", sa.DateTime(timezone=True), nullable=True),
            sa.Column("exit_price", sa.Float(), nullable=True),
            sa.Column("exit_reason", sa.String(length=20), nullable=True),
            sa.Column("pnl_pips", sa.Float(), nullable=True),
            sa.Column("pnl_pct", sa.Float(), nullable=True),
            sa.Column("executed_lots", sa.Float(), nullable=True),
            sa.Column("model_used", sa.String(length=50), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=True),
            sa.Column("output_tokens", sa.Integer(), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.ForeignKeyConstraint(["run_id"], ["backtest_run.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_backtest_trade_run_id" not in existing_indexes.get("backtest_trade", set()):
        op.create_index("ix_backtest_trade_run_id", "backtest_trade", ["run_id"], unique=False)

    if "job_deliveries" not in existing_tables:
        op.create_table(
            "job_deliveries",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("output_text", sa.Text(), nullable=True),
            sa.Column("delivered_at", sa.Float(), nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["scheduled_jobs.job_id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_job_deliveries_job_id" not in existing_indexes.get("job_deliveries", set()):
        op.create_index("ix_job_deliveries_job_id", "job_deliveries", ["job_id"], unique=False)

    if "llm_benchmark_result" not in existing_tables:
        op.create_table(
            "llm_benchmark_result",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("run_id", sa.Integer(), nullable=False),
            sa.Column("task_id", sa.String(length=80), nullable=False),
            sa.Column("category", sa.String(length=40), nullable=False),
            sa.Column("model_name", sa.String(length=160), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("context_key", sa.String(length=160), nullable=False),
            sa.Column("input_tokens", sa.Integer(), nullable=True),
            sa.Column("output_tokens", sa.Integer(), nullable=True),
            sa.Column("cost_usd", sa.Float(), nullable=True),
            sa.Column("latency_s", sa.Float(), nullable=True),
            sa.Column("schema_valid", sa.Boolean(), nullable=True),
            sa.Column("deterministic_score", sa.Float(), nullable=True),
            sa.Column("judge_scores_json", sa.Text(), nullable=True),
            sa.Column("judge_overall", sa.Float(), nullable=True),
            sa.Column("overall_score", sa.Float(), nullable=True),
            sa.Column("raw_output", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("cached_tokens", sa.Integer(), nullable=False),
            sa.Column("cost_usd_no_cache", sa.Float(), nullable=False),
            sa.Column("cost_usd_with_cache", sa.Float(), nullable=False),
            sa.Column("thinking_tokens", sa.Integer(), nullable=False),
            sa.Column("provider_route", sa.String(length=80), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["llm_benchmark_run.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_llm_benchmark_result_model_name" not in existing_indexes.get("llm_benchmark_result", set()):
        op.create_index("ix_llm_benchmark_result_model_name", "llm_benchmark_result", ["model_name"], unique=False)
    if "ix_llm_benchmark_result_run_id" not in existing_indexes.get("llm_benchmark_result", set()):
        op.create_index("ix_llm_benchmark_result_run_id", "llm_benchmark_result", ["run_id"], unique=False)
    if "ix_llm_benchmark_result_task_id" not in existing_indexes.get("llm_benchmark_result", set()):
        op.create_index("ix_llm_benchmark_result_task_id", "llm_benchmark_result", ["task_id"], unique=False)

    if "news_classification_outcomes" not in existing_tables:
        op.create_table(
            "news_classification_outcomes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("news_item_id", sa.Integer(), nullable=False),
            sa.Column("symbol_checked", sa.String(length=20), nullable=False),
            sa.Column("classified_impact", sa.String(length=20), nullable=False),
            sa.Column("classified_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("price_at_classification", sa.Float(), nullable=True),
            sa.Column("price_2h_after", sa.Float(), nullable=True),
            sa.Column("move_pct_2h", sa.Float(), nullable=True),
            sa.Column("outcome_matched_classification", sa.Boolean(), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["news_item_id"], ["news_items.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_ncls_outcome_pending" not in existing_indexes.get("news_classification_outcomes", set()):
        op.create_index(
            "idx_ncls_outcome_pending", "news_classification_outcomes", ["checked_at", "classified_at"], unique=False
        )

    if "mt5_signals" not in existing_tables:
        op.create_table(
            "mt5_signals",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("asset_analysis_id", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("action", sa.String(length=10), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("mt5_ticket", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(["asset_analysis_id"], ["asset_analysis.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_mt5_signals_asset_analysis_id" not in existing_indexes.get("mt5_signals", set()):
        op.create_index("ix_mt5_signals_asset_analysis_id", "mt5_signals", ["asset_analysis_id"], unique=False)
    if "ix_mt5_signals_symbol" not in existing_indexes.get("mt5_signals", set()):
        op.create_index("ix_mt5_signals_symbol", "mt5_signals", ["symbol"], unique=False)

    if "orders" not in existing_tables:
        op.create_table(
            "orders",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("client_order_id", sa.String(length=64), nullable=False),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("order_type", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("requested_price", sa.Float(), nullable=False),
            sa.Column("executed_price", sa.Float(), nullable=True),
            sa.Column("slippage_pips", sa.Float(), nullable=False),
            sa.Column("requested_volume", sa.Float(), nullable=False),
            sa.Column("filled_volume", sa.Float(), nullable=False),
            sa.Column("requested_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("executed_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("slippage_pips_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("requested_volume_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("filled_volume_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("status", sa.String(length=30), nullable=False),
            sa.Column("replay_policy", sa.String(length=20), nullable=False),
            sa.Column("intent_committed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("settlement_committed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("mt5_ticket", sa.BigInteger(), nullable=True),
            sa.Column("is_paper", sa.Boolean(), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_orders_analysis_id" not in existing_indexes.get("orders", set()):
        op.create_index("ix_orders_analysis_id", "orders", ["analysis_id"], unique=False)
    if "ix_orders_client_order_id" not in existing_indexes.get("orders", set()):
        op.create_index("ix_orders_client_order_id", "orders", ["client_order_id"], unique=True)
    if "ix_orders_mt5_ticket" not in existing_indexes.get("orders", set()):
        op.create_index("ix_orders_mt5_ticket", "orders", ["mt5_ticket"], unique=False)
    if "ix_orders_status" not in existing_indexes.get("orders", set()):
        op.create_index("ix_orders_status", "orders", ["status"], unique=False)
    if "ix_orders_symbol" not in existing_indexes.get("orders", set()):
        op.create_index("ix_orders_symbol", "orders", ["symbol"], unique=False)
    if "uq_orders_symbol_active" not in existing_indexes.get("orders", set()):
        op.create_index(
            "uq_orders_symbol_active",
            "orders",
            ["symbol"],
            unique=True,
            postgresql_where=sa.text(
                "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', 'partially_filled', 'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED', 'PARTIALLY_FILLED')"
            ),
            sqlite_where=sa.text(
                "status IN ('pending_submit', 'intent_committed', 'submitted', 'accepted', 'partially_filled', 'PENDING_SUBMIT', 'INTENT_COMMITTED', 'SUBMITTED', 'ACCEPTED', 'PARTIALLY_FILLED')"
            ),
        )

    if "paper_trade_records" not in existing_tables:
        op.create_table(
            "paper_trade_records",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("stop_loss", sa.Float(), nullable=False),
            sa.Column("take_profit", sa.Float(), nullable=False),
            sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("exit_price", sa.Float(), nullable=True),
            sa.Column("exit_reason", sa.String(length=100), nullable=True),
            sa.Column("detection_method", sa.String(length=100), nullable=True),
            sa.Column("risk_pct", sa.Float(), nullable=True),
            sa.Column("initial_stop_loss", sa.Float(), nullable=True),
            sa.Column("initial_risk_pct", sa.Float(), nullable=True),
            sa.Column("accounting_status", sa.String(length=30), server_default="ok", nullable=False),
            sa.Column("entry_condition_type", sa.String(length=20), nullable=True),
            sa.Column("stated_entry_price", sa.Float(), nullable=True),
            sa.Column("is_pending_fill", sa.Boolean(), nullable=False),
            sa.Column("pnl_pct", sa.Float(), nullable=True),
            sa.Column("holding_hours", sa.Float(), nullable=True),
            sa.Column("slippage_applied", sa.Float(), nullable=True),
            sa.Column("partially_filled", sa.Boolean(), nullable=False),
            sa.Column("requested_lot", sa.Float(), nullable=True),
            sa.Column("status", sa.String(length=10), nullable=False),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("trailing_override_json", sa.Text(), nullable=True),
            sa.Column("was_debate_modified", sa.Boolean(), nullable=True),
            sa.Column("was_ssvp_suppressed", sa.Boolean(), nullable=True),
            sa.Column("mae_pips", sa.Float(), nullable=True),
            sa.Column("mfe_pips", sa.Float(), nullable=True),
            sa.Column("sl_slippage_pips", sa.Float(), nullable=True),
            sa.Column("entry_session", sa.String(length=30), nullable=True),
            sa.Column("market_regime", sa.String(length=50), nullable=True),
            sa.Column("entry_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("stop_loss_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("take_profit_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("exit_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("risk_pct_num", sa.Numeric(precision=8, scale=4), nullable=True),
            sa.Column("pnl_pct_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("requested_lot_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_paper_trade_status" not in existing_indexes.get("paper_trade_records", set()):
        op.create_index("idx_paper_trade_status", "paper_trade_records", ["status"], unique=False)
    if "idx_paper_trade_symbol" not in existing_indexes.get("paper_trade_records", set()):
        op.create_index("idx_paper_trade_symbol", "paper_trade_records", ["symbol"], unique=False)
    if "ix_paper_trade_records_analysis_id" not in existing_indexes.get("paper_trade_records", set()):
        op.create_index("ix_paper_trade_records_analysis_id", "paper_trade_records", ["analysis_id"], unique=False)

    if "trade_plans" not in existing_tables:
        op.create_table(
            "trade_plans",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("status", sa.String(length=30), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("stop_loss", sa.Float(), nullable=False),
            sa.Column("take_profit", sa.Float(), nullable=True),
            sa.Column("take_profit_1", sa.Float(), nullable=True),
            sa.Column("take_profit_2", sa.Float(), nullable=True),
            sa.Column("total_volume", sa.Float(), nullable=False),
            sa.Column("atr_at_creation", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_trade_plan_symbol_status" not in existing_indexes.get("trade_plans", set()):
        op.create_index("idx_trade_plan_symbol_status", "trade_plans", ["symbol", "status"], unique=False)
    if "ix_trade_plans_analysis_id" not in existing_indexes.get("trade_plans", set()):
        op.create_index("ix_trade_plans_analysis_id", "trade_plans", ["analysis_id"], unique=False)
    if "ix_trade_plans_status" not in existing_indexes.get("trade_plans", set()):
        op.create_index("ix_trade_plans_status", "trade_plans", ["status"], unique=False)
    if "ix_trade_plans_symbol" not in existing_indexes.get("trade_plans", set()):
        op.create_index("ix_trade_plans_symbol", "trade_plans", ["symbol"], unique=False)

    if "trade_triggers" not in existing_tables:
        op.create_table(
            "trade_triggers",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("asset_analysis_id", sa.Integer(), nullable=True),
            sa.Column("trigger_type", sa.String(length=20), nullable=False),
            sa.Column("condition_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=10), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("fired_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["asset_analysis_id"], ["asset_analysis.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_trigger_status" not in existing_indexes.get("trade_triggers", set()):
        op.create_index("idx_trigger_status", "trade_triggers", ["status"], unique=False)
    if "ix_trade_triggers_asset_analysis_id" not in existing_indexes.get("trade_triggers", set()):
        op.create_index("ix_trade_triggers_asset_analysis_id", "trade_triggers", ["asset_analysis_id"], unique=False)

    if "confluence_factor_outcomes" not in existing_tables:
        op.create_table(
            "confluence_factor_outcomes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("paper_trade_id", sa.Integer(), nullable=True),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("factor_name", sa.String(length=50), nullable=False),
            sa.Column("was_present", sa.Boolean(), nullable=False),
            sa.Column("trade_outcome", sa.String(length=20), nullable=True),
            sa.Column("pnl_pct", sa.Float(), nullable=True),
            sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["paper_trade_id"], ["paper_trade_records.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_cfo_factor" not in existing_indexes.get("confluence_factor_outcomes", set()):
        op.create_index("idx_cfo_factor", "confluence_factor_outcomes", ["factor_name"], unique=False)
    if "idx_cfo_outcome" not in existing_indexes.get("confluence_factor_outcomes", set()):
        op.create_index("idx_cfo_outcome", "confluence_factor_outcomes", ["trade_outcome"], unique=False)
    if "idx_cfo_symbol" not in existing_indexes.get("confluence_factor_outcomes", set()):
        op.create_index("idx_cfo_symbol", "confluence_factor_outcomes", ["symbol"], unique=False)
    if "ix_confluence_factor_outcomes_analysis_id" not in existing_indexes.get("confluence_factor_outcomes", set()):
        op.create_index(
            "ix_confluence_factor_outcomes_analysis_id", "confluence_factor_outcomes", ["analysis_id"], unique=False
        )
    if "ix_confluence_factor_outcomes_paper_trade_id" not in existing_indexes.get("confluence_factor_outcomes", set()):
        op.create_index(
            "ix_confluence_factor_outcomes_paper_trade_id",
            "confluence_factor_outcomes",
            ["paper_trade_id"],
            unique=False,
        )

    if "order_events" not in existing_tables:
        op.create_table(
            "order_events",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("order_id", sa.String(length=64), nullable=False),
            sa.Column("from_status", sa.String(length=30), nullable=False),
            sa.Column("to_status", sa.String(length=30), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "ix_order_events_order_id" not in existing_indexes.get("order_events", set()):
        op.create_index("ix_order_events_order_id", "order_events", ["order_id"], unique=False)

    if "positions" not in existing_tables:
        op.create_table(
            "positions",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("order_id", sa.String(length=64), nullable=True),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("mt5_ticket", sa.BigInteger(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("initial_volume", sa.Float(), nullable=True),
            sa.Column("requested_volume", sa.Float(), nullable=True),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("sl", sa.Float(), nullable=True),
            sa.Column("tp", sa.Float(), nullable=True),
            sa.Column("slippage_pips", sa.Float(), nullable=True),
            sa.Column("partially_filled", sa.Boolean(), nullable=False),
            sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("status", sa.String(length=10), nullable=False),
            sa.Column("pnl", sa.Float(), nullable=True),
            sa.Column("is_paper", sa.Boolean(), nullable=False),
            sa.Column("pair_group_id", sa.String(length=50), nullable=True),
            sa.Column("trailing_override_json", sa.Text(), nullable=True),
            sa.Column("mae_pips", sa.Float(), nullable=True),
            sa.Column("mfe_pips", sa.Float(), nullable=True),
            sa.Column("sl_slippage_pips", sa.Float(), nullable=True),
            sa.Column("entry_session", sa.String(length=30), nullable=True),
            sa.Column("market_regime", sa.String(length=50), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.Column("volume_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("initial_volume_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.Column("entry_price_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("sl_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("tp_num", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("pnl_num", sa.Numeric(precision=18, scale=4), nullable=True),
            sa.Column("slippage_pips_num", sa.Numeric(precision=12, scale=4), nullable=True),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("mt5_ticket"),
        )
    if "idx_position_status" not in existing_indexes.get("positions", set()):
        op.create_index("idx_position_status", "positions", ["status"], unique=False)
    if "ix_positions_analysis_id" not in existing_indexes.get("positions", set()):
        op.create_index("ix_positions_analysis_id", "positions", ["analysis_id"], unique=False)
    if "ix_positions_order_id" not in existing_indexes.get("positions", set()):
        op.create_index("ix_positions_order_id", "positions", ["order_id"], unique=False)
    if "ix_positions_pair_group_id" not in existing_indexes.get("positions", set()):
        op.create_index("ix_positions_pair_group_id", "positions", ["pair_group_id"], unique=False)
    if "ix_positions_symbol" not in existing_indexes.get("positions", set()):
        op.create_index("ix_positions_symbol", "positions", ["symbol"], unique=False)
    if "uq_position_analysis_open" not in existing_indexes.get("positions", set()):
        op.create_index(
            "uq_position_analysis_open",
            "positions",
            ["analysis_id", "mt5_ticket"],
            unique=True,
            postgresql_where=sa.text("status = 'open' AND analysis_id IS NOT NULL"),
            sqlite_where=sa.text("status = 'open' AND analysis_id IS NOT NULL"),
        )
    if "uq_position_symbol_open" not in existing_indexes.get("positions", set()):
        op.create_index(
            "uq_position_symbol_open",
            "positions",
            ["symbol", "is_paper"],
            unique=True,
            postgresql_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
            sqlite_where=sa.text("status = 'open' AND pair_group_id IS NULL"),
        )

    if "decision_reflections" not in existing_tables:
        op.create_table(
            "decision_reflections",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("position_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("decision", sa.String(length=10), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False),
            sa.Column("confluence_score", sa.Integer(), nullable=True),
            sa.Column("rationale_summary", sa.Text(), nullable=True),
            sa.Column("outcome_pnl_usd", sa.Float(), nullable=True),
            sa.Column("holding_hours", sa.Float(), nullable=True),
            sa.Column("exit_reason", sa.String(length=50), nullable=True),
            sa.Column("was_profitable", sa.Boolean(), nullable=True),
            sa.Column("reflection_text", sa.Text(), nullable=True),
            sa.Column("next_trade_adjustment", sa.Text(), nullable=True),
            sa.Column("specific_lesson", sa.Text(), nullable=True),
            sa.Column("lesson_tags", sa.String(length=500), nullable=True),
            sa.Column("embedding", sa.JSON(), nullable=True),
            sa.Column("alpha_return", sa.Float(), nullable=True),
            sa.Column("benchmark_name", sa.String(length=50), nullable=True),
            sa.Column("benchmark_return", sa.Float(), nullable=True),
            sa.Column("alpha_lesson", sa.Text(), nullable=True),
            sa.Column("process_was_sound", sa.Boolean(), nullable=True),
            sa.Column("outcome_process_classification", sa.String(length=50), nullable=True),
            sa.Column("macro_thesis_correct", sa.Boolean(), nullable=True),
            sa.Column("debate_summary", sa.Text(), nullable=True),
            sa.Column("debate_verdict", sa.String(length=20), nullable=True),
            sa.Column("pre_debate_confidence", sa.Float(), nullable=True),
            sa.Column("is_paper_whatif", sa.Boolean(), nullable=False),
            sa.Column("whatif_reason", sa.String(length=50), nullable=True),
            sa.Column("whatif_entry_price", sa.Float(), nullable=True),
            sa.Column("whatif_price_24h", sa.Float(), nullable=True),
            sa.Column("whatif_hypothetical_pnl_pips", sa.Float(), nullable=True),
            sa.Column("whatif_sl_would_hit", sa.Boolean(), nullable=True),
            sa.Column("whatif_tp_would_hit", sa.Boolean(), nullable=True),
            sa.Column("whatif_direction_correct", sa.Boolean(), nullable=True),
            sa.Column("context_cds_score", sa.Float(), nullable=True),
            sa.Column("context_snapshot_id", sa.String(length=64), nullable=True),
            sa.Column("is_context_contaminated", sa.Boolean(), nullable=False),
            sa.Column("contamination_reason", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("search_vector", postgresql.TSVECTOR().with_variant(sa.Text(), "sqlite"), nullable=True),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["position_id"], ["positions.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_drefl_created" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("idx_drefl_created", "decision_reflections", ["created_at"], unique=False)
    if "idx_drefl_fts" not in existing_indexes.get("decision_reflections", set()):
        op.create_index(
            "idx_drefl_fts", "decision_reflections", ["search_vector"], unique=False, postgresql_using="gin"
        )
    if "idx_drefl_paper" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("idx_drefl_paper", "decision_reflections", ["is_paper_whatif", "status"], unique=False)
    if "idx_drefl_symbol_status" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("idx_drefl_symbol_status", "decision_reflections", ["symbol", "status"], unique=False)
    if "ix_decision_reflections_analysis_id" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("ix_decision_reflections_analysis_id", "decision_reflections", ["analysis_id"], unique=False)
    if "ix_decision_reflections_position_id" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("ix_decision_reflections_position_id", "decision_reflections", ["position_id"], unique=False)
    if "ix_decision_reflections_symbol" not in existing_indexes.get("decision_reflections", set()):
        op.create_index("ix_decision_reflections_symbol", "decision_reflections", ["symbol"], unique=False)

    if "trade_outcomes" not in existing_tables:
        op.create_table(
            "trade_outcomes",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("analysis_id", sa.Integer(), nullable=True),
            sa.Column("position_id", sa.Integer(), nullable=True),
            sa.Column("symbol", sa.String(length=20), nullable=False),
            sa.Column("direction", sa.String(length=10), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=True),
            sa.Column("exit_price", sa.Float(), nullable=True),
            sa.Column("stop_loss", sa.Float(), nullable=True),
            sa.Column("take_profit", sa.Float(), nullable=True),
            sa.Column("pnl_usd", sa.Float(), nullable=True),
            sa.Column("exit_reason", sa.String(length=30), nullable=True),
            sa.Column("confluence_score", sa.Integer(), nullable=True),
            sa.Column("priced_in_score", sa.Integer(), nullable=True),
            sa.Column("analysis_confidence", sa.Float(), nullable=True),
            sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("holding_hours", sa.Float(), nullable=True),
            sa.Column("was_profitable", sa.Boolean(), nullable=True),
            sa.Column("was_debate_modified", sa.Boolean(), nullable=True),
            sa.Column("decision_source", sa.String(length=50), nullable=True),
            sa.Column("source_strategy_id", sa.String(length=100), nullable=True),
            sa.Column("mae_pips", sa.Float(), nullable=True),
            sa.Column("mfe_pips", sa.Float(), nullable=True),
            sa.Column("sl_slippage_pips", sa.Float(), nullable=True),
            sa.Column("entry_session", sa.String(length=30), nullable=True),
            sa.Column("market_regime", sa.String(length=50), nullable=True),
            sa.ForeignKeyConstraint(["analysis_id"], ["asset_analysis.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["position_id"], ["positions.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_trade_outcome_closed" not in existing_indexes.get("trade_outcomes", set()):
        op.create_index("idx_trade_outcome_closed", "trade_outcomes", ["closed_at"], unique=False)
    if "idx_trade_outcome_profitable" not in existing_indexes.get("trade_outcomes", set()):
        op.create_index("idx_trade_outcome_profitable", "trade_outcomes", ["was_profitable"], unique=False)
    if "idx_trade_outcome_symbol" not in existing_indexes.get("trade_outcomes", set()):
        op.create_index("idx_trade_outcome_symbol", "trade_outcomes", ["symbol"], unique=False)
    if "ix_trade_outcomes_analysis_id" not in existing_indexes.get("trade_outcomes", set()):
        op.create_index("ix_trade_outcomes_analysis_id", "trade_outcomes", ["analysis_id"], unique=False)
    if "ix_trade_outcomes_position_id" not in existing_indexes.get("trade_outcomes", set()):
        op.create_index("ix_trade_outcomes_position_id", "trade_outcomes", ["position_id"], unique=False)

    if "trade_plan_legs" not in existing_tables:
        op.create_table(
            "trade_plan_legs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("plan_id", sa.Integer(), nullable=False),
            sa.Column("leg_type", sa.String(length=20), nullable=False),
            sa.Column("volume", sa.Float(), nullable=False),
            sa.Column("target_entry", sa.Float(), nullable=False),
            sa.Column("actual_entry", sa.Float(), nullable=True),
            sa.Column("stop_loss", sa.Float(), nullable=False),
            sa.Column("take_profit", sa.Float(), nullable=True),
            sa.Column("ticket_id", sa.BigInteger(), nullable=True),
            sa.Column("position_id", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("filled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("exit_price", sa.Float(), nullable=True),
            sa.Column("pnl_usd", sa.Float(), nullable=True),
            sa.ForeignKeyConstraint(["plan_id"], ["trade_plans.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["position_id"], ["positions.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    if "idx_trade_plan_leg_plan_status" not in existing_indexes.get("trade_plan_legs", set()):
        op.create_index("idx_trade_plan_leg_plan_status", "trade_plan_legs", ["plan_id", "status"], unique=False)
    if "ix_trade_plan_legs_plan_id" not in existing_indexes.get("trade_plan_legs", set()):
        op.create_index("ix_trade_plan_legs_plan_id", "trade_plan_legs", ["plan_id"], unique=False)
    if "ix_trade_plan_legs_position_id" not in existing_indexes.get("trade_plan_legs", set()):
        op.create_index("ix_trade_plan_legs_position_id", "trade_plan_legs", ["position_id"], unique=False)


def downgrade() -> None:
    existing_tables, existing_indexes, _, offline = _get_existing_tables_and_indexes()

    if offline or "trade_plan_legs" in existing_tables:
        if offline or "ix_trade_plan_legs_position_id" in existing_indexes.get("trade_plan_legs", set()):
            op.drop_index("ix_trade_plan_legs_position_id", table_name="trade_plan_legs")
        if offline or "ix_trade_plan_legs_plan_id" in existing_indexes.get("trade_plan_legs", set()):
            op.drop_index("ix_trade_plan_legs_plan_id", table_name="trade_plan_legs")
        if offline or "idx_trade_plan_leg_plan_status" in existing_indexes.get("trade_plan_legs", set()):
            op.drop_index("idx_trade_plan_leg_plan_status", table_name="trade_plan_legs")
        op.drop_table("trade_plan_legs")
    if offline or "trade_outcomes" in existing_tables:
        if offline or "ix_trade_outcomes_position_id" in existing_indexes.get("trade_outcomes", set()):
            op.drop_index("ix_trade_outcomes_position_id", table_name="trade_outcomes")
        if offline or "ix_trade_outcomes_analysis_id" in existing_indexes.get("trade_outcomes", set()):
            op.drop_index("ix_trade_outcomes_analysis_id", table_name="trade_outcomes")
        if offline or "idx_trade_outcome_symbol" in existing_indexes.get("trade_outcomes", set()):
            op.drop_index("idx_trade_outcome_symbol", table_name="trade_outcomes")
        if offline or "idx_trade_outcome_profitable" in existing_indexes.get("trade_outcomes", set()):
            op.drop_index("idx_trade_outcome_profitable", table_name="trade_outcomes")
        if offline or "idx_trade_outcome_closed" in existing_indexes.get("trade_outcomes", set()):
            op.drop_index("idx_trade_outcome_closed", table_name="trade_outcomes")
        op.drop_table("trade_outcomes")
    if offline or "decision_reflections" in existing_tables:
        if offline or "ix_decision_reflections_symbol" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("ix_decision_reflections_symbol", table_name="decision_reflections")
        if offline or "ix_decision_reflections_position_id" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("ix_decision_reflections_position_id", table_name="decision_reflections")
        if offline or "ix_decision_reflections_analysis_id" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("ix_decision_reflections_analysis_id", table_name="decision_reflections")
        if offline or "idx_drefl_symbol_status" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("idx_drefl_symbol_status", table_name="decision_reflections")
        if offline or "idx_drefl_paper" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("idx_drefl_paper", table_name="decision_reflections")
        if offline or "idx_drefl_fts" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("idx_drefl_fts", table_name="decision_reflections", postgresql_using="gin")
        if offline or "idx_drefl_created" in existing_indexes.get("decision_reflections", set()):
            op.drop_index("idx_drefl_created", table_name="decision_reflections")
        op.drop_table("decision_reflections")
    if offline or "positions" in existing_tables:
        if offline or "uq_position_symbol_open" in existing_indexes.get("positions", set()):
            op.drop_index("uq_position_symbol_open", table_name="positions")
        if offline or "uq_position_analysis_open" in existing_indexes.get("positions", set()):
            op.drop_index("uq_position_analysis_open", table_name="positions")
        if offline or "ix_positions_symbol" in existing_indexes.get("positions", set()):
            op.drop_index("ix_positions_symbol", table_name="positions")
        if offline or "ix_positions_pair_group_id" in existing_indexes.get("positions", set()):
            op.drop_index("ix_positions_pair_group_id", table_name="positions")
        if offline or "ix_positions_order_id" in existing_indexes.get("positions", set()):
            op.drop_index("ix_positions_order_id", table_name="positions")
        if offline or "ix_positions_analysis_id" in existing_indexes.get("positions", set()):
            op.drop_index("ix_positions_analysis_id", table_name="positions")
        if offline or "idx_position_status" in existing_indexes.get("positions", set()):
            op.drop_index("idx_position_status", table_name="positions")
        op.drop_table("positions")
    if offline or "order_events" in existing_tables:
        if offline or "ix_order_events_order_id" in existing_indexes.get("order_events", set()):
            op.drop_index("ix_order_events_order_id", table_name="order_events")
        op.drop_table("order_events")
    if offline or "confluence_factor_outcomes" in existing_tables:
        if offline or "ix_confluence_factor_outcomes_paper_trade_id" in existing_indexes.get(
            "confluence_factor_outcomes", set()
        ):
            op.drop_index("ix_confluence_factor_outcomes_paper_trade_id", table_name="confluence_factor_outcomes")
        if offline or "ix_confluence_factor_outcomes_analysis_id" in existing_indexes.get(
            "confluence_factor_outcomes", set()
        ):
            op.drop_index("ix_confluence_factor_outcomes_analysis_id", table_name="confluence_factor_outcomes")
        if offline or "idx_cfo_symbol" in existing_indexes.get("confluence_factor_outcomes", set()):
            op.drop_index("idx_cfo_symbol", table_name="confluence_factor_outcomes")
        if offline or "idx_cfo_outcome" in existing_indexes.get("confluence_factor_outcomes", set()):
            op.drop_index("idx_cfo_outcome", table_name="confluence_factor_outcomes")
        if offline or "idx_cfo_factor" in existing_indexes.get("confluence_factor_outcomes", set()):
            op.drop_index("idx_cfo_factor", table_name="confluence_factor_outcomes")
        op.drop_table("confluence_factor_outcomes")
    if offline or "trade_triggers" in existing_tables:
        if offline or "ix_trade_triggers_asset_analysis_id" in existing_indexes.get("trade_triggers", set()):
            op.drop_index("ix_trade_triggers_asset_analysis_id", table_name="trade_triggers")
        if offline or "idx_trigger_status" in existing_indexes.get("trade_triggers", set()):
            op.drop_index("idx_trigger_status", table_name="trade_triggers")
        op.drop_table("trade_triggers")
    if offline or "trade_plans" in existing_tables:
        if offline or "ix_trade_plans_symbol" in existing_indexes.get("trade_plans", set()):
            op.drop_index("ix_trade_plans_symbol", table_name="trade_plans")
        if offline or "ix_trade_plans_status" in existing_indexes.get("trade_plans", set()):
            op.drop_index("ix_trade_plans_status", table_name="trade_plans")
        if offline or "ix_trade_plans_analysis_id" in existing_indexes.get("trade_plans", set()):
            op.drop_index("ix_trade_plans_analysis_id", table_name="trade_plans")
        if offline or "idx_trade_plan_symbol_status" in existing_indexes.get("trade_plans", set()):
            op.drop_index("idx_trade_plan_symbol_status", table_name="trade_plans")
        op.drop_table("trade_plans")
    if offline or "paper_trade_records" in existing_tables:
        if offline or "ix_paper_trade_records_analysis_id" in existing_indexes.get("paper_trade_records", set()):
            op.drop_index("ix_paper_trade_records_analysis_id", table_name="paper_trade_records")
        if offline or "idx_paper_trade_symbol" in existing_indexes.get("paper_trade_records", set()):
            op.drop_index("idx_paper_trade_symbol", table_name="paper_trade_records")
        if offline or "idx_paper_trade_status" in existing_indexes.get("paper_trade_records", set()):
            op.drop_index("idx_paper_trade_status", table_name="paper_trade_records")
        op.drop_table("paper_trade_records")
    if offline or "orders" in existing_tables:
        if offline or "uq_orders_symbol_active" in existing_indexes.get("orders", set()):
            op.drop_index("uq_orders_symbol_active", table_name="orders")
        if offline or "ix_orders_symbol" in existing_indexes.get("orders", set()):
            op.drop_index("ix_orders_symbol", table_name="orders")
        if offline or "ix_orders_status" in existing_indexes.get("orders", set()):
            op.drop_index("ix_orders_status", table_name="orders")
        if offline or "ix_orders_mt5_ticket" in existing_indexes.get("orders", set()):
            op.drop_index("ix_orders_mt5_ticket", table_name="orders")
        if offline or "ix_orders_client_order_id" in existing_indexes.get("orders", set()):
            op.drop_index("ix_orders_client_order_id", table_name="orders")
        if offline or "ix_orders_analysis_id" in existing_indexes.get("orders", set()):
            op.drop_index("ix_orders_analysis_id", table_name="orders")
        op.drop_table("orders")
    if offline or "mt5_signals" in existing_tables:
        if offline or "ix_mt5_signals_symbol" in existing_indexes.get("mt5_signals", set()):
            op.drop_index("ix_mt5_signals_symbol", table_name="mt5_signals")
        if offline or "ix_mt5_signals_asset_analysis_id" in existing_indexes.get("mt5_signals", set()):
            op.drop_index("ix_mt5_signals_asset_analysis_id", table_name="mt5_signals")
        op.drop_table("mt5_signals")
    if offline or "news_classification_outcomes" in existing_tables:
        if offline or "idx_ncls_outcome_pending" in existing_indexes.get("news_classification_outcomes", set()):
            op.drop_index("idx_ncls_outcome_pending", table_name="news_classification_outcomes")
        op.drop_table("news_classification_outcomes")
    if offline or "llm_benchmark_result" in existing_tables:
        if offline or "ix_llm_benchmark_result_task_id" in existing_indexes.get("llm_benchmark_result", set()):
            op.drop_index("ix_llm_benchmark_result_task_id", table_name="llm_benchmark_result")
        if offline or "ix_llm_benchmark_result_run_id" in existing_indexes.get("llm_benchmark_result", set()):
            op.drop_index("ix_llm_benchmark_result_run_id", table_name="llm_benchmark_result")
        if offline or "ix_llm_benchmark_result_model_name" in existing_indexes.get("llm_benchmark_result", set()):
            op.drop_index("ix_llm_benchmark_result_model_name", table_name="llm_benchmark_result")
        op.drop_table("llm_benchmark_result")
    if offline or "job_deliveries" in existing_tables:
        if offline or "ix_job_deliveries_job_id" in existing_indexes.get("job_deliveries", set()):
            op.drop_index("ix_job_deliveries_job_id", table_name="job_deliveries")
        op.drop_table("job_deliveries")
    if offline or "backtest_trade" in existing_tables:
        if offline or "ix_backtest_trade_run_id" in existing_indexes.get("backtest_trade", set()):
            op.drop_index("ix_backtest_trade_run_id", table_name="backtest_trade")
        op.drop_table("backtest_trade")
    if offline or "asset_analysis" in existing_tables:
        if offline or "ix_asset_analysis_symbol" in existing_indexes.get("asset_analysis", set()):
            op.drop_index("ix_asset_analysis_symbol", table_name="asset_analysis")
        if offline or "ix_asset_analysis_source_strategy_id" in existing_indexes.get("asset_analysis", set()):
            op.drop_index("ix_asset_analysis_source_strategy_id", table_name="asset_analysis")
        if offline or "ix_asset_analysis_pair_group_id" in existing_indexes.get("asset_analysis", set()):
            op.drop_index("ix_asset_analysis_pair_group_id", table_name="asset_analysis")
        if offline or "ix_asset_analysis_brief_id" in existing_indexes.get("asset_analysis", set()):
            op.drop_index("ix_asset_analysis_brief_id", table_name="asset_analysis")
        if offline or "idx_analysis_sym_date" in existing_indexes.get("asset_analysis", set()):
            op.drop_index("idx_analysis_sym_date", table_name="asset_analysis")
        op.drop_table("asset_analysis")
    if offline or "agent_session_messages" in existing_tables:
        if offline or "ix_agent_session_messages_session_id" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("ix_agent_session_messages_session_id", table_name="agent_session_messages")
        if offline or "ix_agent_session_messages_created_at" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("ix_agent_session_messages_created_at", table_name="agent_session_messages")
        if offline or "ix_agent_session_messages_compacted" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("ix_agent_session_messages_compacted", table_name="agent_session_messages")
        if offline or "ix_agent_session_messages_active" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("ix_agent_session_messages_active", table_name="agent_session_messages")
        if offline or "idx_asm_sess_created" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("idx_asm_sess_created", table_name="agent_session_messages")
        if offline or "idx_asm_sess_active" in existing_indexes.get("agent_session_messages", set()):
            op.drop_index("idx_asm_sess_active", table_name="agent_session_messages")
        op.drop_table("agent_session_messages")
    if offline or "vix_data" in existing_tables:
        op.drop_table("vix_data")
    if offline or "user_preferences" in existing_tables:
        if offline or "ix_user_preferences_user_id" in existing_indexes.get("user_preferences", set()):
            op.drop_index("ix_user_preferences_user_id", table_name="user_preferences")
        if offline or "ix_user_preferences_category" in existing_indexes.get("user_preferences", set()):
            op.drop_index("ix_user_preferences_category", table_name="user_preferences")
        if offline or "idx_user_pref_lookup" in existing_indexes.get("user_preferences", set()):
            op.drop_index("idx_user_pref_lookup", table_name="user_preferences")
        op.drop_table("user_preferences")
    if offline or "user_market_intel" in existing_tables:
        if offline or "ix_user_market_intel_telegram_user_id" in existing_indexes.get("user_market_intel", set()):
            op.drop_index("ix_user_market_intel_telegram_user_id", table_name="user_market_intel")
        if offline or "ix_user_market_intel_is_active" in existing_indexes.get("user_market_intel", set()):
            op.drop_index("ix_user_market_intel_is_active", table_name="user_market_intel")
        if offline or "ix_user_market_intel_expires_at" in existing_indexes.get("user_market_intel", set()):
            op.drop_index("ix_user_market_intel_expires_at", table_name="user_market_intel")
        if offline or "ix_user_market_intel_active_exp" in existing_indexes.get("user_market_intel", set()):
            op.drop_index("ix_user_market_intel_active_exp", table_name="user_market_intel")
        op.drop_table("user_market_intel")
    if offline or "user_journal_entries" in existing_tables:
        if offline or "ix_user_journal_entries_user_id" in existing_indexes.get("user_journal_entries", set()):
            op.drop_index("ix_user_journal_entries_user_id", table_name="user_journal_entries")
        if offline or "ix_user_journal_entries_timestamp" in existing_indexes.get("user_journal_entries", set()):
            op.drop_index("ix_user_journal_entries_timestamp", table_name="user_journal_entries")
        if offline or "ix_user_journal_entries_sentiment_tag" in existing_indexes.get("user_journal_entries", set()):
            op.drop_index("ix_user_journal_entries_sentiment_tag", table_name="user_journal_entries")
        op.drop_table("user_journal_entries")
    if offline or "treasury_yields" in existing_tables:
        if offline or "idx_treasury_tenor_date" in existing_indexes.get("treasury_yields", set()):
            op.drop_index("idx_treasury_tenor_date", table_name="treasury_yields")
        op.drop_table("treasury_yields")
    if offline or "trading_state_logs" in existing_tables:
        if offline or "ix_trading_state_logs_recorded_at" in existing_indexes.get("trading_state_logs", set()):
            op.drop_index("ix_trading_state_logs_recorded_at", table_name="trading_state_logs")
        if offline or "ix_trading_state_logs_cycle_id" in existing_indexes.get("trading_state_logs", set()):
            op.drop_index("ix_trading_state_logs_cycle_id", table_name="trading_state_logs")
        if offline or "idx_tslog_fts" in existing_indexes.get("trading_state_logs", set()):
            op.drop_index("idx_tslog_fts", table_name="trading_state_logs", postgresql_using="gin")
        if offline or "idx_tslog_cycle" in existing_indexes.get("trading_state_logs", set()):
            op.drop_index("idx_tslog_cycle", table_name="trading_state_logs")
        op.drop_table("trading_state_logs")
    if offline or "trading_events" in existing_tables:
        if offline or "ix_trading_events_ts_created" in existing_indexes.get("trading_events", set()):
            op.drop_index("ix_trading_events_ts_created", table_name="trading_events")
        if offline or "ix_trading_events_seq" in existing_indexes.get("trading_events", set()):
            op.drop_index("ix_trading_events_seq", table_name="trading_events")
        if offline or "ix_trading_events_event_type" in existing_indexes.get("trading_events", set()):
            op.drop_index("ix_trading_events_event_type", table_name="trading_events")
        if offline or "ix_trading_events_correlation_id" in existing_indexes.get("trading_events", set()):
            op.drop_index("ix_trading_events_correlation_id", table_name="trading_events")
        if offline or "ix_trading_events_causation_id" in existing_indexes.get("trading_events", set()):
            op.drop_index("ix_trading_events_causation_id", table_name="trading_events")
        op.drop_table("trading_events")
    if offline or "trades" in existing_tables:
        if offline or "ix_trades_symbol" in existing_indexes.get("trades", set()):
            op.drop_index("ix_trades_symbol", table_name="trades")
        if offline or "ix_trades_id" in existing_indexes.get("trades", set()):
            op.drop_index("ix_trades_id", table_name="trades")
        op.drop_table("trades")
    if offline or "token_usage_log" in existing_tables:
        if offline or "ix_token_usage_log_timestamp" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_timestamp", table_name="token_usage_log")
        if offline or "ix_token_usage_log_thinking_tokens" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_thinking_tokens", table_name="token_usage_log")
        if offline or "ix_token_usage_log_task_role" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_task_role", table_name="token_usage_log")
        if offline or "ix_token_usage_log_symbol" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_symbol", table_name="token_usage_log")
        if offline or "ix_token_usage_log_subsystem" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_subsystem", table_name="token_usage_log")
        if offline or "ix_token_usage_log_status" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_status", table_name="token_usage_log")
        if offline or "ix_token_usage_log_is_paid" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_is_paid", table_name="token_usage_log")
        if offline or "ix_token_usage_log_cycle_id" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_cycle_id", table_name="token_usage_log")
        if offline or "ix_token_usage_log_cost_source" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("ix_token_usage_log_cost_source", table_name="token_usage_log")
        if offline or "idx_token_usage_ts_subsys" in existing_indexes.get("token_usage_log", set()):
            op.drop_index("idx_token_usage_ts_subsys", table_name="token_usage_log")
        op.drop_table("token_usage_log")
    if offline or "timesfm_forecasts" in existing_tables:
        if offline or "ix_timesfm_forecasts_symbol" in existing_indexes.get("timesfm_forecasts", set()):
            op.drop_index("ix_timesfm_forecasts_symbol", table_name="timesfm_forecasts")
        if offline or "ix_timesfm_forecasts_generated_at" in existing_indexes.get("timesfm_forecasts", set()):
            op.drop_index("ix_timesfm_forecasts_generated_at", table_name="timesfm_forecasts")
        if offline or "idx_timesfm_sym_time" in existing_indexes.get("timesfm_forecasts", set()):
            op.drop_index("idx_timesfm_sym_time", table_name="timesfm_forecasts")
        op.drop_table("timesfm_forecasts")
    if offline or "telegram_topic_bindings" in existing_tables:
        if offline or "ix_telegram_topic_bindings_topic_id" in existing_indexes.get("telegram_topic_bindings", set()):
            op.drop_index("ix_telegram_topic_bindings_topic_id", table_name="telegram_topic_bindings")
        if offline or "ix_telegram_topic_bindings_session_id" in existing_indexes.get("telegram_topic_bindings", set()):
            op.drop_index("ix_telegram_topic_bindings_session_id", table_name="telegram_topic_bindings")
        if offline or "ix_telegram_topic_bindings_chat_id" in existing_indexes.get("telegram_topic_bindings", set()):
            op.drop_index("ix_telegram_topic_bindings_chat_id", table_name="telegram_topic_bindings")
        if offline or "idx_tg_topic_chat_topic" in existing_indexes.get("telegram_topic_bindings", set()):
            op.drop_index("idx_tg_topic_chat_topic", table_name="telegram_topic_bindings")
        op.drop_table("telegram_topic_bindings")
    if offline or "telegram_conversations" in existing_tables:
        if offline or "ix_telegram_conversations_telegram_user_id" in existing_indexes.get(
            "telegram_conversations", set()
        ):
            op.drop_index("ix_telegram_conversations_telegram_user_id", table_name="telegram_conversations")
        if offline or "idx_tg_user_timestamp" in existing_indexes.get("telegram_conversations", set()):
            op.drop_index("idx_tg_user_timestamp", table_name="telegram_conversations")
        op.drop_table("telegram_conversations")
    if offline or "technical_indicators" in existing_tables:
        if offline or "idx_indicator_sym_tf_ts" in existing_indexes.get("technical_indicators", set()):
            op.drop_index("idx_indicator_sym_tf_ts", table_name="technical_indicators")
        op.drop_table("technical_indicators")
    if offline or "system_prompts" in existing_tables:
        op.drop_table("system_prompts")
    if offline or "system_config" in existing_tables:
        op.drop_table("system_config")
    if offline or "swing_points" in existing_tables:
        if offline or "idx_swing_sym_tf" in existing_indexes.get("swing_points", set()):
            op.drop_index("idx_swing_sym_tf", table_name="swing_points")
        op.drop_table("swing_points")
    if offline or "structure_breaks" in existing_tables:
        if offline or "idx_sb_sym_tf" in existing_indexes.get("structure_breaks", set()):
            op.drop_index("idx_sb_sym_tf", table_name="structure_breaks")
        op.drop_table("structure_breaks")
    if offline or "sr_zones" in existing_tables:
        if offline or "idx_sr_sym_tf" in existing_indexes.get("sr_zones", set()):
            op.drop_index("idx_sr_sym_tf", table_name="sr_zones")
        op.drop_table("sr_zones")
    if offline or "session_tool_records" in existing_tables:
        if offline or "ix_session_tool_records_session_id" in existing_indexes.get("session_tool_records", set()):
            op.drop_index("ix_session_tool_records_session_id", table_name="session_tool_records")
        if offline or "idx_str_lookup" in existing_indexes.get("session_tool_records", set()):
            op.drop_index("idx_str_lookup", table_name="session_tool_records")
        op.drop_table("session_tool_records")
    if offline or "session_stream_index" in existing_tables:
        if offline or "ix_session_stream_index_session_id" in existing_indexes.get("session_stream_index", set()):
            op.drop_index("ix_session_stream_index_session_id", table_name="session_stream_index")
        if offline or "idx_session_stream_idx_sess_seq" in existing_indexes.get("session_stream_index", set()):
            op.drop_index("idx_session_stream_idx_sess_seq", table_name="session_stream_index")
        op.drop_table("session_stream_index")
    if offline or "scheduled_jobs" in existing_tables:
        op.drop_table("scheduled_jobs")
    if offline or "risk_state" in existing_tables:
        if offline or "ix_risk_state_date" in existing_indexes.get("risk_state", set()):
            op.drop_index("ix_risk_state_date", table_name="risk_state")
        op.drop_table("risk_state")
    if offline or "repair_ledger" in existing_tables:
        if offline or "ix_repair_ledger_session_id" in existing_indexes.get("repair_ledger", set()):
            op.drop_index("ix_repair_ledger_session_id", table_name="repair_ledger")
        if offline or "idx_repair_session" in existing_indexes.get("repair_ledger", set()):
            op.drop_index("idx_repair_session", table_name="repair_ledger")
        op.drop_table("repair_ledger")
    if offline or "price_ohlcv_rejected" in existing_tables:
        op.drop_table("price_ohlcv_rejected")
    if offline or "price_ohlcv" in existing_tables:
        if offline or "idx_price_sym_tf_canonical_ts" in existing_indexes.get("price_ohlcv", set()):
            op.drop_index("idx_price_sym_tf_canonical_ts", table_name="price_ohlcv")
        op.drop_table("price_ohlcv")
    if offline or "prescreen_log" in existing_tables:
        if offline or "ix_prescreen_log_symbol" in existing_indexes.get("prescreen_log", set()):
            op.drop_index("ix_prescreen_log_symbol", table_name="prescreen_log")
        if offline or "idx_prescreen_symbol_time" in existing_indexes.get("prescreen_log", set()):
            op.drop_index("idx_prescreen_symbol_time", table_name="prescreen_log")
        op.drop_table("prescreen_log")
    if offline or "playbook_rule_attributions" in existing_tables:
        if offline or "ix_playbook_rule_attributions_symbol" in existing_indexes.get(
            "playbook_rule_attributions", set()
        ):
            op.drop_index("ix_playbook_rule_attributions_symbol", table_name="playbook_rule_attributions")
        if offline or "ix_playbook_rule_attributions_status" in existing_indexes.get(
            "playbook_rule_attributions", set()
        ):
            op.drop_index("ix_playbook_rule_attributions_status", table_name="playbook_rule_attributions")
        if offline or "ix_playbook_rule_attributions_rule_hash" in existing_indexes.get(
            "playbook_rule_attributions", set()
        ):
            op.drop_index("ix_playbook_rule_attributions_rule_hash", table_name="playbook_rule_attributions")
        if offline or "idx_playbook_rule_sym_stat" in existing_indexes.get("playbook_rule_attributions", set()):
            op.drop_index("idx_playbook_rule_sym_stat", table_name="playbook_rule_attributions")
        op.drop_table("playbook_rule_attributions")
    if offline or "pattern_screening_cache" in existing_tables:
        if offline or "ix_pattern_screening_cache_symbol" in existing_indexes.get("pattern_screening_cache", set()):
            op.drop_index("ix_pattern_screening_cache_symbol", table_name="pattern_screening_cache")
        if offline or "ix_pattern_screening_cache_screened_at" in existing_indexes.get(
            "pattern_screening_cache", set()
        ):
            op.drop_index("ix_pattern_screening_cache_screened_at", table_name="pattern_screening_cache")
        if offline or "idx_pattern_cache_sym_at" in existing_indexes.get("pattern_screening_cache", set()):
            op.drop_index("idx_pattern_cache_sym_at", table_name="pattern_screening_cache")
        op.drop_table("pattern_screening_cache")
    if offline or "outbox_deliveries" in existing_tables:
        if offline or "ix_outbox_deliveries_status" in existing_indexes.get("outbox_deliveries", set()):
            op.drop_index("ix_outbox_deliveries_status", table_name="outbox_deliveries")
        if offline or "ix_outbox_deliveries_lease_expires_at" in existing_indexes.get("outbox_deliveries", set()):
            op.drop_index("ix_outbox_deliveries_lease_expires_at", table_name="outbox_deliveries")
        if offline or "ix_outbox_deliveries_job_id" in existing_indexes.get("outbox_deliveries", set()):
            op.drop_index("ix_outbox_deliveries_job_id", table_name="outbox_deliveries")
        if offline or "idx_outbox_status_lease" in existing_indexes.get("outbox_deliveries", set()):
            op.drop_index("idx_outbox_status_lease", table_name="outbox_deliveries")
        op.drop_table("outbox_deliveries")
    if offline or "orders_log" in existing_tables:
        if offline or "ix_orders_log_timestamp" in existing_indexes.get("orders_log", set()):
            op.drop_index("ix_orders_log_timestamp", table_name="orders_log")
        op.drop_table("orders_log")
    if offline or "order_blocks" in existing_tables:
        if offline or "idx_ob_sym_tf" in existing_indexes.get("order_blocks", set()):
            op.drop_index("idx_ob_sym_tf", table_name="order_blocks")
        op.drop_table("order_blocks")
    if offline or "news_items" in existing_tables:
        if offline or "ix_news_items_source" in existing_indexes.get("news_items", set()):
            op.drop_index("ix_news_items_source", table_name="news_items")
        if offline or "idx_news_url" in existing_indexes.get("news_items", set()):
            op.drop_index("idx_news_url", table_name="news_items")
        if offline or "idx_news_source_fetched" in existing_indexes.get("news_items", set()):
            op.drop_index("idx_news_source_fetched", table_name="news_items")
        op.drop_table("news_items")
    if offline or "news_digest_slices" in existing_tables:
        if offline or "ix_news_digest_slices_period_start" in existing_indexes.get("news_digest_slices", set()):
            op.drop_index("ix_news_digest_slices_period_start", table_name="news_digest_slices")
        if offline or "ix_news_digest_slices_period" in existing_indexes.get("news_digest_slices", set()):
            op.drop_index("ix_news_digest_slices_period", table_name="news_digest_slices")
        op.drop_table("news_digest_slices")
    if offline or "news_digest" in existing_tables:
        op.drop_table("news_digest")
    if offline or "market_chronicle" in existing_tables:
        if offline or "ix_market_chronicle_event_date" in existing_indexes.get("market_chronicle", set()):
            op.drop_index("ix_market_chronicle_event_date", table_name="market_chronicle")
        if offline or "idx_chronicle_fts" in existing_indexes.get("market_chronicle", set()):
            op.drop_index("idx_chronicle_fts", table_name="market_chronicle", postgresql_using="gin")
        op.drop_table("market_chronicle")
    if offline or "macro_liquidity_credit_metrics" in existing_tables:
        if offline or "ix_macro_liquidity_credit_metrics_record_date" in existing_indexes.get(
            "macro_liquidity_credit_metrics", set()
        ):
            op.drop_index("ix_macro_liquidity_credit_metrics_record_date", table_name="macro_liquidity_credit_metrics")
        if offline or "ix_macro_liquidity_credit_metrics_metric_type" in existing_indexes.get(
            "macro_liquidity_credit_metrics", set()
        ):
            op.drop_index("ix_macro_liquidity_credit_metrics_metric_type", table_name="macro_liquidity_credit_metrics")
        if offline or "ix_macro_liquidity_credit_metrics_country" in existing_indexes.get(
            "macro_liquidity_credit_metrics", set()
        ):
            op.drop_index("ix_macro_liquidity_credit_metrics_country", table_name="macro_liquidity_credit_metrics")
        if offline or "idx_liq_lookup" in existing_indexes.get("macro_liquidity_credit_metrics", set()):
            op.drop_index("idx_liq_lookup", table_name="macro_liquidity_credit_metrics")
        op.drop_table("macro_liquidity_credit_metrics")
    if offline or "llm_benchmark_run" in existing_tables:
        op.drop_table("llm_benchmark_run")
    if offline or "liquidity_zones" in existing_tables:
        if offline or "idx_liq_sym_tf" in existing_indexes.get("liquidity_zones", set()):
            op.drop_index("idx_liq_sym_tf", table_name="liquidity_zones")
        op.drop_table("liquidity_zones")
    if offline or "interest_rates" in existing_tables:
        op.drop_table("interest_rates")
    if offline or "idempotency_in_flight" in existing_tables:
        if offline or "ix_idempotency_in_flight_nonce" in existing_indexes.get("idempotency_in_flight", set()):
            op.drop_index("ix_idempotency_in_flight_nonce", table_name="idempotency_in_flight")
        if offline or "ix_idempotency_in_flight_expires" in existing_indexes.get("idempotency_in_flight", set()):
            op.drop_index("ix_idempotency_in_flight_expires", table_name="idempotency_in_flight")
        op.drop_table("idempotency_in_flight")
    if offline or "harness_experience_records" in existing_tables:
        if offline or "ix_harness_experience_records_domain_slug" in existing_indexes.get(
            "harness_experience_records", set()
        ):
            op.drop_index("ix_harness_experience_records_domain_slug", table_name="harness_experience_records")
        if offline or "idx_harness_exp_domain_created" in existing_indexes.get("harness_experience_records", set()):
            op.drop_index("idx_harness_exp_domain_created", table_name="harness_experience_records")
        op.drop_table("harness_experience_records")
    if offline or "fvg_zones" in existing_tables:
        if offline or "idx_fvg_sym_tf" in existing_indexes.get("fvg_zones", set()):
            op.drop_index("idx_fvg_sym_tf", table_name="fvg_zones")
        op.drop_table("fvg_zones")
    if offline or "fundamental_briefs" in existing_tables:
        op.drop_table("fundamental_briefs")
    if offline or "fedwatch_probabilities" in existing_tables:
        op.drop_table("fedwatch_probabilities")
    if offline or "equity_drawdown_snapshots" in existing_tables:
        if offline or "ix_equity_drawdown_snapshots_timestamp" in existing_indexes.get(
            "equity_drawdown_snapshots", set()
        ):
            op.drop_index("ix_equity_drawdown_snapshots_timestamp", table_name="equity_drawdown_snapshots")
        if offline or "idx_equity_snapshot_ts" in existing_indexes.get("equity_drawdown_snapshots", set()):
            op.drop_index("idx_equity_snapshot_ts", table_name="equity_drawdown_snapshots")
        op.drop_table("equity_drawdown_snapshots")
    if offline or "economic_report_decompositions" in existing_tables:
        if offline or "ix_economic_report_decompositions_report_type" in existing_indexes.get(
            "economic_report_decompositions", set()
        ):
            op.drop_index("ix_economic_report_decompositions_report_type", table_name="economic_report_decompositions")
        if offline or "ix_economic_report_decompositions_release_date" in existing_indexes.get(
            "economic_report_decompositions", set()
        ):
            op.drop_index("ix_economic_report_decompositions_release_date", table_name="economic_report_decompositions")
        if offline or "ix_economic_report_decompositions_period" in existing_indexes.get(
            "economic_report_decompositions", set()
        ):
            op.drop_index("ix_economic_report_decompositions_period", table_name="economic_report_decompositions")
        if offline or "ix_economic_report_decompositions_currency" in existing_indexes.get(
            "economic_report_decompositions", set()
        ):
            op.drop_index("ix_economic_report_decompositions_currency", table_name="economic_report_decompositions")
        if offline or "ix_economic_report_decompositions_country" in existing_indexes.get(
            "economic_report_decompositions", set()
        ):
            op.drop_index("ix_economic_report_decompositions_country", table_name="economic_report_decompositions")
        if offline or "idx_report_lookup" in existing_indexes.get("economic_report_decompositions", set()):
            op.drop_index("idx_report_lookup", table_name="economic_report_decompositions")
        op.drop_table("economic_report_decompositions")
    if offline or "economic_calendar" in existing_tables:
        if offline or "ix_economic_calendar_event_time" in existing_indexes.get("economic_calendar", set()):
            op.drop_index("ix_economic_calendar_event_time", table_name="economic_calendar")
        if offline or "ix_economic_calendar_currency" in existing_indexes.get("economic_calendar", set()):
            op.drop_index("ix_economic_calendar_currency", table_name="economic_calendar")
        op.drop_table("economic_calendar")
    if offline or "dxy_data" in existing_tables:
        op.drop_table("dxy_data")
    if offline or "delivery_records" in existing_tables:
        if offline or "ix_delivery_records_status" in existing_indexes.get("delivery_records", set()):
            op.drop_index("ix_delivery_records_status", table_name="delivery_records")
        if offline or "ix_delivery_records_flood_not_before" in existing_indexes.get("delivery_records", set()):
            op.drop_index("ix_delivery_records_flood_not_before", table_name="delivery_records")
        if offline or "idx_delivery_status" in existing_indexes.get("delivery_records", set()):
            op.drop_index("idx_delivery_status", table_name="delivery_records")
        if offline or "idx_delivery_flood" in existing_indexes.get("delivery_records", set()):
            op.drop_index("idx_delivery_flood", table_name="delivery_records")
        op.drop_table("delivery_records")
    if offline or "decision_memory_backtest" in existing_tables:
        if offline or "ix_decision_memory_backtest_run_id" in existing_indexes.get("decision_memory_backtest", set()):
            op.drop_index("ix_decision_memory_backtest_run_id", table_name="decision_memory_backtest")
        op.drop_table("decision_memory_backtest")
    if offline or "debate_transcripts" in existing_tables:
        if offline or "idx_debate_transcripts_sym_created" in existing_indexes.get("debate_transcripts", set()):
            op.drop_index("idx_debate_transcripts_sym_created", table_name="debate_transcripts")
        if offline or "idx_debate_transcripts_cycle" in existing_indexes.get("debate_transcripts", set()):
            op.drop_index("idx_debate_transcripts_cycle", table_name="debate_transcripts")
        op.drop_table("debate_transcripts")
    if offline or "cycle_performance" in existing_tables:
        if offline or "ix_cycle_performance_cycle_at" in existing_indexes.get("cycle_performance", set()):
            op.drop_index("ix_cycle_performance_cycle_at", table_name="cycle_performance")
        op.drop_table("cycle_performance")
    if offline or "cycle_events" in existing_tables:
        if offline or "ix_cycle_events_cycle_id" in existing_indexes.get("cycle_events", set()):
            op.drop_index("ix_cycle_events_cycle_id", table_name="cycle_events")
        if offline or "idx_cycle_event_type" in existing_indexes.get("cycle_events", set()):
            op.drop_index("idx_cycle_event_type", table_name="cycle_events")
        op.drop_table("cycle_events")
    if offline or "cron_jobs" in existing_tables:
        if offline or "ix_cron_jobs_next_run_at" in existing_indexes.get("cron_jobs", set()):
            op.drop_index("ix_cron_jobs_next_run_at", table_name="cron_jobs")
        if offline or "ix_cron_jobs_is_active" in existing_indexes.get("cron_jobs", set()):
            op.drop_index("ix_cron_jobs_is_active", table_name="cron_jobs")
        op.drop_table("cron_jobs")
    if offline or "cot_report" in existing_tables:
        if offline or "ix_cot_report_market_code" in existing_indexes.get("cot_report", set()):
            op.drop_index("ix_cot_report_market_code", table_name="cot_report")
        if offline or "idx_cot_market_date" in existing_indexes.get("cot_report", set()):
            op.drop_index("idx_cot_market_date", table_name="cot_report")
        op.drop_table("cot_report")
    if offline or "context_spill_blobs" in existing_tables:
        if offline or "ix_context_spill_blobs_tool_name" in existing_indexes.get("context_spill_blobs", set()):
            op.drop_index("ix_context_spill_blobs_tool_name", table_name="context_spill_blobs")
        if offline or "ix_context_spill_blobs_cycle_id" in existing_indexes.get("context_spill_blobs", set()):
            op.drop_index("ix_context_spill_blobs_cycle_id", table_name="context_spill_blobs")
        if offline or "ix_context_spill_blobs_created_at" in existing_indexes.get("context_spill_blobs", set()):
            op.drop_index("ix_context_spill_blobs_created_at", table_name="context_spill_blobs")
        if offline or "ix_context_spill_blobs_blob_id" in existing_indexes.get("context_spill_blobs", set()):
            op.drop_index("ix_context_spill_blobs_blob_id", table_name="context_spill_blobs")
        if offline or "idx_spill_cycle_tool" in existing_indexes.get("context_spill_blobs", set()):
            op.drop_index("idx_spill_cycle_tool", table_name="context_spill_blobs")
        op.drop_table("context_spill_blobs")
    if offline or "central_bank_rate_expectations" in existing_tables:
        if offline or "ix_central_bank_rate_expectations_bank" in existing_indexes.get(
            "central_bank_rate_expectations", set()
        ):
            op.drop_index("ix_central_bank_rate_expectations_bank", table_name="central_bank_rate_expectations")
        if offline or "idx_cb_rate_exp_bank_date" in existing_indexes.get("central_bank_rate_expectations", set()):
            op.drop_index("idx_cb_rate_exp_bank_date", table_name="central_bank_rate_expectations")
        op.drop_table("central_bank_rate_expectations")
    if offline or "central_bank_documents" in existing_tables:
        if offline or "ix_central_bank_documents_meeting_date" in existing_indexes.get("central_bank_documents", set()):
            op.drop_index("ix_central_bank_documents_meeting_date", table_name="central_bank_documents")
        if offline or "ix_central_bank_documents_doc_type" in existing_indexes.get("central_bank_documents", set()):
            op.drop_index("ix_central_bank_documents_doc_type", table_name="central_bank_documents")
        if offline or "ix_central_bank_documents_bank" in existing_indexes.get("central_bank_documents", set()):
            op.drop_index("ix_central_bank_documents_bank", table_name="central_bank_documents")
        if offline or "idx_cb_doc_bank_type_date" in existing_indexes.get("central_bank_documents", set()):
            op.drop_index("idx_cb_doc_bank_type_date", table_name="central_bank_documents")
        op.drop_table("central_bank_documents")
    if offline or "candidate_lessons" in existing_tables:
        if offline or "ix_candidate_lessons_symbol" in existing_indexes.get("candidate_lessons", set()):
            op.drop_index("ix_candidate_lessons_symbol", table_name="candidate_lessons")
        if offline or "ix_candidate_lessons_status" in existing_indexes.get("candidate_lessons", set()):
            op.drop_index("ix_candidate_lessons_status", table_name="candidate_lessons")
        op.drop_table("candidate_lessons")
    if offline or "bond_yield_data" in existing_tables:
        if offline or "idx_bond_yield_ct_date" in existing_indexes.get("bond_yield_data", set()):
            op.drop_index("idx_bond_yield_ct_date", table_name="bond_yield_data")
        op.drop_table("bond_yield_data")
    if offline or "backtest_run" in existing_tables:
        op.drop_table("backtest_run")
    if offline or "agent_sessions" in existing_tables:
        if offline or "ix_agent_sessions_user_id" in existing_indexes.get("agent_sessions", set()):
            op.drop_index("ix_agent_sessions_user_id", table_name="agent_sessions")
        if offline or "ix_agent_sessions_parent_session_id" in existing_indexes.get("agent_sessions", set()):
            op.drop_index("ix_agent_sessions_parent_session_id", table_name="agent_sessions")
        if offline or "idx_agent_sess_user_plat" in existing_indexes.get("agent_sessions", set()):
            op.drop_index("idx_agent_sess_user_plat", table_name="agent_sessions")
        op.drop_table("agent_sessions")
    if offline or "activity_log" in existing_tables:
        if offline or "ix_activity_log_timestamp" in existing_indexes.get("activity_log", set()):
            op.drop_index("ix_activity_log_timestamp", table_name="activity_log")
        if offline or "ix_activity_log_category_timestamp" in existing_indexes.get("activity_log", set()):
            op.drop_index("ix_activity_log_category_timestamp", table_name="activity_log")
        op.drop_table("activity_log")
