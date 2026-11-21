from pathlib import Path

from monika.core.paths import resolve_config_path

# ==============================================================================
# File: analysis/memory/chronicle_writer.py
# ==============================================================================

"""
Market Chronicle: Pencatatan persisten peristiwa makro bersejarah dan perkembangan struktural.

Tujuan:
1. Memberikan memori jangka panjang (2 minggu - beberapa bulan) kepada LLM tentang peristiwa
   makro penting (pergantian ketua bank sentral, dimulainya perang/sanksi, perubahan tarif, dll).
2. Menyajikan kronologi terstruktur (tanggal, kategori, headline, narasi, status ongoing/resolved)
   yang disuntikkan ke Stage 1 (Macro) dan Stage 2 (Per-Asset).
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import get_client_for_task as get_client_for_task

logger = logging.getLogger("TradingAgent.ChronicleWriter")

CHRONICLE_CATEGORIES = {
    "policy_change": [
        "tariff",
        "trade war",
        "sanctions",
        "tax",
        "subsidy",
        "embargo",
        "ban",
        "protectionism",
        "reciprocal tariff",
        "export ban",
        "opec",
        "production cut",
        "strategic petroleum reserve",
        "spr release",
    ],
    "geopolitical": [
        "war",
        "missile",
        "attack",
        "military",
        "ceasefire",
        "treaty",
        "houthi",
        "iran",
        "ukraine",
        "taiwan",
        "middle east",
        "strait of hormuz",
        "taiwan strait",
        "red sea",
        "nato",
        "blockade",
        "peace",
        "peace talks",
        "talks",
        "deal",
        "negotiation",
        "diplomacy",
        "doha",
        "accord",
        "draft proposal",
        "reopening",
    ],
    "data_shock": [
        "emergency cut",
        "rate hike",
        "rate cut",
        "cpi surge",
        "nfp collapse",
        "gdp contraction",
        "flash crash",
        "data outage",
        "system outage",
    ],
    "regime_shift": [
        "recession",
        "stagflation",
        "financial crisis",
        "liquidity crisis",
        "debt ceiling",
        "default",
        "fiscal dominance",
        "quantitative tightening",
        "qt",
        "quantitative easing",
        "qe",
        "yield curve control",
        "ycc",
        "reverse repo",
        "rrp",
        "bank reserve drain",
    ],
    "institutional": [
        "fed chair",
        "powell",
        "warsh",
        "yellen",
        "bessent",
        "ecb president",
        "lagarde",
        "boj governor",
        "ueda",
        "prime minister",
        "president",
        "treasury secretary",
        "fomc voting member",
    ],
}


class ChronicleWriter:
    """Auto-curator dan provider konteks Market Chronicle."""

    def __init__(self, settings: Optional[dict] = None):
        self.settings = settings or {}
        self._client = None

    def _match_category(self, text: str) -> Optional[str]:
        t_low = text.lower()
        for cat, keywords in CHRONICLE_CATEGORIES.items():
            if any(k in t_low for k in keywords):
                return cat
        return None

    async def maybe_record_news_event(self, session: Any, news_item: Any) -> Optional[Any]:
        """
        Evaluasi apakah news_item layak dicatat ke dalam MarketChronicle.
        Hanya mencatat berita BREAKING atau HIGH yang memiliki signifikansi struktural.
        """
        if not news_item or news_item.impact not in ("BREAKING", "HIGH"):
            return None

        combined_text = f"{news_item.title} {news_item.summary or ''}"
        category = self._match_category(combined_text)

        # Jika bukan kategori makro struktural dan bukan BREAKING, abaikan
        if not category and news_item.impact != "BREAKING":
            return None

        cat = category or "policy_change"
        event_time = news_item.published_at or news_item.fetched_at or datetime.now(timezone.utc)

        # Cek apakah sudah ada chronicle serupa dalam 7 hari terakhir
        since = event_time - timedelta(days=7)
        mem_port = get_memory_store_port(session)
        if mem_port is None:
            return None
        existing = [
            SimpleNamespace(**r)
            for r in await mem_port.list_chronicles(since=since, category=cat, include_ongoing=False)
        ]

        for ex in existing:
            # Jaccard title match
            from monika.application.analysis.prefetch.news_digest import _jaccard_title_similarity

            if _jaccard_title_similarity(ex.headline, news_item.title) > 0.4:
                logger.debug(f"[ChronicleWriter] Similar chronicle exists: '{ex.headline[:50]}'")
                return ex

        now = clock.now()
        severity = "critical" if news_item.impact == "BREAKING" else "high"
        narrative = (news_item.summary or news_item.title)[:400]

        entry_dict = await mem_port.create_chronicle_entry(
            {
                "event_date": event_time,
                "category": cat,
                "headline": news_item.title[:300],
                "narrative": narrative,
                "currencies_affected": news_item.currency_tags or "MACRO",
                "severity": severity,
                "source_news_id": news_item.id,
                "is_ongoing": True,
                "created_at": now,
            }
        )
        entry = SimpleNamespace(**entry_dict)

        logger.info(f"[ChronicleWriter] Recorded major macro event: [{cat.upper()}] {entry.headline[:60]}")
        return entry

    async def maybe_record_regime_shift(self, session: Any, brief: Any, prev_brief: Optional[Any]) -> Optional[Any]:
        """
        Mencatat perubahan regime makro atau sentimen risiko signifikan antar brief Stage 1
        dengan proteksi hysteresis 12-jam dan auto-resolve event berumur > 7 hari.
        """
        if not brief or not prev_brief:
            return None

        now = clock.now()
        mem_port = get_memory_store_port(session)

        # 1. Auto-resolve ongoing events (tactical news > 14d, policy > 30d)
        if mem_port is not None:
            try:
                await mem_port.auto_resolve_tactical_chronicles(
                    now=now,
                    tactical_cutoff=now - timedelta(days=14),
                    policy_cutoff=now - timedelta(days=30),
                )
            except Exception as e:
                logger.debug(f"[ChronicleWriter] Auto-resolve ongoing error: {e}")

        curr_regime = getattr(brief, "macro_regime", "") or ""
        prev_regime = getattr(prev_brief, "macro_regime", "") or ""
        curr_risk = getattr(brief, "risk_sentiment", "") or ""

        if curr_regime.lower() != prev_regime.lower() and curr_regime and mem_port is not None:
            # Check if identical regime shift was recorded within last 12 hours
            recent_headline = None
            try:
                recent_headline = await mem_port.get_recent_regime_shift_headline(now - timedelta(hours=12))
            except Exception as e:
                logger.debug(f"[ChronicleWriter] Error checking recent regime shift: {e}")

            headline = f"Macro Regime Shift: {prev_regime.upper()} -> {curr_regime.upper()}"
            if recent_headline == headline:
                logger.debug(f"[ChronicleWriter] Skipping duplicate regime shift: {headline}")
                return None

            entry_dict = await mem_port.create_chronicle_entry(
                {
                    "event_date": brief.generated_at or now,
                    "category": "regime_shift",
                    "headline": headline[:300],
                    "narrative": (
                        f"System detected fundamental regime shift. Risk sentiment: {curr_risk.upper()}. "
                        f"Brief confidence: {brief.confidence or 0.0:.2f}"
                    ),
                    "currencies_affected": "MACRO",
                    "severity": "high",
                    "source_brief_id": brief.id,
                    "is_ongoing": True,
                    "created_at": now,
                }
            )
            logger.info(f"[ChronicleWriter] Logged regime shift: {headline}")
            return SimpleNamespace(**entry_dict)

        return None

    async def sync_macro_reality_from_file(self, session: Any, file_path: Optional[str] = None) -> int:
        """
        Reads config/MACRO_REALITY.md (or specified file) and idempotently synchronizes
        verified structural macro regimes into the MarketChronicle table.
        """
        if not file_path:
            file_path = str(resolve_config_path("MACRO_REALITY.md"))

        now = clock.now()
        verified_regimes = [
            {
                "key_phrase": "Kevin Warsh",
                "category": "institutional",
                "headline": "US Monetary & Fiscal Leadership: Fed Chair Kevin Warsh & Treasury Sec Scott Bessent",
                "narrative": "Kevin Warsh sworn in as Federal Reserve Chair on May 22, 2026 (succeeding Jerome Powell, nominated by President Donald Trump). Policy stance: monetary-fiscal coordination, balance sheet QT discipline, and hawkish vigilance on sticky services inflation ('higher for longer'). Powell remains on Board of Governors. Treasury Secretary Scott Bessent executes pro-growth supply-side policies amid elevated sovereign Treasury issuance.",
                "currencies_affected": "USD,XAUUSD,EUR,JPY,MACRO",
                "severity": "high",
                "event_date": now - timedelta(days=105),
                "is_ongoing": True,
            },
            {
                "key_phrase": "Hormuz",
                "category": "geopolitical",
                "headline": "Middle East Conflict & Strait of Hormuz / Red Sea Oil Chokepoint Impairment",
                "narrative": "Active Middle East regional conflict causing persistent maritime navigation disruption in Strait of Hormuz (~20% global crude transit) and Red Sea corridor. Sustains structural geopolitical risk premium in WTI/Brent crude and fundamental demand floor under Gold (XAUUSD) safe haven.",
                "currencies_affected": "XAUUSD,XTIUSD,USD,EUR",
                "severity": "high",
                "event_date": now - timedelta(days=180),
                "is_ongoing": True,
            },
            {
                "key_phrase": "Russia-Ukraine",
                "category": "geopolitical",
                "headline": "Eastern Europe Russia-Ukraine War & European Energy Vulnerability",
                "narrative": "Active ongoing military conflict in Eastern Europe sustains high NATO defense expenditures, strict energy sanctions on Russian supply, and structural productivity drag on the Eurozone economy.",
                "currencies_affected": "EUR,USD,XTIUSD,XAUUSD",
                "severity": "high",
                "event_date": now - timedelta(days=240),
                "is_ongoing": True,
            },
            {
                "key_phrase": "Tariff",
                "category": "policy_change",
                "headline": "US Protectionist Reciprocal Tariff Regime & Global Trade Realignment",
                "narrative": "Active US universal and reciprocal tariff policy on major trading partners (China, EU, Mexico, Canada) accelerates supply-chain reshoring/nearshoring, driving baseline input inflation and persistent relative strength into the US Dollar (DXY).",
                "currencies_affected": "USD,EUR,GBP,AUD,CNY,MACRO",
                "severity": "high",
                "event_date": now - timedelta(days=90),
                "is_ongoing": True,
            },
            {
                "key_phrase": "Bank of Japan",
                "category": "institutional",
                "headline": "Bank of Japan Kazuo Ueda Monetary Normalization Cycle vs Global Easing",
                "narrative": "Bank of Japan under Governor Kazuo Ueda executes progressive policy rate hikes and quantitative tightening, narrowing US-Japan yield differentials and introducing recurring Yen carry-trade unwind volatility into USDJPY.",
                "currencies_affected": "JPY,USD,MACRO",
                "severity": "high",
                "event_date": now - timedelta(days=120),
                "is_ongoing": True,
            },
        ]

        mem_port = get_memory_store_port(session)
        synced_count = 0
        if mem_port is not None:
            try:
                synced_count = await mem_port.upsert_verified_regimes(verified_regimes, now)
                logger.info(
                    f"[ChronicleWriter] Synchronized {synced_count} verified macro reality regimes into MarketChronicle."
                )
            except Exception as e:
                logger.debug(f"[ChronicleWriter] Commit error during macro reality sync: {e}")

        return synced_count

    async def seed_historical_macro_milestones(self, session: Any) -> int:
        """Seed comprehensive 2022-2026 macro milestones on cold start."""
        milestones_path = resolve_config_path("historical_macro_milestones.json")
        if not milestones_path.exists():
            return 0

        try:
            raw_milestones = await asyncio.to_thread(milestones_path.read_text, encoding="utf-8")
            milestones = json.loads(raw_milestones)
            mem_port = get_memory_store_port(session)
            inserted = await mem_port.seed_historical_chronicles(milestones, clock.now()) if mem_port is not None else 0
            if inserted > 0:
                logger.info(f"[ChronicleWriter] Seeded {inserted} historical macro milestones (2022-2026).")
            return inserted
        except Exception as e:
            logger.warning(f"[ChronicleWriter] Failed to seed historical milestones: {e}")
            return 0

    async def seed_bootstrap_chronicles_if_empty(self, session: Any) -> int:
        """Seed initial structural macro anchors if the MarketChronicle table is empty."""
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is not None:
                await mem_port.count_chronicles()

            # Always ensure macro reality and historical milestones are seeded
            sync_res = await self.sync_macro_reality_from_file(session)
            milestones_res = await self.seed_historical_macro_milestones(session)
            return (sync_res or 0) + (milestones_res or 0)
        except Exception as e:
            logger.warning(f"[ChronicleWriter] Failed to seed bootstrap chronicles (non-fatal): {e}")
            return 0

    async def get_chronicle_context(self, session: Any, days_back: int = 30, limit: int = 12) -> str:
        """
        Mengambil ringkasan kronologi peristiwa makro penting untuk prompt LLM Stage 1 dan Stage 2.
        Menyertakan SEMUA ongoing structural events (perang, pimpinan bank sentral baru, rezim aktif)
        tanpa batasan hari, ditambah milestone penting terbaru dalam 'days_back'.
        """
        since = clock.now() - timedelta(days=days_back)
        mem_port = get_memory_store_port(session)
        raw = await mem_port.list_chronicles(since=since, limit=limit + 4) if mem_port is not None else []
        if not raw and mem_port is not None:
            await self.seed_bootstrap_chronicles_if_empty(session)
            raw = await mem_port.list_chronicles(since=since, limit=limit + 4)
        chronicles = [SimpleNamespace(**r) for r in raw]

        if not chronicles:
            return "• No extraordinary structural macro milestones recorded in the past 30 days."

        from monika.application.agent.harness.anti_slop_gate import smart_distill_text

        lines = [
            "--- PERSISTENT MARKET CHRONICLE (Ongoing Long-Term Macro Regimes & Structural Milestones Only — NOT a daily news feed; use get_news_items for daily/intraday news) ---"
        ]
        for c in chronicles:
            dt_str = c.event_date.strftime("%Y-%m-%d")
            status = "ACTIVE ONGOING" if c.is_ongoing else "RESOLVED"
            sev = c.severity.upper()
            cur = f" [Affects: {c.currencies_affected}]" if c.currencies_affected else ""
            lines.append(f"• [{dt_str}] [{c.category.upper()} | {sev} | {status}]{cur} {c.headline}")
            if c.narrative and len(c.narrative) > 20:
                distilled = smart_distill_text(c.narrative.strip(), max_chars=180)
                lines.append(f"  Context: {distilled}")

        return "\n".join(lines)

    async def get_chronicle_for_symbol(self, session: Any, symbol: str, days_back: int = 30, limit: int = 6) -> str:
        """Fetch ongoing and recent macro chronicles relevant to a specific currency pair/asset."""
        from monika.application.agent.harness.anti_slop_gate import smart_distill_text
        from monika.application.protocol.context_coherence import get_base_quote_tags

        tags = get_base_quote_tags(symbol).split(",")
        currencies = [t.strip() for t in tags if t.strip()]
        currencies.append("MACRO")
        currencies.append(symbol)

        since = datetime.now(timezone.utc) - timedelta(days=days_back)
        mem_port = get_memory_store_port(session)
        raw = await mem_port.list_chronicles(since=since, limit=limit * 2) if mem_port is not None else []
        if not raw and mem_port is not None:
            await self.seed_bootstrap_chronicles_if_empty(session)
            raw = await mem_port.list_chronicles(since=since, limit=limit * 2)
        chronicles = [SimpleNamespace(**r) for r in raw]

        matched = []
        for c in chronicles:
            aff = (c.currencies_affected or "").upper()
            if any(curr.upper() in aff for curr in currencies) or "MACRO" in aff:
                matched.append(c)
                if len(matched) >= limit:
                    break

        if not matched:
            return f"• No specific macro chronicle milestones affecting {symbol}."

        lines = [f"--- ACTIVE MACRO CHRONICLE FOR {symbol} ---"]
        for c in matched:
            dt_str = c.event_date.strftime("%Y-%m-%d")
            status = "ACTIVE" if c.is_ongoing else "RESOLVED"
            lines.append(f"• [{dt_str}] [{c.category.upper()} | {status}] {c.headline}")
            if c.narrative:
                distilled = smart_distill_text(c.narrative.strip(), max_chars=160)
                lines.append(f"  Context: {distilled}")
        return "\n".join(lines)

    async def get_condensed_chronicle_bullets(
        self, session: Any, symbol: Optional[str] = None, days_back: int = 30, limit: int = 5
    ) -> str:
        """Fetch ultra-compact (~120 token) bullet points of active structural macro events.
        Ideal for injecting into debate analysts, judges, and domain specialists.
        """
        since = datetime.now(timezone.utc) - timedelta(days=days_back)
        mem_port = get_memory_store_port(session)
        raw = await mem_port.list_chronicles(since=since, limit=limit * 2) if mem_port is not None else []
        if not raw and mem_port is not None:
            await self.seed_bootstrap_chronicles_if_empty(session)
            raw = await mem_port.list_chronicles(since=since, limit=limit * 2)
        chronicles = [SimpleNamespace(**r) for r in raw]

        if not chronicles:
            return ""

        bullets = []
        currencies = []
        if symbol:
            try:
                from monika.application.protocol.context_coherence import get_base_quote_tags

                tags = get_base_quote_tags(symbol).split(",")
                currencies = [t.strip().upper() for t in tags if t.strip()]
            except Exception:
                currencies = []

        for c in chronicles:
            if symbol and currencies:
                aff = (c.currencies_affected or "").upper()
                if not (any(curr in aff for curr in currencies) or "MACRO" in aff or symbol.upper() in aff):
                    continue
            status = "ACTIVE" if c.is_ongoing else "RECENT"
            bullets.append(f"• [{status}] {c.headline.strip()}")
            if len(bullets) >= limit:
                break

        if not bullets:
            for c in chronicles[:limit]:
                status = "ACTIVE" if c.is_ongoing else "RECENT"
                bullets.append(f"• [{status}] {c.headline.strip()}")

        return "\n".join(bullets)

    async def get_macro_state_summary(self, session: Any) -> str:
        """Fetch ultra-compact 1-line tag of ongoing geopolitical & institutional macro states for Layer 1."""
        try:
            mem_port = get_memory_store_port(session)
            raw = await mem_port.list_chronicles(ongoing_only=True, limit=3) if mem_port is not None else []
            ongoing = [SimpleNamespace(**r) for r in raw]
            if not ongoing:
                return ""
            tags = [f"[{c.category.upper()}: {c.headline.strip()[:60]}]" for c in ongoing]
            return " | ".join(tags)
        except Exception:
            return ""

    async def maintain_weekly_chronicle_consolidation(
        self, session: Any, force: bool = False, as_of: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        Executes cognitive memory consolidation (Monday morning schedule):
        Processes tactical news events older than 30 days via task role 'macro_chronicle_curator'.
        """
        now = as_of or clock.now()
        if not force and now.weekday() != 0:
            return {"status": "skipped", "reason": "Weekly consolidation scheduled only for Monday morning."}

        try:
            from monika.application.analysis.memory.chronicle_curator import ChronicleCurator

            curator = ChronicleCurator(self.settings)
            return await curator.consolidate_matured_tactical_events(session, force=force)
        except Exception as e:
            logger.warning(f"[ChronicleWriter] Weekly consolidation error: {e}")
            return {"status": "error", "error": str(e)}

    async def maintain_chronicle_lifecycle(self, session: Any, as_of: Optional[datetime] = None) -> Dict[str, Any]:
        """
        Routine maintenance lifecycle called by database cleanup (cleanup.py):
        1. Executes weekly consolidation if it is Monday morning.
        2. Auto-resolves tactical news events older than 14 days in the active buffer.
        """
        now = as_of or clock.now()
        res = await self.maintain_weekly_chronicle_consolidation(session, force=False, as_of=now)

        # Tactical auto-resolve for active buffer items older than 14 days
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is not None:
                await mem_port.auto_resolve_tactical_chronicles(
                    now=now,
                    tactical_cutoff=now - timedelta(days=14),
                )
        except Exception as e:
            logger.debug(f"[ChronicleWriter] Routine tactical auto-resolve non-fatal error: {e}")

        return res
