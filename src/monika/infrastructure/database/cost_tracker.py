# ==============================================================================
# File: utils/cost_tracker.py
# ==============================================================================

import json
import logging
from datetime import datetime, timedelta, timezone, UTC
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.ports.risk_ports import get_default_notifier
from monika.infrastructure.database.models import SystemConfig

logger = logging.getLogger("TradingAgent.CostTracker")


def get_general_budget_roles() -> tuple[str, ...]:
    """Derive non-trading ('general' budget) task roles dynamically from ROLE_CAPABILITY_PROFILES + legacy aliases."""
    from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES, ROLE_CAPABILITY_PROFILES

    general_domains = {"coding", "cua", "research", "chat"}
    canonical_general = {
        role_name
        for role_name, profile in ROLE_CAPABILITY_PROFILES.items()
        if profile.domain_profile in general_domains
    }
    alias_general = {alias for alias, target in LEGACY_ROLE_ALIASES.items() if target in canonical_general}
    return tuple(sorted(canonical_general | alias_general | {"general", "chat"}))


class CostTracker:
    _cached_pause_state: Optional[bool] = None
    _cached_pause_time: Optional[datetime] = None
    _cached_pause_by_bucket: dict[str, tuple[bool, datetime]] = {}
    _cache_invalidated: bool = False

    @staticmethod
    def _resolve_task_provider(role_cfg: Any, model_name: str) -> str:
        """Ekstraksi nama provider secara aman dari konfigurasi task_role (string atau dict multi-fallback)."""
        from monika.core.analytics.pricing import infer_provider_from_model

        if isinstance(role_cfg, dict):
            raw = role_cfg.get("provider")
            if isinstance(raw, dict):
                raw = raw.get("primary")
            if not raw or not isinstance(raw, str):
                providers_dict = role_cfg.get("providers")
                if isinstance(providers_dict, dict):
                    raw = providers_dict.get("primary")
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        return infer_provider_from_model(model_name)

    @staticmethod
    async def log_cycle_cost(
        session: AsyncSession,
        stage1_input: int,
        stage1_output: int,
        stage2_input: int,
        stage2_output: int,
        settings: dict | None = None,
        cycle_id: str | None = None,
    ) -> float:
        """
        Mencatat biaya API dari satu siklus analisis dan mengeceknya terhadap anggaran.
        Memprioritaskan agregasi riil dari TokenUsageLog jika cycle_id tersedia.

        Returns:
            cost_usd: Estimasi biaya siklus dalam USD.
        """
        from monika.core.config.settings import get_analysis_config

        s = settings or {}
        task_roles = s.get("llm", {}).get("task_roles", {})
        analysis_cfg = get_analysis_config(s)
        def_model = s.get("llm", {}).get("default_model", "")
        stage1_model = (
            task_roles.get("stage1_fundamental", {}).get("primary")
            or analysis_cfg.get("fundamental_model")
            or def_model
        )
        stage2_model = (
            task_roles.get("stage2_per_asset_primary", {}).get("primary") or analysis_cfg.get("model") or def_model
        )

        calculated_cost: float | None = None

        # 1. Coba agregasikan biaya riil dari TokenUsageLog jika cycle_id ada
        if cycle_id:
            try:
                from monika.infrastructure.database.models import TokenUsageLog

                cycle_records_cnt = (
                    await session.execute(
                        select(func.count(TokenUsageLog.id)).where(TokenUsageLog.cycle_id == str(cycle_id))
                    )
                ).scalar() or 0

                if cycle_records_cnt > 0:
                    db_cycle_cost = (
                        await session.execute(
                            select(func.sum(TokenUsageLog.cost_estimate)).where(
                                TokenUsageLog.cycle_id == str(cycle_id),
                                (TokenUsageLog.is_paid.is_(True)) | (TokenUsageLog.cost_estimate > 0.0),
                            )
                        )
                    ).scalar()
                    calculated_cost = round(float(db_cycle_cost or 0.0), 4)
            except Exception as e:
                logger.debug(f"Could not query TokenUsageLog for cycle {cycle_id}: {e}")

        # 2. Fallback ke kalkulasi manual jika belum terhitung
        if calculated_cost is None:
            from monika.core.analytics.pricing import cost_usd

            p1 = CostTracker._resolve_task_provider(task_roles.get("stage1_fundamental", {}), stage1_model)
            p2 = CostTracker._resolve_task_provider(task_roles.get("stage2_per_asset_primary", {}), stage2_model)
            cost_stage1 = cost_usd(stage1_model, stage1_input, stage1_output, provider=p1)
            cost_stage2 = cost_usd(stage2_model, stage2_input, stage2_output, provider=p2)
            calculated_cost = round(cost_stage1 + cost_stage2, 4)

        entry = {
            "cycle_date": datetime.now(UTC).isoformat(),
            "cycle_id": cycle_id,
            "stage1_tokens": stage1_input + stage1_output,
            "stage2_tokens": stage2_input + stage2_output,
            "total_input_tokens": stage1_input + stage2_input,
            "total_output_tokens": stage1_output + stage2_output,
            "total_cost_usd": calculated_cost,
            "stage1_model": stage1_model,
            "stage2_model": stage2_model,
        }

        # Load existing history for backup tracking
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "api_cost_tracking"))
        ).scalar_one_or_none()

        history = []
        if cfg and cfg.value:
            try:
                history = json.loads(cfg.value)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        history.append(entry)
        history = history[-100:]  # Keep last 100 cycles

        if cfg:
            cfg.value = json.dumps(history)
        else:
            session.add(SystemConfig(key="api_cost_tracking", value=json.dumps(history)))

        await session.commit()
        logger.info(
            f"Cycle API cost logged: ${calculated_cost:.4f} ({stage1_input + stage2_input} in, {stage1_output + stage2_output} out)"
        )

        # --- Budget alert check ---
        if settings:
            await CostTracker.check_and_update_budget_status(
                session, settings, history=history, latest_cost=calculated_cost
            )

        return calculated_cost

    @classmethod
    def invalidate_cache(cls) -> None:
        """Clear cached budget pause state so updated user limits take effect immediately."""
        cls._cached_pause_state = False
        cls._cached_pause_time = None
        cls._cached_pause_by_bucket.clear()
        cls._cache_invalidated = True

    @staticmethod
    def _resolve_bucket_limits(cost_cfg: dict[str, Any], bucket: str) -> tuple[bool, float, float, float]:
        """Resolve (enforce, daily, weekly, monthly) for a budget bucket without overriding explicit 0."""
        from monika.core.config.settings import (
            DEFAULT_DAILY_BUDGET_USD,
            DEFAULT_MONTHLY_BUDGET_USD,
            DEFAULT_WEEKLY_BUDGET_USD,
        )

        raw_bucket = cost_cfg.get(bucket)
        bucket_cfg: dict[str, Any] = raw_bucket if isinstance(raw_bucket, dict) else {}
        enforce_raw = bucket_cfg.get("enforce", cost_cfg.get("enforce", True))
        enforce = bool(enforce_raw)

        def _pick(key: str, default_val: float) -> float:
            if key in bucket_cfg and bucket_cfg[key] is not None:
                return float(bucket_cfg[key])
            if bucket == "trading" and key in cost_cfg and cost_cfg[key] is not None:
                return float(cost_cfg[key])
            if bucket == "general":
                # General coding/research defaults are higher unless user sets explicit limits
                return {"daily_budget_usd": 10.0, "weekly_budget_usd": 50.0, "monthly_budget_usd": 150.0}.get(
                    key, default_val
                )
            return default_val

        return (
            enforce,
            _pick("daily_budget_usd", DEFAULT_DAILY_BUDGET_USD),
            _pick("weekly_budget_usd", DEFAULT_WEEKLY_BUDGET_USD),
            _pick("monthly_budget_usd", DEFAULT_MONTHLY_BUDGET_USD),
        )

    @staticmethod
    async def check_and_update_budget_status(
        session: AsyncSession,
        settings: dict,
        history: list | None = None,
        latest_cost: float = 0.0,
        bucket: str = "trading",
    ) -> dict:
        """
        Evaluasi pengeluaran bulan berjalan & harian vs anggaran secara dinamis (SSOT: TokenUsageLog).
        Memperbarui SystemConfig(key='budget_pause_<bucket>') dan cache memory CostTracker.

        Returns:
            dict ringkasan status budget (mtd_cost, monthly_budget, usage_pct, daily_cost, daily_budget, is_paused).
        """
        cost_cfg = (settings or {}).get("cost_tracking", {}) or {}
        if not isinstance(cost_cfg, dict):
            cost_cfg = dict(cost_cfg)
        enforce_budget, budget_usd, weekly_budget_usd, daily_budget_usd = (lambda b: (b[0], b[3], b[2], b[1]))(
            CostTracker._resolve_bucket_limits(cost_cfg, bucket)
        )
        limit_anthropic = int(cost_cfg.get("daily_anthropic_limit", 10_000_000))
        limit_gemini = int(cost_cfg.get("daily_gemini_limit", cost_cfg.get("daily_token_limit", 4_000_000)))

        now = datetime.now(UTC)
        current_month = now.strftime("%Y-%m")
        current_day = now.strftime("%Y-%m-%d")
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        day_start_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start_dt = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)

        # 1. Query SSOT dari TokenUsageLog untuk MTD, Daily Cost, dan Daily Token Usage per Provider
        try:
            from monika.infrastructure.database.models import TokenUsageLog

            from decimal import Decimal

            def _extract_scalar(res: Any, default: float = 0.0) -> float:
                if hasattr(res, "scalar_one") and callable(res.scalar_one):
                    try:
                        v: Any = res.scalar_one()
                        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
                            return float(v)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                if hasattr(res, "scalar") and callable(res.scalar):
                    try:
                        v: Any = res.scalar()
                        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
                            return float(v)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                return default

            general_roles = get_general_budget_roles()
            bucket_filter = None
            if bucket == "general":
                bucket_filter = TokenUsageLog.task_role.in_(general_roles) | TokenUsageLog.subsystem.in_(general_roles)
            elif bucket == "trading":
                bucket_filter = (TokenUsageLog.task_role.is_(None) | ~TokenUsageLog.task_role.in_(general_roles)) & (
                    TokenUsageLog.subsystem.is_(None) | ~TokenUsageLog.subsystem.in_(general_roles)
                )

            mtd_conds = [
                TokenUsageLog.timestamp >= month_start,
                (TokenUsageLog.is_paid.is_(True)) | (TokenUsageLog.cost_estimate > 0.0),
            ]
            weekly_conds = [
                TokenUsageLog.timestamp >= week_start_dt,
                (TokenUsageLog.is_paid.is_(True)) | (TokenUsageLog.cost_estimate > 0.0),
            ]
            daily_conds = [
                TokenUsageLog.timestamp >= day_start_dt,
                (TokenUsageLog.is_paid.is_(True)) | (TokenUsageLog.cost_estimate > 0.0),
            ]
            if bucket_filter is not None:
                mtd_conds.append(bucket_filter)
                weekly_conds.append(bucket_filter)
                daily_conds.append(bucket_filter)

            db_mtd_res = await session.execute(
                select(func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0)).where(*mtd_conds)
            )
            mtd_cost = _extract_scalar(db_mtd_res, 0.0)

            db_weekly_res = await session.execute(
                select(func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0)).where(*weekly_conds)
            )
            weekly_cost_usd = _extract_scalar(db_weekly_res, 0.0)

            db_daily_res = await session.execute(
                select(func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0)).where(*daily_conds)
            )
            daily_cost_usd = _extract_scalar(db_daily_res, 0.0)

            # Agregasi token harian riil per provider
            provider_token_res = await session.execute(
                select(func.lower(TokenUsageLog.provider), func.coalesce(func.sum(TokenUsageLog.total_tokens), 0))
                .where(TokenUsageLog.timestamp >= day_start_dt)
                .group_by(func.lower(TokenUsageLog.provider))
            )
            provider_token_rows = provider_token_res.all() if hasattr(provider_token_res, "all") else []
            token_map = {}
            if isinstance(provider_token_rows, (list, tuple)):
                for row in provider_token_rows:
                    if isinstance(row, (list, tuple, Row)) and len(row) >= 2 and isinstance(row[0], str):
                        try:
                            token_map[str(row[0])] = int(row[1])
                        except ValueError, TypeError:
                            logging.getLogger("monika.suppressed").debug("suppressed")
            daily_anthropic = token_map.get("anthropic", 0)
            daily_gemini = token_map.get("gemini", 0)

        except Exception as db_err:
            logger.warning(f"TokenUsageLog SSOT query failed, falling back to history JSON: {db_err}")
            if not isinstance(history, list):
                try:
                    cfg = (
                        await session.execute(select(SystemConfig).where(SystemConfig.key == "api_cost_tracking"))
                    ).scalar_one_or_none()
                    parsed = json.loads(cfg.value) if cfg and cfg.value else []
                    history = parsed if isinstance(parsed, list) else []
                except Exception:
                    history = []

            mtd_cost = sum(
                float(e.get("total_cost_usd", e.get("estimated_cost_usd", 0.0)) or 0.0)
                for e in (history or [])
                if isinstance(e, dict) and e.get("cycle_date", "").startswith(current_month)
            )
            week_start_str = week_start_dt.strftime("%Y-%m-%d")
            weekly_cost_usd = sum(
                float(e.get("total_cost_usd", e.get("estimated_cost_usd", 0.0)) or 0.0)
                for e in (history or [])
                if isinstance(e, dict) and e.get("cycle_date", "") >= week_start_str
            )
            daily_cost_usd = sum(
                float(e.get("total_cost_usd", e.get("estimated_cost_usd", 0.0)) or 0.0)
                for e in (history or [])
                if isinstance(e, dict) and e.get("cycle_date", "").startswith(current_day)
            )
            daily_anthropic = sum(
                (e.get("stage1_tokens", 0) if "claude" in str(e.get("stage1_model", "")).lower() else 0)
                + (e.get("stage2_tokens", 0) if "claude" in str(e.get("stage2_model", "")).lower() else 0)
                for e in (history or [])
                if e.get("cycle_date", "").startswith(current_day)
            )
            daily_gemini = sum(
                (e.get("stage1_tokens", 0) if "gemini" in str(e.get("stage1_model", "")).lower() else 0)
                + (e.get("stage2_tokens", 0) if "gemini" in str(e.get("stage2_model", "")).lower() else 0)
                for e in (history or [])
                if e.get("cycle_date", "").startswith(current_day)
            )

        # Enforce Monotonic Invariants: MTD >= Weekly >= Daily
        weekly_cost_usd = max(weekly_cost_usd, daily_cost_usd)
        mtd_cost = max(mtd_cost, weekly_cost_usd, daily_cost_usd)
        usage_pct = (mtd_cost / budget_usd) * 100 if budget_usd > 0 else 0.0
        logger.info(
            f"API cost status [{bucket}]: MTD ${mtd_cost:.4f}/${budget_usd:.2f} ({usage_pct:.1f}%), "
            f"Weekly ${weekly_cost_usd:.4f}/${weekly_budget_usd:.2f}, Daily ${daily_cost_usd:.4f}/${daily_budget_usd:.2f}"
        )

        # 2. Limit validations (respect enforce_budget and 0 = disabled)
        alert_threshold_pct = float(cost_cfg.get("alert_threshold_pct", 80.0) or 80.0)
        is_monthly_budget_exceeded = enforce_budget and budget_usd > 0 and usage_pct >= 95
        is_daily_budget_exceeded = enforce_budget and daily_budget_usd > 0 and daily_cost_usd >= daily_budget_usd
        is_weekly_budget_exceeded = enforce_budget and weekly_budget_usd > 0 and weekly_cost_usd >= weekly_budget_usd
        alerts = []
        if enforce_budget and budget_usd > 0 and 0 < alert_threshold_pct <= usage_pct < 95:
            alerts.append(
                f"Monthly budget at {usage_pct:.1f}% (${mtd_cost:.2f}/${budget_usd:.2f}, alert threshold {alert_threshold_pct:.0f}%)"
            )
        if limit_anthropic > 0 and daily_anthropic >= limit_anthropic * 0.9:
            alerts.append(
                f"Anthropic limit at {daily_anthropic / limit_anthropic * 100:.1f}% ({daily_anthropic}/{limit_anthropic})"
            )
        if limit_gemini > 0 and daily_gemini >= limit_gemini * 0.9:
            alerts.append(f"Gemini limit at {daily_gemini / limit_gemini * 100:.1f}% ({daily_gemini}/{limit_gemini})")
        if is_daily_budget_exceeded:
            alerts.append(f"Daily dollar spend limit reached: ${daily_cost_usd:.2f} >= ${daily_budget_usd:.2f}")
        if is_weekly_budget_exceeded:
            alerts.append(f"Weekly dollar spend limit reached: ${weekly_cost_usd:.2f} >= ${weekly_budget_usd:.2f}")

        if alerts and (usage_pct < 95 and not is_daily_budget_exceeded and not is_weekly_budget_exceeded):
            msg = "[PERINGATAN] <b>DAILY API LIMIT WARNING</b>\n" + "\n".join(alerts)
            try:
                notifier = get_default_notifier()
                if notifier is not None:
                    await notifier.send_critical(msg)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if is_monthly_budget_exceeded:
            msg = (
                f" <b>API BUDGET EXCEEDED</b>\n"
                f"MTD cost: ${mtd_cost:.4f} — budget: ${budget_usd:.2f} ({usage_pct:.1f}%)\n"
                f"Pausing paid AI API calls until budget is acknowledged (free models continue running).\n"
                f"Set <code>cost_tracking.monthly_budget_usd</code> higher or restart to resume."
            )
            logger.error(f"API budget exceeded: ${mtd_cost:.4f} / ${budget_usd:.2f}")
            try:
                notifier = get_default_notifier()
                if notifier is not None:
                    await notifier.send_critical(msg)
            except Exception as e:
                logger.warning(f"Could not send budget alert: {e}")

        should_pause = enforce_budget and (
            is_monthly_budget_exceeded or is_daily_budget_exceeded or is_weekly_budget_exceeded
        )

        bucket_key = f"budget_pause_{bucket}"
        bucket_pause_cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == bucket_key))
        ).scalar_one_or_none()
        pause_cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "budget_pause"))
        ).scalar_one_or_none()

        if should_pause:
            if bucket_pause_cfg:
                bucket_pause_cfg.value = "true"
            else:
                session.add(SystemConfig(key=bucket_key, value="true"))
            if bucket == "trading":
                if pause_cfg:
                    pause_cfg.value = "true"
                else:
                    session.add(SystemConfig(key="budget_pause", value="true"))
            await session.commit()
            CostTracker._cached_pause_by_bucket[bucket] = (True, now)
            CostTracker._cache_invalidated = False
            if bucket == "trading":
                CostTracker._cached_pause_state = True
                CostTracker._cached_pause_time = now
            if is_daily_budget_exceeded and not is_monthly_budget_exceeded:
                try:
                    notifier = get_default_notifier()
                    if notifier is not None:
                        await notifier.send_critical(
                            f"[STOP] <b>DAILY SPEND CIRCUIT BREAKER TRIPPED</b>\nDaily AI spend (${daily_cost_usd:.2f}) reached daily limit (${daily_budget_usd:.2f}). Pausing paid models; continuing with free models."
                        )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            elif is_weekly_budget_exceeded and not is_monthly_budget_exceeded:
                try:
                    notifier = get_default_notifier()
                    if notifier is not None:
                        await notifier.send_critical(
                            f"[STOP] <b>WEEKLY SPEND CIRCUIT BREAKER TRIPPED</b>\nWeekly AI spend (${weekly_cost_usd:.2f}) reached weekly limit (${weekly_budget_usd:.2f}). Pausing paid models; continuing with free models."
                        )
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        else:
            # Auto-clear lingering budget_pause when cost is safely within budget or enforce=False
            committed = False
            if bucket_pause_cfg and bucket_pause_cfg.value == "true":
                bucket_pause_cfg.value = "false"
                committed = True
            if bucket == "trading" and pause_cfg and pause_cfg.value == "true":
                pause_cfg.value = "false"
                committed = True
            if committed:
                await session.commit()
                logger.info(
                    f"Budget pause auto-cleared [{bucket}]: MTD ${mtd_cost:.4f}/${budget_usd:.2f}, Weekly ${weekly_cost_usd:.4f}/${weekly_budget_usd:.2f}, Daily ${daily_cost_usd:.4f}/${daily_budget_usd:.2f}"
                )
            CostTracker._cached_pause_by_bucket[bucket] = (False, now)
            CostTracker._cache_invalidated = False
            if bucket == "trading":
                CostTracker._cached_pause_state = False
                CostTracker._cached_pause_time = now

        if 80 <= usage_pct < 95:
            msg = (
                f"[PERINGATAN] <b>API Budget Warning</b>\n"
                f"MTD cost: ${mtd_cost:.4f} — {usage_pct:.1f}% of ${budget_usd:.2f} budget used.\n"
                f"At current pace, budget may be exceeded before month end."
            )
            logger.warning(f"API budget at {usage_pct:.1f}%: ${mtd_cost:.4f} / ${budget_usd:.2f}")
            try:
                notifier = get_default_notifier()
                if notifier is not None:
                    await notifier.send_warning(msg)
            except Exception as e:
                logger.warning(f"Could not send budget warning: {e}")

        return {
            "mtd_cost": mtd_cost,
            "monthly_budget": budget_usd,
            "usage_pct": usage_pct,
            "daily_cost": daily_cost_usd,
            "daily_budget": daily_budget_usd,
            "weekly_cost": weekly_cost_usd,
            "weekly_budget": weekly_budget_usd,
            "is_paused": should_pause,
            "alerts": alerts,
        }

    @staticmethod
    async def evaluate_budget(
        session: AsyncSession,
        settings: dict,
        history: list | None = None,
        latest_cost: float = 0.0,
    ) -> dict:
        """
        Evaluasi pengeluaran bulan berjalan dan harian vs anggaran secara dinamis (SSOT: TokenUsageLog).
        Alias terstandarisasi untuk check_and_update_budget_status.
        """
        return await CostTracker.check_and_update_budget_status(
            session=session,
            settings=settings,
            history=history,
            latest_cost=latest_cost,
        )

    @staticmethod
    async def _check_budget(
        session: AsyncSession,
        history: list,
        latest_cost: float,
        settings: dict,
    ) -> None:
        """Backward-compatible wrapper for check_and_update_budget_status."""
        await CostTracker.check_and_update_budget_status(
            session=session,
            settings=settings,
            history=history,
            latest_cost=latest_cost,
        )

    @classmethod
    def is_budget_paused_cached(cls, bucket: str = "trading") -> bool:
        """Synchronous fail-closed in-memory check if AI budget is paused for the given bucket."""
        entry = cls._cached_pause_by_bucket.get(bucket)
        if entry is not None:
            return bool(entry[0])
        if bucket == "trading" and cls._cached_pause_state is not None:
            return bool(cls._cached_pause_state)
        if cls._cache_invalidated:
            return False
        return True

    @classmethod
    async def hydrate_pause_cache(
        cls,
        session: AsyncSession,
        settings: dict | None = None,
    ) -> dict[str, bool]:
        """Hydrate per-bucket budget pause cache at startup (trading + general)."""
        now = datetime.now(UTC)
        results: dict[str, bool] = {}
        if settings is not None:
            for b in ("trading", "general"):
                stat = await cls.check_and_update_budget_status(session, settings, bucket=b)
                results[b] = bool(stat.get("is_paused", False))
            cls._cache_invalidated = False
            return results

        key_map = {
            "trading": ("budget_pause_trading", "budget_pause"),
            "general": ("budget_pause_general",),
        }
        for b, keys in key_map.items():
            paused = False
            for k in keys:
                cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == k))).scalar_one_or_none()
                if cfg is not None:
                    paused = str(cfg.value).strip().lower() == "true"
                    break
            cls._cached_pause_by_bucket[b] = (paused, now)
            if b == "trading":
                cls._cached_pause_state = paused
                cls._cached_pause_time = now
            results[b] = paused
        cls._cache_invalidated = False
        return results

    @staticmethod
    async def is_budget_paused(
        session: AsyncSession,
        settings: dict | None = None,
        force_recheck: bool = False,
        bucket: str = "trading",
    ) -> bool:
        """
        Mengembalikan True jika anggaran terlampaui (AI calls akan dihentikan).
        Jika settings disediakan atau cache kedaluwarsa, melakukan re-evaluasi dinamis.
        """
        now = datetime.now(UTC)
        cached_entry = CostTracker._cached_pause_by_bucket.get(bucket)
        cached_ts = (
            cached_entry[1]
            if cached_entry is not None
            else (CostTracker._cached_pause_time if bucket == "trading" else None)
        )

        # Jika settings disediakan dan (dipaksa atau cache kadaluwarsa > 60s), re-evaluasi dinamis
        if settings is not None:
            is_stale = (cached_ts is None) or ((now - cached_ts).total_seconds() >= 60)
            if force_recheck or is_stale:
                status = await CostTracker.check_and_update_budget_status(session, settings, bucket=bucket)
                return bool(status["is_paused"])

        if not force_recheck and cached_ts is not None and (now - cached_ts).total_seconds() < 60:
            if cached_entry is not None:
                return bool(cached_entry[0])
            if bucket == "trading" and CostTracker._cached_pause_state is not None:
                return bool(CostTracker._cached_pause_state)

        bucket_key = f"budget_pause_{bucket}"
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == bucket_key))).scalar_one_or_none()
        if cfg is None and bucket == "trading":
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "budget_pause"))
            ).scalar_one_or_none()

        is_paused = cfg is not None and str(cfg.value).strip().lower() == "true"
        CostTracker._cached_pause_by_bucket[bucket] = (is_paused, now)
        if bucket == "trading":
            CostTracker._cached_pause_state = is_paused
            CostTracker._cached_pause_time = now
        CostTracker._cache_invalidated = False
        return is_paused

    @staticmethod
    async def clear_budget_pause(session: AsyncSession, bucket: Optional[str] = None) -> None:
        """Menghapus flag pause anggaran (dipanggil setelah user mereset anggaran)."""
        now = datetime.now(UTC)
        keys_to_clear = ["budget_pause"]
        buckets_to_clear = ("trading", "general") if bucket is None else (bucket,)
        for b in buckets_to_clear:
            keys_to_clear.append(f"budget_pause_{b}")

        for k in keys_to_clear:
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == k))).scalar_one_or_none()
            if cfg:
                cfg.value = "false"
            elif k == "budget_pause":
                session.add(SystemConfig(key="budget_pause", value="false"))
        await session.commit()

        for b in buckets_to_clear:
            CostTracker._cached_pause_by_bucket[b] = (False, now)
        if bucket in (None, "trading"):
            CostTracker._cached_pause_state = False
            CostTracker._cached_pause_time = now
        logger.info("Budget pause cleared.")

    @staticmethod
    async def get_rolling_7day_cost(session: AsyncSession) -> dict:
        """Mengembalikan metrik pengeluaran 7 hari terakhir berbasis TokenUsageLog (SSOT)."""
        now = datetime.now(UTC)
        seven_days_ago = now - timedelta(days=7)

        try:
            from monika.infrastructure.database.models import TokenUsageLog

            cost_7d_db = (
                await session.execute(
                    select(func.coalesce(func.sum(TokenUsageLog.cost_estimate), 0.0)).where(
                        TokenUsageLog.timestamp >= seven_days_ago
                    )
                )
            ).scalar_one()
            cycles_7d_db = (
                await session.execute(
                    select(func.count(func.distinct(TokenUsageLog.cycle_id))).where(
                        TokenUsageLog.timestamp >= seven_days_ago, TokenUsageLog.cycle_id.isnot(None)
                    )
                )
            ).scalar_one()

            total_7d = float(cost_7d_db or 0.0)
            cycles_cnt = int(cycles_7d_db or 0)
            return {
                "cost_7d": round(total_7d, 4),
                "cycles_7d": cycles_cnt,
                "avg_per_cycle": round(total_7d / cycles_cnt, 4) if cycles_cnt else 0.0,
                "projected_monthly": round(total_7d / 7 * 30, 2),
            }
        except Exception as db_err:
            logger.debug(f"Rolling 7-day TokenUsageLog query failed, using history fallback: {db_err}")
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "api_cost_tracking"))
            ).scalar_one_or_none()

            history = []
            if cfg and cfg.value:
                try:
                    history = json.loads(cfg.value)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            recent = []
            for entry in history:
                try:
                    dt = datetime.fromisoformat(entry["cycle_date"])
                    if dt >= seven_days_ago:
                        recent.append(entry)
                except Exception:
                    continue

            total_7d = sum(float(e.get("total_cost_usd", 0.0) or 0.0) for e in recent)
            return {
                "cost_7d": round(total_7d, 4),
                "cycles_7d": len(recent),
                "avg_per_cycle": round(total_7d / len(recent), 4) if recent else 0.0,
                "projected_monthly": round(total_7d / 7 * 30, 2),
            }
