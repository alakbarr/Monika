# ==============================================================================
# File: skills/loader.py
# ==============================================================================
"""
Skills Loader: Sistem manajemen prompt modular.

Fungsi:
- Memisahkan logic Python dari instruksi prompt statis (playbook, SOP).
- Mendukung Prompt Caching dengan penggabungan file `.md`.
"""

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

logger = logging.getLogger("TradingAgent.SkillLoader")

from monika.core.paths import (
    get_skills_dir,
    get_runtime_skills_dir,
    get_runtime_playbooks_dir,
    get_static_skills_dir,
)

# Resolve canonical skills base directory
_SKILLS_DIR = get_skills_dir() / "trading"


def _sanitize_skill_name(name: str) -> str:
    """Sanitize skill name to prevent directory traversal outside skills folder."""
    if not name or not isinstance(name, str):
        raise ValueError(f"Invalid skill name: '{name}'")
    if ".." in name or "/" in name or "\\" in name:
        raise ValueError(f"Path traversal detected in skill name: '{name}'")
    clean = os.path.basename(name).strip()
    if not clean or clean.startswith("."):
        raise ValueError(f"Invalid skill name: '{name}'")
    return clean


import yaml


def parse_skill_frontmatter(content: str) -> tuple[dict, str]:
    """Parse YAML frontmatter delimited by --- if present (Phase 4.5)."""
    if not content or not content.startswith("---"):
        return {}, content

    parts = content.split("---", 2)
    if len(parts) >= 3:
        raw_yaml = parts[1]
        body = parts[2].lstrip("\r\n")
        try:
            meta = yaml.safe_load(raw_yaml) or {}
            if isinstance(meta, dict):
                return meta, body
        except Exception as e:
            logger.debug(f"Failed to parse skill YAML frontmatter: {e}")
            return {}, content
    return {}, content


@lru_cache(maxsize=1)
def _load_skills_lock_manifest() -> dict[str, str]:
    """Load and cache skills/skills-lock.json SHA-256 integrity map."""
    import json

    lock_path = get_static_skills_dir() / "skills-lock.json"
    if not lock_path.is_file():
        return {}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        files = data.get("files") if isinstance(data, dict) else {}
        if isinstance(files, dict):
            return {str(k).replace("\\", "/"): str(v) for k, v in files.items()}
    except Exception as exc:
        logger.warning(f"Failed to parse skills-lock.json: {exc}")
    return {}


def verify_skill_lock_integrity(path: Path, raw_bytes: Optional[bytes] = None) -> bool:
    """Verify static skill file SHA-256 against skills/skills-lock.json (CRLF/LF normalized)."""
    import hashlib

    static_root = get_static_skills_dir().resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(static_root):
        return True
    rel_key = resolved.relative_to(static_root).as_posix()
    manifest = _load_skills_lock_manifest()
    expected = manifest.get(rel_key)
    if not expected:
        return True
    content_bytes = raw_bytes if raw_bytes is not None else resolved.read_bytes()
    digest_raw = hashlib.sha256(content_bytes).hexdigest()
    if digest_raw == expected:
        return True
    digest_lf = hashlib.sha256(content_bytes.replace(b"\r\n", b"\n")).hexdigest()
    if digest_lf == expected:
        return True
    logger.warning(f"Skill integrity mismatch for '{rel_key}': expected {expected[:12]}, got {digest_lf[:12]}")
    return False


