"""Historical OHLCV data coverage inspector and fail-closed provisioner for 3-way split backtesting."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from monika.domain.market.instrument_identity import symbol_query_aliases
from monika.domain.ports.backtest_port import BacktestDataPort, get_backtest_data_port

MIN_BARS_BY_TF: dict[str, int] = {
    "M15": 24000,
    "H1": 6500,
    "H4": 1800,
    "D1": 360,
}

_SECONDS_PER_WEEK = 7 * 86400
_PROVIDER_ERRORS = (OSError, RuntimeError, ValueError, TimeoutError, ConnectionError)

BackfillCallable = Callable[[object, list[str], list[str], int], Awaitable[dict[str, object]]]
FallbackFetchCallable = Callable[[list[str], list[str], int], Awaitable[dict[str, object]]]
SessionGetter = Callable[[], object]


@dataclass(frozen=True)
class SymbolTimeframeCoverage:
    """Coverage snapshot for a single (symbol, timeframe) pair."""

    symbol: str
    timeframe: str
    bar_count: int
    earliest_utc: datetime | None
    latest_utc: datetime | None
    span_weeks: float
    sufficient_for_3way_split: bool
    data_source: str


@dataclass(frozen=True)
class HistoricalCoverageReport:
    """Aggregated historical data sufficiency report across all requested targets."""

    items: list[SymbolTimeframeCoverage]
    all_sufficient: bool
    missing_targets: list[tuple[str, str]]
    warnings: list[str] = field(default_factory=list)


def _to_utc_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw.astimezone(timezone.utc)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    return None


def _normalize_targets(symbols: Sequence[str], timeframes: Sequence[str]) -> tuple[list[str], list[str]]:
    norm_syms = [s.strip().upper() for s in symbols if s.strip()]
    norm_tfs = [t.strip().upper() for t in timeframes if t.strip()]
    return norm_syms, norm_tfs


class HistoricalDataProvisioner:
    """Fail-closed historical OHLCV coverage inspector and backfill/fallback provisioner."""

    def __init__(
        self,
        *,
        session_getter: SessionGetter | None = None,
        backfill_fn: BackfillCallable | None = None,
        fallback_fetch_fn: FallbackFetchCallable | None = None,
    ) -> None:
        self._session_getter = session_getter
        self._backfill_fn = backfill_fn
        self._fallback_fetch_fn = fallback_fetch_fn

    async def _inspect_with_port(
        self,
        port: BacktestDataPort | None,
        norm_syms: list[str],
        norm_tfs: list[str],
        *,
        days: int,
        min_required_weeks: int,
    ) -> HistoricalCoverageReport:
        if port is None:
            items = [
                SymbolTimeframeCoverage(
                    symbol=sym,
                    timeframe=tf,
                    bar_count=0,
                    earliest_utc=None,
                    latest_utc=None,
                    span_weeks=0.0,
                    sufficient_for_3way_split=False,
                    data_source="none",
                )
                for sym in norm_syms
                for tf in norm_tfs
            ]
            missing = [(item.symbol, item.timeframe) for item in items]
            return HistoricalCoverageReport(
                items=items,
                all_sufficient=False,
                missing_targets=missing,
                warnings=["BacktestDataPort unavailable; cannot inspect historical coverage."],
            )

        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=max(1, days))
        items: list[SymbolTimeframeCoverage] = []

        for sym in norm_syms:
            aliases = symbol_query_aliases(sym) or {sym}
            for tf in norm_tfs:
                bars = await port.get_ohlcv_bars(
                    aliases,
                    tf,
                    start_date=start_date,
                    end_date=end_date,
                    ascending=True,
                )
                timestamps = [
                    dt
                    for bar in bars
                    if (dt := _to_utc_datetime(bar.get("canonical_timestamp") or bar.get("timestamp"))) is not None
                ]
                bar_count = len(bars)
                earliest_utc = min(timestamps) if timestamps else None
                latest_utc = max(timestamps) if timestamps else None
                span_weeks = (
                    round((latest_utc - earliest_utc).total_seconds() / _SECONDS_PER_WEEK, 2)
                    if earliest_utc is not None and latest_utc is not None
                    else 0.0
                )
                min_bars = MIN_BARS_BY_TF.get(tf, 360)
                sufficient = bar_count >= min_bars and span_weeks >= float(min_required_weeks)
                items.append(
                    SymbolTimeframeCoverage(
                        symbol=sym,
                        timeframe=tf,
                        bar_count=bar_count,
                        earliest_utc=earliest_utc,
                        latest_utc=latest_utc,
                        span_weeks=span_weeks,
                        sufficient_for_3way_split=sufficient,
                        data_source="local_db" if bar_count > 0 else "none",
                    )
                )

        missing_targets = [(item.symbol, item.timeframe) for item in items if not item.sufficient_for_3way_split]
        return HistoricalCoverageReport(
            items=items,
            all_sufficient=bool(items) and not missing_targets,
            missing_targets=missing_targets,
            warnings=[],
        )

    async def _run_with_session(
        self,
        fn: Callable[[object | None], Awaitable[HistoricalCoverageReport]],
    ) -> HistoricalCoverageReport:
        if self._session_getter is None:
            return await fn(None)
        ctx = self._session_getter()
        if isinstance(ctx, AbstractAsyncContextManager):
            async with ctx as session:
                return await fn(session)
        return await fn(ctx)

    async def inspect_coverage(
        self,
        symbols: Sequence[str],
        timeframes: Sequence[str],
        *,
        days: int = 540,
        min_required_weeks: int = 48,
    ) -> HistoricalCoverageReport:
        """Inspect local OHLCV coverage for all (symbol, timeframe) targets."""
        norm_syms, norm_tfs = _normalize_targets(symbols, timeframes)

        async def _op(session: object | None) -> HistoricalCoverageReport:
            port = get_backtest_data_port(session)
            return await self._inspect_with_port(
                port,
                norm_syms,
                norm_tfs,
                days=days,
                min_required_weeks=min_required_weeks,
            )

        return await self._run_with_session(_op)

    async def ensure_backtest_history(
        self,
        symbols: Sequence[str],
        timeframes: Sequence[str],
        *,
        days: int = 540,
        min_required_weeks: int = 48,
    ) -> HistoricalCoverageReport:
        """Inspect coverage and invoke primary backfill or fallback provider if targets are insufficient."""
        norm_syms, norm_tfs = _normalize_targets(symbols, timeframes)

        async def _op(session: object | None) -> HistoricalCoverageReport:
            port = get_backtest_data_port(session)
            initial = await self._inspect_with_port(
                port,
                norm_syms,
                norm_tfs,
                days=days,
                min_required_weeks=min_required_weeks,
            )
            if initial.all_sufficient or not initial.missing_targets:
                return initial

            missing_syms = sorted({sym for sym, _ in initial.missing_targets})
            missing_tfs = sorted({tf for _, tf in initial.missing_targets})
            target_count = max(MIN_BARS_BY_TF.get(tf, 360) for tf in missing_tfs)
            warnings = list(initial.warnings)
            used_fallback = False

            if self._backfill_fn is not None:
                try:
                    await self._backfill_fn(session, missing_syms, missing_tfs, target_count)
                except _PROVIDER_ERRORS as exc:
                    warnings.append(f"Primary backfill failed: {exc}")
                    if self._fallback_fetch_fn is not None:
                        used_fallback = await self._try_fallback(missing_syms, missing_tfs, target_count, warnings)
            elif self._fallback_fetch_fn is not None:
                used_fallback = await self._try_fallback(missing_syms, missing_tfs, target_count, warnings)
            else:
                warnings.append("No backfill or fallback data provider configured for missing historical targets.")

            refreshed = await self._inspect_with_port(
                port,
                norm_syms,
                norm_tfs,
                days=days,
                min_required_weeks=min_required_weeks,
            )
            final_items = [
                SymbolTimeframeCoverage(
                    symbol=item.symbol,
                    timeframe=item.timeframe,
                    bar_count=item.bar_count,
                    earliest_utc=item.earliest_utc,
                    latest_utc=item.latest_utc,
                    span_weeks=item.span_weeks,
                    sufficient_for_3way_split=item.sufficient_for_3way_split,
                    data_source="fallback_provider" if (used_fallback and item.bar_count > 0) else item.data_source,
                )
                for item in refreshed.items
            ]
            merged_warnings = list(dict.fromkeys([*warnings, *refreshed.warnings]))
            return HistoricalCoverageReport(
                items=final_items,
                all_sufficient=refreshed.all_sufficient,
                missing_targets=refreshed.missing_targets,
                warnings=merged_warnings,
            )

        return await self._run_with_session(_op)

    async def _try_fallback(
        self,
        missing_syms: list[str],
        missing_tfs: list[str],
        target_count: int,
        warnings: list[str],
    ) -> bool:
        assert self._fallback_fetch_fn is not None
        try:
            await self._fallback_fetch_fn(missing_syms, missing_tfs, target_count)
        except _PROVIDER_ERRORS as exc:
            warnings.append(f"Fallback data fetch failed: {exc}")
            return False
        return True


__all__ = [
    "BackfillCallable",
    "FallbackFetchCallable",
    "HistoricalCoverageReport",
    "HistoricalDataProvisioner",
    "MIN_BARS_BY_TF",
    "SessionGetter",
    "SymbolTimeframeCoverage",
]
