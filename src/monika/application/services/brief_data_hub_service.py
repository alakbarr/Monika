"""Application service backing Workspace II (Brief & Data Hub: News, Twitter, Unified Signals)."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import time
from typing import Any, Dict, Optional, Protocol, runtime_checkable

from monika.application.bootstrap import resolve_port
from monika.core.paths import get_data_dir
from monika.core.primitives import clock
from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    MACRO_COUNCIL_SLOT,
    is_concordant_source,
    is_macro_council_source,
    is_quantitative_source,
)
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url
from monika.core.serialization import fast_json
from monika.domain.ports.brief_data_hub_port import BriefDataHubStorePort
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort

logger = logging.getLogger("TradingAgent.Application.BriefDataHubService")

_MAX_FULL_ARTICLE_CHARS = 20_000
_TWITTER_QUARANTINE_TTL_SECONDS = 6 * 3600
_PAYWALL_STATUS_CODES = frozenset({401, 402, 403, 451})
_PAYWALL_PHRASES = (
    "subscribe to read",
    "subscription required",
    "sign in to read",
    "create a free account",
    "members only",
    "just a moment",
    "attention required",
    "cf-turnstile",
    "verify you are human",
)


@runtime_checkable
class _AsyncWebReaderProtocol(Protocol):
    async def read_url(self, url: str) -> Dict[str, Any]: ...


class NewsFetchRateLimitError(RuntimeError):
    """Raised when on-demand article full-content fetching exceeds configured rate budget."""


class _NewsFetchRateLimiter:
    """In-memory sliding-window + per-article cooldown limiter for full-article fetches."""

    def __init__(self, *, per_item_cooldown_seconds: float = 30.0, max_requests_per_minute: int = 12) -> None:
        self._cooldown = per_item_cooldown_seconds
        self._max_per_min = max_requests_per_minute
        self._last_by_id: dict[int, float] = {}
        self._recent_timestamps: deque[float] = deque()

    def check_and_record(self, news_id: int, *, now_mono: Optional[float] = None) -> Optional[str]:
        now = time.monotonic() if now_mono is None else now_mono
        last_item_ts = self._last_by_id.get(news_id)
        if last_item_ts is not None and (now - last_item_ts) < self._cooldown:
            remaining = max(1, int(self._cooldown - (now - last_item_ts)))
            return f"Cooldown active for news #{news_id}; retry in {remaining}s."
        while self._recent_timestamps and (now - self._recent_timestamps[0]) >= 60.0:
            self._recent_timestamps.popleft()
        if len(self._recent_timestamps) >= self._max_per_min:
            return "Global article fetch rate limit reached (12/min); retry shortly."
        self._last_by_id[news_id] = now
        self._recent_timestamps.append(now)
        return None

    def reset(self) -> None:
        self._last_by_id.clear()
        self._recent_timestamps.clear()


_NEWS_FETCH_LIMITER = _NewsFetchRateLimiter()


def reset_news_fetch_rate_limiter() -> None:
    """Reset the module-level news fetch rate limiter (for deterministic testing)."""
    _NEWS_FETCH_LIMITER.reset()


def _hub_store() -> BriefDataHubStorePort:
    return resolve_port("brief_data_hub_store", BriefDataHubStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


def _mask_session_name(path: Path) -> str:
    stem, suffix = path.stem, path.suffix
    acct = stem.removeprefix("twitter_session_")
    masked = f"***{acct[-4:]}" if len(acct) > 4 else "***"
    return f"twitter_session_{masked}{suffix}"


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError, TypeError:
        return None


def inspect_twitter_session_health(*, session_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect X/Twitter Playwright cookie session presence & quarantine without reading cookie secrets."""
    target_dir = session_dir or (get_data_dir() / "sessions")
    if not target_dir.exists():
        return {
            "status": "missing",
            "total_sessions": 0,
            "active_sessions": 0,
            "quarantined_sessions": 0,
            "masked_sessions": [],
        }

    session_files = sorted(
        p for p in target_dir.glob("twitter_session*.json") if p.is_file() and "poisoned" not in p.name
    )
    quarantine_file = target_dir / "twitter_quarantined.json"
    quarantined_keys: set[str] = set()
    if quarantine_file.is_file():
        try:
            raw_q = fast_json.loads(quarantine_file.read_bytes())
            if isinstance(raw_q, dict):
                now_utc = clock.now()
                for q_path, ts_raw in raw_q.items():
                    q_dt = _parse_iso_utc(str(ts_raw)) if isinstance(ts_raw, str) else None
                    if q_dt is not None and 0.0 <= (now_utc - q_dt).total_seconds() < _TWITTER_QUARANTINE_TTL_SECONDS:
                        quarantined_keys.add(str(q_path))
                        quarantined_keys.add(Path(str(q_path)).name)
        except Exception as exc:
            logger.debug("Ignoring malformed twitter_quarantined.json during health inspection: %s", exc)

    active_count = 0
    quarantined_count = 0
    masked_list: list[str] = []
    for s_path in session_files:
        masked_list.append(_mask_session_name(s_path))
        is_empty = s_path.stat().st_size <= 2
        is_quar = str(s_path) in quarantined_keys or s_path.name in quarantined_keys or is_empty
        if is_quar:
            quarantined_count += 1
        else:
            active_count += 1

    total = len(session_files)
    if total == 0:
        status = "missing"
    elif active_count > 0 and quarantined_count == 0:
        status = "healthy"
    else:
        status = "degraded"

    return {
        "status": status,
        "total_sessions": total,
        "active_sessions": active_count,
        "quarantined_sessions": quarantined_count,
        "masked_sessions": masked_list,
    }