def _read_skill_raw(name: str) -> str:
    """Read raw file content without frontmatter processing."""
    clean_name = _sanitize_skill_name(name)
    variants = [
        clean_name,
        clean_name.replace("_", "-"),
        clean_name.replace("-", "_"),
    ]

    base_root = _SKILLS_DIR.parent.resolve()
    candidate_paths: list[Path] = []

    runtime_dir = get_runtime_skills_dir()
    for v in variants:
        # Dynamic runtime candidates (take precedence)
        candidate_paths.append(runtime_dir / "trading" / v / "SKILL.md")
        candidate_paths.append(runtime_dir / "trading" / f"{v}.md")
        candidate_paths.append(runtime_dir / "playbooks" / v / "SKILL.md")
        candidate_paths.append(runtime_dir / "playbooks" / f"{v}.md")
        candidate_paths.append(runtime_dir / "crystallized" / v / "SKILL.md")
        candidate_paths.append(runtime_dir / "crystallized" / f"{v}.md")
        candidate_paths.append(runtime_dir / "crystallized" / f"{v.removeprefix('crystallized_')}.md")
        # Static tracked candidates
        # 1. Folder-based in _SKILLS_DIR (e.g. trading/<v>/SKILL.md)
        candidate_paths.append(_SKILLS_DIR / v / "SKILL.md")
        # 2. Direct .md in _SKILLS_DIR
        candidate_paths.append(_SKILLS_DIR / f"{v}.md")
        # 3. Playbooks folder / flat
        candidate_paths.append(_SKILLS_DIR / "playbooks" / v / "SKILL.md")
        candidate_paths.append(_SKILLS_DIR / "playbooks" / f"{v}.md")
        # 4. Crystallized folder / flat
        candidate_paths.append(_SKILLS_DIR.parent / "crystallized" / v / "SKILL.md")
        candidate_paths.append(_SKILLS_DIR.parent / "crystallized" / f"{v}.md")
        candidate_paths.append(_SKILLS_DIR.parent / "crystallized" / f"{v.removeprefix('crystallized_')}.md")
        # 5. General folder
        candidate_paths.append(_SKILLS_DIR.parent / "general" / v / "SKILL.md")

    allowed_roots = [
        base_root,
        get_static_skills_dir().resolve(),
        runtime_dir.resolve(),
    ]
    for path in candidate_paths:
        if path.exists() and path.is_file() and path.stat().st_size > 0:
            resolved = path.resolve()
            if not any(resolved.is_relative_to(root) for root in allowed_roots):
                raise ValueError(f"Directory traversal detected outside skills folders: '{name}'")
            raw_bytes = path.read_bytes()
            verify_skill_lock_integrity(resolved, raw_bytes=raw_bytes)
            return raw_bytes.decode("utf-8")

    raise FileNotFoundError(f"Skill '{name}' not found at {_SKILLS_DIR}. Available skills: {list_skills()}")


@lru_cache(maxsize=64)
def get_skill_metadata(name: str) -> dict:
    """Retrieve frontmatter metadata dictionary for a skill (Phase 4.5)."""
    try:
        raw = _read_skill_raw(name)
        meta, _ = parse_skill_frontmatter(raw)
        return meta
    except Exception:
        return {}


def is_skill_active(skill_name: str, context: Optional[dict] = None) -> bool:
    """Check whether a skill should be activated given runtime context (Phase 4.5).
    Evaluates:
      - requires_tools: all required tools must be present in context['tools']
      - fallback_for_tools: skill only activates if NONE of these tools are present
      - markets: active market category or symbol must match
    """
    if not context:
        return True

    meta = get_skill_metadata(skill_name)
    if not meta:
        return True

    active_tools = set(context.get("tools") or context.get("available_tools") or [])
    active_market = str(context.get("market") or "").lower()
    active_symbol = str(context.get("symbol") or "").upper()

    # 1. requires_tools: all must be available
    req_tools = meta.get("requires_tools")
    if req_tools:
        if isinstance(req_tools, str):
            req_tools = [req_tools]
        if active_tools and not all(t in active_tools for t in req_tools):
            return False

    # 2. fallback_for_tools: if any tool present, skill is skipped
    fallback_tools = meta.get("fallback_for_tools")
    if fallback_tools:
        if isinstance(fallback_tools, str):
            fallback_tools = [fallback_tools]
        if any(t in active_tools for t in fallback_tools):
            return False

    # 3. markets: must match active market or symbol
    markets = meta.get("markets")
    if markets:
        if isinstance(markets, str):
            markets = [markets]
        markets_lower = [m.lower() for m in markets]
        matched = False
        if active_market and active_market in markets_lower:
            matched = True
        if active_symbol and any(m.upper() in active_symbol for m in markets):
            matched = True
        if not matched and (active_market or active_symbol):
            return False

    return True


@lru_cache(maxsize=64)
def load_skill(name: str, strip_frontmatter: bool = True) -> str:
    """Muat isi skill markdown berdasarkan nama (tanpa .md), mencari di trading/, trading/playbooks/, dan crystallized/."""
    content = _read_skill_raw(name)
    if strip_frontmatter:
        _, content = parse_skill_frontmatter(content)
    logger.debug(f"Loaded skill '{name}' ({len(content)} chars)")
    return content


