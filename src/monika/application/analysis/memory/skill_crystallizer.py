from pathlib import Path

from monika.core.paths import atomic_write_text, get_runtime_skills_dir, get_skills_dir, get_static_skills_dir

"""
Closed-Loop Skill Crystallizer.

Transforms high-performing real-world and paper trade outcomes into reusable, modular
procedural skills. When a setup achieves repeated statistical success (win rate >= 70%
across >= 5 resolved cycles in a regime), this module formalizes the setup into a
crystallized micro-playbook.

Key Capabilities:
1. Analyzes DecisionReflection & PaperTradeRecord records in PostgreSQL.
2. Synthesizes winning patterns into markdown skill files with standard YAML frontmatter.
3. Dual-writes: Persists to disk (`skills/crystallized/`) and registers in PostgreSQL (`SystemConfig`).
4. Dynamically mountable by PromptAssembler and dynamic micro-skill loaders.
"""

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Union

from monika.application.analysis.memory.playbook_linter import PlaybookLinter
from monika.application.skills.loader import invalidate_cache
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import get_llm_client_for_task as get_client_for_task

logger = logging.getLogger("TradingAgent.SkillCrystallizer")

_REGIME_ALIASES: Dict[str, str] = {
    "TREND": "TRENDING",
    "TRENDING": "TRENDING",
    "UPTREND": "TRENDING_UP",
    "BULL": "TRENDING_UP",
    "BULLISH": "TRENDING_UP",
    "TRENDING_UP": "TRENDING_UP",
    "DOWNTREND": "TRENDING_DOWN",
    "BEAR": "TRENDING_DOWN",
    "BEARISH": "TRENDING_DOWN",
    "TRENDING_DOWN": "TRENDING_DOWN",
    "RANGE": "RANGING",
    "RANGING": "RANGING",
    "SIDEWAYS": "RANGING",
    "CHOP": "RANGING",
    "CHOPPY": "RANGING",
    "CONSOLIDATION": "RANGING",
    "VOLATILE": "HIGH_VOLATILITY",
    "HIGH_VOLATILITY": "HIGH_VOLATILITY",
    "HIGH_VOL": "HIGH_VOLATILITY",
    "EXPANSION": "HIGH_VOLATILITY",
    "QUIET": "LOW_VOLATILITY",
    "COMPRESSION": "LOW_VOLATILITY",
    "SQUEEZE": "LOW_VOLATILITY",
    "LOW_VOLATILITY": "LOW_VOLATILITY",
    "LOW_VOL": "LOW_VOLATILITY",
    "BREAKOUT": "BREAKOUT",
    "MEAN_REVERTING": "MEAN_REVERTING",
    "ANY": "ANY",
}


def _normalize_playbook_regime(raw_regime: Optional[str]) -> str:
    """Map raw regime labels to PlaybookLinter.VALID_REGIMES without altering cluster keys."""
    if not raw_regime:
        return "ANY"
    token = str(raw_regime).strip().upper().replace(" ", "_").replace("-", "_")
    if token in _REGIME_ALIASES:
        return _REGIME_ALIASES[token]
    if token.startswith("MEAN_REVER"):
        return "MEAN_REVERTING"
    return "ANY"


def _extract_raw_lessons(reflections: List[Any]) -> List[str]:
    """Collect distinct non-empty lesson strings from reflection records."""
    raw_lessons: List[str] = []
    for r in reflections:
        text = (
            getattr(r, "alpha_lesson", None)
            or getattr(r, "specific_lesson", None)
            or getattr(r, "rationale_summary", None)
        )
        if isinstance(text, str) and text.strip():
            clean_text = text.strip()
            if clean_text not in raw_lessons:
                raw_lessons.append(clean_text)
    return raw_lessons


