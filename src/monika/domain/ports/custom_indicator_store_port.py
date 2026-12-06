# ==============================================================================
# File: domain/ports/custom_indicator_store_port.py
# ==============================================================================

"""Typed Domain Persistence Port for Custom Indicators Registry."""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class CustomIndicatorStorePort(Protocol):
    """Typed store port for persisted validated Custom Indicators and MQL5 templates."""

    async def list_indicators(
        self,
        *,
        active_only: bool = False,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def get_indicator(
        self,
        indicator_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def get_indicator_by_slug(
        self,
        slug: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def create_indicator(
        self,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def update_indicator(
        self,
        indicator_id: str,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def delete_indicator(
        self,
        indicator_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> bool: ...


__all__ = ["CustomIndicatorStorePort"]