def list_skills() -> list[str]:
    """List semua file skill yang terdeteksi di direktori trading/, trading/playbooks/, dan crystallized/."""
    if not _SKILLS_DIR.exists():
        return []
    skills: list[str] = []

    def _collect_skill_identifiers(p: Path) -> None:
        if p.name == "SKILL.md":
            folder_name = p.parent.name
            if not folder_name.startswith(".") and not folder_name.startswith("_"):
                skills.append(folder_name)
                skills.append(folder_name.replace("-", "_"))
                skills.append(folder_name.replace("_", "-"))
        elif p.suffix == ".md" and not p.name.startswith("."):
            stem = p.stem
            skills.append(stem)
            skills.append(stem.replace("-", "_"))
            skills.append(stem.replace("_", "-"))

    # 1. Trading skills directory: folder/SKILL.md and direct .md
    for p in _SKILLS_DIR.glob("*/SKILL.md"):
        _collect_skill_identifiers(p)
    for p in _SKILLS_DIR.glob("*.md"):
        if p.name != "SKILL.md":
            _collect_skill_identifiers(p)

    # 2. Playbooks directory
    playbooks_dir = _SKILLS_DIR / "playbooks"
    if playbooks_dir.exists():
        for p in playbooks_dir.glob("*/SKILL.md"):
            _collect_skill_identifiers(p)
        for p in playbooks_dir.glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)

    # 3. Crystallized directory
    cryst_dir = _SKILLS_DIR.parent / "crystallized"
    if cryst_dir.exists():
        for p in cryst_dir.glob("*/SKILL.md"):
            _collect_skill_identifiers(p)
        for p in cryst_dir.glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)

    # 4. General skills directory
    gen_dir = _SKILLS_DIR.parent / "general"
    if gen_dir.exists():
        for p in gen_dir.glob("*/SKILL.md"):
            _collect_skill_identifiers(p)
        for p in gen_dir.glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)

    # 5. Runtime dynamic skills directory
    rt_dir = get_runtime_skills_dir()
    if rt_dir.exists():
        for p in (rt_dir / "trading").glob("*/SKILL.md"):
            _collect_skill_identifiers(p)
        for p in (rt_dir / "trading").glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)
        for p in (rt_dir / "playbooks").glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)
        for p in (rt_dir / "crystallized").glob("*/SKILL.md"):
            _collect_skill_identifiers(p)
        for p in (rt_dir / "crystallized").glob("*.md"):
            if p.name != "SKILL.md":
                _collect_skill_identifiers(p)

    return list(dict.fromkeys(skills))


def is_playbook_eligible(skill_name: str, context: Optional[dict] = None) -> bool:
    """Verify if a playbook is currently eligible for production use (not demoted/archived in ledger)."""
    try:
        from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager

        mgr = PlaybookLifecycleManager()
        meta = (
            mgr.get_metadata(skill_name)
            or mgr.get_metadata(f"{skill_name}.md")
            or mgr.get_metadata(skill_name.removesuffix(".md"))
        )
        if meta and meta.status in ("archived", "demoted", "stale"):
            logger.info(
                f"[ProgressiveDisclosure] Skipping ineligible/demoted playbook: {skill_name} (status={meta.status})"
            )
            return False
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")
    return True


def get_progressive_playbook_index(symbol: Optional[str] = None) -> str:
    """Level 0: Compact index of available playbooks and setups (< 150 tokens)."""
    try:
        from monika.application.analysis.memory.progressive_loader import ProgressivePlaybookLoader

        loader = ProgressivePlaybookLoader()
        return loader.get_level0_index()
    except Exception as e:
        logger.debug(f"Progressive playbook loader fallback: {e}")
        return "[AVAILABLE_PLAYBOOKS_INDEX (Level 0)]: SMC/ICT liquidity sweep, order block, and FVG playbooks active."


