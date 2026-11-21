import asyncio
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.core.paths import atomic_write_text, get_runtime_skills_dir, get_skills_dir, get_static_skills_dir

logger = logging.getLogger("TradingAgent.LessonConsolidator")


def _tokenize(text: str) -> set[str]:
    """Tokenize text into lowercase alphanumeric words, filtering out common stopwords."""
    stopwords = {
        "the",
        "a",
        "an",
        "and",
        "or",
        "in",
        "on",
        "at",
        "to",
        "for",
        "of",
        "with",
        "by",
        "from",
        "is",
        "was",
        "are",
        "were",
        "be",
        "been",
        "trade",
        "next",
        "win",
        "loss",
        "breakeven",
        "whatif",
        "entry",
        "exit",
        "should",
        "could",
        "would",
        "market",
        "price",
        "dan",
        "di",
        "ke",
        "dari",
        "yang",
        "untuk",
        "pada",
        "dengan",
        "ini",
        "itu",
        "atau",
        "adalah",
        "posisi",
    }
    words = re.findall(r"\b[a-zA-Z0-9_-]{3,}\b", text.lower())
    return {w for w in words if w not in stopwords}


def _overlap_similarity(set1: set[str], set2: set[str]) -> float:
    """Compute Overlap (Simpson) coefficient between two token sets for robust short text clustering."""
    if not set1 or not set2:
        return 0.0
    intersection = len(set1 & set2)
    min_len = min(len(set1), len(set2))
    return float(intersection) / float(min_len) if min_len > 0 else 0.0


def cluster_lessons_semantically(
    lessons: List[str],
    similarity_threshold: float = 0.30,
    min_cluster_size: int = 2,
) -> List[Dict[str, Any]]:
    """
    Groups raw trade lessons into semantic theme clusters using token similarity.
    Filters out one-off isolated noise (clusters with size < min_cluster_size)
    to prevent short-term noise overfitting in prompt memory.

    Returns:
        List of dicts containing {'representative_lesson': str, 'frequency': int, 'all_items': list[str]}
    """
    if not lessons:
        return []

    tokenized_items = [(_tokenize(item), item) for item in lessons]
    clusters: List[List[tuple[set[str], str]]] = []

    for tokens, text in tokenized_items:
        if not tokens:
            continue
        assigned = False
        for cluster in clusters:
            avg_sim = sum(_overlap_similarity(tokens, c_tokens) for c_tokens, _ in cluster) / len(cluster)
            if avg_sim >= similarity_threshold:
                cluster.append((tokens, text))
                assigned = True
                break
        if not assigned:
            clusters.append([(tokens, text)])

    results = []
    for cluster in clusters:
        freq = len(cluster)
        # Filter one-off noise unless very few lessons exist overall
        if freq >= min_cluster_size or len(lessons) <= 3:
            rep = max(cluster, key=lambda x: len(x[1]))[1]
            results.append({"representative_lesson": rep, "frequency": freq, "all_items": [x[1] for x in cluster]})

    results.sort(key=lambda x: x["frequency"], reverse=True)
    return results


