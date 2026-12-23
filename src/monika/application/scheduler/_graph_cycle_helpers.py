import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("TradingAgent.GraphCycleScheduler")


async def ensure_checkpointer_setup(scheduler: Any) -> None:
    """
    Ensure PostgreSQL checkpointer is initialized (must be called in async context).

    Applies 3x retry with exponential backoff before fallback to MemorySaver.
    Uses 60s timeout and validates DB connectivity before attempting setup.
    """
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    if scheduler._checkpointer_ready:
        return

    MAX_RETRIES = 3
    BASE_TIMEOUT = 60.0

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            if not (
                hasattr(scheduler.graph, "checkpointer")
                and scheduler.graph.checkpointer is not None
                and getattr(scheduler.graph.checkpointer, "_needs_setup", False)
            ):
                scheduler._checkpointer_ready = True
                return

            logger.info(
                f"LangGraph: Setting up PostgreSQL checkpointer (attempt {attempt}/{MAX_RETRIES}, timeout={BASE_TIMEOUT}s)..."
            )

            if hasattr(scheduler.graph.checkpointer, "conn") and hasattr(scheduler.graph.checkpointer.conn, "open"):
                await scheduler.graph.checkpointer.conn.open()

            await asyncio.wait_for(scheduler.graph.checkpointer.setup(), timeout=BASE_TIMEOUT)
            scheduler.graph.checkpointer._needs_setup = False
            scheduler._checkpointer_ready = True
            logger.info(f"LangGraph: PostgreSQL checkpointer setup complete (attempt {attempt})")
            return

        except asyncio.TimeoutError:
            logger.warning(
                f"PostgreSQL checkpointer setup timed out on attempt {attempt}/{MAX_RETRIES} (timeout={BASE_TIMEOUT}s)."
            )
            cp = getattr(scheduler.graph, "checkpointer", None)
            if cp is not None:
                conn = getattr(cp, "conn", None)
                if conn is not None and hasattr(conn, "close"):
                    try:
                        await conn.close()
                    except Exception as exc:
                        logger.debug("Checkpointer close after setup timeout skipped: %s", exc)
            if attempt < MAX_RETRIES:
                backoff = 5 * attempt
                logger.info(f"Retrying in {backoff}s...")
                await asyncio.sleep(backoff)

        except Exception as e:
            logger.warning(f"PostgreSQL checkpointer setup error on attempt {attempt}/{MAX_RETRIES}: {e}")
            cp = getattr(scheduler.graph, "checkpointer", None)
            if cp is not None:
                conn = getattr(cp, "conn", None)
                if conn is not None and hasattr(conn, "close"):
                    try:
                        await conn.close()
                    except Exception as exc:
                        logger.debug("Checkpointer close after setup error skipped: %s", exc)
            if attempt < MAX_RETRIES:
                backoff = 5 * attempt
                logger.info(f"Retrying in {backoff}s...")
                await asyncio.sleep(backoff)

    cp = getattr(scheduler.graph, "checkpointer", None)
    if cp is not None:
        conn = getattr(cp, "conn", None)
        if conn is not None and hasattr(conn, "close"):
            try:
                await conn.close()
            except Exception as exc:
                logger.debug("Checkpointer final close skipped: %s", exc)
    logger.warning(
        f"PostgreSQL checkpointer failed after {MAX_RETRIES} attempts. "
        f"Attempting fallback to local SqliteCheckpointSaver."
    )
    try:
        from monika.core.paths import get_checkpoints_db_path

        sqlite_cp_path = str(get_checkpoints_db_path())
        scheduler.graph.checkpointer = _gcs._llm_runtime().create_graph_checkpoint_saver(sqlite_cp_path)
        logger.info(f"LangGraph: Resilient SqliteCheckpointSaver fallback active at {sqlite_cp_path}")
    except Exception as fallback_err:
        logger.critical(
            f"SqliteCheckpointSaver fallback failed: {fallback_err}. "
            f"Falling back to MemorySaver (state will NOT persist across restarts)."
        )
        try:
            from langgraph.checkpoint.memory import MemorySaver

            scheduler.graph.checkpointer = MemorySaver()
        except ImportError as exc:
            logger.debug("MemorySaver fallback unavailable on ImportError: %s", exc)
    scheduler._checkpointer_ready = True

    try:
        await _gcs._notification_port().send_warning(
            "[PERINGATAN] <b>LangGraph: PostgreSQL Checkpointer Gagal</b>\n\n"
            f"Setup gagal setelah {MAX_RETRIES} percobaan.\n"
            f"Aktif menggunakan checkpointer: {type(scheduler.graph.checkpointer).__name__}.\n\n"
            "Periksa koneksi DB dan variabel DATABASE_URL."
        )
    except Exception as exc:
        logger.debug("Checkpointer warning notification skipped: %s", exc)


