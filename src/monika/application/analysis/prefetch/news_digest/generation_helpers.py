"""News digest cache, metadata, and consistency reconciliation helpers."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

import monika.core.primitives.clock as clock
from monika.application.analysis.prefetch.news_digest.base import (
    _NewsDigestBase,
    logger,
)
from monika.application.analysis.prefetch.news_digest.constants import (
    DIGEST_CONSISTENCY_SCHEMA,
)
from monika.application.analysis.prefetch.news_digest.helpers import (
    _has_cot_or_prompt_leakage,
    _normalize_contradictions,
)
from monika.application.analysis.prefetch.news_digest.reconciliation import (
    apply_surgical_digest_patches,
    build_numbered_editable_digest,
    select_unresolved_contradictions,
)
from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.runtime_ports import get_client_for_task, resolve_effective_max_tokens

NEWS_DIGEST_VERIFIER_SYSTEM_PROMPT = """=== MONIKA NEWS DIGEST CONSISTENCY VERIFIER ===
You are an editorial reviewer evaluating trading news digests for internal consistency, factual coherence, and contradictory claims across macro and currency-specific sections.
Identify any glaring logical contradictions or conflicting market bias statements that would compromise trading decisions."""

RECONCILE_DIGEST_SYSTEM_PROMPT = """=== MONIKA NEWS DIGEST CONTRADICTION RECONCILER ===
You are an authoritative macroeconomic editorial arbitrator resolving material internal contradictions within trading news digests.
Evaluate conflicting claims strictly against evidence grounded in the digest (favoring more recent, more concrete, and quantifiably sourced facts).
Emit ONLY a concise JSON patch editing defeated contradictory sentences; never rewrite the full digest and never invent numbers."""


class _NewsDigestGenerationHelpersComponent(_NewsDigestBase):
    async def _should_use_cache(self, session: Any, cache_hours: float) -> tuple[bool, Optional[str]]:
        """Determine if existing digest is still valid."""
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return False, None

        now = clock.now()
        since = now - timedelta(hours=cache_hours)
        digest = await macro_port.get_latest_news_digest_row(since=since, end_time=now)

        if not digest:
            return False, None

        digest_gen_at = digest.get("generated_at")
        # Check if any BREAKING news arrived after digest was generated
        if digest_gen_at is not None:
            breaking_items = await macro_port.get_news_items_window(
                start_time=digest_gen_at + timedelta(microseconds=1),
                impacts=["BREAKING"],
                limit=1,
            )
            if breaking_items:
                logger.info(
                    f'Cache invalidated: BREAKING news "{breaking_items[0].get("title", "")[:50]}" arrived after digest generation'
                )
                return False, None

            high_count_after = await macro_port.count_news_items_by_impact(after_time=digest_gen_at, impact="HIGH")
        else:
            high_count_after = 0
        if high_count_after >= 3:
            logger.info(
                f"Cache invalidated: {high_count_after} item HIGH-impact masuk sejak digest dibuat (akumulasi signifikan)"
            )
            return False, None

        return True, digest.get("digest_text")

    def _compute_quick_priced_in(self, news_items: Sequence[Any] | list, theme_counts: dict) -> dict:
        """Quick computation of priced-in signals from news saturation."""
        high_saturation_themes = {k: v for k, v in theme_counts.items() if v >= 5}
        moderate_themes = {k: v for k, v in theme_counts.items() if 2 <= v < 5}

        return {
            "high_saturation": list(high_saturation_themes.keys()),
            "moderate_saturation": list(moderate_themes.keys()),
            "saturation_risk": "HIGH"
            if len(high_saturation_themes) >= 2
            else "MEDIUM"
            if high_saturation_themes
            else "LOW",
        }

    async def _build_structured_metadata_dict(self, session: Any, all_significant: Sequence[Any] | list) -> dict:
        macro_port = get_macro_data_port(session)

        INTERNAL_TAGS = {"IRRELEVANT_PREFILTERED", "DUPLICATE_PREFILTERED", "IRRELEVANT", "DUPLICATE"}
        theme_counts = {}
        for item in all_significant:
            if item.sentiment:
                for sentiment in item.sentiment.split(","):
                    s = sentiment.strip()
                    if s and s not in INTERNAL_TAGS:
                        theme_counts[s] = theme_counts.get(s, 0) + 1
        top_themes = sorted(theme_counts.items(), key=lambda x: x[1], reverse=True)[:5]
        vix = await macro_port.get_latest_vix() if macro_port is not None else None
        dxy_rows = await macro_port.get_latest_dxy(limit=5) if macro_port is not None else []
        surprises = []
        for item in all_significant:
            if item.sentiment and "SURPRISE_" in item.sentiment:
                mag = [t.split("_")[1] for t in item.sentiment.split(",") if t.startswith("SURPRISE_")]
                if mag:
                    surprises.append({"title": item.title, "magnitude": mag[0]})
        key_data_points = [
            {"title": i.title[:100], "data": getattr(i, "key_data_point", "")}
            for i in all_significant
            if getattr(i, "key_data_point", None)
        ]

        now = clock.now()
        since_window = now - timedelta(hours=12)
        total_in_window = (
            await macro_port.count_news_items_by_impact(since=since_window, end_time=now)
            if macro_port is not None
            else len(all_significant)
        ) or len(all_significant)

        return {
            "generated_at": now.isoformat(),
            "items_in_window_total": total_in_window,
            "items_classified_high_medium": len(all_significant),
            "items_excluded_low_none": max(0, total_in_window - len(all_significant)),
            "items_analyzed": len(all_significant),
            "breaking_count": sum(1 for i in all_significant if i.impact == "BREAKING"),
            "breaking_headlines": [i.title for i in all_significant if i.impact == "BREAKING"],
            "high_count": sum(1 for i in all_significant if i.impact == "HIGH"),
            "key_economic_surprises": surprises,
            "key_data_points": key_data_points,
            "market_snapshot": {
                "vix": vix.get("close") if vix else None,
                "dxy_trend": (
                    "strengthening"
                    if len(dxy_rows) >= 2 and float(dxy_rows[0]["close"]) > float(dxy_rows[-1]["close"])
                    else "weakening"
                )
                if dxy_rows
                else None,
                "dominant_themes": [t[0] for t in top_themes[:3]],
                "theme_counts": dict(top_themes[:5]),
            },
            "priced_in_signal": self._compute_quick_priced_in(all_significant, theme_counts),
        }

    async def _build_structured_metadata(
        self, session: Any, all_significant: Sequence[Any] | list, *, metadata_dict: Optional[dict] = None
    ) -> str:
        """Build structured metadata block for agent consumption."""
        import json

        metadata = (
            metadata_dict
            if metadata_dict is not None
            else await self._build_structured_metadata_dict(session, all_significant)
        )
        return f"```digest_metadata\n{json.dumps(metadata, indent=2)}\n```\n\n"

    def _extract_prior_metadata(self, text: str) -> dict:
        import json

        try:
            if "```digest_metadata" in text:
                block = text.split("```digest_metadata")[1].split("```")[0]
                return json.loads(block)
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        return {}

    def _build_structured_delta(self, curr_meta: dict, prev_meta: dict) -> str:
        import json

        if not prev_meta:
            return "No previous digest state found. This is a baseline digest."

        delta = {"new_breaking_events": [], "theme_shifts": {}, "surprise_shifts": []}
        curr_breaking = set(curr_meta.get("breaking_headlines", []))
        prev_breaking = set(prev_meta.get("breaking_headlines", []))
        delta["new_breaking_events"] = list(curr_breaking - prev_breaking)

        curr_themes = curr_meta.get("market_snapshot", {}).get("theme_counts", {})
        prev_themes = prev_meta.get("market_snapshot", {}).get("theme_counts", {})
        all_themes = set(curr_themes.keys()) | set(prev_themes.keys())
        for th in all_themes:
            c = curr_themes.get(th, 0)
            p = prev_themes.get(th, 0)
            if c != p:
                delta["theme_shifts"][th] = f"{p} -> {c}"

        curr_surprises = {s["title"]: s["magnitude"] for s in curr_meta.get("key_economic_surprises", [])}
        prev_surprises = {s["title"]: s["magnitude"] for s in prev_meta.get("key_economic_surprises", [])}
        for title, mag in curr_surprises.items():
            if title not in prev_surprises:
                delta["surprise_shifts"].append(f"NEW Surprise: {title} ({mag})")

        return f"```digest_delta\n{json.dumps(delta, indent=2)}\n```\n"

    async def _build_currency_signals_summary(self, grouped_news: dict, target_currencies: list) -> str:
        IMPACT_WEIGHT = {"BREAKING": 3, "HIGH": 2, "MEDIUM": 1}
        lines = ["\n### CURRENCY SIGNAL SUMMARY (Structured, Impact-Weighted)\n"]
        lines.append("| Currency | Dominant Signal | Confidence | Weighted Score | Key Driver |")
        lines.append("|----------|----------------|------------|-----------------|------------|")
        for currency in target_currencies:
            items = grouped_news.get(currency, [])
            if not items:
                lines.append(f"| {currency} | NEUTRAL | - | 0 | No significant news |")
                continue
            bullish_weight = sum(
                IMPACT_WEIGHT.get(i.impact, 1) for i in items if i.sentiment and f"BULLISH_{currency}" in i.sentiment
            )
            bearish_weight = sum(
                IMPACT_WEIGHT.get(i.impact, 1) for i in items if i.sentiment and f"BEARISH_{currency}" in i.sentiment
            )
            net_weight = bullish_weight - bearish_weight
            has_breaking = any(getattr(i, "impact", None) == "BREAKING" for i in items)
            total_weight = bullish_weight + bearish_weight

            # Calibrated smoothing: guard against false divergence from single isolated items
            if len(items) < 2 and not has_breaking and total_weight < 3:
                signal, confidence = "MIXED/NEUTRAL", "LOW"
            elif bullish_weight >= bearish_weight * 1.4 and (bullish_weight - bearish_weight) >= 2:
                signal, confidence = "BULLISH", ("HIGH" if bullish_weight >= 6 else "MEDIUM")
            elif bearish_weight >= bullish_weight * 1.4 and (bearish_weight - bullish_weight) >= 2:
                signal, confidence = "BEARISH", ("HIGH" if bearish_weight >= 6 else "MEDIUM")
            else:
                signal, confidence = "MIXED/NEUTRAL", "LOW"

            key_item = max(items, key=lambda i: IMPACT_WEIGHT.get(str(getattr(i, "impact", "") or ""), 1))
            key_driver = (key_item.title[:50] + "...") if key_item.title else "No headline"
            lines.append(f"| {currency} | {signal} | {confidence} | {net_weight:+d} | {key_driver} |")
        return "\n".join(lines)

    @staticmethod
    def _build_consistency_gate_state(digest_text: str, max_chars: int = 12000) -> tuple[str, list[str]]:
        """Build a balanced, metadata-stripped state view plus deterministic red flags for gating."""
        red_flags: list[str] = []
        if "[UNVERIFIED_NUM]" in digest_text or "[UNVERIFIED_RANGE]" in digest_text:
            red_flags.append("unverified_num_present")
        leak = _has_cot_or_prompt_leakage(digest_text)
        if leak is not None:
            red_flags.append(leak)

        without_meta = re.sub(r"```digest_metadata\b.*?```\s*", "", digest_text, flags=re.DOTALL).strip()
        if len(without_meta) <= max_chars:
            return without_meta, red_flags

        sections = [
            s.strip()
            for s in re.split(r"(?=^###\s+|\*\*\[|\[PRICED-IN SUMMARY\])", without_meta, flags=re.MULTILINE)
            if s.strip()
        ]
        per_sec_cap = max(350, max_chars // max(1, len(sections)))
        parts: list[str] = []
        for sec in sections:
            if len(sec) > per_sec_cap:
                parts.append(sec[: per_sec_cap - 15].rstrip() + "\n[...]")
            else:
                parts.append(sec)
        return "\n\n".join(parts)[:max_chars], red_flags

    async def _check_digest_internal_consistency(self, digest_text: str) -> Optional[dict]:
        prompt = (
            "You are an editorial reviewer. Read this trading news digest and identify glaring contradictions "
            "or logical breaks between sections (e.g. Macro Overview says 'USD strengthening' but a "
            "currency-specific section says 'Current USD Bias: Bearish'; or an item is called BREAKING while "
            "its surprise magnitude was 'none').\n\n"
            f"DIGEST TO REVIEW:\n{digest_text}\n\n"
            "For each contradiction, quote the two conflicting claims verbatim (short excerpts) and rate "
            "severity: 'material' if it would change a trading decision, 'minor' if just stylistic/nuance. "
            "If none, return has_contradictions=false with empty list."
        )
        try:
            compact_state, red_flags = self._build_consistency_gate_state(digest_text)
            if red_flags:
                logger.warning(
                    f"[NewsDigest] Skipping Decision Model consistency gate due to deterministic red flags "
                    f"({red_flags}); escalating to Generation Model verifier."
                )
            else:
                # Decision Model fast gating: check if digest is clean in sub-100ms
                try:
                    from monika.core.primitives.decision_primitives import (
                        build_digest_consistency_questions,
                        parse_noul_bool,
                    )

                    nc_cfg = self.settings.get("news_classification") if isinstance(self.settings, dict) else None
                    digest_gate_enabled = (
                        bool(nc_cfg.get("digest_decision_gate_enabled", True)) if isinstance(nc_cfg, dict) else True
                    )
                    decision_client = None
                    if digest_gate_enabled:
                        if (
                            getattr(self._verifier, "supports_native_decisions", False) is True
                            or getattr(self._verifier, "provider_name", None) == "typesafe"
                        ):
                            decision_client = self._verifier
                        elif isinstance(self.settings, dict) and (
                            self.settings.get("typesafe", {}).get("enabled") or self.settings.get("llm")
                        ):
                            cand = get_client_for_task("news_classification_verifier", self.settings)
                            if (
                                getattr(cand, "supports_native_decisions", False) is True
                                or getattr(cand, "provider_name", None) == "typesafe"
                            ):
                                decision_client = cand

                    if decision_client and hasattr(decision_client, "classify_json"):
                        gating_q = build_digest_consistency_questions()
                        gate_res = await decision_client.classify_json(
                            prompt="", state=compact_state, decision_questions=gating_q
                        )
                        if isinstance(gate_res, dict) and gate_res:
                            noul_probs = gate_res.get("_noul_probs")
                            if isinstance(noul_probs, dict) and "has_contradictions" in noul_probs:
                                has_contra = float(noul_probs["has_contradictions"]) >= 0.40
                            else:
                                has_contra = parse_noul_bool(gate_res.get("has_contradictions"), default=True)
                            sev = gate_res.get("contradiction_severity")
                            if not has_contra and sev in ("none", "low", 0, 1, None):
                                logger.info(
                                    "[NewsDigest] Decision Model verified digest consistency (no contradictions) — skipping Generation Model verifier"
                                )
                                return {"has_contradictions": False, "contradictions": []}
                except Exception as decision_gate_err:
                    logger.debug(f"Digest Decision Model gating check bypassed: {decision_gate_err}")

            verifier_sys = PromptCompiler.compile_role_system_prompt(
                NEWS_DIGEST_VERIFIER_SYSTEM_PROMPT,
                task_role="news_digest_verifier",
                client=self._verifier,
                settings=getattr(self, "settings", None),
                force_anchor_for_capable=True,
            )
            return await self._verifier.classify_json(
                prompt=prompt,
                system_prompt=verifier_sys,
                schema=DIGEST_CONSISTENCY_SCHEMA,
                task_role="news_digest_verifier",
            )
        except Exception as e:
            logger.debug(f"Consistency check failed: {e}")
            return None

    async def _reconcile_digest_contradictions(self, digest_text: str, contradictions: list[dict]) -> Optional[str]:
        """Aktif memperbaiki kontradiksi MATERIAL via surgical JSON patch (imun terhadap output truncation)."""
        normalized = _normalize_contradictions(contradictions)
        material = [c for c in normalized if c.get("severity") == "material"]
        if not material:
            return None

        def _format_conflicts(pairs: Sequence[tuple[int, dict[str, str]]]) -> str:
            return "\n".join(
                f'{idx}. In [{c.get("section_a", "Section A")}]: "{c.get("claim_a", "")}" '
                f'CONTRADICTS [{c.get("section_b", "Section B")}]: "{c.get("claim_b", "")}"'
                for idx, c in pairs
            )

        def _build_patch_prompt(doc_lines: str, pairs: Sequence[tuple[int, dict[str, str]]]) -> str:
            return (
                "The following trading news digest contains MATERIAL internal contradictions that must be resolved "
                "before traders rely on it. For each numbered contradiction below, determine which claim is better "
                "supported by evidence in the digest (favor more recent, more specific, more concrete data), then "
                "emit a minimal JSON patch editing ONLY the defeated sentence(s) to align with the winning claim.\n"
                "Do NOT rewrite the whole digest. Never modify protected metadata blocks or fabricate numbers.\n\n"
                f"CONTRADICTIONS TO RESOLVE:\n{_format_conflicts(pairs)}\n\n"
                f"EDITABLE DIGEST LINES:\n{doc_lines}\n\n"
                "Respond ONLY with valid JSON matching this schema:\n"
                '{"edits": [{"contradiction_index": 1, "line_id": "L123", "section": "...", '
                '"find": "exact defeated sentence/phrase on that line", '
                '"replace": "corrected sentence/phrase", "rationale": "brief reason"}], '
                '"summary": "1-sentence summary of resolved contradictions"}'
            )

        try:
            synth_model = getattr(self._macro_synth, "model", None)
            synth_prov = getattr(self._macro_synth, "provider_name", None)
            reconcile_sys = PromptCompiler.compile_role_system_prompt(
                RECONCILE_DIGEST_SYSTEM_PROMPT,
                task_role="news_digest_macro_overview",
                client=self._macro_synth,
                settings=getattr(self, "settings", None),
                force_anchor_for_capable=True,
            )
            reconcile_max_tokens = resolve_effective_max_tokens(
                model_name=synth_model if isinstance(synth_model, str) else None,
                provider_name=synth_prov if isinstance(synth_prov, str) else None,
                requested_max_tokens=max(4096, len(digest_text) // 2),
                settings=getattr(self, "settings", None),
                min_answer_headroom=2048,
            )

            async def _invoke_reconciler(prompt_text: str) -> object:
                try:
                    return await self._macro_synth.generate(
                        prompt_text,
                        system=reconcile_sys,
                        task_role="news_digest_macro_overview",
                        max_tokens=reconcile_max_tokens,
                    )
                except TypeError:
                    return await self._macro_synth.generate(prompt_text, system=reconcile_sys)

            indexed_material = list(enumerate(material, 1))
            prompt1 = _build_patch_prompt(build_numbered_editable_digest(digest_text), indexed_material)
            res1 = await _invoke_reconciler(prompt1)
            result1 = apply_surgical_digest_patches(digest_text, res1, material_count=len(material))
            if result1.used_legacy_full_text and result1.reconciled_text is not None:
                return result1.reconciled_text

            working_body = result1.patched_body
            total_applied = result1.applied_count
            summary_text = result1.summary
            unresolved = (
                select_unresolved_contradictions(indexed_material, result1)
                if result1.has_json_payload
                else indexed_material
            )
            last_reason = result1.reason

            if result1.has_json_payload and unresolved:
                base_doc = working_body if working_body is not None else digest_text
                hints = tuple(
                    s
                    for _, item in unresolved
                    for s in (str(item.get("section_a") or "").strip(), str(item.get("section_b") or "").strip())
                    if s
                )
                scoped_lines = build_numbered_editable_digest(base_doc, section_hints=hints)
                prompt2 = _build_patch_prompt(scoped_lines, unresolved)
                res2 = await _invoke_reconciler(prompt2)
                result2 = apply_surgical_digest_patches(base_doc, res2, material_count=len(unresolved))
                if result2.patched_body is not None:
                    working_body = result2.patched_body
                    total_applied += result2.applied_count
                    if result2.summary:
                        summary_text = result2.summary
                    unresolved = select_unresolved_contradictions(unresolved, result2)
                else:
                    last_reason = result2.reason

            if working_body is not None and total_applied > 0:
                suffix = f" — {summary_text}" if summary_text else ""
                if unresolved:
                    rem_note = "\n".join(
                        f"- [{c.get('section_a', 'Section A')}] {c.get('claim_a', '')}  vs  [{c.get('section_b', 'Section B')}] {c.get('claim_b', '')}"
                        for _, c in unresolved
                    )
                    return (
                        f"{working_body}\n\n"
                        f"[RECONCILED: {total_applied}/{len(material)} material contradictions resolved{suffix}]\n\n"
                        f"### CONSISTENCY CHECK (sisa belum terselesaikan — perlakukan dengan hati-hati)\n{rem_note}"
                    )
                return f"{working_body}\n\n[RECONCILED: {total_applied} material contradictions resolved{suffix}]"

            raw_len = len(res1) if isinstance(res1, str) else 0
            logger.warning(
                f"[NewsDigest] Reconciliation output rejected (reason={last_reason}, "
                f"len={raw_len} vs original={len(digest_text)}), keeping original digest."
            )
            return None
        except Exception as e:
            logger.warning(f"Digest reconciliation failed (non-fatal, fallback to passive note): {e}")
            return None

    async def _compute_coverage_gaps(self, session: Any, digest_text: str) -> str:
        """Cek aset utama yang absen dari digest via DB query, beri peringatan agar pipeline tahu."""
        macro_port = get_macro_data_port(session)
        now = clock.now()
        since = now - timedelta(hours=12)
        major_assets = ["USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "BTC"]
        counts_by_currency: Dict[str, int] = {}
        if macro_port is not None:
            if hasattr(macro_port, "count_high_breaking_news_by_currency"):
                counts_by_currency = await macro_port.count_high_breaking_news_by_currency(
                    since=since, end_time=now, currencies=major_assets
                )
            else:
                for cur in major_assets:
                    b_cnt = await macro_port.count_news_items_by_impact(
                        since=since, end_time=now, impact="BREAKING", currency=cur
                    )
                    h_cnt = await macro_port.count_news_items_by_impact(
                        since=since, end_time=now, impact="HIGH", currency=cur
                    )
                    counts_by_currency[cur] = b_cnt + h_cnt
        missing = []
        for cur in major_assets:
            cnt = counts_by_currency.get(cur, 0)
            if cnt == 0 and f"{cur} Nuances" not in digest_text and f"{cur} Bias" not in digest_text:
                missing.append(cur)

        if not missing:
            return ""
        return (
            f"WARNING: No HIGH/BREAKING news detected in DB for {', '.join(missing)} in this cycle (12h window). "
            "Stage 2 analysis for these assets will rely entirely on technicals and carry-over "
            "sentiment. If severe volatility is observed, assume uncaptured breaking news."
        )

    async def _cleanup_old_digests(self, session: Any) -> None:
        """Hapus digests lama lebih dari 24 jam untuk menghemat storage."""
        if clock.is_simulated():
            return
        try:
            macro_port = get_macro_data_port(session)
            if macro_port is not None:
                cutoff = clock.now() - timedelta(hours=24)
                await macro_port.delete_old_news_digests(cutoff)
        except Exception as e:
            logger.debug(f"Digest cleanup failed (non-fatal): {e}")

    async def get_latest_digest(self, session: Any, hours_back: int = 12) -> Optional[str]:
        """Mengambil rangkuman berita (digest) terbaru dari DB (cache read)."""
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return None

        now = clock.now()
        since = now - timedelta(hours=hours_back + 2)
        digest = await macro_port.get_latest_news_digest_row(since=since, end_time=now)
        return digest.get("digest_text") if digest else None


_NewsDigestGenerationHelpersMixin = _NewsDigestGenerationHelpersComponent
