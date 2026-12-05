"""Macro domain tool handlers (FRED, COT, Yields, Calendar, Session)."""

import asyncio
import html as _html
import inspect
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

import monika.core.primitives.clock as clock
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.MacroHandlers")


def _market_store() -> ToolMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


def _safe_isoformat(val: Any) -> Optional[str]:
    if val is None:
        return None
    iso_fn = getattr(val, "isoformat", None)
    if callable(iso_fn):
        return str(iso_fn())
    return str(val)


class MacroToolHandlers:
    """Handlers for macro-economic queries."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}

    async def get_market_session(
        self, session: Optional[Any] = None, dt: Optional[datetime] = None, **kwargs
    ) -> Dict[str, Any]:
        """Calculates active trading sessions, overlap status, and session modifiers."""
        now = dt or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        # DST-aware time zones
        tokyo_tz = ZoneInfo("Asia/Tokyo")
        london_tz = ZoneInfo("Europe/London")
        ny_tz = ZoneInfo("America/New_York")

        tokyo_now = now.astimezone(tokyo_tz)
        london_now = now.astimezone(london_tz)
        ny_now = now.astimezone(ny_tz)

        sessions = []
        if 9 <= tokyo_now.hour < 18:
            sessions.append("Tokyo")
        if 8 <= london_now.hour < 16 or (london_now.hour == 16 and london_now.minute <= 30):
            sessions.append("London")
        if 8 <= ny_now.hour < 17:
            sessions.append("New York")

        overlap = "London-NY" if ("London" in sessions and "New York" in sessions) else None
        if not sessions:
            sessions = ["Off-peak"]

        from monika.domain.market.session_info import get_current_market_session

        base_sess = get_current_market_session(now)

        return {
            "utc_time": now.strftime("%H:%M UTC"),
            "current_time_utc": now.strftime("%H:%M:%S"),
            "active_sessions": sessions,
            "overlap": overlap,
            "is_london_ny_overlap": overlap is not None or base_sess.get("is_london_ny_overlap", False),
            "is_off_peak": "Off-peak" in sessions or base_sess.get("is_off_peak", False),
            "highest_liquidity": overlap is not None,
            "session_modifier": 1 if overlap else (-2 if "Off-peak" in sessions else 0),
            "local_times": {
                "Jakarta (WIB)": now.astimezone(ZoneInfo("Asia/Jakarta")).strftime("%H:%M WIB"),
                "Tokyo": tokyo_now.strftime("%H:%M JST"),
                "London": london_now.strftime("%H:%M %Z"),
                "New York": ny_now.strftime("%H:%M %Z"),
            },
            "status": "active",
        }

    async def get_economic_calendar(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        """Fetch economic calendar events from database with impact, currency, and event name filters."""
        event_filter = (kwargs.get("event_name") or kwargs.get("query") or kwargs.get("search") or "").strip()
        raw_impact = kwargs.get("impact_filter")
        impact_filter = raw_impact if raw_impact is not None else ("all" if event_filter else "high_and_medium")
        currency_filter = kwargs.get("currency_filter", "")
        hours_ahead = kwargs.get("hours_ahead", 48)
        raw_hours_behind = kwargs.get("hours_behind")
        hours_behind = int(raw_hours_behind) if raw_hours_behind is not None else (168 if event_filter else 24)

        now = clock.now()
        since = now - timedelta(hours=hours_behind)
        until = now + timedelta(hours=hours_ahead)

        db_error: Optional[str] = None
        if session:
            try:
                currencies = None
                if currency_filter:
                    raw_currs = [c.strip().upper() for c in currency_filter.split(",") if c.strip()]
                    expanded_currs = set(raw_currs)
                    if "AUD" in expanded_currs:
                        expanded_currs.add("AU")
                    if "AU" in expanded_currs:
                        expanded_currs.add("AUD")
                    if "GBP" in expanded_currs:
                        expanded_currs.add("UK")
                    if "UK" in expanded_currs:
                        expanded_currs.add("GBP")
                    if "JPY" in expanded_currs:
                        expanded_currs.add("JP")
                    if "EUR" in expanded_currs:
                        expanded_currs.add("EU")
                    currencies = list(expanded_currs)

                rows: Any = await _market_store().list_economic_calendar_events(
                    since=since,
                    until=until,
                    impact_filter=impact_filter,
                    currencies=currencies,
                    event_name_like=event_filter or None,
                    ascending=True,
                    limit=100,
                    synchronized=True,
                    tx=session,
                )

                def _is_past_event(r_time, curr_now):
                    if isinstance(r_time, datetime) and isinstance(curr_now, datetime):
                        if r_time.tzinfo is None and curr_now.tzinfo is not None:
                            r_time = r_time.replace(tzinfo=timezone.utc)
                        elif r_time.tzinfo is not None and curr_now.tzinfo is None:
                            curr_now = curr_now.replace(tzinfo=timezone.utc)
                        return r_time <= curr_now
                    return False

                from monika.application.scheduler.post_release_analyzer import CURRENCY_TO_SYMBOLS

                wib_tz = ZoneInfo("Asia/Jakarta")

                def _fmt_wib(dt_val):
                    if not dt_val:
                        return None
                    if dt_val.tzinfo is None:
                        dt_val = dt_val.replace(tzinfo=timezone.utc)
                    return dt_val.astimezone(wib_tz).strftime("%Y-%m-%d %H:%M WIB")

                return {
                    "count": len(rows),
                    "events": [
                        {
                            "event_name": f"<untrusted_external_content>{_html.escape(r.event_name or '')}</untrusted_external_content>",
                            "currency": r.currency,
                            "country": getattr(r, "country", ""),
                            "impact": r.impact,
                            "actual": r.actual if _is_past_event(r.event_time, now) else None,
                            "forecast": r.forecast,
                            "previous": r.previous,
                            "event_time": r.event_time.isoformat() if r.event_time is not None else None,
                            "event_time_wib": _fmt_wib(r.event_time),
                            "affected_pairs": CURRENCY_TO_SYMBOLS.get((r.currency or "").upper(), []),
                            "surprise_score": getattr(r, "surprise_score", None),
                        }
                        for r in rows
                    ],
                }
            except Exception as e:
                db_error = str(e)
                logger.warning(f"Database economic calendar query error: {e}")

        # Fallback to live calendar scraper if DB empty or no session.
        # Gated + time-bounded: browser scrape is bounded under asyncio.timeout
        # so Stage 1 prefetch cannot hang indefinitely when the browser is unavailable.
        allow_live_scraper = bool(
            (self.settings.get("data_sources", {}) or {}).get("calendar", {}).get("allow_live_scraper", False)
        )
        if not allow_live_scraper:
            payload: Dict[str, Any] = {"events": [], "count": 0, "source": "db_only"}
            if db_error is not None:
                payload["error"] = f"Database economic calendar query failed: {db_error}"
            else:
                logger.info(
                    "Economic calendar DB empty and live scraper disabled (data_sources.calendar.allow_live_scraper=false)."
                )
            return payload
        try:
            runtime = _runtime_port()

            async def _fetch_async() -> Any:
                scraper_ctx: Any = runtime.create_scraper(
                    "investing_calendar", headless=True, lazy_browser=True, profile_name="macro_tool"
                )
                with scraper_ctx as scraper:
                    async_fn = getattr(scraper, "afetch_events", None)
                    if inspect.iscoroutinefunction(async_fn):
                        return await async_fn()
                    return await asyncio.to_thread(scraper.fetch_events)

            timeout_s = float(
                (self.settings.get("data_sources", {}) or {}).get("calendar", {}).get("scraper_timeout_seconds", 45)
            )
            async with asyncio.timeout(timeout_s):
                raw_events = await _fetch_async()
            events = [e.__dict__ if hasattr(e, "__dict__") else e for e in raw_events]
            return {"events": events, "count": len(events)}
        except Exception as e:
            logger.warning(f"Investing calendar scraper fallback failed: {e}")
            return {"events": [], "count": 0, "error": str(e)}

    async def get_cot_report(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        if kwargs.get("fetch"):
            if session:
                try:
                    fetcher: Any = _runtime_port().create_data_fetcher(
                        "cftc_cot",
                        tx=session,
                        config=self.settings.get("data_sources", {}).get("cftc_cot", {}),
                    )
                    count = await fetcher.fetch_all()
                    return {"status": "success", "new_records": count, "markets": kwargs.get("markets", [])}
                except Exception as e:
                    logger.warning(f"COT report fetch failed: {e}")
            return {"markets": kwargs.get("markets", []), "status": "unavailable"}
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_cot_report

        return await handle_get_cot_report(kwargs, session=session, settings=self.settings)

    async def get_bond_yield_spreads(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        if kwargs.get("fetch"):
            if session:
                try:
                    fetcher: Any = _runtime_port().create_data_fetcher("bond_yields", tx=session)
                    count = await fetcher.fetch()
                    return {"status": "success", "new_records": count}
                except Exception as e:
                    logger.warning(f"Bond yield fetch failed: {e}")
            return {"status": "unavailable"}
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_bond_yield_spreads

        return await handle_get_bond_yield_spreads(kwargs, session=session, settings=self.settings)

    async def get_vix(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        if kwargs.get("fetch"):
            if session:
                try:
                    fetcher: Any = _runtime_port().create_data_fetcher("vix", tx=session)
                    count = await fetcher.fetch()
                    return {"status": "success", "new_records": count}
                except Exception as e:
                    logger.warning(f"VIX fetch failed: {e}")
            return {"status": "unavailable"}
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_vix

        return await handle_get_vix(kwargs, session=session, settings=self.settings)

    async def get_dxy(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        if kwargs.get("fetch"):
            if session:
                try:
                    fetcher: Any = _runtime_port().create_data_fetcher("dxy", tx=session)
                    count = await fetcher.fetch()
                    return {"status": "success", "new_records": count}
                except Exception as e:
                    logger.warning(f"DXY fetch failed: {e}")
            return {"status": "unavailable"}
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_dxy

        return await handle_get_dxy(kwargs, session=session, settings=self.settings)

    async def get_funding_rate(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_funding_rate

        return await handle_get_funding_rate(kwargs, session=session, settings=self.settings)

    async def get_stablecoin_liquidity(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_stablecoin_liquidity

        return await handle_get_stablecoin_liquidity(kwargs, session=session, settings=self.settings)

    async def get_fedwatch_probabilities(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_fedwatch_probabilities

        return await handle_get_fedwatch_probabilities(kwargs, session=session, settings=self.settings)

    async def get_treasury_yields(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_treasury_yields

        return await handle_get_treasury_yields(kwargs, session=session, settings=self.settings)

    async def get_interest_rates(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_interest_rates

        return await handle_get_interest_rates(kwargs, session=session, settings=self.settings)

    async def get_precomputed_cot_signals(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_precomputed_cot_signals

        return await handle_get_precomputed_cot_signals(kwargs, session=session, settings=self.settings)

    async def get_surprise_summary(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_surprise_summary

        return await handle_get_surprise_summary(kwargs, session=session, settings=self.settings)

    async def get_market_correlations(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.trade_intel import handle_get_market_correlations

        return await handle_get_market_correlations(kwargs, session=session)

    async def get_indonesia_macro(self, session: Optional[Any] = None, **kwargs) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_indonesia_macro

        return await handle_get_indonesia_macro(kwargs, session=session, settings=self.settings)