async def update_adaptive_thresholds_realtime(session: Any, closed_trades: list) -> None:
    """
    Update adaptive confluence thresholds in real-time after each trade closure.
    This implements the Proof-or-Stop loop: if recent trades fail, immediately
    raise the threshold without waiting for the weekly performance review.
    """
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    try:
        store = _gcs._cycle_store()
        now_utc = _gcs.datetime.now(timezone.utc)
        existing_threshold_rows: list[Any] = await store.list_system_configs_by_prefix(
            prefix="adaptive_threshold_",
            tx=session,
        )

        for row in existing_threshold_rows:
            try:
                data = json.loads(row.value)
                set_at_str = data.get("set_at")
                if set_at_str:
                    set_at = datetime.fromisoformat(set_at_str)
                    if set_at.tzinfo is None:
                        set_at = set_at.replace(tzinfo=timezone.utc)
                    if (now_utc - set_at).total_seconds() > 48 * 3600:
                        if data.get("adjustment", 0) > 0:
                            data["adjustment"] = 0
                            data["decayed_at"] = now_utc.isoformat()
                            data["reason"] = "48h_time_decay_reset"
                            row.value = json.dumps(data)
                            logger.info(f"[RealTimeThreshold] {row.key}: 48h decay expired, reset adjustment to 0")
            except Exception as decay_err:
                logger.debug(f"Error checking threshold decay for {row.key}: {decay_err}")

        recent_records: list[Any] = await store.list_closed_paper_trades(
            exit_reasons=["sl_hit", "tp_hit"],
            limit=30,
            order_desc=True,
            tx=session,
        )

        by_symbol: dict[str, list[Any]] = {}
        for r in recent_records:
            if r.symbol not in by_symbol:
                by_symbol[r.symbol] = []
            by_symbol[r.symbol].append(r)

        for symbol, trades in by_symbol.items():
            if len(trades) < 5:
                continue

            wins = sum(1 for t in trades if t.exit_reason == "tp_hit")
            recent_wr = wins / len(trades) * 100

            key = f"adaptive_threshold_{symbol}"
            adjustment = 0
            if recent_wr < 30 and len(trades) >= 8:
                adjustment = 3
            elif recent_wr < 38 and len(trades) >= 5:
                adjustment = 2
            elif recent_wr < 45 and len(trades) >= 5:
                adjustment = 1
            elif recent_wr >= 55 and len(trades) >= 10:
                adjustment = 0
            else:
                continue

            adj_data = json.dumps(
                {
                    "adjustment": adjustment,
                    "set_at": _gcs.datetime.now(timezone.utc).isoformat(),
                    "recent_wr": recent_wr,
                    "trades_analyzed": len(trades),
                    "reason": f"realtime_update_wr_{recent_wr:.0f}pct",
                }
            )

            await store.upsert_system_config(key=key, value=adj_data, tx=session, commit=False)

            if adjustment > 0:
                from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE

                logger.warning(
                    f"[RealTimeThreshold] {symbol}: WR={recent_wr:.0f}% → "
                    f"threshold +{adjustment} (effective: {7 + adjustment}/{DEFAULT_MAX_CONFLUENCE_SCORE})"
                )

        await store.commit_tx(tx=session)
    except Exception as e:
        logger.debug(f"Real-time threshold update failed (non-fatal): {e}")


def get_session_open_utc(tz_name: str, open_hour: int, open_minute: int = 0) -> datetime:
    """Calculate today's session open in UTC, strictly DST-aware."""
    from monika.application.scheduler import graph_cycle_scheduler as _gcs
    from monika.application.scheduler.wall_clock import get_tzinfo

    now_utc = _gcs.datetime.now(timezone.utc)
    tz = get_tzinfo(tz_name)
    local_now = now_utc.astimezone(tz)
    local_open = local_now.replace(hour=open_hour, minute=open_minute, second=0, microsecond=0)
    return local_open.astimezone(timezone.utc)