def _classify_fetch_failure(result: Dict[str, Any]) -> str:
    err_str = str(result.get("error") or "").lower()
    if "ssrf" in err_str:
        return "ssrf_blocked"
    http_status = result.get("status")
    raw_content = str(result.get("content") or "").lower()
    if isinstance(http_status, int) and http_status in _PAYWALL_STATUS_CODES:
        return "paywalled"
    if any(phrase in err_str or phrase in raw_content for phrase in _PAYWALL_PHRASES):
        return "paywalled"
    if any(f"http {code}" in err_str for code in _PAYWALL_STATUS_CODES):
        return "paywalled"
    return "error"


def _classify_signal_origin(row: Dict[str, Any]) -> tuple[str, str]:
    """Classify an `AssetAnalysis` row cleanly into `(category, subtype)`."""
    dec_src = str(row.get("decision_source") or "").strip().lower()
    strat_id = str(row.get("source_strategy_id") or "").strip()
    if is_concordant_source(dec_src):
        return "concordant", strat_id or "concordant"
    if is_quantitative_source(dec_src):
        return "quant", strat_id or dec_src.removeprefix("quant_") or "quant"
    if is_macro_council_source(strat_id, dec_src):
        return "ai", MACRO_COUNCIL_SLOT
    if strat_id and strat_id != AI_DISCRETIONARY_SLOT and row.get("quant_scorecard") is not None:
        return "quant", strat_id
    return "ai", AI_DISCRETIONARY_SLOT


