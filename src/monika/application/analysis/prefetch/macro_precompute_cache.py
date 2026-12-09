# ==============================================================================
# File: analysis/prefetch/macro_precompute_cache.py
# ==============================================================================

"""
Deterministic precomputed macro cache reader, fingerprint validator, and self-healer.

Separated from `macro_preprocessor.py` to keep module size modular under architectural
ceilings while sharing the single source of truth `get_fresh_precomputed_macro`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any, Optional

import monika.core.primitives.clock as clock

logger = logging.getLogger(__name__)

_PRECOMPUTED_CONFIG_KEYS = ("llm_preprocessed_latest", "gemini_preprocessed_latest")
_COT_DATE_CONFIG_KEYS = ("cot_last_report_date", "gemini_cot_last_report_date")
_SURPRISE_DECAY_TTL_SECONDS = 6 * 3600


async def _resolve_cot_fingerprint(macro_port: Any, as_of: Any) -> Optional[dict[str, Any]]:
    fn = getattr(macro_port, "get_latest_cot_fingerprint", None)
    if fn is None:
        return None
    try:
        fp = await fn(as_of)
        return fp if isinstance(fp, dict) else None
    except Exception as e:
        logger.debug(f"COT fingerprint check skipped: {e}")
        return None


async def _resolve_surprise_fingerprint(macro_port: Any, as_of: datetime) -> Optional[list[Any]]:
    fn = getattr(macro_port, "get_surprise_fingerprint", None)
    if fn is None:
        return None
    try:
        fp = await fn(as_of)
        return list(fp) if isinstance(fp, (list, tuple)) else None
    except Exception as e:
        logger.debug(f"Surprise fingerprint check skipped: {e}")
        return None


def _parse_preprocessed_json(raw_val: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw_val:
        return None
    parsed = json.loads(raw_val)
    return parsed if isinstance(parsed, dict) else {}


async def _read_preprocessed_raw(data_port: Any = None) -> Optional[str]:
    if data_port is not None:
        for cfg_key in _PRECOMPUTED_CONFIG_KEYS:
            cfg_val = await data_port.get_system_config(cfg_key)
            if cfg_val:
                return str(cfg_val)
    return None


def _extract_latest_cot_date_str(cot: dict[str, Any]) -> Optional[str]:
    dates = [
        str(entry["report_date"]) for entry in cot.values() if isinstance(entry, dict) and entry.get("report_date")
    ]
    return max(dates) if dates else None


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _is_timestamp_older_than(raw_ts: Any, now_dt: datetime, max_age_seconds: int) -> bool:
    if not raw_ts:
        return True
    try:
        parsed_utc = _as_utc(datetime.fromisoformat(str(raw_ts)))
        return (_as_utc(now_dt) - parsed_utc).total_seconds() >= max_age_seconds
    except Exception:
        return True


def _is_cot_cache_stale(payload: dict[str, Any], live_cot_fp: Optional[dict[str, Any]]) -> bool:
    if live_cot_fp is None:
        return False
    cached_fp = payload.get("cot_fingerprint")
    if isinstance(cached_fp, dict):
        return cached_fp != live_cot_fp
    return bool(live_cot_fp)


def _is_surprise_cache_stale(payload: dict[str, Any], live_surp_fp: Optional[list[Any]], now_dt: datetime) -> bool:
    if live_surp_fp is None:
        return False
    cached_fp = payload.get("surprise_fingerprint")
    if isinstance(cached_fp, list):
        return cached_fp != live_surp_fp or _is_timestamp_older_than(
            payload.get("computed_at"), now_dt, _SURPRISE_DECAY_TTL_SECONDS
        )
    return bool(live_surp_fp[0] > 0)


def _is_not_future_timestamp(raw_ts: Any, now_dt: datetime) -> bool:
    if not raw_ts:
        return False
    try:
        parsed_utc = _as_utc(datetime.fromisoformat(str(raw_ts)))
        return parsed_utc <= _as_utc(now_dt)
    except Exception:
        return False


async def get_fresh_precomputed_macro(
    session: Any,
    settings: Optional[dict[str, Any]] = None,
    *,
    market_store: Any = None,
    sections: tuple[str, ...] = ("cot_signals", "surprise_summary"),
    allow_empty_cache_recompute: bool = True,
) -> dict[str, Any]:
    """Single source of truth for reading precomputed macro intelligence.

    Handles simulated-clock zero look-ahead, live COT/surprise DB fingerprint
    validation, and <5ms deterministic self-healing when SystemConfig is stale.
    """
    from monika.application.analysis.prefetch import macro_preprocessor as _mp

    now_dt = clock.now()
    simulated = clock.is_simulated()
    data_port = None if market_store is not None else _mp.get_analysis_data_port(session)
    raw_val: Optional[str] = None
    if session is not None:
        try:
            if market_store is not None:
                raw_val = await market_store.get_first_system_config_value(keys=_PRECOMPUTED_CONFIG_KEYS, tx=session)
            elif data_port is not None:
                raw_val = await _read_preprocessed_raw(data_port=data_port)
        except Exception as e:
            logger.debug(f"Failed fetching precomputed macro cache from SystemConfig: {e}")

    payload: dict[str, Any] = {}
    if raw_val:
        try:
            parsed = _parse_preprocessed_json(raw_val)
            payload = parsed if parsed is not None else {}
        except Exception as e:
            if not allow_empty_cache_recompute:
                return {"_parse_error": str(e)}
            logger.debug(f"Corrupt precomputed macro cache JSON ignored: {e}")

    if simulated:
        if payload and not _is_not_future_timestamp(payload.get("computed_at"), now_dt):
            payload = {}
        preproc = _mp.MacroPreprocessor(settings=settings)
        cot_out = await preproc.compute_cot_signals(session) if "cot_signals" in sections else {}
        surp_out = await preproc.compute_surprise_summary(session) if "surprise_summary" in sections else {}
        if cot_out:
            payload["cot_signals"] = cot_out
        if surp_out:
            payload["surprise_summary"] = surp_out
        if not payload:
            return {}
        payload.setdefault("computed_at", now_dt.isoformat())
        return payload

    if not raw_val and not allow_empty_cache_recompute:
        return {}

    if session is None:
        return payload

    macro_port = _mp.get_macro_data_port(session)
    live_cot_fp = await _resolve_cot_fingerprint(macro_port, now_dt) if "cot_signals" in sections else None
    live_surp_fp = await _resolve_surprise_fingerprint(macro_port, now_dt) if "surprise_summary" in sections else None

    need_cot = "cot_signals" in sections and (
        _is_cot_cache_stale(payload, live_cot_fp) or (allow_empty_cache_recompute and not payload.get("cot_signals"))
    )
    need_surp = "surprise_summary" in sections and (
        _is_surprise_cache_stale(payload, live_surp_fp, now_dt)
        or (allow_empty_cache_recompute and not payload.get("surprise_summary"))
    )

    if not need_cot and not need_surp:
        return payload

    preproc = _mp.MacroPreprocessor(settings=settings)
    updated = dict(payload)
    healed = False

    if need_cot:
        fresh_cot = await preproc.compute_cot_signals(session)
        if fresh_cot:
            updated["cot_signals"] = fresh_cot
            healed = True
        if live_cot_fp is not None:
            updated["cot_fingerprint"] = live_cot_fp

    if need_surp:
        fresh_surp = await preproc.compute_surprise_summary(session)
        if fresh_surp:
            updated["surprise_summary"] = fresh_surp
            healed = True
        if live_surp_fp is not None:
            updated["surprise_fingerprint"] = live_surp_fp

    if healed:
        updated["computed_at"] = now_dt.isoformat()
        write_port = data_port if data_port is not None else _mp.get_analysis_data_port(session)
        if write_port is not None:
            try:
                serialized = json.dumps(updated)
                for cfg_key in _PRECOMPUTED_CONFIG_KEYS:
                    await write_port.set_system_config(cfg_key, serialized)
                if need_cot and isinstance(updated.get("cot_signals"), dict):
                    cot_date_str = _extract_latest_cot_date_str(updated["cot_signals"])
                    if cot_date_str:
                        for date_key in _COT_DATE_CONFIG_KEYS:
                            await write_port.set_system_config(date_key, cot_date_str)
            except Exception as e:
                logger.debug(f"Self-heal write-back to SystemConfig skipped: {e}")

    return updated
