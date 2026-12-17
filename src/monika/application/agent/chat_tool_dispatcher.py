# ==============================================================================
# Package: monika.application.agent
# File: chat_tool_dispatcher.py
# ==============================================================================

"""Semantic vector indexing and intent-to-tool dispatching for ChatToolRouter."""

from __future__ import annotations

import logging
import math
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from monika.application.agent.chat_tool_domain_router import ChatToolDomainRouter
from monika.application.agent.chat_tool_policy import ChatToolPolicy

if TYPE_CHECKING:
    from monika.application.agent.chat_tool_router import ChatToolRouter

logger = logging.getLogger("Monika.Application.ChatToolRouter")


class ChatToolDispatcher:
    """Executes TF-IDF semantic matching, explicit intent dispatch, and tool budget capping."""

    def __init__(self, router: ChatToolRouter) -> None:
        self._router = router
        self._domain_router = ChatToolDomainRouter(router)

    def tokenize(self, text: str) -> List[str]:
        if not text:
            return []
        tokens = re.findall(r"[a-zA-Z0-9_\-]+", text.lower())
        return [t for t in tokens if len(t) >= 2 and t not in ChatToolPolicy.STOPWORDS]

    def build_semantic_index(self) -> Dict[str, Dict[str, float]]:
        """Build normalized TF-IDF vector index over all registered tool definitions."""
        raw_tool_tokens: Dict[str, List[str]] = {}
        df: Dict[str, int] = {}

        for tool in self._router.all_tools:
            name = tool.get("name", "")
            if not name:
                continue

            doc_text = f"{name} {name.replace('_', ' ')} "
            doc_text += f"{tool.get('description', '')} "

            schema = tool.get("input_schema", {})
            props = schema.get("properties", {})
            for p_name, p_meta in props.items():
                doc_text += f"{p_name} {p_name.replace('_', ' ')} {p_meta.get('description', '')} "
                enums = p_meta.get("enum", [])
                if enums:
                    doc_text += " ".join(str(e) for e in enums) + " "

            tokens = self._router._tokenize(doc_text)
            raw_tool_tokens[name] = tokens
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1

        num_docs = len(raw_tool_tokens)
        self._router._idf = {tok: math.log((num_docs + 1.0) / (cnt + 0.5)) + 1.0 for tok, cnt in df.items()}

        index: Dict[str, Dict[str, float]] = {}
        for name, tokens in raw_tool_tokens.items():
            tf: Dict[str, float] = {}
            for tok in tokens:
                weight = 3.0 if tok in name.lower() else 1.0
                tf[tok] = tf.get(tok, 0.0) + weight

            tfidf: Dict[str, float] = {}
            for tok, count in tf.items():
                tfidf[tok] = (1.0 + math.log(count)) * self._router._idf.get(tok, 1.0)

            norm = sum(w * w for w in tfidf.values()) ** 0.5
            index[name] = {tok: w / norm for tok, w in tfidf.items()} if norm > 0 else tfidf

        return index

    def semantic_vector_search(self, query: str, top_k: int = 10, min_score: float = 0.04) -> List[str]:
        """Compute TF-IDF cosine similarity between query tokens and tool catalog profiles."""
        q_tokens = self._router._tokenize(query)
        if not q_tokens:
            return []

        q_tf: Dict[str, float] = {}
        for t in q_tokens:
            q_tf[t] = q_tf.get(t, 0.0) + 1.0

        q_tfidf: Dict[str, float] = {}
        for t, count in q_tf.items():
            q_tfidf[t] = (1.0 + math.log(count)) * self._router._idf.get(t, 2.0)

        q_norm = sum(v * v for v in q_tfidf.values()) ** 0.5
        if q_norm == 0:
            return []
        q_vec = {t: v / q_norm for t, v in q_tfidf.items()}

        has_workspace_intent = bool(self._router.WORKSPACE_PATTERNS.search(query))
        scores: Dict[str, float] = {}
        for name, doc_vec in self._router._semantic_index.items():
            if name.startswith("mcp_") and not has_workspace_intent:
                continue
            sim = 0.0
            for tok, q_val in q_vec.items():
                if tok in doc_vec:
                    sim += q_val * doc_vec[tok]
                elif len(tok) >= 4:
                    for d_tok, d_val in doc_vec.items():
                        if tok in d_tok or d_tok in tok:
                            sim += q_val * d_val * 0.75
                            break
            if sim >= min_score:
                scores[name] = sim

        sorted_tools = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return [t[0] for t in sorted_tools[:top_k]]

    def resolve_tool_entry(self, name: str) -> Optional[Dict[str, Any]]:
        """Resolve a tool name directly or via canonical aliases against `router.tool_map`."""
        tool_map = self._router.tool_map
        if name in tool_map:
            return tool_map[name]
        alias_map = {
            "tool_search": "search_tools",
            "search_tools": "tool_search",
        }
        alt = alias_map.get(name)
        if alt and alt in tool_map:
            return tool_map[alt]
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            canonical = unified_tool_registry.resolve_name(name)
            if canonical and canonical in tool_map:
                return tool_map[canonical]
        except Exception as exc:
            logger.debug("Canonical tool alias lookup skipped for %s: %s", name, exc)
        return None

    def get_tools_by_names(self, names: List[str]) -> List[Dict[str, Any]]:
        result = []
        missing: List[str] = []
        for n in names:
            entry = self._router._resolve_tool_entry(n)
            if entry is not None:
                result.append(entry)
            else:
                missing.append(n)
        if missing:
            logger.warning(f"ChatToolRouter: requested tool(s) not found in router catalog (no silent drop): {missing}")
        return result

    def finalize_selected(
        self,
        selected: List[Dict[str, Any]],
        *,
        intent_domain: str = "trading",
        max_tools: int = ChatToolPolicy.MAX_ROUTED_TOOLS,
    ) -> List[Dict[str, Any]]:
        """Deduplicate, inject domain-appropriate progressive baseline, and enforce hard cap <= 16 tools."""
        if not selected:
            return []

        cap = max(1, min(int(max_tools or self._router.MAX_ROUTED_TOOLS), self._router.MAX_ROUTED_TOOLS))
        domain_key = (intent_domain or "trading").strip().lower()
        baseline_names = self._router.DOMAIN_BASELINES.get(domain_key, self._router.DOMAIN_BASELINES["general"])

        deduped: List[Dict[str, Any]] = []
        seen: set[str] = set()
        raw_names = {str(td.get("name") or "") for td in selected if isinstance(td, dict) and td.get("name")}
        suppressed_aliases: set[str] = set()
        if "execute_code" in raw_names:
            suppressed_aliases.add("execute_analysis_code")
        if "search_tools" in raw_names or "search_tools" in baseline_names:
            suppressed_aliases.add("tool_search")
        if "apply_file_patch" in raw_names:
            suppressed_aliases.add("patch")
        if "todo_write" in raw_names:
            suppressed_aliases.add("manage_todo")
        if "read_url" in raw_names or "read_url" in baseline_names:
            suppressed_aliases.add("web_fetch")
        if "clarify_with_user" in raw_names:
            suppressed_aliases.add("ask_question")
        if "manage_cron" in raw_names:
            suppressed_aliases.add("schedule_cron_job")

        for tool_def in selected:
            if not isinstance(tool_def, dict):
                continue
            name = tool_def.get("name")
            if not name or name in seen or name in suppressed_aliases:
                continue
            deduped.append(tool_def)
            seen.add(name)

        baseline_present = [self._router.tool_map[inj] for inj in baseline_names if inj in self._router.tool_map]
        if cap <= 10 and len(baseline_present) > max(3, cap // 2):
            baseline_present = baseline_present[: max(3, cap // 2)]
        baseline_set = {t.get("name") for t in baseline_present if t.get("name")}
        missing_baseline = [t for t in baseline_present if t.get("name") not in seen]
        if len(deduped) + len(missing_baseline) <= cap:
            return deduped + missing_baseline

        non_baseline = [t for t in deduped if t.get("name") not in baseline_set]
        primary_budget = max(0, cap - len(baseline_present))
        return (non_baseline[:primary_budget] + baseline_present)[:cap]

    def infer_intent_domain(self, tools: List[Dict[str, Any]], explicit_domain: Optional[str] = None) -> str:
        if explicit_domain and explicit_domain.strip():
            return explicit_domain.strip().lower()
        names = {str(n) for t in tools if isinstance(t, dict) for n in (t.get("name"),) if isinstance(n, str) and n}
        has_tr = bool(names & ChatToolPolicy.TRADING_EXCLUSIVE_TOOLS) or any(n.startswith("get_mt5_") for n in names)
        if names & ChatToolPolicy.CODING_EXCLUSIVE_TOOLS:
            return "coding"
        if names & ChatToolPolicy.CUA_EXCLUSIVE_TOOLS:
            return "cua"
        if names & ChatToolPolicy.RESEARCH_EXCLUSIVE_TOOLS:
            return "trading" if has_tr else "research"
        if has_tr:
            return "trading"
        if names & set(self._router.CODING_TOOL_NAMES):
            return "coding"
        if names & set(self._router.CUA_TOOL_NAMES):
            return "cua"
        if names & set(self._router.GENERAL_RESEARCH_TOOL_NAMES):
            return "research"
        return "trading"

    _SESSION_RECALL_RE = re.compile(
        r"\b(?:cari\s+(?:diskusi|percakapan|obrolan|chat|catatan\s+lama)|"
        r"(?:diskusi|percakapan|obrolan|chat)\s+(?:kita\s+)?(?:sebelumnya|terdahulu|lama|selama|kemarin|telegram)|"
        r"riwayat\s+(?:percakapan|diskusi|obrolan|chat|sesi)|session_search)\b",
        re.IGNORECASE,
    )
    _SAVED_SCRIPTS_RE = re.compile(
        r"\b(?:user_scripts|save_script|saved[\s_-]*scripts?|simpan\s+script|"
        r"script\s+tersimpan|daftar\s+script|list_saved_scripts|run_saved_script)\b",
        re.IGNORECASE,
    )
    _UNDERSPECIFIED_BUILD_RE = re.compile(
        r"\b(?:buat|bikin|bangun)\s+(?:sistem\s+)?(?:otomasi|automation|bot|strategi)\s+trading\b",
        re.IGNORECASE,
    )
    _BROWSER_SESSION_RE = re.compile(
        r"\b(?:browser(?:_session\w*)?|playwright|halaman\s+web|localhost:\d+|kolom\s+pencarian|tombol\s+submit)\b|https?://",
        re.IGNORECASE,
    )

    def route_explicit_domain(self, query: str, domain: str) -> Optional[List[Dict[str, Any]]]:
        r = self._router
        dom = domain.strip().lower()
        q_str = query if isinstance(query, str) else ""
        if dom == "coding":
            coding_names: List[str] = list(r.CODING_TOOL_NAMES)
            if q_str and (ChatToolPolicy.MISSION_START_PATTERNS.search(q_str) or len(q_str) >= 240):
                coding_names = ["start_autonomous_mission", "get_mission_status", *coding_names]
            if q_str and self._BROWSER_SESSION_RE.search(q_str):
                coding_names = [*ChatToolPolicy.BROWSER_SESSION_TOOLS, *coding_names]
            if q_str and r.BACKTEST_PATTERNS.search(q_str):
                coding_names = [
                    "run_parameter_plateau_optimization",
                    "run_strategy_backtest",
                    "run_walk_forward_analysis",
                    "run_monte_carlo_simulation",
                    *coding_names,
                ]
            if q_str and re.search(r"\b(cpu|ram|disk|telemetri|telemetry)\b", q_str, re.I):
                coding_names = ["get_server_telemetry", *coding_names]
            if q_str and self._SAVED_SCRIPTS_RE.search(q_str):
                coding_names = ["list_saved_scripts", "save_script", "run_saved_script", *coding_names]
            if q_str and re.search(r"\b(plan\s+mode|enter_plan_mode|exit_plan_mode|propose_plan)\b", q_str, re.I):
                coding_names = ["enter_plan_mode", "propose_plan", "exit_plan_mode", *coding_names]
            if q_str and self._SESSION_RECALL_RE.search(q_str):
                coding_names = ["session_search", *coding_names]
            if q_str and self._UNDERSPECIFIED_BUILD_RE.search(q_str):
                coding_names = ["clarify_with_user", *coding_names]
            if q_str and re.search(r"\.docx\b|\bdocx\b|\bgenerate_docx_report\b", q_str, re.I):
                coding_names = ["generate_docx_report", "present_deliverables", *coding_names]
            if q_str and (
                r.SYMBOL_PATTERNS.search(q_str) or r.PORTFOLIO_PATTERNS.search(q_str) or r.TRADE_KEYWORDS.search(q_str)
            ):
                coding_names = ["get_market_quote", "get_portfolio_state", *coding_names]
            selected = r._get_tools_by_names(coding_names)
            if selected:
                return r._finalize_selected(selected, intent_domain="coding")
        elif dom == "devops":
            selected = r._get_tools_by_names(list(r.DEVOPS_TOOL_NAMES))
            if selected:
                return r._finalize_selected(selected, intent_domain="devops")
        elif dom == "general":
            general_names: List[str] = list(r.GENERAL_TOOL_NAMES)
            if q_str:
                if re.search(r"\b(cpu|ram|disk|telemetri|telemetry)\b", q_str, re.I):
                    general_names = ["get_server_telemetry", *general_names]
                if r.BACKTEST_PATTERNS.search(q_str):
                    general_names = [
                        "run_parameter_plateau_optimization",
                        "run_strategy_backtest",
                        "run_walk_forward_analysis",
                        "run_monte_carlo_simulation",
                        *general_names,
                    ]
                if re.search(r"\b(negative\s*constraint|aturan\s*pantangan)\b", q_str, re.I):
                    general_names = ["get_active_negative_constraints", *general_names]
                if re.search(r"\.docx\b|\bdocx\b|\bgenerate_docx_report\b", q_str, re.I):
                    general_names = [
                        "generate_docx_report",
                        "present_deliverables",
                        "get_market_quote",
                        "get_technical_indicators",
                        *general_names,
                    ]
                if re.search(r"\.pptx\b|\bpptx\b|\bpowerpoint\b|\bslide\s+deck\b", q_str, re.I):
                    general_names = ["generate_pptx_deck", "present_deliverables", *general_names]
                if self._SESSION_RECALL_RE.search(q_str):
                    general_names = ["session_search", *general_names]
                if self._SAVED_SCRIPTS_RE.search(q_str):
                    general_names = ["list_saved_scripts", "save_script", "run_saved_script", *general_names]
                if self._UNDERSPECIFIED_BUILD_RE.search(q_str):
                    general_names = ["clarify_with_user", *general_names]
                if re.search(
                    r"\b(hitung|kalkulasi|calculate|compute|bunga\s+majemuk|compound\s+interest|persentase|rumus|matematika)\b",
                    q_str,
                    re.IGNORECASE,
                ):
                    general_names = ["execute_code", *general_names]
                if r.POWER_TOOL_PATTERNS.search(q_str):
                    general_names = [
                        *r.PACK_POWER_TOOLS,
                        "todo_write",
                        "enter_plan_mode",
                        "propose_plan",
                        "exit_plan_mode",
                        *general_names,
                    ]
                if r.MEMORY_PATTERNS.search(q_str) or re.search(
                    r"\b(ingat|memory|memori|preferensi|favorit)\b", q_str, re.IGNORECASE
                ):
                    general_names = ["memory", "session_search", *general_names]
                if re.search(
                    r"\b(skill|skills|keahlian|kemampuan|kapabilitas|bisa\s+melakukan\s+apa)\b", q_str, re.IGNORECASE
                ):
                    general_names = ["skills_list", "skill_view", *general_names]
                if re.search(
                    r"\b(buat(?:kan)?\s+file|tulis\s+file|write_file)\b", q_str, re.IGNORECASE
                ) and not re.search(r"\.(?:docx|pptx|xlsx)\b", q_str, re.IGNORECASE):
                    general_names = ["write_file", "read_file", *general_names]
                if r.MODEL_CATALOG_PATTERNS.search(q_str):
                    general_names = [*r.PACK_MODEL_CATALOG_MANAGEMENT, *general_names]
            selected = r._get_tools_by_names(general_names)
            if selected:
                return r._finalize_selected(selected, intent_domain="general")
        elif dom == "cua":
            cua_names: List[str] = list(r.CUA_TOOL_NAMES)
            if q_str and self._BROWSER_SESSION_RE.search(q_str):
                cua_names = [*ChatToolPolicy.BROWSER_SESSION_TOOLS, *cua_names]
            if q_str and re.search(r"\b(mt5|metatrader|chart|deal|broker|ticket)\b", q_str, re.I):
                cua_names = [
                    "get_mt5_deal_history",
                    "get_mt5_order_history",
                    "get_mt5_terminal_info",
                    "get_mt5_broker_logs",
                    "capture_mt5_chart_screenshot",
                ] + cua_names
            selected = r._get_tools_by_names(cua_names)
            if selected:
                return r._finalize_selected(selected, intent_domain="cua")
        elif dom == "research":
            res_names: List[str] = list(r.GENERAL_RESEARCH_TOOL_NAMES)
            if q_str and self._SESSION_RECALL_RE.search(q_str):
                res_names = ["session_search", *res_names]
            is_market_res = bool(
                r.MACRO_PATTERNS.search(q_str) or r.SYMBOL_PATTERNS.search(q_str) or r.TRADE_KEYWORDS.search(q_str)
            )
            if not is_market_res or (q_str and self._SESSION_RECALL_RE.search(q_str)):
                selected = r._get_tools_by_names(res_names)
                if selected:
                    return r._finalize_selected(selected, intent_domain="research")
        return None

    def route_special_intents(self, q_clean: str) -> Optional[List[Dict[str, Any]]]:
        """Handle zero-tool fast paths, commands, and dedicated vertical intents before domain union."""
        r = self._router
        if re.search(r"^(translate|terjemahkan|artikan)\b", q_clean, re.IGNORECASE):
            if not any(
                k in q_clean.lower()
                for k in (
                    "http",
                    "www",
                    "indicator",
                    "chart",
                    "pnl",
                    "balance",
                    "gold",
                    "xau",
                    "eur",
                    "usd",
                    "code",
                    "script",
                    "def ",
                    "import ",
                )
            ):
                logger.info("ChatToolRouter: Selected ZERO-TOOL mode for translation request")
                return []

        if (
            r.MODEL_CATALOG_PATTERNS.search(q_clean)
            and not r.CODING_PATTERNS.search(q_clean)
            and not re.search(r"^\s*/", q_clean)
        ):
            selected = r._get_tools_by_names(
                [*r.PACK_MODEL_CATALOG_MANAGEMENT, "inspect_monika_runtime", "list_operator_commands", "search_tools"]
            )
            if selected:
                return r._finalize_selected(selected, intent_domain="general")

        if re.search(
            r"\b(konfigurasi|setting|settings|parameter\s*risk|config|ubah\s+config|naikin\s+risk|turunin\s+risk|"
            r"runtime\s+config|inspect_monika_runtime|monika_api|search_system_docs|dokumentasi\s+prd)\b",
            q_clean,
            re.IGNORECASE,
        ) and not re.search(r"\b(chart|grafik|candle)\b", q_clean, re.IGNORECASE):
            selected = r._get_tools_by_names(
                [
                    "inspect_monika_runtime",
                    "monika_api",
                    "search_system_docs",
                    "list_operator_commands",
                    "get_system_health",
                    "get_risk_state",
                    "run_system_doctor_check",
                    "update_config_parameter",
                    "propose_action",
                ]
            )
            if selected:
                return r._finalize_selected(selected, intent_domain="trading")

        if q_clean.startswith("/"):
            for cmd_pattern, tool_names in r.COMMAND_PATTERNS.items():
                if cmd_pattern.search(q_clean):
                    selected = r._get_tools_by_names(tool_names)
                    if selected:
                        cmd_domain = (
                            "research" if re.match(r"^/(research|riset)\b", q_clean, re.IGNORECASE) else "trading"
                        )
                        logger.info(f"ChatToolRouter: Command matched ({len(selected)} tools)")
                        return r._finalize_selected(selected, intent_domain=cmd_domain)
            if re.match(r"^/help\b", q_clean, re.IGNORECASE):
                return []

        if r.GREETING_PATTERNS.search(q_clean) and not self._has_functional_intent(q_clean):
            logger.info("ChatToolRouter: Selected ZERO-TOOL mode for conversational query")
            return []

        if re.search(r"\b(economic\s+surprise|kejutan\s+ekonomi|actual\s+vs\s+forecast)\b", q_clean, re.IGNORECASE):
            selected = r._get_tools_by_names(
                [
                    "get_economic_surprise",
                    "get_surprise_summary",
                    "get_economic_calendar",
                    "get_treasury_yields",
                    "get_dxy",
                ]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected ECONOMIC_SURPRISE intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading")

        if re.search(
            r"\b(fed\s+net\s+liquidity|net\s+liquidity|tga\b.*\brrp\b|rrp\b.*\btga\b)\b", q_clean, re.IGNORECASE
        ):
            selected = r._get_tools_by_names(
                ["get_fed_net_liquidity_and_stress", "get_treasury_yields", "get_dxy", "get_vix", "web_search"]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected FED_LIQUIDITY intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading")

        if self._SESSION_RECALL_RE.search(q_clean):
            selected = r._get_tools_by_names(
                ["session_search", "memory", "get_journal_entries", "search_tools", "describe_tool"]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected SESSION_RECALL intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="general")

        if re.search(
            r"\b(?:command|commands|slash\s*commands?|perintah\s+(?:telegram|cli|bot|operator)|"
            r"daftar\s+(?:command|perintah)|menu\s+(?:telegram|bot)|web\s+dashboard|dokumentasi|prd|clean\s+architecture|"
            r"monika_api|rest\s+api\s+endpoint)\b",
            q_clean,
            re.IGNORECASE,
        ) and not r.CODING_PATTERNS.search(q_clean):
            selected = r._get_tools_by_names(
                [
                    "list_operator_commands",
                    "search_system_docs",
                    "inspect_monika_runtime",
                    "monika_api",
                    "get_system_health",
                    "read_system_logs",
                    "skill_view",
                    "search_tools",
                    "describe_tool",
                ]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected OPERATOR_COMMANDS/DOCS intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="general")

        if re.search(r"\b(negative\s*constraint|aturan\s*pantangan)\b", q_clean, re.IGNORECASE):
            selected = r._get_tools_by_names(
                ["get_active_negative_constraints", "trigger_learning_cycle", "memory", "get_risk_state"]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected NEGATIVE_CONSTRAINTS intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading")

        if re.search(r"\.docx\b|\bgenerate_docx_report\b", q_clean, re.IGNORECASE):
            selected = r._get_tools_by_names(
                [
                    "generate_docx_report",
                    "present_deliverables",
                    "get_market_quote",
                    "get_technical_indicators",
                    "get_portfolio_state",
                ]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected DOCX_REPORT intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading")

        if self._SAVED_SCRIPTS_RE.search(q_clean) and not re.search(
            r"\b(mql5|expert\s*advisor|\.mq5)\b", q_clean, re.IGNORECASE
        ):
            selected = r._get_tools_by_names(
                ["list_saved_scripts", "save_script", "run_saved_script", "execute_code", "read_file", "search_files"]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected SAVED_SCRIPTS intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="coding")

        if self._UNDERSPECIFIED_BUILD_RE.search(q_clean):
            selected = r._get_tools_by_names(
                ["clarify_with_user", "enter_plan_mode", "propose_plan", "search_files", "read_file"]
            )
            if selected:
                logger.info(f"ChatToolRouter: Selected CLARIFY_BUILD intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="general")

        if r.CODING_PATTERNS.search(q_clean) or re.search(r"\b(mql5|expert\s*advisor|\.mq5)\b", q_clean, re.IGNORECASE):
            coding_names: List[str] = list(r.CODING_TOOL_NAMES)
            if re.search(r"\b(custom\s+indicator|indikator|backtest|walk[- ]?forward|z[- ]?score)\b", q_clean, re.I):
                coding_names = [
                    "manage_custom_indicator",
                    "run_walk_forward_analysis",
                    "run_custom_strategy_backtest",
                    *coding_names,
                ]
            if re.search(r"\b(mql5|expert\s*advisor|\.mq5)\b", q_clean, re.IGNORECASE):
                coding_names = ["compile_mql5_ea", *coding_names]
            has_hybrid_market = bool(
                r.SYMBOL_PATTERNS.search(q_clean)
                or r.PORTFOLIO_PATTERNS.search(q_clean)
                or r.TRADE_KEYWORDS.search(q_clean)
            )
            if has_hybrid_market:
                coding_names = [
                    "get_market_quote",
                    "get_portfolio_state",
                    "get_verified_market_snapshot",
                    "get_technical_indicators",
                    *coding_names,
                ]
            if r.POWER_TOOL_PATTERNS.search(q_clean):
                coding_names = [
                    "enter_plan_mode",
                    "propose_plan",
                    "exit_plan_mode",
                    "delegate_task",
                    "todo_write",
                    *coding_names,
                ]
            if r.MEMORY_PATTERNS.search(q_clean):
                coding_names = ["memory", *coding_names]
            if self._BROWSER_SESSION_RE.search(q_clean):
                coding_names = [*ChatToolPolicy.BROWSER_SESSION_TOOLS, *coding_names]
            if ChatToolPolicy.MISSION_START_PATTERNS.search(q_clean) or len(q_clean) >= 240:
                coding_names = ["start_autonomous_mission", "get_mission_status", *coding_names]
            selected = r._get_tools_by_names(coding_names)
            if selected:
                logger.info(
                    f"ChatToolRouter: Selected CODING intent (hybrid={has_hybrid_market}, {len(selected)} tools)"
                )
                return r._finalize_selected(selected, intent_domain="trading" if has_hybrid_market else "coding")

        if r.DEVOPS_PATTERNS.search(q_clean):
            selected = r._get_tools_by_names(list(r.DEVOPS_TOOL_NAMES))
            if selected:
                logger.info(f"ChatToolRouter: Selected DEVOPS intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="devops")

        if r.INTEL_PATTERNS.search(q_clean):
            selected = r._get_tools_by_names(
                ["save_market_intelligence", "list_active_intelligence", "archive_market_intelligence"]
            )
            logger.info(f"ChatToolRouter: Selected INTEL intent ({len(selected)} tools)")
            return r._finalize_selected(selected, intent_domain="trading")

        if r.SKILL_PATTERNS.search(q_clean):
            skill_tool_names = [
                "skill_view",
                "skills_list",
                "create_skill",
                "skill_manage",
                "bind_skill_to_agents",
                "propose_action",
            ]
            for t_name in r.tool_map:
                if "skill" in t_name.lower() and t_name not in skill_tool_names:
                    skill_tool_names.append(t_name)
            selected = r._get_tools_by_names(skill_tool_names)
            logger.info(f"ChatToolRouter: Selected SKILL intent ({len(selected)} tools)")
            return r._finalize_selected(selected, intent_domain="skill")

        if re.search(
            r"\b(?:slippage|requote|kualitas\s+eksekusi|execution\s+quality|audit_mt5_execution_quality)\b",
            q_clean,
            re.IGNORECASE,
        ):
            exec_audit_names = [
                "audit_mt5_execution_quality",
                "get_slippage_summary",
                "get_open_positions",
                "get_trade_history",
                "get_mt5_deal_history",
                "get_smc_zones",
                "get_asset_analysis",
                "get_broker_expenses_summary",
            ]
            selected = r._get_tools_by_names(exec_audit_names)
            if selected:
                return r._finalize_selected(selected, intent_domain="trading")

        if r.CUA_PATTERNS.search(q_clean):
            is_mt5_cua = bool(re.search(r"\b(mt5|metatrader|broker|chart|algo\s*trading|deal)\b", q_clean, re.I))
            cua_names: List[str] = (
                [
                    "get_mt5_deal_history",
                    "get_mt5_order_history",
                    "get_mt5_broker_logs",
                    "get_mt5_terminal_info",
                    "capture_mt5_chart_screenshot",
                ]
                if is_mt5_cua
                else []
            )
            if self._BROWSER_SESSION_RE.search(q_clean):
                cua_names.extend(ChatToolPolicy.BROWSER_SESSION_TOOLS)
            cua_names.extend(r.CUA_TOOL_NAMES)
            selected = r._get_tools_by_names(cua_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected CUA intent (mt5={is_mt5_cua}, {len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading" if is_mt5_cua else "cua")

        if r.WORKSPACE_PATTERNS.search(q_clean):
            workspace_names, has_trading_ctx = self._workspace_tools(q_clean)
            selected = r._get_tools_by_names(workspace_names)
            if selected:
                logger.info(f"ChatToolRouter: Selected WORKSPACE intent ({len(selected)} tools)")
                return r._finalize_selected(selected, intent_domain="trading" if has_trading_ctx else "workspace")

        return self._domain_router.route_domain_verticals(q_clean)

    def _has_functional_intent(self, q_clean: str) -> bool:
        r = self._router
        return any(
            pat.search(q_clean)
            for pat in (
                r.SYMBOL_PATTERNS,
                r.PORTFOLIO_PATTERNS,
                r.MACRO_PATTERNS,
                r.RESEARCH_PATTERNS,
                r.TRADE_KEYWORDS,
                r.TECHNICAL_PATTERNS,
                r.SYSTEM_PATTERNS,
                r.SENTIMENT_PATTERNS,
                r.REPORT_PATTERNS,
                r.TIMESFM_PATTERNS,
                r.WORKSPACE_PATTERNS,
                r.INTEL_PATTERNS,
                r.SKILL_PATTERNS,
                r.CODING_PATTERNS,
                r.CUA_PATTERNS,
                r.POWER_TOOL_PATTERNS,
                r.MEMORY_PATTERNS,
                r.MODEL_CATALOG_PATTERNS,
            )
        )

    def _workspace_tools(self, q_clean: str) -> tuple[List[str], bool]:
        r = self._router
        q_lower = q_clean.lower()
        names: List[str] = ["read_file", "search_files"]
        has_mt5_ctx = any(k in q_lower for k in ("broker", "metatrader", "mt5", "log", "algo trading"))
        if has_mt5_ctx:
            names.extend(
                [
                    "get_mt5_broker_logs",
                    "get_mt5_terminal_info",
                    "get_mt5_deal_history",
                    "get_mt5_order_history",
                    "computer_use",
                    "terminal",
                    "read_system_logs",
                ]
            )
        if any(k in q_lower for k in ("excel", "spreadsheet", "sheet", "sheets", "xlsx", "xls", "csv")):
            names.extend(
                [
                    "mcp_excel_tabular_excel_append_row",
                    "mcp_excel_tabular_excel_read_sheet",
                    "mcp_excel_tabular_excel_list_sheets",
                    "mcp_excel_tabular_excel_create_sheet",
                ]
            )
        if any(k in q_lower for k in ("google", "gdrive", "drive", "gsheet", "gdoc")):
            names.extend(t for t in r.tool_map if t.startswith("mcp_google") and t not in names)
        has_trading_ctx = bool(
            r.TRADE_KEYWORDS.search(q_clean)
            or r.PORTFOLIO_PATTERNS.search(q_clean)
            or r.SYMBOL_PATTERNS.search(q_clean)
            or any(k in q_lower for k in ("jurnal", "journal", "trading", "posisi", "broker", "metatrader", "mt5"))
        )
        if has_trading_ctx:
            names.extend(
                [
                    "get_market_quote",
                    "get_portfolio_state",
                    "get_open_positions",
                    "get_trade_history",
                    "get_account_info",
                    "get_trade_details",
                    "get_journal_entries",
                    "propose_action",
                ]
            )
        names.extend(
            [
                "mcp_filesystem_workspace_fs_read_file",
                "mcp_filesystem_workspace_fs_write_file",
                "mcp_filesystem_workspace_fs_list_directory",
                "mcp_filesystem_workspace_fs_search_files",
                "mcp_excel_tabular_excel_read_sheet",
                "mcp_excel_tabular_excel_append_row",
                "mcp_local_market_fs_fs_read_file",
                "mcp_local_market_fs_fs_write_file",
            ]
        )
        if r.RESEARCH_PATTERNS.search(q_clean) or r.MACRO_PATTERNS.search(q_clean):
            names.extend(
                [
                    "web_search",
                    "read_url",
                    "get_economic_calendar",
                    "get_fundamental_brief",
                    "save_market_intelligence",
                ]
            )
        for t_name in r.tool_map:
            if t_name.startswith("mcp_") and any(
                k in t_name for k in ("workspace", "fs", "excel", "notion", "file", "google", "sheets", "docs")
            ):
                if t_name not in names:
                    names.append(t_name)
        return names, has_trading_ctx

    def _route_domain_verticals(self, q_clean: str) -> Optional[List[Dict[str, Any]]]:
        return self._domain_router.route_domain_verticals(q_clean)

    def _route_trade_intent(self, q_clean: str) -> List[Dict[str, Any]]:
        return self._domain_router.route_trade_intent(q_clean)

    def route_multi_domain_fallback(self, q_clean: str, domain: Optional[str]) -> List[Dict[str, Any]]:
        return self._domain_router.route_multi_domain_fallback(q_clean, domain)