def is_near_open(now_utc: datetime, open_utc: datetime, before_min: int = 15, after_min: int = 15) -> bool:
    """Check if now_utc is within [open - before_min, open + after_min]."""
    delta_seconds = (now_utc - open_utc).total_seconds()
    return (-before_min * 60) <= delta_seconds <= (after_min * 60)


async def should_run_session_trigger(scheduler: Any) -> tuple[bool, str]:
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    if not scheduler.settings.get("trading", {}).get("schedule", {}).get("session_trigger_enabled", False):
        return False, "session_trigger_disabled_by_config"

    now = _gcs.datetime.now(timezone.utc)
    weekday = now.weekday()

    if weekday >= 5:
        return False, "weekend"

    tokyo_open = scheduler._get_session_open_utc("Asia/Tokyo", 9, 0)
    london_open = scheduler._get_session_open_utc("Europe/London", 8, 0)
    ny_open = scheduler._get_session_open_utc("America/New_York", 9, 30)

    is_asian_open = scheduler._is_near_open(now, tokyo_open)
    is_london_open = scheduler._is_near_open(now, london_open)
    is_ny_open = scheduler._is_near_open(now, ny_open)

    if not (is_asian_open or is_london_open or is_ny_open):
        return False, "not_session_open"

    session_name = "asian_open" if is_asian_open else "london_open" if is_london_open else "ny_open"

    store = _gcs._cycle_store()
    today = now.strftime("%Y-%m-%d")
    key = f"session_trigger_{session_name}_{today}"

    async with _gcs.get_session() as session:
        existing = await store.get_system_config_row(key=key, tx=session)

        if existing:
            return False, f"{session_name}_already_triggered_today"

        brief: Any = await store.get_latest_fundamental_brief(tx=session)

        if not brief:
            return False, "no_brief_available"

        brief_age = (
            now
            - brief.generated_at.replace(
                tzinfo=timezone.utc if brief.generated_at.tzinfo is None else brief.generated_at.tzinfo
            )
        ).total_seconds() / 3600

        if brief_age > 9.0:
            return False, f"brief_too_old_{brief_age:.1f}h"

    return True, session_name


async def run_session_trigger(scheduler: Any) -> dict:
    from monika.application.scheduler import graph_cycle_scheduler as _gcs

    should_run, reason = await scheduler._should_run_session_trigger()
    if not should_run:
        return {"status": "skipped", "reason": reason}

    async with scheduler._cycle_lock:
        logger.info(f"[SessionTrigger] Running Stage 2-only analysis for {reason}")

        from monika.application.agent.turn_lease_manager import SymbolTurnLeaseManager

        lease_mgr = SymbolTurnLeaseManager.get_instance()
        session_holder_id = f"session_trigger_{reason}_{int(_gcs.datetime.now(timezone.utc).timestamp())}"
        leased_symbols = []
        for sym in scheduler.asset_universe:
            if await lease_mgr.acquire_lease(sym, holder_id=session_holder_id, ttl_seconds=300.0):
                leased_symbols.append(sym)

        if not leased_symbols:
            logger.info(f"[GraphCycleScheduler] All symbols actively leased during trigger '{reason}'. Skipping.")
            return {"status": "skipped", "reason": "all_symbols_leased"}

        try:
            pa_results = await scheduler._per_asset.run_all(
                session_factory=_gcs.get_session,
                symbols=leased_symbols,
                is_secondary=True,
                use_session_trigger_client=True,
                extra_context=(
                    f"\n[SESSION TRIGGER: {reason.upper().replace('_', ' ')}] "
                    f"This analysis is specifically timed for {reason.replace('_', ' ')}. "
                    f"The current session is the PRIMARY execution window. "
                    f"Only submit BUY/SELL if setup is clear and executable NOW.\n"
                ),
            )

            actionable = [
                (sym, r)
                for sym, r in pa_results.items()
                if r.get("decision") in ("buy", "sell") and r.get("analysis_id")
            ]

            if actionable:
                logger.info(
                    f"[SessionTrigger] Found {len(actionable)} actionable trade(s). Routing through LangGraph ReactiveStateGraph..."
                )
                try:
                    from monika.application.graph.reactive_graph import get_reactive_graph

                    reactive_graph = get_reactive_graph()
                    reactive_state = {
                        "symbols": list(scheduler.asset_universe),
                        "actionable_trades": actionable,
                        "event_type": "session_trigger",
                        "extra_context": f"Session trigger for {reason}",
                        "event_data": {"session_trigger": reason, "symbols": list(scheduler.asset_universe)},
                        "market_regime": "normal",
                        "summary": {},
                        "errors": [],
                        "should_pause": False,
                    }
                    config = {"configurable": {"scheduler": scheduler}}
                    await reactive_graph.ainvoke(reactive_state, config=config)
                except Exception as e:
                    logger.error(f"[SessionTrigger] Reactive graph execution failed: {e}", exc_info=True)

            now = _gcs.datetime.now(timezone.utc)
            today = now.strftime("%Y-%m-%d")
            key = f"session_trigger_{reason}_{today}"
            async with _gcs.get_session() as session:
                await _gcs._cycle_store().upsert_system_config(key=key, value=now.isoformat(), tx=session)

            return {
                "status": "executed",
                "session": reason,
                "assets_analyzed": len(pa_results),
                "actionable": len(actionable),
            }
        except Exception as e:
            logger.error(f"[SessionTrigger] Failed: {e}")
            return {"status": "error", "reason": str(e)}
        finally:
            for sym in leased_symbols:
                await lease_mgr.release_lease(sym, holder_id=session_holder_id)