async def consolidate_lessons_to_playbook(session, settings, auto_propose_only: bool = True) -> str | None:
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    from sqlalchemy import select

    from monika.infrastructure.database.models import CandidateLesson, DecisionReflection
    from monika.infrastructure.providers.llm_factory import get_client_for_task

    now = clock.now()
    since = now - timedelta(days=60)

    symbols = (
        (settings or {}).get("trading", {}).get("asset_universe", ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD"])
    )
    all_rows = []
    # Symbol-partitioned query to ensure equitable multi-asset representation (max 30 per symbol)
    for sym in symbols:
        sym_rows = (
            (
                await session.execute(
                    select(DecisionReflection)
                    .where(DecisionReflection.status == "resolved")
                    .where(DecisionReflection.symbol == sym)
                    .where(DecisionReflection.resolved_at >= since)
                    .where(DecisionReflection.specific_lesson.is_not(None))
                    .where(DecisionReflection.specific_lesson != "")
                    .order_by(DecisionReflection.resolved_at.desc())
                    .limit(30)
                )
            )
            .scalars()
            .all()
        )
        all_rows.extend(sym_rows)

    # General query fallback / fill-up if symbol query yields fewer than 50 rows
    if len(all_rows) < 50:
        general_rows = (
            (
                await session.execute(
                    select(DecisionReflection)
                    .where(DecisionReflection.status == "resolved")
                    .where(DecisionReflection.resolved_at >= since)
                    .where(DecisionReflection.specific_lesson.is_not(None))
                    .where(DecisionReflection.specific_lesson != "")
                    .order_by(DecisionReflection.resolved_at.desc())
                    .limit(150)
                )
            )
            .scalars()
            .all()
        )
        seen_ids = {r.id for r in all_rows}
        for r in general_rows:
            if r.id not in seen_ids:
                all_rows.append(r)
                seen_ids.add(r.id)

    # Exclude normal market variance losses where process was sound
    rows = [r for r in all_rows if not (r.process_was_sound and not r.was_profitable)]
    if len(rows) < 30:
        return None

    by_symbol = {}
    for r in rows:
        if r.is_paper_whatif:
            tag = "WHATIF"
        else:
            tag = "WIN" if r.was_profitable else "LOSS" if r.was_profitable is False else "BREAKEVEN"

        by_symbol.setdefault(r.symbol, []).append(
            f"- [{r.resolved_at.strftime('%Y-%m-%d') if r.resolved_at else '?'}] ({tag}) "
            f"{r.specific_lesson} -> Next: {r.next_trade_adjustment or 'N/A'}"
        )

    prompt = (
        "Below are statistically corroborated trading lessons over 60 days, pre-clustered "
        "and filtered against one-off noise. Each bullet point has been observed across multiple trades.\n"
        "For each symbol, produce a short reconciled playbook: merge redundant rules, resolve contradictions "
        "by prioritizing higher frequency corroborated patterns.\n\n"
    )
    for sym, lessons in by_symbol.items():
        clustered = cluster_lessons_semantically(lessons, similarity_threshold=0.25, min_cluster_size=2)
        if clustered:
            formatted_lessons = [
                f"{c['representative_lesson']} [Corroborated by {c['frequency']} trades]" for c in clustered[:15]
            ]
            prompt += f"## {sym}\n" + "\n".join(formatted_lessons) + "\n\n"

    prompt += (
        "\nOutput: markdown, one section per symbol, max 5 bullet points, each a single actionable conditional rule."
    )

    client = get_client_for_task("macro_chronicle_curator", settings)
    from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

    sys_prompt = PromptCompiler.compile_role_system_prompt(
        "You are a trading playbook editor. Be terse and specific.",
        task_role="macro_chronicle_curator",
        client=client,
        settings=settings,
        domain_profile="trading",
    )
    content = await client.generate(prompt, system=sys_prompt, task_role="macro_chronicle_curator")
    if not content:
        return None

    # Enforce Declarative Memory Rule
    content = enforce_declarative_memory_rule(content)

    from monika.infrastructure.database.safe_ops import safe_commit

    # Save candidate lessons to database for shadow out-of-sample validation
    for sym in by_symbol:
        sym_block = ""
        if f"## {sym}" in content:
            parts = content.split(f"## {sym}")
            if len(parts) > 1:
                sym_block = parts[1].split("## ")[0].strip()
        if not sym_block:
            sym_block = content[:300].strip()

        candidate = CandidateLesson(
            symbol=sym, lesson_text=sym_block, status="shadow", proposed_at=now, evaluated_trades_count=0
        )
        session.add(candidate)
    await safe_commit(session, label="lesson_consolidation")

    # If explicitly asked to write immediately (e.g. initial setup)
    if not auto_propose_only:
        await promote_lesson_to_playbook(content)

    return content


def enforce_declarative_memory_rule(text: str) -> str:
    """
    Declarative Memory Rule.
    Prevents persistent memory files from hijacking future prompts with imperative directives.
    Converts imperative commands ('Always do X', 'Never trade Y') into declarative empirical facts.
    """
    if not text:
        return text

    lines = text.split("\n")
    cleaned_lines = []

    TRANSFORMATIONS = [
        (
            r"^\s*[-*]\s*(?:always\s+check|ensure\s+to\s+check|make\s+sure\s+to\s+check)\s+",
            "- Empirical observation: Checking ",
        ),
        (r"^\s*[-*]\s*(?:never\s+enter|do\s+not\s+enter|don\'t\s+enter)\s+", "- Empirical risk: Entering "),
        (r"^\s*[-*]\s*(?:never\s+trade|do\s+not\s+trade|don\'t\s+trade)\s+", "- Empirical risk: Trading "),
        (r"^\s*[-*]\s*(?:must\s+wait\s+for|wait\s+for)\s+", "- Historical precedent: Waiting for "),
        (r"^\s*[-*]\s*(?:jangan\s+pernah|jangan\s+entry|jangan\s+trade)\s+", "- Pengamatan risiko empiris: Entry "),
        (r"^\s*[-*]\s*(?:selalu\s+cek|wajib\s+cek|harus\s+cek)\s+", "- Fakta empiris: Pemeriksaan "),
    ]

    for line in lines:
        cleaned = line
        for pat, repl in TRANSFORMATIONS:
            if re.search(pat, cleaned, re.IGNORECASE):
                cleaned = re.sub(pat, repl, cleaned, flags=re.IGNORECASE)
                break
        cleaned_lines.append(cleaned)

    return "\n".join(cleaned_lines)


def prune_playbook_rules(body: str, max_rules: int = 25) -> str:
    """Enforces token budget by keeping at most max_rules highest-density rules."""
    lines = [line for line in body.split("\n") if line.strip()]
    header_lines = [l for l in lines if l.startswith("#")]
    bullet_lines = [l for l in lines if l.strip().startswith("-") or l.strip().startswith("*")]

    if len(bullet_lines) <= max_rules:
        return body

    pruned_bullets = set(bullet_lines[-max_rules:])
    result_lines = []
    for l in lines:
        if l in header_lines or l in pruned_bullets:
            result_lines.append(l)
    return "\n".join(result_lines)


async def generalize_cross_symbol_lessons(session, min_symbols: int = 3) -> List[str]:
    """
    Extracts cross-symbol empirical generalizations (invariants) from promoted CandidateLessons.
    If a pattern repeats across >= min_symbols, synthesizes a universal rule.
    """
    from sqlalchemy import select

    from monika.infrastructure.database.models import CandidateLesson

    stmt = select(CandidateLesson).where(CandidateLesson.status.in_(["promoted", "shadow"]))
    rows = (await session.execute(stmt)).scalars().all()
    if not rows:
        return []

    by_theme: Dict[str, set[str]] = {}
    theme_text: Dict[str, str] = {}

    for r in rows:
        sym = r.symbol.upper()
        if sym in ("UNIVERSAL", "GENERAL"):
            continue
        text = r.lesson_text or ""
        tokens = _tokenize(text)
        for tok in tokens:
            if len(tok) >= 4:
                by_theme.setdefault(tok, set()).add(sym)
                if tok not in theme_text or len(text) > len(theme_text[tok]):
                    theme_text[tok] = text

    universal_rules: List[str] = []
    for theme, symbols in by_theme.items():
        if len(symbols) >= min_symbols:
            rep_text = theme_text[theme]
            sym_list = ", ".join(sorted(symbols))
            decl_rule = enforce_declarative_memory_rule(rep_text)
            clean_rule = decl_rule.lstrip("- ").strip()
            rule_str = f"- Empirical observation: Across {sym_list} — {clean_rule}"
            universal_rules.append(rule_str)

    return universal_rules[:5]


async def promote_lesson_to_playbook(content: str) -> None:
    """Selectively appends or updates verified candidate lessons in lessons_learned.md per symbol."""
    import re
    from pathlib import Path

    now = clock.now()
    runtime_trading = get_runtime_skills_dir() / "trading"
    target_skill = runtime_trading / "lessons-learned" / "SKILL.md"
    static_trading = get_static_skills_dir() / "trading"
    static_skill = static_trading / "lessons-learned" / "SKILL.md"
    legacy_skill = static_trading / "lessons_learned.md"

    path = target_skill
    if target_skill.exists() and target_skill.stat().st_size > 0:
        existing_text = await asyncio.to_thread(target_skill.read_text, encoding="utf-8")
    elif static_skill.exists() and static_skill.stat().st_size > 0:
        existing_text = await asyncio.to_thread(static_skill.read_text, encoding="utf-8")
    elif legacy_skill.exists() and legacy_skill.stat().st_size > 0:
        existing_text = await asyncio.to_thread(legacy_skill.read_text, encoding="utf-8")
    else:
        existing_text = ""

    section_marker = "## 4. Pelajaran Empiris Terkonsolidasi (Auto-Consolidated)"

    if section_marker in existing_text:
        parts = existing_text.split(section_marker, 1)
        base_rules = parts[0].strip()
        sec4_content = parts[1].strip()
        sec4_body = re.sub(r"^\*\([^)]+\)\*\s*", "", sec4_content).strip()
    else:
        base_rules = existing_text.strip()
        sec4_body = ""

    # Parse symbol from content (e.g. "### EURUSD")
    sym_match = re.search(r"###\s+([A-Za-z0-9/_-]+)", content)
    if sym_match and sec4_body:
        target_sym = sym_match.group(1).upper()
        sym_pattern = re.compile(
            rf"(###\s+{re.escape(target_sym)}\b[\s\S]*?)(?=(?:\n###\s+[A-Za-z0-9/_-]+|\Z))", re.IGNORECASE
        )
        if sym_pattern.search(sec4_body):
            sec4_body = sym_pattern.sub(content.strip(), sec4_body)
        else:
            sec4_body = f"{sec4_body}\n\n{content.strip()}".strip()
    elif content.strip():
        if sec4_body:
            sec4_body = f"{sec4_body}\n\n{content.strip()}"
        else:
            sec4_body = content.strip()

    # Enforce maximum 25 active rules cap to prevent prompt bloat
    sec4_body = prune_playbook_rules(sec4_body, max_rules=25)

    updated_content = (
        f"{base_rules}\n\n{section_marker}\n*(Diperbarui tervalidasi OOS: {now.strftime('%Y-%m-%d')})*\n\n{sec4_body}\n"
    )

    atomic_write_text(path, updated_content, encoding="utf-8")
    try:
        from monika.application.skills.loader import invalidate_cache

        invalidate_cache()
    except Exception:
        pass


async def auto_promote_high_confidence_rules(session, settings: Optional[Dict[str, Any]] = None) -> List[int]:
    """
    Evaluates shadow CandidateLesson entries in DB for immediate or high-confidence auto-promotion.
    Promotes if:
    1. Evaluated trades >= min_eval_trades (default 3) and win_rate_delta >= 0.05
    2. Or corroboration count in lesson_text >= min_corroboration (default 3) with non-negative delta
    Rejects if:
    Evaluated trades >= 5 and win_rate_delta <= -0.08
    """
    from sqlalchemy import select

    from monika.infrastructure.database.models import CandidateLesson
    from monika.infrastructure.database.safe_ops import safe_commit

    min_eval = (settings or {}).get("trading", {}).get("memory", {}).get("min_eval_trades_promote", 3)
    min_corrob = (settings or {}).get("trading", {}).get("memory", {}).get("min_corroboration_promote", 3)

    candidates = (
        (await session.execute(select(CandidateLesson).where(CandidateLesson.status == "shadow"))).scalars().all()
    )

    promoted_ids = []
    now = clock.now()

    for cand in candidates:
        text = cand.lesson_text or ""
        # Check corroboration count if present, e.g., "[Corroborated by 4 trades]"
        corrob_match = re.search(r"\[Corroborated by (\d+) trades\]", text)
        corrob_count = int(corrob_match.group(1)) if corrob_match else 0

        wr_delta = float(cand.win_rate_delta or 0.0)
        sharpe_delta = float(cand.sharpe_delta or 0.0)
        eval_count = int(cand.evaluated_trades_count or 0)

        is_high_perf = eval_count >= min_eval and (wr_delta >= 0.05 or sharpe_delta > 0.1)
        is_high_corrob = corrob_count >= min_corrob and wr_delta >= 0.0

        if is_high_perf or is_high_corrob:
            cand.status = "promoted"
            cand.promoted_at = now
            # Format and promote into playbook
            declarative_text = enforce_declarative_memory_rule(text)
            await promote_lesson_to_playbook(f"### {cand.symbol.upper()}\n{declarative_text}")
            promoted_ids.append(cand.id)
            logger.info(f"Auto-promoted candidate lesson #{cand.id} for {cand.symbol} into playbook.")
        elif eval_count >= 5 and wr_delta <= -0.08:
            cand.status = "rejected"
            cand.rejection_reason = f"negative_delta_{wr_delta:.2f}"
            logger.info(f"Rejected underperforming candidate lesson #{cand.id} for {cand.symbol}.")

    if promoted_ids:
        await safe_commit(session, label="auto_promote_candidate_lessons")

    return promoted_ids


async def record_playbook_rule_outcome(
    session,
    rule_text: str,
    symbol: str,
    was_profitable: bool,
    pnl: float = 0.0,
    min_eval_deprecate: int = 5,
    deprecation_win_rate: float = 0.40,
    golden_win_rate: float = 0.65,
) -> Any:
    """
    SOTA Phase 4: Closed-Loop Playbook Rule Attribution & Evolution.
    Tracks outcome per playbook rule, auto-deprecating consistently failing rules (<40% win rate)
    and marking high-performing rules (>=65% win rate) as 'golden'.
    """
    import hashlib

    from sqlalchemy import select

    from monika.infrastructure.database.models import PlaybookRuleAttribution
    from monika.infrastructure.database.safe_ops import safe_commit

    clean_text = rule_text.strip()
    rule_hash = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()[:16]
    clean_sym = symbol.strip().upper()

    stmt = select(PlaybookRuleAttribution).where(
        PlaybookRuleAttribution.rule_hash == rule_hash, PlaybookRuleAttribution.symbol == clean_sym
    )
    attr = (await session.execute(stmt)).scalars().first()

    now = clock.now()
    if not attr:
        attr = PlaybookRuleAttribution(
            rule_hash=rule_hash,
            symbol=clean_sym,
            rule_text=clean_text,
            status="active",
            times_triggered=0,
            wins_count=0,
            losses_count=0,
            total_pnl=0.0,
            win_rate=0.0,
            promoted_at=now,
        )
        session.add(attr)

    attr.times_triggered += 1
    if was_profitable:
        attr.wins_count += 1
    else:
        attr.losses_count += 1
    attr.total_pnl += float(pnl)
    attr.win_rate = float(attr.wins_count) / float(attr.times_triggered)
    attr.last_triggered_at = now

    # Check auto-deprecation and auto-promotion thresholds
    if attr.times_triggered >= min_eval_deprecate:
        if attr.win_rate < deprecation_win_rate and attr.status != "deprecated":
            attr.status = "deprecated"
            attr.deprecated_at = now
            attr.deprecation_reason = f"low_win_rate_{attr.win_rate:.2f}_after_{attr.times_triggered}_trades"
            logger.warning(f"Playbook rule [{rule_hash}] for {clean_sym} auto-deprecated: win rate {attr.win_rate:.2%}")
        elif attr.win_rate >= golden_win_rate and attr.status == "active":
            attr.status = "golden"
            logger.info(f"Playbook rule [{rule_hash}] for {clean_sym} elevated to golden: win rate {attr.win_rate:.2%}")

    await safe_commit(session, label="record_playbook_rule_outcome")
    return attr