def compose_system_prompt(
    *skill_names: str,
    separator: str = "\n\n---\n\n",
    max_tokens: Optional[int] = None,
    progressive: bool = False,
    sandwich_bottom_anchor: Optional[str] = None,
    **template_vars,
) -> str:
    """Rangkai beberapa skill menjadi satu system prompt dan isi template variables."""
    # Check if max_tokens or progressive was passed via kwargs or explicitly
    if max_tokens is None and "max_tokens" in template_vars:
        max_tokens = template_vars.pop("max_tokens")
    if not progressive and "progressive" in template_vars:
        progressive = bool(template_vars.pop("progressive"))
    if sandwich_bottom_anchor is None and "sandwich_bottom_anchor" in template_vars:
        sandwich_bottom_anchor = template_vars.pop("sandwich_bottom_anchor")

    runtime_context = template_vars.pop("context", None) or template_vars.pop("active_context", None) or {}

    parts = []
    included_index = False

    for name in skill_names:
        # Filter with Playbook Ledger FSM
        if not is_playbook_eligible(name, runtime_context):
            continue

        if runtime_context and not is_skill_active(name, runtime_context):
            logger.debug(f"Skill '{name}' skipped by conditional activation (Phase 4.5)")
            continue

        # Progressive Disclosure: list-then-load for bulky playbooks
        is_bulky_playbook = "playbook" in name.lower() or name.startswith("alpha_")
        if progressive and is_bulky_playbook:
            active_setup = str(
                runtime_context.get("setup")
                or runtime_context.get("pattern")
                or runtime_context.get("focus_playbook")
                or ""
            ).lower()
            # If explicit setup matches, load full content (Level 1)
            if active_setup and (active_setup in name.lower() or name.lower() in active_setup):
                try:
                    parts.append(load_skill(name))
                except FileNotFoundError:
                    continue
            else:
                # Include compact index once instead of entire bulky text
                if not included_index:
                    parts.append(get_progressive_playbook_index(symbol=runtime_context.get("symbol")))
                    included_index = True
            continue

        try:
            parts.append(load_skill(name))
        except FileNotFoundError as e:
            logger.warning(f"Skill not found during compose: {e}")
            # Graceful degradation: skip missing skill, don't crash
            continue

    composed = separator.join(parts)

    # Auto-include performance notes if they exist
    # (only for stage 2 compositions that include smc_ict_playbook)
    if "smc_ict_playbook" in skill_names and "performance_notes" not in skill_names:
        try:
            performance_notes = load_skill("performance_notes")
            if performance_notes and len(performance_notes) > 100:
                composed = composed + separator + performance_notes
        except FileNotFoundError:
            logger.debug("Optional performance_notes skill not present.")

    if sandwich_bottom_anchor:
        composed = composed + separator + sandwich_bottom_anchor.strip()

    if template_vars:
        import re

        escaped_keys = [re.escape(str(k)) for k in template_vars.keys()]
        if escaped_keys:

            def _replace_match(m: re.Match) -> str:
                key = m.group(1) or m.group(2)
                return str(template_vars.get(key, m.group(0)))

            pattern = re.compile(r"\{\{(" + "|".join(escaped_keys) + r")\}\}|\{(" + "|".join(escaped_keys) + r")\}")
            composed = pattern.sub(_replace_match, composed)

    if max_tokens:
        try:

            def _estimate_tokens(text: str) -> int:
                return max(1, len(text) // 4) if text else 0

            def _truncate_to_budget(text: str, budget: int) -> str:
                max_chars = max(0, int(budget) * 4)
                return text[:max_chars] if len(text) > max_chars else text

            current = _estimate_tokens(composed)
            if current > max_tokens:
                if "performance_notes" in skill_names or "performance notes" in composed.lower():
                    logger.warning(
                        f"Skill composition {current} tok exceeds budget {max_tokens}. Pruning optional performance notes to preserve core rules."
                    )
                    lines = composed.split(separator)
                    filtered = [
                        l
                        for l in lines
                        if "performance_notes" not in l.lower() and "historical execution notes" not in l.lower()
                    ]
                    composed = separator.join(filtered)
                    current = _estimate_tokens(composed)
                if current > max_tokens:
                    if sandwich_bottom_anchor:
                        anchor_tokens = _estimate_tokens(sandwich_bottom_anchor)
                        body_budget = max(500, max_tokens - anchor_tokens - 50)
                        composed = (
                            _truncate_to_budget(composed, body_budget) + separator + sandwich_bottom_anchor.strip()
                        )
                    else:
                        composed = _truncate_to_budget(composed, max_tokens)
        except Exception as e:
            logger.debug(f"Max tokens enforcement non-fatal: {e}")

    return composed


def invalidate_cache() -> None:
    """Kosongkan cache memori LRU untuk skill dan metadata."""
    load_skill.cache_clear()
    get_skill_metadata.cache_clear()
    logger.info("Skill and metadata caches cleared")


def get_dynamic_micro_skills(symbol: str, context: Optional[dict] = None) -> list[str]:
    """Menghasilkan list skill yang terarah dinamis berdasarkan aset dan regim pasar."""
    sym = (symbol or "").strip().upper().replace("/", "")
    ctx = context or {}

    # Base core skills present in all analytical agents
    skills = [
        "adjudication_framework",
        "central_banks_framework",
        "smc_ict_playbook",
        "market_dynamics_framework",
        "liquidity_and_macro_edge",
        "post_event_orderflow_absorption",
        "risk_management_principles",
        "session_timing_rules",
        "lessons_learned",
    ]

    # Asset-specific micro-agent playbooks
    if sym in ("BTCUSD", "ETHUSD", "SOLUSD") or "crypto" in sym.lower():
        if "crypto_analysis" not in skills:
            skills.insert(1, "crypto_analysis")
    elif sym in ("XAUUSD", "XTIUSD", "XBRUSD", "BRENT", "XAGUSD") or "commodity" in sym.lower():
        if "commodity_analysis" not in skills:
            skills.insert(1, "commodity_analysis")
    elif sym in ("USDIDR", "IDR") or "idr" in sym.lower():
        if "emerging-markets-idr" not in skills:
            skills.insert(1, "emerging-markets-idr")

    # Active empirical playbook injection from quantitative screener
    active_pb = str(ctx.get("active_playbook") or ctx.get("playbook_id") or "").strip()
    if active_pb:
        for candidate in (active_pb, f"{active_pb}_playbook", active_pb.removesuffix("_playbook")):
            candidate_clean = candidate.lower()
            rt_pb = get_runtime_playbooks_dir() / f"{candidate_clean}.md"
            pb_path = _SKILLS_DIR / "playbooks" / f"{candidate_clean}.md"
            if (rt_pb.exists() or pb_path.exists()) and candidate_clean not in skills:
                skills.insert(2, candidate_clean)
                break

    # Dynamic autonomous micro-playbook routing by regime
    regime = str(ctx.get("regime") or ctx.get("macro_regime") or "").lower().strip()
    if regime:
        regime_tokens = [regime]
        if "trend" in regime:
            regime_tokens.extend(["trend", "trending"])
        elif "range" in regime or "chop" in regime:
            regime_tokens.extend(["range", "ranging", "chop"])
        elif regime.endswith("ing"):
            regime_tokens.append(regime[:-3])
        elif regime.endswith("e"):
            regime_tokens.append(regime[:-1] + "ing")
        else:
            regime_tokens.append(regime + "ing")

        seen_candidates = set()
        matched = False
        for r in regime_tokens:
            for candidate_playbook in (f"{sym.lower()}_{r}_playbook", f"{sym.lower()}_{r}"):
                if candidate_playbook not in seen_candidates:
                    seen_candidates.add(candidate_playbook)
                    rt_playbook = get_runtime_playbooks_dir() / f"{candidate_playbook}.md"
                    playbook_path = _SKILLS_DIR / "playbooks" / f"{candidate_playbook}.md"
                    if (rt_playbook.exists() or playbook_path.exists()) and candidate_playbook not in skills:
                        skills.insert(2, candidate_playbook)
                        matched = True
                        break
            if matched:
                break

        if not matched:
            try:
                from monika.domain.market.playbook_screener import PlaybookRegistry

                specs = PlaybookRegistry.load_playbooks_for_symbol(sym)
                target_regimes = set(regime_tokens)
                if "trend" in regime:
                    target_regimes.update(["trending", "trend"])
                if "range" in regime or "chop" in regime or "mean" in regime:
                    target_regimes.update(["mean_reverting", "range", "ranging"])
                if "break" in regime:
                    target_regimes.update(["breakout", "expansion"])
                if "volatil" in regime:
                    target_regimes.update(["volatile", "high_volatility"])
                if "compress" in regime or "squeeze" in regime:
                    target_regimes.update(["compression", "low_volatility"])

                for spec in specs:
                    if spec.regime.lower() in target_regimes and spec.name not in skills:
                        skills.insert(2, spec.name)
                        matched = True
                        break
            except Exception as e:
                logger.debug(f"PlaybookRegistry regime load non-fatal: {e}")

    # Crystallized operational playbooks (closed-loop learning)
    try:
        from monika.application.skills.crystallized_registry import (
            get_crystallized_skills_for_symbol,
            is_skill_deprecated,
        )

        crystallized = get_crystallized_skills_for_symbol(sym)
        for c_name in crystallized[:2]:
            if c_name not in skills and not is_skill_deprecated(c_name):
                skills.insert(2, c_name)
        # Exclude any deprecated skill that might be in the candidate list
        skills = [s for s in skills if not is_skill_deprecated(s)]
    except Exception as e:
        logger.debug(f"Crystallized skills load non-fatal: {e}")

    return skills


class SafeDict(dict):
    """Dict helper yang biarkan {key} tak tersentuh jika variabel tidak diprovide."""

    def __missing__(self, key: str) -> str:
        return f"{{{key}}}"


# Backward compat alias
_SafeDict = SafeDict

__all__ = [
    "load_skill",
    "list_skills",
    "get_skill_metadata",
    "compose_system_prompt",
    "get_dynamic_micro_skills",
    "invalidate_cache",
    "SafeDict",
    "_SKILLS_DIR",
]
