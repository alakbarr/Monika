# ==============================================================================
# File: application/analysis/prefetch/news_digest/macro_context.py
# ==============================================================================

"""
Macro context builder, calendar priors, and pre-filtering relevance checks.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
from typing import Any, Optional
import weakref

import monika.core.primitives.clock as clock
from monika.core.primitives.clock import ensure_utc
from monika.core.primitives.currency_tags import CURRENCY_PATTERNS
from monika.domain.market.news_impact_keywords import (
    GEOPOLITICAL_HOTSPOT_ENTITIES,
    GEOPOLITICAL_LEADERS,
    HIGH_IMPACT_KEYWORDS,
    SHOCK_KEYWORDS,
)
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.application.analysis.prefetch.news_digest.base import (
    _NewsDigestBase,
    logger,
)
from monika.application.analysis.prefetch.news_digest.helpers import (
    _jaccard_similarity_from_tokens,
    _tokenize_title_for_jaccard,
)


_MACRO_CACHE_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()

_macro_context_cache: Optional[str] = None
_macro_context_cache_time: Optional[datetime] = None
_last_known_brief_id: Optional[int] = None
_last_known_breaking_id: Optional[int] = None


def get_macro_cache_lock() -> asyncio.Lock:
    """Return the event-loop-scoped lock serializing macro context cache operations."""
    loop = asyncio.get_running_loop()
    lock = _MACRO_CACHE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _MACRO_CACHE_LOCKS[loop] = lock
    return lock


def invalidate_global_macro_context_cache() -> None:
    """Explicitly invalidate global in-memory 5-day macro context cache across all instances."""
    global _macro_context_cache, _macro_context_cache_time, _last_known_brief_id, _last_known_breaking_id
    _macro_context_cache = None
    _macro_context_cache_time = None
    _last_known_brief_id = None
    _last_known_breaking_id = None


_URGENT_RE = re.compile(
    r"\b(?:breaking|flash|urgent|alert|bulletin|just in|emergency|war|sanctions?|crisis|crises|"
    r"attack(?:ed|s|ing)?|explosion|embargo|escalation|coup|default|bailout|ultimatum|"
    r"threaten(?:s|ed|ing)?|retaliat\w*)\b",
    re.IGNORECASE,
)
_DIPLOMACY_RE = re.compile(r"\b(?:trilateral|bilateral|summit|diplomatic|accord)\b", re.IGNORECASE)
_JAPAN_RE = re.compile(r"\bjapan\b", re.IGNORECASE)
_JAPAN_FX_RE = re.compile(r"\b(?:forex|fx|currency|intervention)\b", re.IGNORECASE)


def _compile_keyword_union(keywords: tuple[str, ...] | list[str] | set[str] | frozenset[str]) -> re.Pattern[str]:
    ordered = sorted({kw.strip() for kw in keywords if kw and kw.strip()}, key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(kw) for kw in ordered) + r")\b", re.IGNORECASE)


_LEADERS_RE = _compile_keyword_union(GEOPOLITICAL_LEADERS)
_HOTSPOTS_RE = _compile_keyword_union(GEOPOLITICAL_HOTSPOT_ENTITIES)
_HIGH_IMPACT_RE = _compile_keyword_union(list(HIGH_IMPACT_KEYWORDS) + list(SHOCK_KEYWORDS))
_GENERIC_MACRO_TERMS = (
    "stock market",
    "wall street",
    "bond yield",
    "crude oil",
    "commodities",
    "risk appetite",
    "safe haven",
    "market selloff",
    "rally",
    "volatility",
    "crypto",
    "bitcoin",
    "recession",
    "tariff",
    "tariffs",
    "inflation",
    "cpi",
    "pce",
    "gdp",
    "nfp",
    "employment",
    "unemployment",
    "fomc",
    "fed",
    "ecb",
    "boe",
    "boj",
    "pboc",
    "snb",
    "rba",
    "rbnz",
    "opec",
    "treasury",
    "equities",
    "gold",
    "dollar",
    "euro",
    "yen",
    "pound",
    "oil",
    "dow",
    "s&p",
    "dxy",
    "vix",
    "rate hike",
    "rate cut",
    "stimulus",
    "debt ceiling",
    "central bank",
    "interest rate",
)
_GENERIC_MACRO_RE = _compile_keyword_union(_GENERIC_MACRO_TERMS)


class MacroContextComponent(_NewsDigestBase):
    """Mixin providing 5-day macro context, calendar impact priors, and headline relevance."""

    @property
    def _macro_context_cache(self) -> Optional[str]:
        return _macro_context_cache

    @_macro_context_cache.setter
    def _macro_context_cache(self, value: Optional[str]) -> None:
        global _macro_context_cache
        _macro_context_cache = value

    @property
    def _macro_context_cache_time(self) -> Optional[datetime]:
        return _macro_context_cache_time

    @_macro_context_cache_time.setter
    def _macro_context_cache_time(self, value: Optional[datetime]) -> None:
        global _macro_context_cache_time
        _macro_context_cache_time = value

    @property
    def _last_known_brief_id(self) -> Optional[int]:
        return _last_known_brief_id

    @_last_known_brief_id.setter
    def _last_known_brief_id(self, value: Optional[int]) -> None:
        global _last_known_brief_id
        _last_known_brief_id = value

    @property
    def _last_known_breaking_id(self) -> Optional[int]:
        return _last_known_breaking_id

    @_last_known_breaking_id.setter
    def _last_known_breaking_id(self, value: Optional[int]) -> None:
        global _last_known_breaking_id
        _last_known_breaking_id = value

    def invalidate_macro_context_cache(self) -> None:
        """Explicitly invalidate in-memory 5-day macro context cache across all instances."""
        invalidate_global_macro_context_cache()

    async def _build_7day_macro_grounding_context(self, session: Any, now_utc: datetime) -> str:
        """Membangun ringkasan narasi makro institusional dan grounding pasar yang komprehensif."""
        async with get_macro_cache_lock():
            return await self._build_7day_macro_grounding_context_locked(session, now_utc)

    async def _build_7day_macro_grounding_context_locked(self, session: Any, now_utc: datetime) -> str:
        """
        Membangun ringkasan narasi makro institusional dan grounding pasar yang komprehensif:
        1. Macro Core dari FundamentalBrief (Regime, Risk Sentiment, Biases, Priced-In Consensus, Invalidation).
        2. Kalender Ekonomi Berdampak Tinggi (HIGH) 7 hari ke depan (Immediate 24-48h vs Rest of Week).
        3. Riwayat Berita Berdampak Tinggi (HIGH + BREAKING) 7 hari terakhir dengan deduplikasi Jaccard.
        4. Kronik Makro Struktural 60 hari terakhir.
        Dilengkapi Hybrid Event-Driven Caching (TTL 60 menit + Reactive Invalidation).
        """
        macro_port = get_macro_data_port(session)

        # Check for reactive invalidation triggers (new brief or new breaking news)
        try:
            latest_brief_row = await macro_port.get_latest_fundamental_brief() if macro_port is not None else None
            latest_brief_id = latest_brief_row.get("id") if latest_brief_row else None
            latest_breaking_row = await macro_port.get_latest_breaking_news_item() if macro_port is not None else None
            latest_breaking_id = latest_breaking_row.get("id") if latest_breaking_row else None

            # If new event occurred since cache creation, invalidate immediately
            if (self._last_known_brief_id is not None and latest_brief_id != self._last_known_brief_id) or (
                self._last_known_breaking_id is not None and latest_breaking_id != self._last_known_breaking_id
            ):
                self.invalidate_macro_context_cache()

            self._last_known_brief_id = latest_brief_id
            self._last_known_breaking_id = latest_breaking_id
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

        # Check in-memory TTL (up to 60 minutes)
        if self._macro_context_cache and self._macro_context_cache_time:
            if (now_utc - self._macro_context_cache_time).total_seconds() < 3600:
                return self._macro_context_cache

        try:
            # 1. Macro Core dari FundamentalBrief terbaru
            brief = await macro_port.get_latest_fundamental_brief() if macro_port is not None else None

            macro_core_lines = []
            if brief:
                regime = str(brief.get("macro_regime") or "mixed").upper()
                risk = str(brief.get("risk_sentiment") or "mixed").upper()
                cb = brief.get("currency_bias") or {}
                if isinstance(cb, dict) and cb:
                    bias_str = ", ".join([f"{k}:{v}" for k, v in cb.items() if v != "neutral"][:8])
                else:
                    bias_str = "Balanced"
                macro_core_lines.append(f"• REGIME & BIAS: Regime={regime} | Risk={risk} | Biases={bias_str}")

                s_json = brief.get("structured_json")
                if s_json and isinstance(s_json, str):
                    try:
                        b_data = json.loads(s_json)
                        # Priced-in assessment
                        pi = b_data.get("priced_in_assessment", {})
                        if isinstance(pi, dict):
                            dom = pi.get("dominant_driver", "")
                            score = pi.get("priced_in_score", 5)
                            fw = pi.get("fedwatch_shift_summary", "")
                            unpriced = pi.get("key_unpriced_drivers", [])
                            if dom:
                                macro_core_lines.append(f"• PRICED-IN CONSENSUS (Score {score}/10): {dom}")
                            if fw:
                                macro_core_lines.append(f"• FEDWATCH / RATE EXPECTATIONS: {fw}")
                            if unpriced and isinstance(unpriced, list):
                                macro_core_lines.append(f"• KEY UNPRICED VULNERABILITY: {unpriced[0]}")

                        # Invalidation conditions
                        inv = b_data.get("invalidation_conditions", {})
                        if isinstance(inv, dict) and inv:
                            inv_sample = [f"{k}: {v[:90]}" for k, v in list(inv.items())[:3]]
                            macro_core_lines.append(f"• THESIS INVALIDATION THRESHOLDS: {' | '.join(inv_sample)}")

                        # Key upcoming risks
                        risks = b_data.get("key_upcoming_risks", [])
                        if isinstance(risks, list) and risks:
                            risk_strs = []
                            for r in risks[:3]:
                                if isinstance(r, dict):
                                    ev = r.get("event", "")
                                    tm = r.get("time", "")
                                    risk_strs.append(f"{ev} ({tm})")
                            if risk_strs:
                                macro_core_lines.append(f"• KEY MACRO RISKS MONITORED: {' | '.join(risk_strs)}")
                    except Exception as _b_err:
                        logger.debug(f"Failed to parse structured_json in brief: {_b_err}")
            else:
                macro_core_lines.append("• REGIME & BIAS: Regime=BALANCED | Risk=NEUTRAL | Biases=Balanced")

            macro_core_block = "\n".join(macro_core_lines)

            # 2. Upcoming High-Impact Economic Calendar (Next 7 Days)
            cal_rows = (
                await macro_port.get_economic_calendar(
                    start_time=now_utc,
                    end_time=now_utc + timedelta(days=7),
                    impacts=["high", "HIGH"],
                    limit=16,
                )
                if macro_port is not None
                else []
            )

            imm_lines, week_lines = [], []
            cutoff_48h = now_utc + timedelta(hours=48)
            for c in cal_rows:
                ev_time = c.get("event_time")
                if not ev_time:
                    continue
                c_utc = ensure_utc(ev_time) or ev_time
                t_str = c_utc.strftime("%m-%d %H:%M UTC")
                fc_str = f"Forecast: {c['forecast']}" if c.get("forecast") else "No Frcst"
                pv_str = f"Prev: {c['previous']}" if c.get("previous") else "No Prev"
                line = f"• [{c.get('currency') or 'MACRO'}] {c.get('event_name', '')} ({t_str}) | {fc_str} | {pv_str}"
                if c_utc <= cutoff_48h:
                    imm_lines.append(line)
                else:
                    week_lines.append(line)

            cal_block = "[NEXT 24-48H IMMEDIATE CATALYSTS AWAITED]:\n" + (
                "\n".join(imm_lines) if imm_lines else "• No high-impact releases scheduled in next 48h."
            )
            if week_lines:
                cal_block += "\n[REST OF THE WEEK MAJOR RISK EVENTS]:\n" + "\n".join(week_lines[:5])

            # 3. 7-Day History of HIGH + BREAKING News (deduplicated)
            seven_days_ago = now_utc - timedelta(days=7)
            recent_high_items = (
                await macro_port.get_news_items_window(
                    start_time=seven_days_ago, impacts=["BREAKING", "HIGH"], limit=40
                )
                if macro_port is not None
                else []
            )

            theme_lines = []
            seen_title_tokens: list[tuple[frozenset[str], Optional[str]]] = []
            for row in recent_high_items:
                t = row.get("title")
                if not t:
                    continue
                # Filter similar titles to keep the theme list compact and high-signal
                t_tok = _tokenize_title_for_jaccard(t)
                if any(_jaccard_similarity_from_tokens(t_tok, st) > 0.40 for st in seen_title_tokens):
                    continue
                seen_title_tokens.append(t_tok)
                cur = row.get("currency_tags") or "MACRO"
                imp = row.get("impact")
                fetched_at = row.get("fetched_at")
                r_utc = ensure_utc(fetched_at) if fetched_at else None
                age_days = max(0, round((now_utc - r_utc).total_seconds() / 86400, 1)) if r_utc else 0
                theme_lines.append(f"• [{cur}] ({imp}, {age_days}d ago): {t[:110]}")
                if len(theme_lines) >= 12:
                    break

            themes_block = (
                "\n".join(theme_lines) if theme_lines else "• No dominant multi-day shock recorded in recent 7 days."
            )

            # 4. SOTA Memory Grounding: Active structural chronicles (ongoing wars, central bank leadership, tariffs)
            chronicle_block = ""
            try:
                from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

                c_writer = ChronicleWriter(self.settings)
                c_bullets = await c_writer.get_condensed_chronicle_bullets(session, days_back=60, limit=5)
                if c_bullets:
                    chronicle_block = (
                        f"ACTIVE STRUCTURAL MACRO REGIMES (Ongoing Historical Milestones & Conflicts):\n{c_bullets}\n\n"
                    )
            except Exception as _c_err:
                logger.debug(f"Failed to fetch chronicle in news context: {_c_err}")

            context = (
                f"=== MONIKA 7-DAY MACRO GROUNDING & 5-DAY MACRO NARRATIVE CONTEXT ===\n"
                f"{chronicle_block}"
                f"INSTITUTIONAL MACRO BASELINE:\n{macro_core_block}\n\n"
                f"UPCOMING HIGH-IMPACT ECONOMIC CALENDAR (CONSENSUS BENCHMARKS):\n{cal_block}\n\n"
                f"ESTABLISHED 7-DAY HIGH-IMPACT THEMES & HISTORICAL SHOCKS:\n{themes_block}\n\n"
                f"TEMPORAL GROUNDING RULES FOR THIS BATCH:\n"
                f"1. REHASH / ALREADY KNOWN: If an item merely repeats or comments on an ongoing 7-day theme or known conflict without fresh concrete quantitative data/unprecedented actions, cap at MEDIUM or LOW (tag 'NARRATIVE_EXHAUSTION').\n"
                f"2. IN-LINE DATA: If scheduled data release meets consensus/forecast above, cap at HIGH or MEDIUM (tag 'PRICED_IN', NEVER mark BREAKING).\n"
                f"3. EXTREME DATA SURPRISE: If scheduled data release deviates significantly from the calendar forecast above (surprise_magnitude='large'), classify as BREAKING (tag 'FRESH_CATALYST').\n"
                f"4. UNPRECEDENTED SHOCK: If a news item introduces concrete NEW emergency measures, retaliatory escalations, or unprecedented actions not in chronicles/themes above, classify as BREAKING (tag 'FRESH_CATALYST').\n"
                f"5. DAMPENER / DE-ESCALATION: If a news item eases active market tension (e.g. negotiation progress, tariff exemption, ceasefire), classify whether it acts as a risk relief dampener (tag 'DEESCALATION_RELIEF')."
            )
            self._macro_context_cache = context
            self._macro_context_cache_time = now_utc
            return context
        except Exception as e:
            logger.debug(f"Failed to build 7-day macro grounding context (non-fatal): {e}")
            return "=== 7-DAY MACRO CONTEXT ===\nEvaluate news items objectively based on fresh catalysts vs market consensus."

    async def _build_5day_macro_context(self, session: Any, now_utc: datetime) -> str:
        """Backwards compatibility alias for _build_7day_macro_grounding_context."""
        return await self._build_7day_macro_grounding_context(session, now_utc)

    async def _get_calendar_impact_priors(
        self, session: Any, batch: list[Any], now_utc: datetime
    ) -> dict[int, Optional[str]]:
        macro_port = get_macro_data_port(session)

        priors: dict[int, Optional[str]] = {idx: None for idx in range(1, len(batch) + 1)}
        MIN_TOKEN_OVERLAP = 2  # FIX: sebelumnya 1 — terlalu longgar, rawan false-match
        MIN_OVERLAP_RATIO = 0.25  # FIX BARU: overlap harus jadi porsi berarti dari nama event

        if macro_port is None:
            return priors

        pending_specs: list[tuple[int, Any, datetime, set[str]]] = []
        all_currencies: set[str] = set()
        min_start: Optional[datetime] = None
        max_end: Optional[datetime] = None

        for idx, item in enumerate(batch, start=1):
            if not item.currency_tags:
                continue
            currencies = {c.strip().upper() for c in item.currency_tags.split(",") if c.strip() and c.strip() != "NON"}
            if not currencies:
                continue
            check_time = ensure_utc(item.fetched_at) or now_utc
            win_start = check_time - timedelta(hours=2)
            win_end = check_time + timedelta(hours=1)
            min_start = win_start if min_start is None or win_start < min_start else min_start
            max_end = win_end if max_end is None or win_end > max_end else max_end
            all_currencies.update(currencies)
            pending_specs.append((idx, item, check_time, currencies))

        if not pending_specs or min_start is None or max_end is None:
            return priors

        all_events = await macro_port.get_economic_calendar(
            start_time=min_start,
            end_time=max_end,
            currencies=sorted(all_currencies),
        )
        if not all_events:
            return priors

        tokenized_events: list[tuple[dict[str, Any], Optional[datetime], str, set[str]]] = []
        for ev in all_events:
            ev_dt = ensure_utc(ev["event_time"]) if ev.get("event_time") is not None else None
            ev_cur = str(ev.get("currency") or "").strip().upper()
            ev_tokens = {w for w in (ev.get("event_name") or "").lower().split() if len(w) > 4}
            tokenized_events.append((ev, ev_dt, ev_cur, ev_tokens))

        for idx, item, check_time, currencies in pending_specs:
            win_start = check_time - timedelta(hours=2)
            win_end = check_time + timedelta(hours=1)
            candidates = [
                (ev, ev_dt, ev_tokens)
                for ev, ev_dt, ev_cur, ev_tokens in tokenized_events
                if (not ev_cur or ev_cur in currencies) and (ev_dt is None or win_start <= ev_dt <= win_end)
            ]
            if not candidates:
                continue
            title_tokens = {w for w in (item.title or "").lower().split() if len(w) > 4}
            best_match, best_overlap, best_ratio = None, 0, 0.0
            for ev, _ev_dt, ev_tokens in candidates:
                if not ev_tokens:
                    continue
                overlap = len(title_tokens & ev_tokens)
                ratio = overlap / len(ev_tokens)
                if overlap > best_overlap or (overlap == best_overlap and ratio > best_ratio):
                    best_overlap, best_ratio, best_match = overlap, ratio, ev
            if best_match and best_overlap >= MIN_TOKEN_OVERLAP and (best_ratio >= MIN_OVERLAP_RATIO):
                priors[idx] = (best_match.get("impact") or "").lower()
            else:
                # Fallback: umumkan "high" bila ada release HIGH mata uang sama dalam ±20 menit.
                tight_candidates = [
                    ev
                    for ev, ev_dt, _ev_tokens in candidates
                    if (ev.get("impact") or "").lower() == "high"
                    and ev_dt is not None
                    and abs((ev_dt - check_time).total_seconds()) <= 1200
                ]
                if tight_candidates:
                    priors[idx] = "high"
        return priors

    def _is_potentially_relevant(self, title: Optional[str], summary: Optional[str]) -> bool:
        text = f"{title or ''} {summary or ''}".strip()
        if not text:
            return False

        # 1. Urgent/breaking headlines always relevant (H-3)
        if _URGENT_RE.search(text):
            return True

        # 1.1 Geopolitical Hotspot + Leader combination (e.g. Trump + Iran, Putin + Xi)
        if _LEADERS_RE.search(text) and _HOTSPOTS_RE.search(text):
            return True

        # 1.2 High-level diplomatic summits, accords, and strategic talks
        if _DIPLOMACY_RE.search(text):
            return True

        # 1.3 Japan FX / intervention watch without false-matching non-macro Japan articles
        if _JAPAN_RE.search(text) and _JAPAN_FX_RE.search(text):
            return True

        for patterns in CURRENCY_PATTERNS.values():
            if any(p.search(text) for p in patterns):
                return True
        if _HIGH_IMPACT_RE.search(text):
            return True

        return bool(_GENERIC_MACRO_RE.search(text))

    async def _get_recent_classified_titles(self, session: Any, hours: int = 12) -> list[str]:
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return []
        now = clock.now()
        since = now - timedelta(hours=hours)
        return await macro_port.get_recent_classified_news_titles(since=since, end_time=now)


MacroContextMixin = MacroContextComponent