def _parse_hhmm_minutes(hhmm: object, default_mins: int) -> int:
    text = str(hhmm or "").strip()
    if ":" not in text:
        return default_mins
    h_str, m_str = text.split(":", 1)
    try:
        h_val, m_val = int(h_str), int(m_str)
    except ValueError:
        return default_mins
    if 0 <= h_val <= 23 and 0 <= m_val <= 59:
        return h_val * 60 + m_val
    return default_mins


def _is_prewarm_past_abort(now_utc: datetime, abort_et: str) -> bool:
    from zoneinfo import ZoneInfo

    et_dt = now_utc.astimezone(ZoneInfo("America/New_York"))
    if et_dt.weekday() >= 5:
        return False
    mins = et_dt.hour * 60 + et_dt.minute
    abort_mins = _parse_hhmm_minutes(abort_et, 9 * 60 + 25)
    return abort_mins <= mins < (9 * 60 + 30)


def _select_prewarm_equity_symbols(settings: dict[str, Any], max_equities: int) -> list[str]:
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    trading = settings.get("trading", {}) if isinstance(settings, dict) else {}
    quant_univ = trading.get("quant_universe") or []
    equities = [str(s) for s in quant_univ if s and is_equity_cfd_symbol(str(s))]
    limit = max(1, min(60, int(max_equities)))
    return list(dict.fromkeys(equities))[:limit]


async def _run_quant_profile_timesfm_batch(scheduler: Any, target_syms: list[str]) -> int:
    """Execute scheduled TimesFM profile refreshes (H1/3h, H4/6h, D1/12h) & 09:00 ET equity prewarm."""
    import monika.core.primitives.clock as clock
    from monika.application.scheduler import graph_cycle_scheduler as _gcs
    from monika.core.config.risk_defaults import get_timesfm_config

    tfm_cfg = get_timesfm_config(scheduler.settings)
    if not tfm_cfg.get("enabled", True):
        return 0
    profiles = tfm_cfg.get("schedule_profiles")
    if not isinstance(profiles, list) or not profiles:
        profiles = [
            {"timeframe": "H1", "horizon_steps": 24, "cache_ttl_hours": 3.0},
            {"timeframe": "H4", "horizon_steps": 48, "cache_ttl_hours": 6.0},
            {"timeframe": "D1", "horizon_steps": 8, "cache_ttl_hours": 12.0},
        ]

    prewarm_enabled = bool(tfm_cfg.get("prewarm_enabled", True))
    prewarm_max_eq = int(tfm_cfg.get("prewarm_max_equities", 36))
    prewarm_abort_et = str(tfm_cfg.get("prewarm_abort_et") or "09:25")
    now_utc = clock.now()
    prewarm_aborted = _is_prewarm_past_abort(now_utc, prewarm_abort_et)
    prewarm_syms = (
        _select_prewarm_equity_symbols(scheduler.settings or {}, prewarm_max_eq)
        if (prewarm_enabled and not prewarm_aborted)
        else []
    )

    refreshed = 0
    async with _gcs.get_session() as tfm_sess:
        open_pos_syms: list[str] = []
        try:
            open_rows = await _gcs._cycle_store().list_open_positions(tx=tfm_sess)
            open_pos_syms = sorted(
                {str(getattr(p, "symbol", "") or "") for p in open_rows if getattr(p, "symbol", None)}
            )
        except Exception as pos_err:
            logger.debug(f"[QuantProfileTimesFM] Open positions lookup skipped: {pos_err}")

        for prof in profiles:
            if not isinstance(prof, dict):
                continue
            tf_name = str(prof.get("timeframe", "H1"))
            h_steps = int(prof.get("horizon_steps", 24))
            ttl_h = float(prof.get("cache_ttl_hours", 3.0))
            raw_ctx = prof.get("context_length")
            ctx_len = int(raw_ctx) if isinstance(raw_ctx, (int, float)) and int(raw_ctx) >= 16 else None
            extra_syms = [*open_pos_syms, *prewarm_syms] if tf_name == "D1" else []
            if tf_name == "D1" and prewarm_syms and _is_prewarm_past_abort(clock.now(), prewarm_abort_et):
                logger.warning(
                    "[QuantProfileTimesFM] Aborting US equity prewarm past deadline %s ET.", prewarm_abort_et
                )
                extra_syms = open_pos_syms
            batch_syms = list(dict.fromkeys([*target_syms, *extra_syms]))
            if not batch_syms:
                continue
            await _gcs._llm_runtime().run_timesfm_universe_forecasts(
                settings=scheduler.settings,
                symbols=batch_syms,
                tx=tfm_sess,
                timeframe=tf_name,
                horizon_steps=h_steps,
                respect_cache_ttl_hours=ttl_h,
                context_length=ctx_len,
            )
            refreshed += 1
        await _gcs._cycle_store().commit_tx(tx=tfm_sess)
    return refreshed


