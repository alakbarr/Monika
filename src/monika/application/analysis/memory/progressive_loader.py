from collections.abc import Mapping, Sequence
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.core.paths import get_runtime_skills_dir, get_skills_dir
from monika.core.primitives.decision_primitives import (
    Noul,
    extract_binary_prob,
    normalize_decisions_questions,
)
from monika.domain.ports.runtime_ports import resolve_native_decision_client

logger = logging.getLogger("TradingAgent.Memory.ProgressiveLoader")


class ProgressivePlaybookLoader:
    """Manages progressive 3-tier loading of trading playbooks."""

    def __init__(self, base_dir: Optional[str] = None):
        if base_dir:
            self.base_dir = Path(base_dir)
            self.runtime_crystallized_dir: Optional[Path] = None
        else:
            self.base_dir = get_skills_dir() / "trading"
            self.runtime_crystallized_dir = get_runtime_skills_dir() / "crystallized"

        self.playbooks_dir = self.base_dir / "playbooks"
        self.crystallized_dir = self.base_dir.parent / "crystallized"

    def _get_crystallized_dirs(self) -> List[Path]:
        """Return crystallized skill directories in runtime-first overlay order."""
        dirs: List[Path] = []
        if self.runtime_crystallized_dir is not None:
            dirs.append(self.runtime_crystallized_dir)
        if self.crystallized_dir not in dirs:
            dirs.append(self.crystallized_dir)
        return dirs

    def get_level0_index(self) -> str:
        """
        Level 0: Return compact progressive disclosure index of available strategies and active regimes
        with parsed YAML frontmatter descriptions.
        """
        from monika.application.skills.frontmatter import parse_skill_frontmatter

        skills_summary: List[str] = []

        def _format_entry(file_path: Path, prefix: str) -> str:
            default_name = file_path.parent.name if file_path.name == "SKILL.md" else file_path.stem
            clean_name = default_name.replace("-", " ").replace("_", " ").title()
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    head = f.read(1024)
                meta, _ = parse_skill_frontmatter(head)
                name = meta.get("name") or clean_name
                desc = meta.get("description", "")
                if desc:
                    return f"- {prefix}: {name} — {desc.strip()[:50]}"
                return f"- {prefix}: {name}"
            except Exception:
                return f"- {prefix}: {clean_name}"

        def _is_deprecated(file_path: Path) -> bool:
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    head = f.read(1024)
                meta, _ = parse_skill_frontmatter(head)
                return str(meta.get("status", "")).strip().lower() == "deprecated"
            except Exception:
                return False

        # Collect crystallized skills first (runtime overlay shadows static), then group playbooks by symbol prefix
        crystallized_entries: List[str] = []
        seen_crystallized: set[str] = set()
        for c_dir in self._get_crystallized_dirs():
            if not c_dir.exists():
                continue
            for c in sorted(c_dir.glob("*/SKILL.md")):
                cname = c.parent.name.lower()
                if cname in seen_crystallized or _is_deprecated(c):
                    continue
                seen_crystallized.add(cname)
                crystallized_entries.append(_format_entry(c, "Crystallized"))
            for c in sorted(c_dir.glob("*.md")):
                cname = c.stem.lower()
                if c.name == "SKILL.md" or cname in seen_crystallized or _is_deprecated(c):
                    continue
                seen_crystallized.add(cname)
                crystallized_entries.append(_format_entry(c, "Crystallized"))

        playbook_buckets: Dict[str, List[str]] = {}
        if self.playbooks_dir.exists():
            pb_files = list(sorted(self.playbooks_dir.glob("*/SKILL.md"))) + [
                p for p in sorted(self.playbooks_dir.glob("*.md")) if p.name != "SKILL.md"
            ]
            for p in pb_files:
                if _is_deprecated(p):
                    continue
                stem = (p.parent.name if p.name == "SKILL.md" else p.stem).lower()
                bucket = stem.split("_", 1)[0].split("-", 1)[0]
                playbook_buckets.setdefault(bucket, []).append(_format_entry(p, "Playbook"))

        # Round-robin across symbol buckets so no single symbol (e.g. audusd_*) monopolizes Level 0
        diverse_playbooks: List[str] = []
        bucket_keys = sorted(playbook_buckets.keys())
        idx = 0
        while True:
            added = False
            for bk in bucket_keys:
                items = playbook_buckets[bk]
                if idx < len(items):
                    diverse_playbooks.append(items[idx])
                    added = True
            if not added:
                break
            idx += 1

        skills_summary = crystallized_entries + diverse_playbooks

        if not skills_summary:
            return (
                "[AVAILABLE_PLAYBOOKS_INDEX (Level 0)]:\n"
                "<available_skills>\n"
                "- Playbook: Standard SMC/ICT and Macro Disciplinary Frameworks Active.\n"
                "</available_skills>"
            )

        selected: List[str] = []
        current_len = 75
        for item in skills_summary[:10]:
            if current_len + len(item) + 1 > 920:
                break
            selected.append(item)
            current_len += len(item) + 1
        entries = "\n".join(selected)
        return f"[AVAILABLE_PLAYBOOKS_INDEX (Level 0)]:\n<available_skills>\n{entries}\n</available_skills>"

    def _collect_symbol_playbooks(
        self,
        symbol: str,
        *,
        regime: Optional[str] = None,
        session_label: Optional[str] = None,
    ) -> tuple[Optional[str], list[tuple[int, int, str, str]]]:
        """Collect active canonical playbook match or delimiter-bounded scored candidates."""
        from monika.application.skills.frontmatter import parse_skill_frontmatter

        clean_sym = symbol.strip().upper()
        sym_lower = clean_sym.lower()
        sym_pattern = re.compile(rf"^(?:.*[_-])?{re.escape(sym_lower)}(?:[_-].*)?$")

        regime_tokens = {tok for tok in re.split(r"[^a-z0-9]+", (regime or "").lower()) if len(tok) >= 3}
        session_tokens = {tok for tok in re.split(r"[^a-z0-9]+", (session_label or "").lower()) if len(tok) >= 2}

        def _read_active_with_meta(path: Path) -> Optional[tuple[str, dict[str, Any]]]:
            if not path.exists():
                return None
            try:
                content = path.read_text(encoding="utf-8")
                meta, _ = parse_skill_frontmatter(content[:1024])
                if str(meta.get("status", "")).strip().lower() == "deprecated":
                    return None
                return content, meta
            except Exception as e:
                logger.warning(f"Failed to read Level 1 playbook {path}: {e}")
                return None

        def _score_candidate(path: Path, meta: dict[str, Any], content: str) -> int:
            score = 0
            status = str(meta.get("status", "")).strip().lower()
            if status in ("validated", "active"):
                score += 10
            haystack = f"{path.stem} {path.parent.name} {meta.get('tags', '')} {meta.get('description', '')} {content[:512]}".lower()
            for tok in regime_tokens:
                if tok in haystack:
                    score += 3
            for tok in session_tokens:
                if tok in haystack:
                    score += 3
            return score

        cryst_dirs = self._get_crystallized_dirs()
        exact_candidates: list[Path] = []
        for c_dir in cryst_dirs:
            exact_candidates.append(c_dir / sym_lower / "SKILL.md")
            exact_candidates.append(c_dir / f"{sym_lower}.md")
        exact_candidates.extend(
            [
                self.playbooks_dir / sym_lower / "SKILL.md",
                self.playbooks_dir / f"{sym_lower}-playbook" / "SKILL.md",
                self.playbooks_dir / f"{sym_lower}_playbook" / "SKILL.md",
                self.playbooks_dir / f"{sym_lower}.md",
                self.playbooks_dir / f"{sym_lower}_playbook.md",
            ]
        )
        for c in exact_candidates:
            res = _read_active_with_meta(c)
            if res is not None:
                return res[0], []

        scored_matches: list[tuple[int, int, str, str]] = []
        seen_cryst_names: set[str] = set()
        num_cryst = len(cryst_dirs)
        for dir_prio, sdir in enumerate((*cryst_dirs, self.playbooks_dir)):
            if not sdir.exists():
                continue
            candidates_in_dir: list[tuple[str, Path]] = [
                (md_file.stem.lower(), md_file) for md_file in sorted(sdir.glob("*.md")) if md_file.name != "SKILL.md"
            ]
            for sub_skill in sorted(sdir.glob("*/SKILL.md")):
                candidates_in_dir.append((sub_skill.parent.name.lower(), sub_skill))
            for cand_name, cand_path in candidates_in_dir:
                if dir_prio < num_cryst and cand_name in seen_cryst_names:
                    continue
                if sym_pattern.match(cand_name):
                    res = _read_active_with_meta(cand_path)
                    if res is not None:
                        if dir_prio < num_cryst:
                            seen_cryst_names.add(cand_name)
                        content, meta = res
                        sc = _score_candidate(cand_path, meta, content)
                        scored_matches.append((-sc, dir_prio, str(cand_path), content))

        scored_matches.sort(key=lambda item: (item[0], item[1], item[2]))
        if scored_matches:
            return None, scored_matches

        for gen_smc in (
            self.base_dir / "smc-ict-playbook" / "SKILL.md",
            self.base_dir / "smc_ict_playbook" / "SKILL.md",
            self.base_dir / "smc_ict_playbook.md",
        ):
            res = _read_active_with_meta(gen_smc)
            if res is not None:
                return res[0], []
        return None, []

    def get_level1_playbook(
        self,
        symbol: str,
        *,
        regime: Optional[str] = None,
        session_label: Optional[str] = None,
    ) -> Optional[str]:
        """Level 1: Retrieve symbol & regime specific playbook markdown without bloat."""
        exact_or_fallback, scored_matches = self._collect_symbol_playbooks(
            symbol, regime=regime, session_label=session_label
        )
        if exact_or_fallback is not None:
            return exact_or_fallback
        if scored_matches:
            return scored_matches[0][3]
        return None

    async def get_level1_playbook_reranked(
        self,
        symbol: str,
        *,
        regime: Optional[str] = None,
        session_label: Optional[str] = None,
        settings: Optional[Mapping[str, Any]] = None,
        client: Any = None,
    ) -> Optional[str]:
        """Load Level 1 playbook and filter contradictory regimes via 1-Pass Decision cross-encoder."""
        if type(self).get_level1_playbook is not _CANONICAL_GET_LEVEL1_PLAYBOOK:
            return self.get_level1_playbook(symbol, regime=regime, session_label=session_label)

        exact_or_fallback, scored_matches = self._collect_symbol_playbooks(
            symbol, regime=regime, session_label=session_label
        )
        if exact_or_fallback is not None:
            return exact_or_fallback
        if len(scored_matches) <= 1 or not _is_reranker_enabled(settings):
            return scored_matches[0][3] if scored_matches else None

        reranked = await rerank_candidates_with_decision_model(
            [
                {"id": idx, "label": Path(path).stem, "text": content[:800], "payload": content}
                for idx, (_, _, path, content) in enumerate(scored_matches[:6])
            ],
            query=f"Target setup context: symbol={symbol.strip().upper()}, regime={regime or 'unknown'}, session={session_label or 'unknown'}",
            settings=settings,
            client=client,
            top_k=1,
            drop_contradictory_threshold=0.55,
        )
        if reranked:
            return str(reranked[0]["payload"])
        return None

    def get_level2_reference(self, topic: str) -> Optional[str]:
        """
        Level 2: Load granular tactical micro-reference on-demand.
        """
        clean_topic = topic.strip().lower().replace(" ", "_")
        refs_dir = self.base_dir / "references"
        if not refs_dir.exists():
            return None

        for ref_file in refs_dir.glob("*.md"):
            if clean_topic in ref_file.stem.lower():
                try:
                    with open(ref_file, "r", encoding="utf-8") as f:
                        return f.read()
                except Exception as e:
                    logger.warning(f"Failed to read Level 2 reference {ref_file}: {e}")
        return None


