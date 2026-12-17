# ==============================================================================
# Package: monika.application.agent.harness
# File: summary_compactor.py
# ==============================================================================

"""
Structured Domain Extraction & Auxiliary/Replay-Prefix Summary Compactor.
Extracts structured trading and general coding/research facts, formats XML metadata
blocks, and drives Phase-3 auxiliary model or replay-prefix KV-cache summarization.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from monika.application.agent.harness.message_budgeter import MessageBudgeter
from monika.core.primitives.compaction import normalize_compression_profile

logger = logging.getLogger("TradingAgent.ContextCompressor")

TRADING_SUMMARY_SECTIONS: List[str] = [
    "active_user_request_symbols",
    "verified_tool_provenance",
    "market_regime",
    "technical_structure",
    "liquidity_pois",
    "intermarket_sentiment",
    "active_hypotheses",
    "established_levels",
    "risk_constraints",
    "completed_actions_evidence",
]

GENERAL_CODING_RESEARCH_SECTIONS: List[str] = [
    "active_user_request_symbols",
    "verified_tool_provenance",
    "task_goal_and_plan",
    "read_files",
    "modified_files",
    "commands_and_exit_codes",
    "test_lint_failures",
    "research_citations_urls",
    "key_findings_decisions",
    "next_steps_pending",
]

EXPERIMENT_RESEARCH_SECTIONS: Tuple[str, ...] = (
    "mission_acceptance_criteria",
    "tried_hypotheses_and_params",
    "best_oos_frontier",
    "rejected_overfit_reasons",
    "next_search_directions",
)

_EXPERIMENT_SIGNAL_RE = re.compile(
    r"\b(?:PF|OOS|DSR|PBO|mission_id|strategy_id|backtest|walk[- ]?forward|monte\s*carlo|holdout|overfit)\b|trades/wk",
    re.IGNORECASE,
)

_EXPERIMENT_SECTION_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("mission_acceptance_criteria", r"(mission_id\s*[:=]\s*[A-Za-z0-9_\-]+)"),
    (
        "mission_acceptance_criteria",
        r"((?:acceptance|criteria|target|goal|min_pf|min_trades|max_dd)\s*[:=]\s*[^\n,;]+)",
    ),
    ("tried_hypotheses_and_params", r"(strategy_id\s*[:=]\s*[A-Za-z0-9_\-]+)"),
    (
        "tried_hypotheses_and_params",
        r"((?:hypothesis|hipotesis|params?|parameters?|variant|candidate)\s*[:=]\s*[^\n]+)",
    ),
    (
        "best_oos_frontier",
        r"((?:OOS|best\s+OOS|frontier|PF\s*[:=]\s*\d+\.?\d*|DSR\s*[:=]\s*\d+\.?\d*|PBO\s*[:=]\s*\d+\.?\d*|trades/wk\s*[:=]\s*\d+\.?\d*)[^\n]{0,160})",
    ),
    (
        "rejected_overfit_reasons",
        r"((?:rejected|overfit(?:ting)?|disqualified|ditolak|failed\s+(?:OOS|holdout|gate|validation)|PBO\s*>\s*\d+\.?\d*|DSR\s*<\s*\d+\.?\d*)[^\n]{0,160})",
    ),
    (
        "next_search_directions",
        r"((?:next\s+(?:search|direction|hypothesis|experiment|iteration)|arah\s+(?:riset|pencarian)|try\s+next)\s*[:=\-]?\s*[^\n]{3,160})",
    ),
)

_EXPERIMENT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "run_strategy_backtest",
        "run_custom_strategy_backtest",
        "evaluate_strategy_portfolio",
        "audit_candidate_on_sealed_holdout",
        "run_walk_forward_analysis",
        "run_walk_forward_optimization",
        "run_monte_carlo_simulation",
        "create_or_update_custom_strategy",
        "start_autonomous_mission",
    }
)

_TRADING_SECTION_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("market_regime", r"(DXY\s*[:=]\s*\d+\.?\d*)"),
    ("market_regime", r"(VIX\s*[:=]\s*\d+\.?\d*)"),
    ("market_regime", r"(regime\s*[:=]\s*[A-Z_]+)"),
    ("market_regime", r"(macro\s*[:=]\s*[^,\n\.]+)"),
    ("technical_structure", r"(ATR(?:_14)?\s*[:=]\s*\d+\.?\d*)"),
    ("technical_structure", r"(RSI(?:_14)?\s*[:=]\s*\d+\.?\d*)"),
    ("technical_structure", r"(BOS\s*[:=]\s*[^,\n\.]+)"),
    ("technical_structure", r"(ChoCH\s*[:=]\s*[^,\n\.]+)"),
    ("technical_structure", r"(trend\s*[:=]\s*(?:bullish|bearish|neutral|ranging))"),
    ("liquidity_pois", r"((?:order\s*block|OB)\s*[:=]\s*[^,\n\.]+)"),
    ("liquidity_pois", r"((?:FVG|fair\s*value\s*gap)\s*[:=]\s*[^,\n\.]+)"),
    ("liquidity_pois", r"((?:liquidity|sweep)\s*[:=]\s*[^,\n\.]+)"),
    ("liquidity_pois", r"(Asian\s*(?:range|high|low)\s*[:=]\s*[^,\n\.]+)"),
    ("intermarket_sentiment", r"((?:yield|10Y|treasury)\s*[:=]\s*[^,\n\.]+)"),
    ("intermarket_sentiment", r"(COT\s*[:=]\s*[^,\n\.]+)"),
    ("intermarket_sentiment", r"(sentiment\s*[:=]\s*[^,\n\.]+)"),
    ("active_hypotheses", r"(bias\s*[:=]\s*(?:bullish|bearish|neutral))"),
    ("active_hypotheses", r"(confluence(?:\s*score)?\s*[:=]\s*[^,\n\.]+)"),
    ("active_hypotheses", r"(thesis\s*[:=]\s*[^,\n\.]+)"),
    ("established_levels", r"(\b[A-Z]{3,6}\b\s*price\s*[:=]\s*\d+\.?\d*)"),
    ("established_levels", r"(Stop\s*Loss\s*[:=]\s*\d+\.?\d*)"),
    ("established_levels", r"(Take\s*Profit\s*[:=]\s*\d+\.?\d*)"),
    ("established_levels", r"(invalidation\s*[:=]\s*[^,\n\.]+)"),
    ("established_levels", r"(entry\s*[:=]\s*\d+\.?\d*)"),
    ("risk_constraints", r"((?:lot\s*size|lots)\s*[:=]\s*\d+\.?\d*)"),
    ("risk_constraints", r"(R:R\s*[:=]\s*\d+\.?\d*)"),
    ("risk_constraints", r"(ADR\s*[:=]\s*[^,\n\.]+)"),
    ("risk_constraints", r"(max\s*risk\s*[:=]\s*[^,\n\.]+)"),
    ("completed_actions_evidence", r"((?:action|verified|tool)\s*[:=]\s*[^,\n\.]+)"),
)

_TRADING_FLAT_FACT_PATTERNS: Tuple[str, ...] = (
    r"(\b[A-Z]{3,6}\b\s*price\s*[:=]\s*\d+\.?\d*)",
    r"(ATR(?:_14)?\s*[:=]\s*\d+\.?\d*)",
    r"(RSI(?:_14)?\s*[:=]\s*\d+\.?\d*)",
    r"(DXY\s*[:=]\s*\d+\.?\d*)",
    r"(VIX\s*[:=]\s*\d+\.?\d*)",
    r"(Stop\s*Loss\s*[:=]\s*\d+\.?\d*)",
    r"(Take\s*Profit\s*[:=]\s*\d+\.?\d*)",
    r"(bias\s*[:=]\s*(?:bullish|bearish|neutral))",
    r"(regime\s*[:=]\s*[A-Z_]+)",
)


def extract_experiment_research_facts(messages_or_text: Any) -> Dict[str, List[str]]:
    """Extract mission criteria, tried hypotheses/params, OOS frontier, rejection reasons, and next directions."""
    categorized: Dict[str, List[str]] = {sec: [] for sec in EXPERIMENT_RESEARCH_SECTIONS}
    seen: Dict[str, set[str]] = {sec: set() for sec in EXPERIMENT_RESEARCH_SECTIONS}

    def _add(sec: str, value: str) -> None:
        cleaned = value.strip()
        key = cleaned.lower()
        if key not in seen[sec] and len(categorized[sec]) < 20:
            seen[sec].add(key)
            categorized[sec].append(cleaned[:220])

    items = [messages_or_text] if isinstance(messages_or_text, str) else list(messages_or_text or [])
    for item in items:
        if isinstance(item, dict):
            text = SummaryCompactor.extract_message_text(item)
            for fn_name, parsed in SummaryCompactor.extract_tool_calls(item):
                if fn_name in _EXPERIMENT_TOOL_NAMES:
                    compact_args = json.dumps(parsed, sort_keys=True, default=str)[:180]
                    _add("tried_hypotheses_and_params", f"{fn_name}({compact_args})")
        else:
            text = str(item or "")
        if not text or not _EXPERIMENT_SIGNAL_RE.search(text):
            continue
        for sec, pat in _EXPERIMENT_SECTION_PATTERNS:
            for match in re.findall(pat, text, re.IGNORECASE):
                _add(sec, str(match))
    return categorized


class SummaryCompactor:
    """Extracts domain facts and runs Phase-3 summarization with deterministic fallback."""

    def __init__(
        self,
        settings: Optional[dict] = None,
        aux_client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> None:
        self.settings = settings or {}
        self.aux_client = aux_client
        self.domain_profile = domain_profile if domain_profile is not None else self.settings.get("domain_profile")

    def resolve_profile(
        self,
        domain_profile: Optional[str] = None,
        messages: Optional[List[dict]] = None,
    ) -> str:
        effective = domain_profile if domain_profile is not None else self.domain_profile
        return normalize_compression_profile(effective, messages=messages)

    @staticmethod
    def extract_existing_summary(middle_messages: List[dict]) -> Tuple[Optional[str], List[dict]]:
        """Extract existing condensed summary to chain iteratively across long multi-turn runs."""
        existing_summary = None
        filtered: List[dict] = []
        for m in middle_messages:
            cnt = str(m.get("content", ""))
            if "<compacted-summary>" in cnt:
                match = re.search(r"<compacted-summary>(.*?)</compacted-summary>", cnt, re.DOTALL)
                if match:
                    existing_summary = match.group(1).strip()
                else:
                    filtered.append(m)
            elif "[CONDENSED CONTEXT SUMMARY" in cnt:
                match = re.search(r"\[CONDENSED CONTEXT SUMMARY —.*?\]\n(.*?)\n\[END SUMMARY", cnt, re.DOTALL)
                if match:
                    existing_summary = match.group(1).strip()
                else:
                    filtered.append(m)
            else:
                filtered.append(m)
        return existing_summary, filtered

    @staticmethod
    def extract_message_text(msg: dict) -> str:
        """Flatten string or block-list message content cleanly into searchable plain text."""
        content = msg.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: List[str] = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(str(block.get("content", "") or block.get("text", "")))
                else:
                    parts.append(str(block))
            return " ".join(p for p in parts if p)
        return str(content or "")

    @staticmethod
    def extract_tool_calls(msg: dict) -> List[Tuple[str, Dict[str, Any]]]:
        """Extract normalized `(tool_name, args_dict)` pairs from OpenAI or Anthropic tool blocks."""
        extracted: List[Tuple[str, Dict[str, Any]]] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else getattr(tc, "function", None)
            fn_name = str(fn.get("name", "") if isinstance(fn, dict) else getattr(fn, "name", ""))
            raw_args = fn.get("arguments", "{}") if isinstance(fn, dict) else getattr(fn, "arguments", "{}")
            parsed_args: Dict[str, Any] = {}
            if isinstance(raw_args, dict):
                parsed_args = raw_args
            elif isinstance(raw_args, str):
                try:
                    loaded = json.loads(raw_args)
                    if isinstance(loaded, dict):
                        parsed_args = loaded
                except Exception as exc:
                    logger.debug("SummaryCompactor tool arg JSON parse skipped for %s: %s", fn_name, exc)
            if fn_name:
                extracted.append((fn_name, parsed_args))
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    nm = str(block.get("name", ""))
                    inp = block.get("input", {})
                    extracted.append((nm, inp if isinstance(inp, dict) else {}))
        return extracted

    @staticmethod
    def _extract_path_arg(parsed: Dict[str, Any]) -> Any:
        return (
            parsed.get("Path")
            or parsed.get("path")
            or parsed.get("file_path")
            or parsed.get("target_file")
            or parsed.get("TargetFile")
            or parsed.get("filename")
        )

    @classmethod
    def extract_read_files(cls, messages: List[dict]) -> List[str]:
        """Extract files read from tool arguments or text."""
        read_set = set()
        for m in messages:
            text_str = cls.extract_message_text(m)
            for fn_name, parsed in cls.extract_tool_calls(m):
                if any(k in fn_name.lower() for k in ("read", "view", "grep", "search_files")):
                    p = cls._extract_path_arg(parsed)
                    if p:
                        read_set.add(str(p))
            for m_path in re.findall(
                r"(?:read|opened|reading|viewed)\s+[`'\"]?([a-zA-Z0-9_\-\./\\:]+\.[a-zA-Z0-9]{1,8})[`'\"]?",
                text_str,
                re.IGNORECASE,
            ):
                read_set.add(m_path.strip())
        return sorted(read_set)

    @classmethod
    def extract_modified_files(cls, messages: List[dict]) -> List[str]:
        """Extract files modified or written from tool arguments or text."""
        mod_set = set()
        for m in messages:
            text_str = cls.extract_message_text(m)
            for fn_name, parsed in cls.extract_tool_calls(m):
                if any(k in fn_name.lower() for k in ("edit", "write", "patch", "modify", "apply_file_patch")):
                    p = cls._extract_path_arg(parsed)
                    if p:
                        mod_set.add(str(p))
            for m_path in re.findall(
                r"(?:edited|modified|written|patched|\+\+\+\s+b/|Update File:|Add File:)\s*[`'\"]?([a-zA-Z0-9_\-\./\\:]+\.[a-zA-Z0-9]{1,8})[`'\"]?",
                text_str,
                re.IGNORECASE,
            ):
                mod_set.add(m_path.strip())
        return sorted(mod_set)

    @staticmethod
    def extract_structured_trading_sections(messages: List[dict]) -> Dict[str, List[str]]:
        """Extract facts classified into standardized trading domain sections (including symbols & tool provenance)."""
        from monika.application.agent.harness._grounding_provenance import extract_requested_symbols

        categorized: Dict[str, List[str]] = {sec: [] for sec in TRADING_SUMMARY_SECTIONS}
        seen: set[str] = set()

        for msg in messages:
            content = msg.get("content", "")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = " ".join(str(b.get("content", "")) for b in content if isinstance(b, dict))

            for sym in extract_requested_symbols(text):
                key = f"sym:{sym.lower()}"
                if key not in seen:
                    seen.add(key)
                    categorized["active_user_request_symbols"].append(sym)

            for m_prov in re.findall(
                r"((?:tool|verified|quote)\s*[:=]\s*[^,\n\.]+|verified\s+quotes?)", text, re.IGNORECASE
            ):
                pf = m_prov.strip()
                if pf and f"prov:{pf.lower()}" not in seen:
                    seen.add(f"prov:{pf.lower()}")
                    categorized["verified_tool_provenance"].append(pf)

            for sec, pat in _TRADING_SECTION_PATTERNS:
                for m in re.findall(pat, text, re.IGNORECASE):
                    f = m.strip()
                    if f and f.lower() not in seen:
                        seen.add(f.lower())
                        categorized[sec].append(f)

        return categorized

    @classmethod
    def extract_structured_coding_research_sections(
        cls,
        messages: List[dict],
        todo_state: Optional[Any] = None,
        plan_state: Optional[Any] = None,
    ) -> Dict[str, List[str]]:
        """Extract facts classified into 8 general coding & research summary sections."""
        categorized: Dict[str, List[str]] = {sec: [] for sec in GENERAL_CODING_RESEARCH_SECTIONS}
        seen: Dict[str, set[str]] = {sec: set() for sec in GENERAL_CODING_RESEARCH_SECTIONS}

        def _add(sec: str, value: str, cap: int = 20) -> None:
            cleaned = value.strip()
            if not cleaned:
                return
            key = cleaned.lower()
            if key not in seen[sec] and len(categorized[sec]) < cap:
                seen[sec].add(key)
                categorized[sec].append(cleaned)

        for p in cls.extract_read_files(messages):
            _add("read_files", p, cap=30)
        for p in cls.extract_modified_files(messages):
            _add("modified_files", p, cap=30)

        if plan_state is not None:
            _add("task_goal_and_plan", f"PlanState: {str(plan_state)[:300]}")
        if todo_state is not None:
            _add("task_goal_and_plan", f"TodoState: {str(todo_state)[:300]}")

        for idx, msg in enumerate(messages):
            role = str(msg.get("role", "")).lower()
            text = cls.extract_message_text(msg)
            if idx == 0 and role == "user" and text.strip():
                _add("task_goal_and_plan", f"Objective: {text.strip()[:240]}")

            for fn_name, parsed in cls.extract_tool_calls(msg):
                low = fn_name.lower()
                if any(k in low for k in ("terminal", "execute_code", "run_saved_script")):
                    cmd = parsed.get("command") or parsed.get("cmd") or parsed.get("script_name") or parsed.get("code")
                    if cmd:
                        _add("commands_and_exit_codes", f"cmd[{fn_name}]: {str(cmd).strip()[:160]}")
                elif any(k in low for k in ("plan_mode", "propose_plan", "manage_todo", "todo_write")):
                    summary_arg = (
                        parsed.get("title") or parsed.get("plan") or parsed.get("todos") or parsed.get("status")
                    )
                    if summary_arg is not None:
                        _add("task_goal_and_plan", f"{fn_name}: {str(summary_arg)[:200]}")

            for m_exit in re.findall(
                r"(?:exit\s*code|returncode|Command\s+exited\s+with\s+code)[:=\s]+(-?\d+)",
                text,
                re.IGNORECASE,
            ):
                _add("commands_and_exit_codes", f"exit_code={m_exit}")
            if role == "tool":
                for line in text.splitlines():
                    if re.search(
                        r"(exit\s*code|returncode|status[:=]\s*(?:success|failed|error))", line, re.IGNORECASE
                    ):
                        _add("commands_and_exit_codes", line.strip()[:180])

            for pat in (
                r"(FAILED\s+[^\n]{4,180})",
                r"(\b\d+\s+failed(?:,\s*\d+\s+passed)?[^\n]{0,100})",
                r"((?:AssertionError|SyntaxError|TypeError|ValueError|RuntimeError)[^\n]{0,180})",
                r"(\b[A-Z][A-Za-z0-9_/\.\-]+\.py:\d+:\s*(?:error|[EWFI]\d{3,4})[^\n]{0,160})",
                r"(pyright[^\n]{0,120}\berror\b[^\n]{0,120})",
                r"(ruff[^\n]{0,120}(?:\b[EWFI]\d{3,4}\b|error)[^\n]{0,120})",
            ):
                for m_fail in re.findall(pat, text, re.IGNORECASE):
                    _add("test_lint_failures", m_fail[:200])

            for url in re.findall(r"https?://[^\s<>\"'\)\]]+", text):
                _add("research_citations_urls", url.rstrip(".,;"))
            for doi in re.findall(r"\bdoi:\s*10\.\d{4,9}/[^\s<>\"'\)]+", text, re.IGNORECASE):
                _add("research_citations_urls", doi)
            for arxiv in re.findall(r"\barXiv:\d{4}\.\d{4,5}(?:v\d+)?\b", text, re.IGNORECASE):
                _add("research_citations_urls", arxiv)

            for m_plan in re.findall(
                r"(?:<plan-mode>|PlanMode|TodoState|\[(in_progress|pending|completed)\])\s*([^\n]{3,180})",
                text,
                re.IGNORECASE,
            ):
                status_tag, detail = m_plan
                label = f"[{status_tag}] {detail}" if status_tag else detail
                if status_tag and status_tag.lower() in ("in_progress", "pending"):
                    _add("next_steps_pending", label[:180])
                _add("task_goal_and_plan", label[:180])

            for m_find in re.findall(
                r"(?:finding|decision|root\s+cause|conclusion|verified)\s*:\s*([^\n]{4,180})",
                text,
                re.IGNORECASE,
            ):
                _add("key_findings_decisions", m_find[:180])

            for m_next in re.findall(
                r"(?:next\s+step|remaining|todo)\s*:\s*([^\n]{4,180})",
                text,
                re.IGNORECASE,
            ):
                _add("next_steps_pending", m_next[:180])

        return categorized

    def extract_deterministic_facts(
        self,
        messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> List[str]:
        """Fallback rule-based extraction when auxiliary LLM is unavailable."""
        resolved_profile = self.resolve_profile(domain_profile, messages=messages)
        if resolved_profile == "general_coding_research":
            categorized = self.extract_structured_coding_research_sections(messages)
            facts: List[str] = []
            for sec in GENERAL_CODING_RESEARCH_SECTIONS:
                for item in categorized.get(sec, []):
                    facts.append(f"[{sec}] {item}")
                    if len(facts) >= 25:
                        return facts
            return facts

        facts = []
        for msg in messages:
            content = msg.get("content", "")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = " ".join(str(b.get("content", "")) for b in content if isinstance(b, dict))

            for p in _TRADING_FLAT_FACT_PATTERNS:
                for m in re.findall(p, text, re.IGNORECASE):
                    f = m.strip()
                    if f and f not in facts:
                        facts.append(f)
                        if len(facts) >= 25:
                            return facts
        exp_facts = extract_experiment_research_facts(messages)
        for sec in EXPERIMENT_RESEARCH_SECTIONS:
            for item in exp_facts.get(sec, []):
                facts.append(f"[{sec}] {item}")
                if len(facts) >= 25:
                    return facts
        return facts

    @staticmethod
    def build_summarization_directive(resolved_profile: str, *, replay_mode: bool = False) -> str:
        """Build domain-specific summarization prompt directive without duplicating templates."""
        target_ref = "the conversation ABOVE" if replay_mode else "the following intermediate conversation"
        if resolved_profile == "general_coding_research":
            return (
                f"You are an expert software engineering and deep-research context compactor. Summarize {target_ref} "
                "into the 8 standardized sections using concise Markdown engineering bullets "
                "(zero fluff; preserve exact file paths, command exit codes, failing test/lint diagnostics, URLs, DOIs, "
                "arXiv IDs, and active PlanMode/TodoState items verbatim):\n"
                "## Task Goal & Active Plan\n"
                "## Read Files\n"
                "## Modified Files\n"
                "## Commands & Exit Codes\n"
                "## Test & Lint Failures\n"
                "## Research Citations & URLs\n"
                "## Key Findings & Decisions\n"
                "## Next Steps & Pending Tasks\n"
                "Enclose the entire Markdown output within <compacted-summary>...</compacted-summary>."
            )
        return (
            f"You are an expert quantitative trading context compactor. Condense {target_ref} into "
            "the 8 standardized sections using concise Markdown engineering bullets "
            "(zero fluff, exact numbers, timestamps, and prices preserved verbatim):\n"
            "## Primary Objective & Active Thesis\n"
            "## Quantitative & Macro Regime\n"
            "## Market Structure & Liquidity POIs\n"
            "## Completed Actions & Established Evidence\n"
            "## Open Positions & Risk Gate Status\n"
            "## Pending Jobs & Deferred Tasks\n"
            "## Next Step\n"
            "## Critical Constraints & Context\n"
            "Enclose the entire Markdown output within <compacted-summary>...</compacted-summary>."
        )

    @staticmethod
    def append_profile_meta_blocks(
        summary_str: str,
        resolved_profile: str,
        read_files: List[str],
        modified_files: List[str],
        categorized: Dict[str, List[str]],
    ) -> str:
        """Append deterministic XML meta-blocks if omitted by auxiliary LLM output."""
        if "<compacted-summary>" not in summary_str:
            summary_str = f"<compacted-summary>\n{summary_str}\n</compacted-summary>"

        extra_blocks: List[str] = []
        if read_files and "<read-files>" not in summary_str:
            extra_blocks.append("<read-files>\n" + "\n".join(f"- {f}" for f in read_files) + "\n</read-files>")
        if modified_files and "<modified-files>" not in summary_str:
            extra_blocks.append(
                "<modified-files>\n" + "\n".join(f"- {f}" for f in modified_files) + "\n</modified-files>"
            )

        if resolved_profile == "general_coding_research":
            cmd_exits = categorized.get("commands_and_exit_codes", [])
            if cmd_exits and "<commands-and-exit-codes>" not in summary_str:
                extra_blocks.append(
                    "<commands-and-exit-codes>\n"
                    + "\n".join(f"- {item}" for item in cmd_exits[:15])
                    + "\n</commands-and-exit-codes>"
                )
            failures = categorized.get("test_lint_failures", [])
            if failures and "<test-lint-failures>" not in summary_str:
                extra_blocks.append(
                    "<test-lint-failures>\n" + "\n".join(f"- {item}" for item in failures) + "\n</test-lint-failures>"
                )
            citations = categorized.get("research_citations_urls", [])
            if citations and "<research-citations>" not in summary_str:
                extra_blocks.append(
                    "<research-citations>\n" + "\n".join(f"- {item}" for item in citations) + "\n</research-citations>"
                )
            plan_items = categorized.get("task_goal_and_plan", []) + categorized.get("next_steps_pending", [])
            if plan_items and "<plan-todo-state>" not in summary_str:
                dedup_plan = list(dict.fromkeys(plan_items))
                extra_blocks.append(
                    "<plan-todo-state>\n" + "\n".join(f"- {item}" for item in dedup_plan[:15]) + "\n</plan-todo-state>"
                )
        else:
            established_levels = categorized.get("established_levels", [])
            if established_levels and "<established_levels>" not in summary_str:
                extra_blocks.append(
                    "<established_levels>\n"
                    + "\n".join(f"- {lvl}" for lvl in established_levels)
                    + "\n</established_levels>"
                )

        exp_lines = [f"- [{sec}] {item}" for sec in EXPERIMENT_RESEARCH_SECTIONS for item in categorized.get(sec, [])]
        if exp_lines and "<experiment-research>" not in summary_str:
            extra_blocks.append("<experiment-research>\n" + "\n".join(exp_lines) + "\n</experiment-research>")

        if extra_blocks:
            summary_str = f"{summary_str}\n" + "\n".join(extra_blocks)
        return summary_str

    def _collect_profile_sections(
        self, clean_middle: List[dict], resolved_profile: str
    ) -> Tuple[Dict[str, List[str]], List[str], List[str], List[str]]:
        if resolved_profile == "general_coding_research":
            categorized = self.extract_structured_coding_research_sections(clean_middle)
            section_order = list(GENERAL_CODING_RESEARCH_SECTIONS)
            read_files = categorized.get("read_files", [])
            modified_files = categorized.get("modified_files", [])
        else:
            categorized = self.extract_structured_trading_sections(clean_middle)
            section_order = list(TRADING_SUMMARY_SECTIONS)
            read_files = self.extract_read_files(clean_middle)
            modified_files = self.extract_modified_files(clean_middle)
        exp_sections = extract_experiment_research_facts(clean_middle)
        for sec in EXPERIMENT_RESEARCH_SECTIONS:
            items = exp_sections.get(sec, [])
            if items:
                categorized[sec] = items
                section_order.append(sec)
        return categorized, section_order, read_files, modified_files

    async def summarize_middle(
        self,
        middle_messages: List[dict],
        domain_profile: Optional[str] = None,
    ) -> str:
        """Phase 3: Auxiliary Model Summarization with Iterative Chaining."""
        if not middle_messages:
            return "No intermediate turns to summarize."

        resolved_profile = self.resolve_profile(domain_profile, messages=middle_messages)
        existing_summary, clean_middle = self.extract_existing_summary(middle_messages)
        facts = self.extract_deterministic_facts(clean_middle, domain_profile=resolved_profile)
        categorized, section_order, read_files, modified_files = self._collect_profile_sections(
            clean_middle, resolved_profile
        )

        should_call_llm = self.aux_client is not None or not MessageBudgeter.feasibility_skip(clean_middle)
        client = self.aux_client
        if client is None and should_call_llm:
            try:
                from monika.application.bootstrap import resolve_port
                from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

                provider_port = resolve_port("model_provider_port", ModelProviderGatewayPort)
                client = provider_port.resolve_client_for_role("context_compaction", self.settings or {})
            except Exception:
                client = None

        if should_call_llm and client and hasattr(client, "generate"):
            try:
                snippets = [
                    f"[{m.get('role', 'unknown')}]: {str(m.get('content', ''))[:2000]}" for m in clean_middle[:40]
                ]
                chunk = "\n".join(snippets)
                prompt_parts = []
                if existing_summary:
                    prompt_parts.append(f"PREVIOUS CONTEXT SUMMARY:\n{existing_summary}")
                prompt_parts.append(f"{self.build_summarization_directive(resolved_profile)}\n\n{chunk}")
                summary = await client.generate("\n\n".join(prompt_parts), max_tokens=450)
                if summary and len(summary.strip()) > 30:
                    return self.append_profile_meta_blocks(
                        summary.strip(),
                        resolved_profile=resolved_profile,
                        read_files=read_files,
                        modified_files=modified_files,
                        categorized=categorized,
                    )
            except Exception as e:
                logger.debug(f"Auxiliary model summarization failed, falling back to rule extraction: {e}")

        lines = [
            "Key established facts from prior turns:",
            "<compacted-summary>",
        ]
        if existing_summary:
            lines.append(f"  • Prior Summary: {existing_summary[:200]}")
        for sec in section_order:
            items = categorized.get(sec, [])
            if items:
                lines.append(f"  <{sec}>")
                for item in items:
                    lines.append(f"    • {item}")
                lines.append(f"  </{sec}>")

        classified_items = {item for sublist in categorized.values() for item in sublist}
        unclassified = [f for f in facts if f not in classified_items]
        if unclassified:
            lines.extend(f"  • {f}" for f in unclassified)
        lines.append("</compacted-summary>")

        if read_files:
            lines.append("<read-files>\n" + "\n".join(f"- {f}" for f in read_files) + "\n</read-files>")
        if modified_files:
            lines.append("<modified-files>\n" + "\n".join(f"- {f}" for f in modified_files) + "\n</modified-files>")

        return "\n".join(lines)

    async def summarize_with_replay_prefix(
        self,
        head: List[dict],
        middle: List[dict],
        client: Optional[Any] = None,
        domain_profile: Optional[str] = None,
    ) -> str:
        """Phase 3 (Optimized): Replay-Prefix KV-Cache Preserving Summarization."""
        resolved_profile = self.resolve_profile(domain_profile, messages=head + middle)
        if not client:
            return await self.summarize_middle(middle, domain_profile=resolved_profile)

        generate_fn: Optional[Callable[..., Any]] = getattr(client, "generate_from_messages", None) or getattr(
            client, "run_agent_from_messages", None
        )
        if not callable(generate_fn):
            return await self.summarize_middle(middle, domain_profile=resolved_profile)

        _existing_summary, clean_middle = self.extract_existing_summary(middle)
        categorized, _section_order, read_files, modified_files = self._collect_profile_sections(
            clean_middle, resolved_profile
        )
        compaction_directive = self.build_summarization_directive(resolved_profile, replay_mode=True)
        replay_messages = list(head) + list(clean_middle) + [{"role": "user", "content": compaction_directive}]
        try:
            resp = await generate_fn(messages=replay_messages, max_tokens=450)
            summary_text = getattr(resp, "content", str(resp))
            if isinstance(summary_text, list):
                summary_text = " ".join(
                    str(b.get("text", "")) for b in summary_text if isinstance(b, dict) and b.get("type") == "text"
                )
            summary_str = str(summary_text).strip()
            if len(summary_str) > 30:
                return self.append_profile_meta_blocks(
                    summary_str,
                    resolved_profile=resolved_profile,
                    read_files=read_files,
                    modified_files=modified_files,
                    categorized=categorized,
                )
        except Exception as e:
            logger.debug(
                f"[ContextCompressor] Replay prefix summarization failed, falling back to modular summarizer: {e}"
            )

        return await self.summarize_middle(middle, domain_profile=resolved_profile)


__all__ = [
    "EXPERIMENT_RESEARCH_SECTIONS",
    "GENERAL_CODING_RESEARCH_SECTIONS",
    "SummaryCompactor",
    "TRADING_SUMMARY_SECTIONS",
    "extract_experiment_research_facts",
]