async def refresh_timesfm_for_quant_profile(scheduler: Any) -> dict[str, Any]:
    """Keep TimesFM H1/D1 forecasts fresh in `quant_profile` mode under recovery & cycle lock guards."""
    import monika.core.primitives.clock as clock

    rec_event = getattr(scheduler, "_recovery_complete_event", None)
    if rec_event is not None and not getattr(scheduler, "_first_cycle_done", True):
        if not rec_event.is_set():
            logger.info(
                "[GraphCycleScheduler] Waiting for post-restart recovery before quant_profile TimesFM refresh..."
            )
            try:
                await asyncio.wait_for(rec_event.wait(), timeout=180.0)
            except asyncio.TimeoutError:
                logger.warning("[GraphCycleScheduler] Recovery wait timed out (180s) in quant_profile mode.")
        scheduler._first_cycle_done = True

    cycle_lock = getattr(scheduler, "_cycle_lock", None)
    if cycle_lock is not None and cycle_lock.locked():
        logger.info("Graph cycle already running — skipping concurrent quant_profile TimesFM refresh")
        return {"status": "skipped", "reason": "cycle_already_running"}

    now = clock.now()
    weekday = now.weekday()
    hour = now.hour
    is_weekend_close = (weekday == 4 and hour >= 21) or weekday == 5 or (weekday == 6 and hour < 21)
    settings = scheduler.settings or {}
    raw_universe = getattr(scheduler, "asset_universe", None) or settings.get("trading", {}).get("asset_universe") or []
    target_syms = list(raw_universe)
    if is_weekend_close:
        from monika.application.scheduler._market_data_sync_helpers import WEEKEND_CRYPTO_SYMBOLS

        always_open = set(settings.get("trading", {}).get("24_7_assets", list(WEEKEND_CRYPTO_SYMBOLS)))
        always_open |= set(WEEKEND_CRYPTO_SYMBOLS)
        target_syms = [a for a in target_syms if str(a).upper() in always_open]

    refreshed = 0
    if target_syms:
        try:
            if cycle_lock is not None:
                async with cycle_lock:
                    refreshed = await _run_quant_profile_timesfm_batch(scheduler, target_syms)
            else:
                refreshed = await _run_quant_profile_timesfm_batch(scheduler, target_syms)
        except Exception as exc:
            logger.warning(f"[GraphCycleScheduler] quant_profile TimesFM refresh failed (non-fatal): {exc}")

    logger.info(
        "[GraphCycleScheduler] Periodic Stage-2 LLM cycle skipped (decision_mode=quant_profile, timesfm_profiles=%d).",
        refreshed,
    )
    return {
        "status": "skipped",
        "reason": "decision_mode_quant_profile",
        "timesfm_refreshed": refreshed,
        "started_at": now.isoformat(),
    }