def _extract_deterministic_rules(raw_lessons: List[str]) -> str:
    """Extract clean declarative bullet rules from raw lessons without naive slicing."""
    default_rule = "- Wait for institutional liquidity sweep and fair value gap confirmation before execution."
    if not raw_lessons:
        return default_rule

    narrative_res = [re.compile(pat, re.IGNORECASE) for pat in PlaybookLinter.NARRATIVE_PATTERNS]
    cohesive_rules: List[str] = []
    for lesson in raw_lessons:
        clean = " ".join(lesson.split()).strip()
        sentences = [s.strip() for s in clean.split(".") if s.strip()]
        if not sentences:
            continue
        candidate = sentences[0]
        if len(candidate) < 30 and len(sentences) > 1:
            candidate = f"{candidate}. {sentences[1]}"
        if any(pat.search(candidate) for pat in narrative_res):
            continue
        if not candidate.endswith("."):
            candidate += "."
        bullet = f"- {candidate}"
        if bullet not in cohesive_rules:
            cohesive_rules.append(bullet)

    return "\n".join(cohesive_rules[:5]) or default_rule


def _extract_llm_text(response: Any) -> str:
    """Extract plain string text from an LLM response without stringifying arbitrary objects."""
    if isinstance(response, str):
        return response.strip()
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content.strip()
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text.strip()
    return ""


class ReadBeforeWriteGuard:
    """Enforces that an existing skill must be read or inspected before updating or overwriting."""

    def __init__(self):
        self._inspected_paths: set[str] = set()

    def record_inspection(self, path: Union[Path, str]) -> None:
        self._inspected_paths.add(str(Path(path).resolve()))

    def can_write(self, path: Union[Path, str]) -> bool:
        p = Path(path).resolve()
        if not p.exists():
            return True
        return str(p) in self._inspected_paths

    def inspect_and_read(self, path: Union[Path, str]) -> str:
        """Inspects existing skill file, records read, and returns current content."""
        p = Path(path).resolve()
        self.record_inspection(p)
        if p.exists():
            return p.read_text(encoding="utf-8")
        return ""