class BriefDataHubService:
    """Facade for News Feed, On-Demand Article Fetch, Twitter Feed, and Unified Signals."""

    @staticmethod
    async def get_news_feed(
        *,
        source: Optional[str] = None,
        exclude_twitter: bool = True,
        symbol: Optional[str] = None,
        impact: Optional[str] = None,
        sentiment: Optional[str] = None,
        search: Optional[str] = None,
        hours: int = 72,
        limit: int = 50,
        offset: int = 0,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        items, total, sources = await _hub_store().list_news_feed(
            since=since,
            source=source,
            exclude_twitter=exclude_twitter,
            symbol=symbol,
            impact=impact,
            sentiment=sentiment,
            search=search,
            limit=limit,
            offset=offset,
            tx_opener=session_factory,
        )
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "sources": sources,
        }

    @staticmethod
    async def fetch_news_full_content(
        news_id: int,
        *,
        force: bool = False,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        item = await _hub_store().get_news_item_by_id(news_id, tx_opener=session_factory)
        if item is None:
            return None

        existing_full = item.get("full_content")
        summary = str(item.get("summary") or "")
        if (
            not force
            and isinstance(existing_full, str)
            and existing_full.strip()
            and len(existing_full.strip()) > len(summary.strip())
        ):
            return {
                "news_id": news_id,
                "status": "ok",
                "full_content": existing_full,
                "title": item.get("title"),
                "engine": "db_cache",
                "detail": "Served from cached full_content.",
                "cached": True,
            }

        rate_err = _NEWS_FETCH_LIMITER.check_and_record(news_id)
        if rate_err is not None:
            raise NewsFetchRateLimitError(rate_err)

        raw_url = str(item.get("url") or "").strip()
        try:
            await async_validate_request_url(raw_url)
        except (SSRFViolationError, ValueError) as exc:
            return {
                "news_id": news_id,
                "status": "ssrf_blocked",
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": item.get("title"),
                "engine": "ssrf_guard",
                "detail": str(exc),
                "cached": False,
            }

        reader_obj = _runtime_port().create_web_reader(max_chars=_MAX_FULL_ARTICLE_CHARS)
        if not isinstance(reader_obj, _AsyncWebReaderProtocol):
            return {
                "news_id": news_id,
                "status": "error",
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": item.get("title"),
                "engine": None,
                "detail": "Configured WebReader runtime does not implement async read_url().",
                "cached": False,
            }

        try:
            async with asyncio.timeout(25.0):
                res = await reader_obj.read_url(raw_url)
        except Exception as exc:
            return {
                "news_id": news_id,
                "status": "error",
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": item.get("title"),
                "engine": "http",
                "detail": str(exc),
                "cached": False,
            }

        raw_content = str(res.get("content") or "").strip()
        if not res.get("success") or not raw_content:
            fail_status = _classify_fetch_failure(res)
            return {
                "news_id": news_id,
                "status": fail_status,
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": res.get("title") or item.get("title"),
                "engine": res.get("engine"),
                "detail": str(res.get("error") or "No extractable article content returned."),
                "cached": False,
            }

        if _classify_fetch_failure(res) == "paywalled" and len(raw_content) < 280:
            return {
                "news_id": news_id,
                "status": "paywalled",
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": res.get("title") or item.get("title"),
                "engine": res.get("engine"),
                "detail": "Paywall or challenge gate detected before full article extraction.",
                "cached": False,
            }

        sanitized = PromptInjectionScanner.sanitize_or_block(raw_content, source=f"news_fetch:{news_id}")
        sanitized_text = sanitized[:_MAX_FULL_ARTICLE_CHARS]
        if sanitized_text.startswith("[BLOCKED:"):
            return {
                "news_id": news_id,
                "status": "error",
                "full_content": existing_full if isinstance(existing_full, str) else None,
                "title": res.get("title") or item.get("title"),
                "engine": res.get("engine"),
                "detail": sanitized_text,
                "cached": False,
            }

        await _hub_store().save_news_full_content(news_id, full_content=sanitized_text, tx_opener=session_factory)
        return {
            "news_id": news_id,
            "status": "ok",
            "full_content": sanitized_text,
            "title": res.get("title") or item.get("title"),
            "engine": res.get("engine"),
            "detail": "Fetched and cached full article content.",
            "cached": False,
        }

    @staticmethod
    async def get_twitter_feed(
        *,
        handle: Optional[str] = None,
        symbol: Optional[str] = None,
        search: Optional[str] = None,
        hours: int = 72,
        limit: int = 50,
        offset: int = 0,
        session_dir: Optional[Path] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        items, total, handles = await _hub_store().list_twitter_feed(
            since=since,
            handle=handle,
            symbol=symbol,
            search=search,
            limit=limit,
            offset=offset,
            tx_opener=session_factory,
        )
        health = inspect_twitter_session_health(session_dir=session_dir)
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "handles": handles,
            "session_health": health,
        }

    @staticmethod
    async def get_unified_signals(
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        bundle = await _hub_store().list_unified_signals_bundle(
            limit=limit,
            symbol=symbol,
            tx_opener=session_factory,
        )
        raw_analyses = bundle.get("analyses")
        rows = raw_analyses if isinstance(raw_analyses, list) else []

        ai_signals: list[dict[str, Any]] = []
        quant_signals: list[dict[str, Any]] = []
        concordant_signals: list[dict[str, Any]] = []
        quant_suppressed_or_held = 0
        mt5_executed_total = 0

        for raw in rows:
            if not isinstance(raw, dict):
                continue
            category, subtype = _classify_signal_origin(raw)
            exec_status = str(raw.get("execution_status") or "").lower()
            mt5_sig = raw.get("mt5_signal")
            if isinstance(mt5_sig, dict) and str(mt5_sig.get("status") or "").lower() == "executed":
                mt5_executed_total += 1
            entry = {
                "dossier_id": raw.get("id"),
                "symbol": raw.get("symbol"),
                "signal_category": category,
                "signal_subtype": subtype,
                "decision": raw.get("decision"),
                "confidence": raw.get("confidence"),
                "confluence_score": raw.get("confluence_score"),
                "entry_price": raw.get("entry_price"),
                "stop_loss": raw.get("stop_loss"),
                "take_profit": raw.get("take_profit"),
                "decision_source": raw.get("decision_source"),
                "source_strategy_id": raw.get("source_strategy_id"),
                "arbitration_reason": raw.get("arbitration_reason"),
                "execution_status": raw.get("execution_status"),
                "execution_notes": raw.get("execution_notes"),
                "market_regime": raw.get("market_regime"),
                "generated_at": raw.get("generated_at"),
                "rationale": raw.get("rationale"),
                "quant_scorecard": raw.get("quant_scorecard"),
                "mt5_signal": mt5_sig,
                "trigger": raw.get("trigger"),
            }
            if category == "quant":
                if exec_status in ("suppressed", "held", "rejected") or str(raw.get("decision") or "").lower() in (
                    "wait",
                    "avoid",
                ):
                    quant_suppressed_or_held += 1
                if len(quant_signals) < limit:
                    quant_signals.append(entry)
            elif category == "concordant":
                if len(concordant_signals) < limit:
                    concordant_signals.append(entry)
            else:
                if len(ai_signals) < limit:
                    ai_signals.append(entry)

        raw_standalone = bundle.get("standalone_mt5_count") if isinstance(bundle, dict) else None
        standalone_mt5 = (
            raw_standalone if isinstance(raw_standalone, int) and not isinstance(raw_standalone, bool) else 0
        )
        return {
            "ai_signals": ai_signals,
            "quant_signals": quant_signals,
            "concordant_signals": concordant_signals,
            "summary": {
                "ai_total": len(ai_signals),
                "quant_total": len(quant_signals),
                "concordant_total": len(concordant_signals),
                "quant_suppressed_or_held": quant_suppressed_or_held,
                "mt5_executed_total": mt5_executed_total,
                "standalone_mt5_count": standalone_mt5,
            },
        }


__all__ = [
    "BriefDataHubService",
    "NewsFetchRateLimitError",
    "inspect_twitter_session_health",
    "reset_news_fetch_rate_limiter",
]
