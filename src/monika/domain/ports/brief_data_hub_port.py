"""Domain port for Fase 3 Brief & Data Hub queries (News, Twitter, Unified Signals)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class BriefDataHubStorePort(Protocol):
    """Persistence queries backing Workspace II (Brief & Data Hub)."""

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
    ) -> tuple[list[dict[str, object]], int, list[str]]: ...

    async def get_news_item_by_id(
        self,
        news_id: int,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def save_news_full_content(
        self,
        news_id: int,
        *,
        full_content: str,
        tx_opener: Optional[object] = None,
    ) -> bool: ...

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
    ) -> tuple[list[dict[str, object]], int, list[str]]: ...

    async def list_unified_signals_bundle(
        self,
        *,
        limit: int = 50,
        symbol: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...


__all__ = ["BriefDataHubStorePort"]