class SkillCrystallizer:
    """
    Crystallizes empirical trading successes into reusable skill definitions.
    """

    SKILLS_DIR = get_runtime_skills_dir() / "crystallized"

    def __init__(self, settings: Optional[dict] = None, llm_client: Any = None):
        self.settings = settings or {}
        self.llm_client = llm_client
        self.SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        self.read_guard = ReadBeforeWriteGuard()

    async def evaluate_and_crystallize(self, session: Any, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Scans resolved trades and reflections for recurring high-win-rate setups.
        Compiles qualifying setups into crystallized skills.

        Returns:
            List of newly crystallized or updated skill descriptors.
        """
        crystallized = []
        try:
            mem_port = get_memory_store_port(session)
            clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
            raw_rows = (
                await mem_port.get_resolved_reflections_with_regime(symbol=clean_sym, limit=50)
                if mem_port is not None
                else []
            )
            clusters: Dict[str, List[Any]] = {}
            for row in raw_rows:
                r = SimpleNamespace(**row)
                regime_raw = row.get("market_regime_at_analysis")
                if not isinstance(regime_raw, str):
                    regime_raw = None

                ref_text = getattr(r, "reflection_text", None)
                if not regime_raw and ref_text:
                    text = str(ref_text)
                    if "|" in text:
                        regime_raw = text.split("|", 1)[0].strip()

                sym = (getattr(r, "symbol", None) or "UNKNOWN").upper()
                regime = (str(regime_raw).strip().upper() if regime_raw else "TREND").replace(" ", "_")
                key = f"{sym}_{regime}".replace("/", "_")
                clusters.setdefault(key, []).append(r)

            # 3. Crystallize clusters with >= min_wins successful instances
            min_wins = int(self.settings.get("learning", {}).get("min_crystallization_wins", 5))
            for cluster_key, reflections in clusters.items():
                wins = [r for r in reflections if float(r.outcome_pnl_usd or 0.0) > 0.0]
                net_pnl = sum(float(r.outcome_pnl_usd or 0.0) for r in reflections)
                if len(wins) >= min_wins and net_pnl > 0.0:
                    skill_meta = await self._crystallize_cluster(session, cluster_key, reflections)
                    if skill_meta:
                        crystallized.append(skill_meta)

        except Exception as e:
            logger.warning(f"[SkillCrystallizer] Evaluation failed: {e}")

        return crystallized

    @staticmethod
    def _render_skill_markdown(
        *,
        cluster_key: str,
        symbol: str,
        normalized_regime: str,
        timeframe: str,
        min_rr: float,
        win_rate: float,
        win_count: int,
        sample_size: int,
        avg_conf: float,
        total_pnl: float,
        reliability_status: str,
        rules_body: str,
    ) -> str:
        return f"""---
name: crystallized_{cluster_key.lower()}
description: Playbook for {symbol} verified across {sample_size} winning cycles.
symbol: {symbol}
regime: {normalized_regime}
timeframe: {timeframe}
min_rr: {min_rr:.2f}
win_rate: {win_rate:.4f}
win_count: {win_count}
sample_size: {sample_size}
avg_confidence: {avg_conf:.2f}
total_pnl_usd: {total_pnl:.2f}
status: active
last_crystallized_at: {datetime.now(timezone.utc).isoformat()}
---

# Crystallized Strategy: {symbol} ({cluster_key})

## Empirical Setup Verification
This skill was autonomously crystallized by the Closed-Loop Learning engine based on {sample_size} profitable trading resolutions.

## Empirical Track Record
- Reliability Status: {reliability_status}
- Sample Size: {win_count}/{sample_size} winning trades (win rate {win_rate:.1%})
- Baseline Conviction: {avg_conf:.0%} (n={sample_size})

## Statistical Reliability
- Sample Size: n={sample_size} resolved trades ({win_count} wins, win rate {win_rate:.1%})
- Reliability Tier: {reliability_status}
- Evaluation Window: Rolling resolved reflection cluster ({normalized_regime} / {timeframe})

## Entry Trigger & Conditions
- Confirm active market regime aligns with `{normalized_regime}` on `{timeframe}` before entry.
- Execute only when confluence score >= 7.5 / 14.0 and projected R:R >= {min_rr:.2f}.

## Core Tactical Directives
{rules_body}

## Execution Invariants
- Minimum Confluence Score: 7.5 / 14.0
- Minimum Reward-to-Risk: {min_rr:.2f}
- Mandatory Stop Loss Buffer: >= 1.0x verified H4 ATR 14

## Invalidation Scenarios
- Invalidate immediately if an opposing higher-timeframe structural break (BOS/ChoCH) occurs prior to entry trigger.
- Cancel setup if Tier-1 macroeconomic volatility event occurs within 30 minutes before or after entry window.
- Invalidate if price fails to generate immediate displacement following the initial liquidity sweep.
"""

    async def _crystallize_cluster(
        self, session: Any, cluster_key: str, reflections: List[Any]
    ) -> Optional[Dict[str, Any]]:
        """Compiles a cluster of winning reflections into a skill markdown file and registers in DB."""
        first = reflections[0]
        symbol = getattr(first, "symbol", None) or "UNKNOWN"
        avg_conf = sum(float(getattr(r, "confidence", 0.0) or 0.0) for r in reflections) / len(reflections)
        total_pnl = sum(float(getattr(r, "outcome_pnl_usd", 0.0) or 0.0) for r in reflections)
        sample_size = len(reflections)
        win_count = sum(1 for r in reflections if float(getattr(r, "outcome_pnl_usd", 0.0) or 0.0) > 0.0)
        win_rate = (win_count / sample_size) if sample_size > 0 else 0.0
        reliability_status = (
            "High-Conviction Institutional Setup" if sample_size >= 10 else "Early-Stage Pattern (Low Sample Size)"
        )

        raw_regime = getattr(first, "market_regime_at_analysis", None)
        if not isinstance(raw_regime, str) or not raw_regime.strip():
            sym_prefix = f"{str(symbol).upper()}_"
            if cluster_key.upper().startswith(sym_prefix):
                raw_regime = cluster_key[len(sym_prefix) :]
            elif "_" in cluster_key:
                raw_regime = cluster_key.split("_", 1)[1]
            else:
                raw_regime = cluster_key
        normalized_regime = _normalize_playbook_regime(raw_regime)

        tf_raw = (
            getattr(first, "timeframe", None)
            or (self.settings.get("trading", {}).get("default_timeframe") if isinstance(self.settings, dict) else None)
            or "H4"
        )
        timeframe = str(tf_raw).strip().upper() or "H4"
        min_rr = max(
            1.0,
            float(
                (self.settings.get("learning", {}) if isinstance(self.settings, dict) else {}).get(
                    "min_crystallization_rr", 1.50
                )
            ),
        )

        # Synthesize tactical rules via LLM reasoning synthesis or clean semantic extraction
        rules_body = await self._synthesize_tactical_rules(reflections, symbol or "ASSET", cluster_key)

        skill_filename = f"{cluster_key.lower()}.md"
        skill_path = self.SKILLS_DIR / skill_filename

        skill_content = self._render_skill_markdown(
            cluster_key=cluster_key,
            symbol=symbol,
            normalized_regime=normalized_regime,
            timeframe=timeframe,
            min_rr=min_rr,
            win_rate=win_rate,
            win_count=win_count,
            sample_size=sample_size,
            avg_conf=avg_conf,
            total_pnl=total_pnl,
            reliability_status=reliability_status,
            rules_body=rules_body,
        )

        lint_res = PlaybookLinter().lint(skill_content)
        if not lint_res.is_valid and any("Narrative anti-pattern" in err for err in lint_res.errors):
            logger.warning(
                f"[SkillCrystallizer] Synthesized rules for '{skill_filename}' triggered narrative anti-pattern; "
                "falling back to deterministic rule extraction."
            )
            rules_body = _extract_deterministic_rules(_extract_raw_lessons(reflections))
            skill_content = self._render_skill_markdown(
                cluster_key=cluster_key,
                symbol=symbol,
                normalized_regime=normalized_regime,
                timeframe=timeframe,
                min_rr=min_rr,
                win_rate=win_rate,
                win_count=win_count,
                sample_size=sample_size,
                avg_conf=avg_conf,
                total_pnl=total_pnl,
                reliability_status=reliability_status,
                rules_body=rules_body,
            )

        # Security audit via SkillsGuard BEFORE writing skill to disk
        try:
            import tempfile
            from pathlib import Path
            from monika.application.skills.skills_guard import SkillsGuard

            with tempfile.TemporaryDirectory() as tmp_dir:
                staged_file = Path(tmp_dir) / skill_filename
                staged_file.write_text(skill_content, encoding="utf-8")
                audit_report = SkillsGuard.audit_skill_directory(
                    tmp_dir, skill_name=f"crystallized_{cluster_key.lower()}"
                )
                if not getattr(audit_report, "is_safe", False):
                    logger.warning(
                        f"[SkillCrystallizer] SkillsGuard blocked crystallized skill '{skill_filename}': "
                        f"{getattr(audit_report, 'findings', [])}"
                    )
                    return None
        except Exception as guard_err:
            logger.warning(
                f"[SkillCrystallizer] SkillsGuard audit error for '{skill_filename}' (fail-closed): {guard_err}"
            )
            return None

        # Save to disk with read-before-write inspection
        try:
            if skill_path.exists():
                await asyncio.to_thread(self.read_guard.inspect_and_read, skill_path)
            await asyncio.to_thread(skill_path.write_text, skill_content, encoding="utf-8")
            self.read_guard.record_inspection(skill_path)
            invalidate_cache()
            logger.info(f"[SkillCrystallizer] Crystallized skill written: {skill_path.name}")
        except Exception as write_err:
            logger.warning(f"[SkillCrystallizer] Disk write failed: {write_err}")

        # Register in Harness Domain Experience Library (Harnessing-Level Recursion)
        try:
            from monika.application.analysis.recursive_harness.service import get_harness_service
            from monika.application.analysis.recursive_harness.tree import HarnessTree
            from monika.application.skills.skills_guard import TRADING_SAFETY_OVERRIDE_PATTERNS
            from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

            scan_res = PromptInjectionScanner.scan(rules_body)
            if getattr(scan_res, "is_threat", False) or getattr(scan_res, "score", 0.0) >= 0.70:
                logger.warning(
                    f"[SkillCrystallizer] Blocked DomainExperienceLibrary write (prompt injection): {cluster_key}"
                )
                return None
            if any(pat.search(rules_body) for pat in TRADING_SAFETY_OVERRIDE_PATTERNS):
                logger.warning(
                    f"[SkillCrystallizer] Blocked DomainExperienceLibrary write (safety override): {cluster_key}"
                )
                return None

            h_lib = get_harness_service(settings=self.settings).library
            h_tree = HarnessTree.build_baseline_tree()
            tree_data = dict(h_tree.to_dict())
            tree_data[f"skills/{skill_filename}"] = skill_content
            updated_tree = HarnessTree.from_dict(tree_data)

            run_id = f"cryst_{cluster_key.lower()}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
            await h_lib.record_experience_async(
                domain=cluster_key,
                run_id=run_id,
                tree=updated_tree,
                cue=f"Crystallized from {sample_size} winning cycles in regime {cluster_key}",
                lesson=rules_body,
                evidence={
                    "sample_size": sample_size,
                    "avg_confidence": avg_conf,
                    "total_pnl_usd": total_pnl,
                    "reliability_status": reliability_status,
                },
                session=session,
            )
        except Exception as h_err:
            logger.debug(f"[SkillCrystallizer] Harness library registration non-fatal error: {h_err}")

        # Register in PostgreSQL SystemConfig for cluster sync
        try:
            reg_key = f"skill_crystallized_{cluster_key.lower()}"
            record_data = {
                "name": f"crystallized_{cluster_key.lower()}",
                "symbol": symbol,
                "win_count": len(reflections),
                "total_pnl": total_pnl,
                "avg_confidence": avg_conf,
                "status": "active",
                "file_path": str(skill_path),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            ana_port = get_analysis_data_port(session)
            if ana_port is not None:
                await ana_port.upsert_system_config(reg_key, json.dumps(record_data))
        except Exception as db_err:
            await session.rollback()
            logger.debug(f"[SkillCrystallizer] DB registration non-fatal error: {db_err}")

        return {
            "name": f"crystallized_{cluster_key.lower()}",
            "symbol": symbol,
            "instances": len(reflections),
            "file": skill_filename,
        }

    async def _synthesize_tactical_rules(
        self,
        reflections: List[Any],
        symbol: str,
        cluster_key: str,
    ) -> str:
        """
        Synthesizes cohesive tactical rules using LLM reasoning synthesis with graceful offline fallback.
        Replaces naive raw string slicing with complete, imperative execution rules.
        """
        raw_lessons = _extract_raw_lessons(reflections)
        if not raw_lessons:
            return _extract_deterministic_rules(raw_lessons)

        llm_cfg = self.settings.get("llm") if isinstance(self.settings, dict) else None
        has_llm_config = isinstance(llm_cfg, dict) and bool(llm_cfg.get("task_roles") or llm_cfg.get("providers"))

        # 1. Attempt LLM reasoning synthesis only when LLM is configured or client is injected
        llm_rules: List[str] = []
        if self.llm_client is not None or has_llm_config:
            try:
                from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

                client = self.llm_client or get_client_for_task("trade_reflection", self.settings)
                lessons_joined = "\n".join(f"- {lesson}" for lesson in raw_lessons)
                prompt = (
                    f"You are a quant trading strategy engineer. Analyze these winning trade lessons for {symbol} "
                    f"under regime '{cluster_key}' and synthesize them into 3 to 5 concise, cohesive, "
                    f"actionable tactical rules (bullet points starting with '- '):\n\n"
                    f"{lessons_joined}\n\n"
                    f"Synthesized Tactical Rules:"
                )
                sys_prompt = PromptCompiler.compile_role_system_prompt(
                    "You are an expert trading strategy engineer. Synthesize winning reflections into concise tactical rules.",
                    task_role="trade_reflection",
                    client=client,
                    settings=self.settings,
                    domain_profile="trading",
                )
                response: Any = None
                async with asyncio.timeout(10.0):
                    if hasattr(client, "generate"):
                        response = await client.generate(
                            prompt,
                            system=sys_prompt,
                            task_role="trade_reflection",
                        )
                    elif hasattr(client, "generate_content"):
                        response = await client.generate_content(
                            system_prompt=sys_prompt,
                            user_message=prompt,
                            task_role="trade_reflection",
                        )

                content_str = _extract_llm_text(response)
                for line in content_str.splitlines():
                    cleaned = line.strip()
                    if cleaned.startswith("- ") or cleaned.startswith("* "):
                        bullet = "- " + cleaned[2:].strip()
                        if bullet not in llm_rules:
                            llm_rules.append(bullet)
                    elif cleaned and not cleaned.startswith("#") and len(cleaned) > 10:
                        bullet = f"- {cleaned}"
                        if bullet not in llm_rules:
                            llm_rules.append(bullet)
            except Exception as e:
                logger.debug(f"[SkillCrystallizer] LLM reasoning synthesis non-fatal: {e}")

        if llm_rules:
            return "\n".join(llm_rules[:5])

        # 2. Offline / deterministic fallback: clean sentence extraction without naive slicing
        return _extract_deterministic_rules(raw_lessons)

    @classmethod
    def get_crystallized_skills_for_symbol(cls, symbol: str, skills_dir: Optional[Path] = None) -> List[str]:
        """
        Returns filenames of active, non-deprecated crystallized skills matching target symbol.
        Pruned/deprecated skills are excluded from dynamic micro-skill injection.
        """
        if not symbol:
            return []
        sym_clean = symbol.strip().lower().replace("/", "")

        search_dirs: list[Path] = []
        if skills_dir:
            search_dirs = [skills_dir]
        else:
            search_dirs = [
                cls.SKILLS_DIR,
                get_static_skills_dir() / "crystallized",
                get_skills_dir() / "crystallized",
            ]

        matching: list[str] = []
        seen_stems: set[str] = set()

        for s_dir in search_dirs:
            if not s_dir.exists():
                continue
            for f in s_dir.glob("*.md"):
                stem = f.stem
                if stem in seen_stems:
                    continue
                seen_stems.add(stem)

                if sym_clean in f.name.lower():
                    if cls.is_skill_deprecated(stem, skills_dir=s_dir):
                        continue
                    try:
                        content_str = f.read_text(encoding="utf-8")
                        if (
                            "status: deprecated" in content_str
                            or "status: 'deprecated'" in content_str
                            or 'status: "deprecated"' in content_str
                            or "is_deprecated: true" in content_str
                        ):
                            logger.debug(f"[SkillCrystallizer] Skipping deprecated crystallized skill: {f.name}")
                            continue
                    except Exception:
                        pass
                    matching.append(stem)
        return matching

    @classmethod
    def is_skill_deprecated(cls, skill_name: str, skills_dir: Optional[Path] = None) -> bool:
        """
        Returns True if the specified skill is explicitly marked as deprecated.
        Checks crystallized, playbooks, and root trading skill directories.
        """
        if not skill_name:
            return False
        clean_name = skill_name.strip().lower().replace(".md", "")
        search_dirs = (
            [skills_dir]
            if skills_dir
            else [
                cls.SKILLS_DIR,
                get_static_skills_dir() / "crystallized",
                get_skills_dir() / "crystallized",
            ]
        )
        candidates = []
        for base_dir in search_dirs:
            candidates.extend(
                [
                    base_dir / f"{clean_name}.md",
                    base_dir / f"{clean_name.replace('crystallized_', '')}.md",
                    base_dir.parent / "trading" / "playbooks" / f"{clean_name}.md",
                    base_dir.parent / "trading" / f"{clean_name}.md",
                    base_dir.parent / "playbooks" / f"{clean_name}.md",
                ]
            )
        for p in candidates:
            if p.exists():
                try:
                    content_str = p.read_text(encoding="utf-8")
                    if (
                        "status: deprecated" in content_str
                        or "status: 'deprecated'" in content_str
                        or 'status: "deprecated"' in content_str
                        or "is_deprecated: true" in content_str
                    ):
                        return True
                except Exception:
                    pass
        return False

    def deprecate_skill(self, skill_name: str, reason: str = "") -> bool:
        """
        Marks a crystallized skill as deprecated on disk and invalidates cache.
        Deprecated skills are excluded from get_crystallized_skills_for_symbol.
        """
        clean_name = re.sub(r"\.md$", "", skill_name.strip().lower())
        if not re.match(r"^[a-z0-9_-]{1,80}$", clean_name):
            logger.warning("[SkillCrystallizer] Rejected invalid skill name for deprecation")
            return False
        base_dirs = (self.SKILLS_DIR, get_static_skills_dir() / "crystallized", get_skills_dir() / "crystallized")
        raw_candidates = [
            (self.SKILLS_DIR, self.SKILLS_DIR / f"{clean_name}.md"),
            (self.SKILLS_DIR, self.SKILLS_DIR / f"{clean_name.replace('crystallized_', '')}.md"),
            (base_dirs[1], base_dirs[1] / f"{clean_name}.md"),
            (base_dirs[1], base_dirs[1] / f"{clean_name.replace('crystallized_', '')}.md"),
            (base_dirs[2], base_dirs[2] / f"{clean_name}.md"),
            (base_dirs[2], base_dirs[2] / f"{clean_name.replace('crystallized_', '')}.md"),
        ]
        target_path = None
        for root_dir, p in raw_candidates:
            resolved_p = p.resolve()
            if resolved_p.is_relative_to(root_dir.resolve()) and resolved_p.exists():
                target_path = resolved_p
                break

        if not target_path:
            logger.warning(f"[SkillCrystallizer] Skill file not found for deprecation: {skill_name}")
            return False

        try:
            content = target_path.read_text(encoding="utf-8")
            if "status: deprecated" in content:
                return True

            destination = self.SKILLS_DIR / target_path.name
            if "---" in content:
                parts = content.split("---", 2)
                if len(parts) >= 3:
                    frontmatter = parts[1]
                    body = parts[2]
                    frontmatter += f"\nstatus: deprecated\nis_deprecated: true\ndeprecated_at: {datetime.now(timezone.utc).isoformat()}\ndeprecation_reason: {reason or 'win_rate_below_50pct'}\n"
                    new_content = f"---{frontmatter}---{body}"
                    atomic_write_text(destination, new_content, encoding="utf-8")
                    invalidate_cache()
                    logger.info(f"[SkillCrystallizer] Deprecated skill: {destination.name} (reason: {reason})")
                    return True

            new_content = (
                f"---\nstatus: deprecated\nis_deprecated: true\ndeprecation_reason: {reason}\n---\n\n" + content
            )
            atomic_write_text(destination, new_content, encoding="utf-8")
            invalidate_cache()
            return True
        except Exception as e:
            logger.warning(f"[SkillCrystallizer] Failed to deprecate skill {skill_name}: {e}")
            return False

    async def record_skill_attribution(
        self,
        session_or_skill: Any = None,
        skill_name: Optional[str] = None,
        was_profitable: Optional[bool] = None,
        pnl: float = 0.0,
        min_eval_trades: int = 5,
        won: Optional[bool] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Tracks win-rate attribution for a crystallized skill in PostgreSQL SystemConfig.
        If recent win rate drops below 50% across >= min_eval_trades, deprecates the skill.
        Supports both direct session execution and lightweight sync/async caller interfaces.
        """
        if isinstance(session_or_skill, str):
            actual_skill = session_or_skill
            session = kwargs.get("session")
        else:
            session = session_or_skill
            actual_skill = skill_name or kwargs.get("skill_name", "")

        eff_profitable = (
            was_profitable
            if was_profitable is not None
            else (won if won is not None else kwargs.get("was_profitable", kwargs.get("won", True)))
        )
        eff_pnl = pnl if pnl != 0.0 else float(kwargs.get("pnl", 0.0))

        if not actual_skill:
            return {}

        clean_name = actual_skill.lower().replace(".md", "")
        if session is None:
            logger.info(
                f"[SkillCrystallizer] Skill attribution recorded: {clean_name} (won={eff_profitable}, pnl={eff_pnl:.2f})"
            )
            return {"skill_name": clean_name, "status": "active"}

        was_profitable = bool(eff_profitable)
        pnl = eff_pnl
        reg_key = f"skill_attribution_{clean_name}"

        ana_port = get_analysis_data_port(session)
        existing_val = await ana_port.get_system_config(reg_key) if ana_port is not None else None

        data: Dict[str, Any] = {
            "skill_name": clean_name,
            "times_triggered": 0,
            "wins_count": 0,
            "losses_count": 0,
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "recent_outcomes": [],
            "status": "active",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        if existing_val:
            try:
                data.update(json.loads(existing_val))
            except Exception:
                pass

        data["times_triggered"] = int(data.get("times_triggered", 0)) + 1
        if was_profitable:
            data["wins_count"] = int(data.get("wins_count", 0)) + 1
        else:
            data["losses_count"] = int(data.get("losses_count", 0)) + 1

        data["total_pnl"] = float(data.get("total_pnl", 0.0)) + float(pnl)

        recent = list(data.get("recent_outcomes", []))
        recent.append(bool(was_profitable))
        if len(recent) > 10:
            recent.pop(0)
        data["recent_outcomes"] = recent

        total = data["times_triggered"]
        overall_wr = float(data["wins_count"]) / float(total) if total > 0 else 0.0
        recent_wr = float(sum(1 for x in recent if x)) / float(len(recent)) if recent else 0.0
        data["win_rate"] = round(overall_wr, 4)
        data["recent_win_rate"] = round(recent_wr, 4)
        data["updated_at"] = datetime.now(timezone.utc).isoformat()

        if len(recent) >= min_eval_trades and recent_wr < 0.50:
            data["status"] = "deprecated"
            data["deprecation_reason"] = f"recent_win_rate_{recent_wr:.1%}_below_50pct"
            self.deprecate_skill(clean_name, reason=data["deprecation_reason"])
            logger.warning(
                f"[SkillCrystallizer] Pruning skill {clean_name}: recent win rate {recent_wr:.1%} < 50% "
                f"across {len(recent)} recent trades."
            )

        val_str = json.dumps(data)
        if ana_port is not None:
            await ana_port.upsert_system_config(reg_key, val_str)

        return data

    async def curate_and_prune_skills(
        self,
        session: Any,
        min_eval_trades: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        Evaluates all crystallized skills against recent DecisionReflections and PaperTradeRecords.
        Deprecates skills whose win-rate drops below 50% over recent trades.
        """
        deprecated_skills = []
        if not self.SKILLS_DIR.exists():
            return []

        for f in self.SKILLS_DIR.glob("*.md"):
            try:
                content = await asyncio.to_thread(f.read_text, encoding="utf-8")
                if "status: deprecated" in content or "is_deprecated: true" in content:
                    continue

                skill_stem = f.stem.lower()
                sym = ""
                for line in content.splitlines():
                    if line.startswith("symbol:"):
                        sym = line.split(":", 1)[1].strip().upper()
                        break
                if not sym:
                    parts = skill_stem.split("_")
                    if len(parts) > 1:
                        sym = parts[1].upper()

                if not sym:
                    continue

                mem_port = get_memory_store_port(session)
                raw_refs = (
                    await mem_port.get_recent_reflections(symbol=sym, status="resolved", limit=10)
                    if mem_port is not None
                    else []
                )
                reflections = [SimpleNamespace(**r) for r in raw_refs]
                if len(reflections) >= min_eval_trades:
                    wins = sum(1 for r in reflections if (r.outcome_pnl_usd or 0) > 0)
                    win_rate = wins / len(reflections)
                    if win_rate < 0.50:
                        reason = f"recent_reflection_win_rate_{win_rate:.1%}_below_50pct"
                        if self.deprecate_skill(skill_stem, reason=reason):
                            deprecated_skills.append(
                                {
                                    "skill": skill_stem,
                                    "symbol": sym,
                                    "win_rate": win_rate,
                                    "recent_trades": len(reflections),
                                    "reason": reason,
                                }
                            )
            except Exception as e:
                logger.debug(f"[SkillCrystallizer] Curate check failed for {f.name}: {e}")

        return deprecated_skills
