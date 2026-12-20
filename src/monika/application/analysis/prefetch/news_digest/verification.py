# ==============================================================================
# File: application/analysis/prefetch/news_digest/verification.py
# ==============================================================================

"""
Second-pass verification, breaking news cross-checks, calendar corroboration, and metrics tracking.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.primitives.clock import ensure_utc
from monika.domain.market.news_impact_keywords import SHOCK_KEYWORDS
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.application.analysis.prefetch.news_digest.base import (
    logger,
)
from monika.application.analysis.prefetch.news_digest.constants import (
    NON_BREAKING_TITLE_PATTERN,
    _SENTIMENT_SET,
)
from monika.application.analysis.prefetch.news_digest.helpers import (
    _is_zero_based_series,
    _jaccard_similarity_from_tokens,
    _resolve_item_index,
    _tokenize_title_for_jaccard,
)

from monika.application.analysis.prefetch.news_digest.verification_escalation import (
    NEWS_BOUNDARY_CALIBRATION_SYSTEM_PROMPT as NEWS_BOUNDARY_CALIBRATION_SYSTEM_PROMPT,
    NEWS_ESCALATION_SYSTEM_PROMPT as NEWS_ESCALATION_SYSTEM_PROMPT,
    _NewsClassificationEscalationComponent,
)


class NewsClassificationVerificationComponent(_NewsClassificationEscalationComponent):
    """Mixin providing classification verification, boundary cross-checks, and metrics."""

    async def _validate_classification_batch(
        self,
        session: Any,
        result: list | dict,
        batch: list,
        now_utc: datetime,
        seen_breaking_titles: list,
        global_breaking_budget: dict,
        calendar_priors: dict,
    ) -> list:
        """Validate and correct classification results."""
        if not result:
            return []
        if isinstance(result, dict):
            result = (
                result.get("items")
                or result.get("results")
                or result.get("data")
                or result.get("classifications")
                or [result]
            )
        if not isinstance(result, list):
            return []

        validated = []
        breaking_indices = set()
        resolved_batch_indices = set()
        seen_high_titles: list[str] = []
        is_zero_based = _is_zero_based_series(result, len(batch))

        for item_result in result:
            if not isinstance(item_result, dict):
                continue
            idx = _resolve_item_index(item_result, batch, is_zero_based=is_zero_based)
            if idx is None or idx in resolved_batch_indices:
                continue
            resolved_batch_indices.add(idx)
            item_result["index"] = idx + 1
            news_item = batch[idx]
            impact = item_result.get("impact", "MEDIUM")
            if impact not in ("BREAKING", "HIGH", "MEDIUM", "LOW", "NONE"):
                impact = "MEDIUM"
            item_result["impact"] = impact
            mag = item_result.get("surprise_magnitude", "none")

            # === NEW: hard calendar-based cap (deterministic, cannot be bypassed by LLM) ===
            calendar_prior = calendar_priors.get(idx + 1)
            if calendar_prior:
                IMPACT_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "BREAKING": 4}
                CALENDAR_CAP = {"high": "BREAKING", "medium": "HIGH", "low": "MEDIUM"}
                cap = CALENDAR_CAP.get(calendar_prior)
                if cap and IMPACT_RANK.get(impact, 0) > IMPACT_RANK.get(cap, 4):
                    item_result["_downgraded_reason"] = f"calendar_impact_rating={calendar_prior} caps at {cap}"
                    impact = cap
                    item_result["impact"] = cap
                # also enforce a FLOOR: don't let LLM under-classify a HIGH-rated calendar event to LOW/NONE
                CALENDAR_FLOOR = {"high": "MEDIUM"}  # conservative floor, avoid over-forcing
                floor = CALENDAR_FLOOR.get(calendar_prior)
                if floor and IMPACT_RANK.get(impact, 0) < IMPACT_RANK.get(floor, 0):
                    item_result["_upgraded_reason"] = f"calendar_impact_rating={calendar_prior} floors at {floor}"
                    impact = floor
                    item_result["impact"] = floor
            # === existing magnitude/confidence/duplicate/budget checks continue unchanged below ===
            title_summary = f"{news_item.title or ''} {news_item.summary or ''}".lower()
            is_non_data_shock = any(w in title_summary for w in SHOCK_KEYWORDS) or any(
                w in title_summary
                for w in (
                    "emergency rate",
                    "rate cut",
                    "rate hike",
                    "war",
                    "invasion",
                    "missile",
                    "sanction",
                    "ban",
                    "default",
                    "halted",
                    "crisis",
                    "tariff",
                    "black swan",
                )
            )

            if impact == "BREAKING" and mag not in ("large", "moderate") and not is_non_data_shock:
                item_result["_downgraded_reason"] = f"magnitude={mag} not large/moderate (non-shock)"
                impact = "HIGH"
                item_result["impact"] = "HIGH"

            # Confidence-based safety downgrade
            confidence = item_result.get("confidence", 1.0)
            DOWNGRADE_MAP = {"BREAKING": "HIGH", "HIGH": "MEDIUM", "MEDIUM": "LOW"}
            if confidence is not None and confidence < 0.6 and impact in DOWNGRADE_MAP:
                downgraded = DOWNGRADE_MAP[impact]
                item_result["_confidence_downgrade"] = f"{impact}->{downgraded} (confidence={confidence:.2f})"
                impact = downgraded
                item_result["impact"] = downgraded

            # Hard validation: BREAKING requires TIME-IN-SYSTEM < 120 minutes
            if impact == "BREAKING" and news_item.fetched_at:
                f_at = ensure_utc(news_item.fetched_at)
                time_in_system = (now_utc - f_at).total_seconds() / 60 if f_at else 0
                if time_in_system > 120:
                    impact = "MEDIUM"
                    item_result["impact"] = "MEDIUM"
                    item_result["_downgraded_reason"] = f"time_in_system={time_in_system:.0f}min > 120"

            # Auto-tightening validation (reads both rate-anomaly & outcome-corroborated flags)
            if impact == "BREAKING":
                data_port = get_analysis_data_port(session)
                tighten_val = await data_port.get_system_config("news_auto_tighten") if data_port is not None else None
                outcome_tighten_val = (
                    await data_port.get_system_config("news_outcome_tighten") if data_port is not None else None
                )
                if tighten_val == "1" or outcome_tighten_val == "1":
                    is_shock = any(w in (news_item.title or "").lower() for w in SHOCK_KEYWORDS)
                    if not is_shock:
                        impact = "HIGH"
                        item_result["impact"] = "HIGH"
                        item_result["_downgraded_reason"] = "auto_tightening_active"

            # Cross-batch deduplication for BREAKING themes (duplicates -> MEDIUM, not HIGH)
            if impact == "BREAKING":
                is_duplicate = await self._is_duplicate_breaking_event(session, news_item, now_utc)
                if is_duplicate:
                    impact = "MEDIUM"
                    item_result["impact"] = "MEDIUM"
                    item_result["_downgraded_reason"] = "duplicate_breaking_in_db"
                else:
                    news_tok = _tokenize_title_for_jaccard(news_item.title or "")
                    is_similar_to_seen = any(
                        _jaccard_similarity_from_tokens(news_tok, _tokenize_title_for_jaccard(seen_title)) >= 0.5
                        for seen_title in seen_breaking_titles
                    )
                    if is_similar_to_seen:
                        impact = "MEDIUM"
                        item_result["impact"] = "MEDIUM"
                        item_result["_downgraded_reason"] = "cross_batch_dedup_jaccard"
                    else:
                        seen_breaking_titles.append(news_item.title or "")

            if impact == "BREAKING" and NON_BREAKING_TITLE_PATTERN.search(news_item.title or ""):
                impact = "MEDIUM"
                item_result["impact"] = "MEDIUM"
                item_result["_downgraded_reason"] = (
                    "non_breaking_title_pattern (opinion/analysis/preview/wrap detected in headline)"
                )

            # Hard validation: BREAKING max 2 per batch
            if impact == "BREAKING":
                if len(breaking_indices) >= 2:
                    impact = "HIGH"
                    item_result["impact"] = "HIGH"
                    item_result["_downgraded_reason"] = "max_breaking_per_batch_exceeded"
                elif global_breaking_budget["count"] >= global_breaking_budget["max"]:
                    impact = "HIGH"
                    item_result["impact"] = "HIGH"
                    item_result["_downgraded_reason"] = "global_breaking_budget_exceeded"
                else:
                    breaking_indices.add(idx)
                    global_breaking_budget["count"] += 1

            # Calendar cross-check
            if impact == "BREAKING":
                has_event = await self._cross_check_breaking_against_calendar(session, news_item, now_utc)
                if not has_event:
                    # Downgrade if no recent calendar event supports this breaking data release
                    # Unless it contains keywords indicative of shock or high confidence from LLM
                    is_shock = any(w in (news_item.title or "").lower() for w in SHOCK_KEYWORDS)
                    conf = float(item_result.get("confidence", 1.0) or 1.0)
                    if not is_shock and conf < 0.70:
                        impact = "HIGH"
                        item_result["impact"] = "HIGH"
                        item_result["_downgraded_reason"] = "no_calendar_event_low_conf"

            # Cross-check surprise magnitude for data releases (non-data shocks exempt)
            if impact == "BREAKING" and not is_non_data_shock and mag in ("large", "moderate"):
                kdp = item_result.get("key_data_point", "").strip()
                if not kdp:
                    impact = "HIGH"
                    item_result["impact"] = "HIGH"
                    item_result["_downgraded_reason"] = "missing_key_data_point_grounding"
                else:
                    magnitude_ok, mag_reason = await self._cross_check_breaking_surprise_magnitude(
                        session, news_item, now_utc
                    )
                    if not magnitude_ok:
                        impact = "HIGH"
                        item_result["impact"] = "HIGH"
                        item_result["_downgraded_reason"] = f"surprise_magnitude_check: {mag_reason}"

            # Deterministic HIGH quality guards (prevent commentary/wraps/duplicates polluting HIGH)
            if impact == "HIGH":
                if NON_BREAKING_TITLE_PATTERN.search(news_item.title or ""):
                    impact = "MEDIUM"
                    item_result["impact"] = "MEDIUM"
                    item_result["_downgraded_reason"] = "high_non_catalyst_title_pattern"
                else:
                    high_tok = _tokenize_title_for_jaccard(news_item.title or "")
                    is_dup_high = any(
                        _jaccard_similarity_from_tokens(high_tok, _tokenize_title_for_jaccard(seen_h)) >= 0.55
                        for seen_h in seen_high_titles
                    )
                    if is_dup_high:
                        impact = "MEDIUM"
                        item_result["impact"] = "MEDIUM"
                        item_result["_downgraded_reason"] = "high_cross_batch_dedup_jaccard"
                    else:
                        seen_high_titles.append(news_item.title or "")

            item_result["impact"] = impact

            # Validate currencies
            valid_currencies = {"USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "BTC", "NON"}
            currencies = [c for c in item_result.get("currencies", []) if c in valid_currencies]
            if not currencies:
                currencies = ["NON"]
            item_result["currencies"] = currencies

            # NEW: validasi sentiment terhadap taksonomi terkontrol
            sentiments = [s for s in item_result.get("sentiments", []) if s in _SENTIMENT_SET]
            item_result["sentiments"] = sentiments

            validated.append(item_result)

        return validated

    async def _is_duplicate_breaking_event(self, session: Any, news_item, now_utc: datetime) -> bool:
        """Check database for recent BREAKING news on the same theme."""
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return False

        check_time = ensure_utc(news_item.fetched_at) or now_utc
        since = check_time - timedelta(hours=4)

        # Get recent breaking news
        recent_breaking = await macro_port.get_recent_breaking_news_items(
            since=since, exclude_id=getattr(news_item, "id", None)
        )

        if not recent_breaking:
            return False

        FINANCIAL_COMMON_WORDS = {
            "market",
            "markets",
            "dollar",
            "rates",
            "report",
            "economic",
            "prices",
            "price",
            "yield",
            "yields",
            "today",
            "ahead",
            "after",
            "since",
            "about",
            "could",
            "would",
            "first",
            "month",
            "years",
            "daily",
            "weekly",
            "update",
        }
        title_lower = (news_item.title or "").lower()
        keywords = set(w for w in title_lower.split() if len(w) > 4 and w not in FINANCIAL_COMMON_WORDS)

        for rb in recent_breaking:
            rb_title = (rb.get("title") or "").lower()
            rb_keywords = set(w for w in rb_title.split() if len(w) > 4 and w not in FINANCIAL_COMMON_WORDS)

            # If they share 4 or more specific significant words, consider it a duplicate event
            overlap = keywords.intersection(rb_keywords)
            if len(overlap) >= 4:
                return True

        return False

    async def _cross_check_breaking_against_calendar(self, session: Any, news_item, now_utc: datetime) -> bool:
        """Check if there was a HIGH impact calendar event in the last 4 hours."""
        try:
            macro_port = get_macro_data_port(session)
            if macro_port is None:
                return False

            # Check window: 4 hours before fetched time
            check_time = ensure_utc(news_item.fetched_at) or now_utc
            since = check_time - timedelta(hours=4)

            currencies = []
            if getattr(news_item, "currency_tags", None):
                currencies = [c.strip().upper() for c in news_item.currency_tags.split(",") if c.strip()]
            elif getattr(news_item, "title", None):
                import re

                found = re.findall(r"\b(USD|EUR|GBP|JPY|AUD|CAD|CHF|NZD|XAU)\b", (news_item.title or "").upper())
                currencies = list(set(found))

            events = await macro_port.get_economic_calendar(
                start_time=since,
                end_time=check_time + timedelta(hours=1),
                currencies=currencies or None,
                impacts=["HIGH", "High", "high"],
                limit=1,
            )
            return len(events) > 0
        except Exception as e:
            logger.warning(f"Calendar cross-check failed (fail-closed): {e}")
            return False

    async def _cross_check_breaking_surprise_magnitude(
        self, session: Any, news_item, now_utc: datetime
    ) -> tuple[bool, str]:
        """Memvalidasi bahwa klasifikasi BREAKING untuk data release didukung oleh surprise_score
        aktual yang tersimpan di EconomicCalendar (bukan sekadar klaim LLM)."""
        try:
            macro_port = get_macro_data_port(session)
            if macro_port is None:
                return (False, "no_surprise_data_available_fail_closed")

            check_time = ensure_utc(news_item.fetched_at) or now_utc
            since = check_time - timedelta(hours=4)

            currencies = []
            if getattr(news_item, "currency_tags", None):
                currencies = [c.strip().upper() for c in news_item.currency_tags.split(",") if c.strip()]
            elif getattr(news_item, "title", None):
                import re

                found = re.findall(r"\b(USD|EUR|GBP|JPY|AUD|CAD|CHF|NZD|XAU)\b", (news_item.title or "").upper())
                currencies = list(set(found))

            events = await macro_port.get_economic_calendar(
                start_time=since,
                end_time=check_time + timedelta(hours=1),
                currencies=currencies or None,
                impacts=["high", "High", "HIGH"],
                has_surprise=True,
                limit=3,
                desc_order=True,
            )
            if not events:
                return (False, "no_surprise_data_available_fail_closed")
            max_abs_surprise = max(abs(e.get("surprise_score") or 0.0) for e in events)
            MIN_SURPRISE_FOR_BREAKING = 15.0  # tinjau ulang periodik via compute_news_classification_calibration

            from monika.application.analysis.calculators.economic_surprise import _parse_numeric

            # Check relative score (>= 15.0) AND indicator-specific absolute thresholds
            has_major_surprise = False
            for e in events:
                if abs(e.get("surprise_score") or 0.0) >= MIN_SURPRISE_FOR_BREAKING:
                    has_major_surprise = True
                    break
                act_v = _parse_numeric(e.get("actual"))
                fc_v = _parse_numeric(e.get("forecast"))
                if act_v is not None and fc_v is not None:
                    name_l = (e.get("event_name") or "").lower()
                    diff = abs(act_v - fc_v)
                    # Interest Rate decision: 15 bps (0.15%)
                    if any(k in name_l for k in ("rate", "fed funds", "refinancing", "cash rate")) and diff >= 0.15:
                        has_major_surprise = True
                        break
                    # CPI / PCE / Inflation: 0.20%
                    if any(k in name_l for k in ("cpi", "pce", "inflation", "ppi")) and diff >= 0.20:
                        has_major_surprise = True
                        break
                    # NFP / Payrolls: 30K
                    if any(k in name_l for k in ("nonfarm", "payroll", "employment change")) and (
                        diff >= 30000 or (diff >= 30.0 and act_v < 1000)
                    ):
                        has_major_surprise = True
                        break
                    # Unemployment Rate: 0.20%
                    if "unemployment" in name_l and diff >= 0.20:
                        has_major_surprise = True
                        break

            if not has_major_surprise:
                return (
                    False,
                    f"surprise_score={max_abs_surprise:.1f} and indicator values below absolute BREAKING thresholds",
                )
            return (True, f"surprise confirms BREAKING magnitude (score={max_abs_surprise:.1f})")
        except Exception as e:
            logger.warning(f"Surprise magnitude cross-check failed (fail-closed): {e}")
            return (False, "check_failed_fail_closed")

    async def _track_classification_metrics(self, session: Any, classified_items: list):
        data_port = get_analysis_data_port(session)
        impact_dist = {"BREAKING": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "NONE": 0}
        for item in classified_items:
            impact = getattr(item, "impact", "NONE") or "NONE"
            impact_dist[impact] = impact_dist.get(impact, 0) + 1
        total = sum(impact_dist.values())
        breaking_pct = impact_dist["BREAKING"] / total * 100 if total > 0 else 0
        if breaking_pct > 20:
            logger.warning(f"[NewsClassification] RATE ANOMALY: {breaking_pct:.0f}% item BREAKING (ambang: 20%).")
            try:
                from monika.application.analytics.news_classification_tracker import (
                    compute_news_classification_calibration,
                )

                calib = await compute_news_classification_calibration(session, days_back=3)
                breaking_stats = calib.get("by_impact", {}).get("BREAKING", {})
                match_rate = breaking_stats.get("match_rate_pct", 100)
                sample = breaking_stats.get("total", 0)
                # Hanya auto-tighten kalau ADA bukti outcome bahwa BREAKING beneran sering
                # tidak match pergerakan harga nyata — bukan cuma karena hari ini banyak berita.
                should_tighten = sample < 5 or match_rate < 45
                new_val = "1" if should_tighten else "0"
                if data_port is not None:
                    await data_port.set_system_config("news_outcome_tighten", new_val)
                logger.warning(
                    f"[NewsClassification] Rate anomaly {'DIKONFIRMASI' if should_tighten else 'DITOLAK'} oleh outcome "
                    f"(3d BREAKING match_rate={match_rate}% dari {sample} sampel). news_outcome_tighten={new_val}"
                )
            except Exception as e:
                logger.debug(f"Outcome-corroborated anomaly check gagal, fallback ke rate-only: {e}")
        import json

        hour_key = f"news_cls_dist_{clock.now().strftime('%Y%m%d_%H')}"
        if data_port is not None:
            existing = await data_port.get_system_config(hour_key)
            if not existing:
                await data_port.set_system_config(
                    hour_key, json.dumps({**impact_dist, "breaking_pct": round(breaking_pct, 1)})
                )


NewsClassificationVerificationMixin = NewsClassificationVerificationComponent
