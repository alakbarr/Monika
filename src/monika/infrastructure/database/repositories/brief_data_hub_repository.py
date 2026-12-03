"""SQLAlchemy repository backing `BriefDataHubStorePort` (Workspace II Brief & Data Hub)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
from typing import Any, AsyncIterator, Optional

from sqlalchemy import func, or_, select

from monika.infrastructure.database import db as _db
from monika.infrastructure.database.models import AssetAnalysis, MT5Signal, NewsItem, TradeTrigger

_NEWS_FEED_ORDER = (
    func.coalesce(NewsItem.published_at, NewsItem.fetched_at).desc(),
    NewsItem.fetched_at.desc(),
    NewsItem.id.desc(),
)


@asynccontextmanager
async def _open_tx(*, tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session
        return
    async with _db.AsyncSessionLocal() as session:
        yield session


def _safe_json_obj(raw: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _news_row_to_dict(item: NewsItem) -> dict[str, object]:
    meta = _safe_json_obj(getattr(item, "metadata_json", None))
    full_content = getattr(item, "full_content", None)
    return {
        "id": item.id,
        "source": item.source,
        "title": item.title,
        "summary": item.summary,
        "full_content": full_content,
        "has_full_content": bool(full_content and len(full_content.strip()) > len((item.summary or "").strip())),
        "url": item.url,
        "published_at": item.published_at.isoformat() if item.published_at else None,
        "currency_tags": item.currency_tags,
        "fetched_at": item.fetched_at.isoformat() if item.fetched_at else None,
        "impact": item.impact,
        "sentiment": item.sentiment,
        "key_data_point": item.key_data_point,
        "metadata": meta,
    }


def _tweet_row_to_dict(item: NewsItem) -> dict[str, object]:
    meta = _safe_json_obj(getattr(item, "metadata_json", None)) or {}
    raw_handle = meta.get("handle")
    if not raw_handle and item.title.startswith("@") and ":" in item.title:
        raw_handle = item.title[1:].split(":", 1)[0].strip()
    media_raw = meta.get("media_urls")
    media_urls = [str(u) for u in media_raw if isinstance(u, str)] if isinstance(media_raw, list) else []
    return {
        "id": item.id,
        "handle": str(raw_handle or "unknown"),
        "tweet_id": str(meta["tweet_id"]) if meta.get("tweet_id") is not None else None,
        "title": item.title,
        "content": getattr(item, "full_content", None) or item.summary or item.title,
        "url": str(meta.get("permalink") or item.url or ""),
        "published_at": item.published_at.isoformat() if item.published_at else None,
        "fetched_at": item.fetched_at.isoformat() if item.fetched_at else None,
        "currency_tags": item.currency_tags,
        "impact": item.impact,
        "sentiment": item.sentiment,
        "is_repost": bool(meta.get("is_repost", False)),
        "retweet_context": meta.get("retweet_context"),
        "is_pinned": bool(meta.get("is_pinned", False)),
        "media_urls": media_urls,
    }


class SqlAlchemyBriefDataHubRepository:
    """SQLAlchemy adapter for News feed, Full-Content caching, Twitter feed, and Unified Signals."""

    async def list_news_feed(
        self,
        *,
        since: Optional[datetime] = None,
        source: Optional[str] = None,
        exclude_twitter: bool = True,
        symbol: Optional[str] = None,
        impact: Optional[str] = None,
        sentiment: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], int, list[str]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(NewsItem)
            count_q = select(func.count(NewsItem.id))
            conditions = []
            if since is not None:
                conditions.append(NewsItem.fetched_at >= since)
            if exclude_twitter:
                conditions.append(NewsItem.source != "twitter")
            if source:
                conditions.append(NewsItem.source.ilike(f"%{source.strip()}%"))
            if symbol:
                conditions.append(NewsItem.currency_tags.contains(symbol.strip().upper()))
            if impact:
                conditions.append(NewsItem.impact.ilike(impact.strip()))
            if sentiment:
                conditions.append(NewsItem.sentiment.ilike(f"%{sentiment.strip()}%"))
            if search:
                term = f"%{search.strip()}%"
                conditions.append(or_(NewsItem.title.ilike(term), NewsItem.summary.ilike(term)))

            for cond in conditions:
                q = q.where(cond)
                count_q = count_q.where(cond)

            total = int((await session.execute(count_q)).scalar_one() or 0)
            rows = (await session.execute(q.order_by(*_NEWS_FEED_ORDER).offset(offset).limit(limit))).scalars().all()

            src_stmt = select(NewsItem.source).distinct()
            if exclude_twitter:
                src_stmt = src_stmt.where(NewsItem.source != "twitter")
            sources = sorted({str(s) for s in (await session.execute(src_stmt)).scalars().all() if s})
            return [_news_row_to_dict(r) for r in rows], total, sources

    async def get_news_item_by_id(
        self,
        news_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            row = (await session.execute(select(NewsItem).where(NewsItem.id == int(news_id)))).scalar_one_or_none()
            return _news_row_to_dict(row) if row is not None else None

    async def save_news_full_content(
        self,
        news_id: int,
        *,
        full_content: str,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx_opener=tx_opener) as session:
            row = (await session.execute(select(NewsItem).where(NewsItem.id == int(news_id)))).scalar_one_or_none()
            if row is None:
                return False
            row.full_content = full_content
            await session.commit()
            return True

    async def list_twitter_feed(
        self,
        *,
        since: Optional[datetime] = None,
        handle: Optional[str] = None,
        symbol: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], int, list[str]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(NewsItem).where(NewsItem.source == "twitter")
            count_q = select(func.count(NewsItem.id)).where(NewsItem.source == "twitter")
            conditions = []
            if since is not None:
                conditions.append(NewsItem.fetched_at >= since)
            if handle:
                clean_h = handle.strip().lstrip("@")
                conditions.append(
                    or_(NewsItem.title.ilike(f"@{clean_h}%"), NewsItem.metadata_json.ilike(f"%{clean_h}%"))
                )
            if symbol:
                conditions.append(NewsItem.currency_tags.contains(symbol.strip().upper()))
            if search:
                term = f"%{search.strip()}%"
                conditions.append(or_(NewsItem.title.ilike(term), NewsItem.summary.ilike(term)))

            for cond in conditions:
                q = q.where(cond)
                count_q = count_q.where(cond)

            total = int((await session.execute(count_q)).scalar_one() or 0)
            rows = (await session.execute(q.order_by(*_NEWS_FEED_ORDER).offset(offset).limit(limit))).scalars().all()
            items = [_tweet_row_to_dict(r) for r in rows]
            handles = sorted({str(it["handle"]) for it in items if it.get("handle")})
            return items, total, handles

    async def list_unified_signals_bundle(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            ana_q = select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc(), AssetAnalysis.id.desc())
            if symbol:
                ana_q = ana_q.where(AssetAnalysis.symbol == symbol.strip().upper())
            analyses = (await session.execute(ana_q.limit(limit * 3))).scalars().all()

            sig_q = select(MT5Signal).order_by(MT5Signal.created_at.desc(), MT5Signal.id.desc())
            if symbol:
                sig_q = sig_q.where(MT5Signal.symbol == symbol.strip().upper())
            mt5_signals = (await session.execute(sig_q.limit(limit * 2))).scalars().all()

            trig_q = select(TradeTrigger).order_by(TradeTrigger.created_at.desc(), TradeTrigger.id.desc())
            triggers = (await session.execute(trig_q.limit(limit * 2))).scalars().all()

            sig_by_analysis: dict[int, MT5Signal] = {}
            for s in mt5_signals:
                if s.asset_analysis_id is not None and s.asset_analysis_id not in sig_by_analysis:
                    sig_by_analysis[int(s.asset_analysis_id)] = s

            trig_by_analysis: dict[int, TradeTrigger] = {}
            for t in triggers:
                if t.asset_analysis_id is not None and t.asset_analysis_id not in trig_by_analysis:
                    trig_by_analysis[int(t.asset_analysis_id)] = t

            analysis_rows: list[dict[str, object]] = []
            for a in analyses:
                mt5_s = sig_by_analysis.get(int(a.id)) if a.id is not None else None
                trig = trig_by_analysis.get(int(a.id)) if a.id is not None else None
                factors = _safe_json_obj(getattr(a, "confluence_factors_json", None))
                quant_sc = factors.get("quant_scorecard") if isinstance(factors, dict) else None
                analysis_rows.append(
                    {
                        "id": a.id,
                        "symbol": a.symbol,
                        "decision": a.decision,
                        "confidence": a.confidence,
                        "confluence_score": a.confluence_score,
                        "entry_price": a.entry_price,
                        "stop_loss": a.stop_loss,
                        "take_profit": a.take_profit,
                        "decision_source": a.decision_source,
                        "source_strategy_id": a.source_strategy_id,
                        "arbitration_reason": a.arbitration_reason,
                        "execution_status": a.execution_status,
                        "execution_notes": a.execution_notes,
                        "market_regime": a.market_regime_at_analysis,
                        "generated_at": a.generated_at.isoformat() if a.generated_at else None,
                        "rationale": a.rationale,
                        "quant_scorecard": quant_sc if isinstance(quant_sc, dict) else None,
                        "mt5_signal": (
                            {
                                "id": mt5_s.id,
                                "status": mt5_s.status,
                                "action": mt5_s.action,
                                "mt5_ticket": mt5_s.mt5_ticket,
                                "executed_at": mt5_s.executed_at.isoformat() if mt5_s.executed_at else None,
                            }
                            if mt5_s is not None
                            else None
                        ),
                        "trigger": (
                            {
                                "id": trig.id,
                                "trigger_type": trig.trigger_type,
                                "status": trig.status,
                            }
                            if trig is not None
                            else None
                        ),
                    }
                )
            return {
                "analyses": analysis_rows,
                "standalone_mt5_count": sum(1 for s in mt5_signals if s.asset_analysis_id is None),
            }


__all__ = ["SqlAlchemyBriefDataHubRepository"]