# Alias for backward compatibility
def _is_reranker_enabled(settings: Optional[Mapping[str, Any]]) -> bool:
    ms_cfg = settings.get("memory_supervisor") if isinstance(settings, Mapping) else None
    if isinstance(ms_cfg, Mapping) and ms_cfg.get("decision_reranker_enabled") is not None:
        return bool(ms_cfg["decision_reranker_enabled"])
    return True


async def rerank_candidates_with_decision_model(
    items: Sequence[Mapping[str, Any]],
    *,
    query: str,
    settings: Optional[Mapping[str, Any]] = None,
    client: Any = None,
    top_k: int = 3,
    drop_contradictory_threshold: float = 0.55,
) -> list[dict[str, Any]]:
    """1-Pass Cross-Encoder Decision reranker stripping opposite-regime/contradictory memories."""
    item_list = [dict(it) for it in items]
    if not item_list or not _is_reranker_enabled(settings):
        return item_list[: max(1, top_k)]

    dec_client = resolve_native_decision_client(
        settings=settings,
        primary_client=client,
        gateway_role="decision_trigger_validator",
        task_role="decision_trigger_validator",
    )
    if dec_client is None:
        return item_list[: max(1, top_k)]

    bounded = item_list[:6]
    questions: dict[str, Any] = {}
    state_items: list[dict[str, Any]] = []
    for idx, it in enumerate(bounded, start=1):
        label = str(it.get("label") or f"cand_{idx}")
        snippet = str(it.get("text") or "")[:600]
        state_items.append({"idx": idx, "label": label, "snippet": snippet})
        questions[f"c{idx}_relevant"] = Noul(
            instructions=f"Is candidate [idx={idx} '{label}'] structurally relevant to '{query}'?"
        )
        questions[f"c{idx}_contradictory_regime"] = Noul(
            instructions=(
                f"Does candidate [idx={idx} '{label}'] prescribe the OPPOSITE market regime, stale direction, "
                f"or contradictory rule against '{query}'?"
            )
        )

    norm_q = (
        normalize_decisions_questions(questions, allow_indeterminate=True)
        if getattr(dec_client, "supports_native_decisions", False) is True
        else questions
    )
    try:
        res = await dec_client.classify_json(
            prompt="",
            state={"query": query, "candidates": state_items},
            decision_questions=norm_q,
            task_role="decision_trigger_validator",
        )
        if not isinstance(res, dict) or not res:
            return item_list[: max(1, top_k)]

        scored: list[tuple[float, dict[str, Any]]] = []
        for idx, it in enumerate(bounded, start=1):
            p_rel = extract_binary_prob(res, f"c{idx}_relevant")
            p_contra = extract_binary_prob(res, f"c{idx}_contradictory_regime")
            if p_contra is not None and p_contra >= drop_contradictory_threshold:
                continue
            rel_val = 0.5 if p_rel is None else p_rel
            contra_val = 0.0 if p_contra is None else p_contra
            score = rel_val * (1.0 - contra_val)
            scored.append((score, it))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [pair[1] for pair in scored[: max(1, top_k)]]
    except Exception as exc:
        logger.debug(f"[DecisionReranker] 1-pass cross-encoder bypassed: {exc}")
        return item_list[: max(1, top_k)]


_CANONICAL_GET_LEVEL1_PLAYBOOK = ProgressivePlaybookLoader.get_level1_playbook
ProgressiveMemoryLoader = ProgressivePlaybookLoader
