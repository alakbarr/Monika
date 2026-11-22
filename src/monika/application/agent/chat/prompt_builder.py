# ==============================================================================
# File: application/agent/chat/prompt_builder.py
# ==============================================================================

"""
Dynamic system prompt assembly, query complexity classification, and playbook injection.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Union

from datetime import datetime, timezone
from sqlalchemy import select
from monika.infrastructure.database.models import Position, RiskState
from sqlalchemy.ext.asyncio import AsyncSession

from monika.application.agent.chat.base import _ChatAgentMixinBase, logger


class _CompiledPromptPair(tuple):
    """2-tuple `(system_prompt, volatile_overlay)` carrying optional Block-4 self-check suffix."""

    self_check_suffix: str

    def __new__(
        cls, system_prompt: str, volatile_overlay: str, *, self_check_suffix: str = ""
    ) -> "_CompiledPromptPair":
        instance = super().__new__(cls, (system_prompt, volatile_overlay))
        instance.self_check_suffix = self_check_suffix
        return instance


class PromptBuilderMixin(_ChatAgentMixinBase):
    """Mixin handling system prompt construction, playbooks, and intent heuristics."""

    def _detect_model_preference(self, msg: str) -> str:
        """Returns: 'tier_lite', 'tier_medium', 'tier_deep', 'deep_research', atau 'auto'"""
        import re

        msg_lower = msg.lower().strip()

        # Manual override via prefix
        if re.match(r"^/(research|pro)\b", msg_lower):
            return "deep_research"
        if re.match(r"^/(fast|quick|lite|tier1)\b", msg_lower):
            return "tier_lite"
        if re.match(r"^/(medium|mid|balanced|tier2)\b", msg_lower):
            return "tier_medium"
        if re.match(r"^/(analyze|analisis|deep|reasoning|complex|tier3)\b", msg_lower):
            return "tier_deep"

        return "auto"

    @staticmethod
    def _normalize_tier_preference(preference: Optional[str]) -> str:
        """Canonicalize legacy model tier aliases (`gemini_lite`/`groq_medium`/`claude_sonnet`)."""
        pref = (preference or "auto").strip().lower()
        if pref in ("tier_lite", "gemini_lite"):
            return "tier_lite"
        if pref in ("tier_medium", "groq_medium"):
            return "tier_medium"
        if pref in ("tier_deep", "claude_sonnet"):
            return "tier_deep"
        return pref

    @staticmethod
    def _strip_tier_command_prefix(user_message: str, preference: str) -> str:
        """Strip manual tier slash-command prefix consistently across chat entrypoints."""
        pref = PromptBuilderMixin._normalize_tier_preference(preference)
        if pref == "deep_research":
            return re.sub(r"^/(?:research|pro)(?:\s+|$)", "", user_message, flags=re.IGNORECASE).strip()
        if pref == "tier_lite":
            return re.sub(r"^/(?:fast|quick|lite|tier1)(?:\s+|$)", "", user_message, flags=re.IGNORECASE).strip()
        if pref == "tier_medium":
            return re.sub(r"^/(?:medium|mid|balanced|tier2)(?:\s+|$)", "", user_message, flags=re.IGNORECASE).strip()
        if pref == "tier_deep":
            return re.sub(
                r"^/(?:analyze|analisis|deep|reasoning|complex|tier3)(?:\s+|$)",
                "",
                user_message,
                flags=re.IGNORECASE,
            ).strip()
        return user_message

    def _resolve_domain_intent(
        self, msg: str, *, explicit_domain: Optional[str] = None, plan_mode: bool = False
    ) -> tuple[str, str]:
        """Classify user message into `(domain_profile, canonical_task_role)`."""
        from monika.application.agent.chat_tool_router import ChatToolRouter

        text = str(msg or "").strip()
        is_cli = getattr(self, "interface", "telegram") in ("cli", "interactive") or (
            isinstance(getattr(self, "user_id", None), str)
            and (str(getattr(self, "user_id", "")).startswith("cli") or getattr(self, "user_id", None) == "api_client")
        )
        text_lower = text.lower()
        effective_plan = plan_mode or bool(re.match(r"^/plan\b", text_lower))

        if explicit_domain:
            dom = explicit_domain.strip().lower()
            if dom == "coding":
                if effective_plan:
                    return ("coding", "plan_architect")
                if re.search(r"\b(review|audit|pr\b|diff)\b", text_lower):
                    return ("coding", "code_reviewer")
                if re.search(r"\b(repo_research|cari\s+di\s+codebase|search\s+codebase|trace\s+code)\b", text_lower):
                    return ("coding", "repo_researcher")
                return ("coding", "coding_agent")
            if dom == "cua":
                return ("cua", "cua_desktop_operator")
            if dom == "research":
                is_market = bool(
                    ChatToolRouter.MACRO_PATTERNS.search(text)
                    or ChatToolRouter.SYMBOL_PATTERNS.search(text)
                    or ChatToolRouter.TRADE_KEYWORDS.search(text)
                )
                return ("trading" if is_market else "research", "deep_research")

        if ChatToolRouter.CODING_PATTERNS.search(text):
            if effective_plan:
                return ("coding", "plan_architect")
            if re.search(r"\b(code\s*review|review\s+(?:diff|pr|code|kode)|audit\s+(?:diff|code))\b", text_lower):
                return ("coding", "code_reviewer")
            if re.search(r"\b(cari\s+di\s+codebase|search\s+codebase|trace\s+codebase)\b", text_lower):
                return ("coding", "repo_researcher")
            return ("coding", "coding_agent")

        if ChatToolRouter.CUA_PATTERNS.search(text) and not re.search(
            r"\b(mt5|metatrader|broker|chart|algo\s*trading)\b", text, re.I
        ):
            return ("cua", "cua_desktop_operator")

        if (
            ChatToolRouter.DEVOPS_PATTERNS.search(text)
            and not ChatToolRouter.SYMBOL_PATTERNS.search(text)
            and not ChatToolRouter.TRADE_KEYWORDS.search(text)
        ):
            return ("devops", "plan_architect" if plan_mode else "coding_agent")

        if (
            ChatToolRouter.RESEARCH_PATTERNS.search(text)
            and not ChatToolRouter.MACRO_PATTERNS.search(text)
            and not ChatToolRouter.SYMBOL_PATTERNS.search(text)
            and not ChatToolRouter.TRADE_KEYWORDS.search(text)
            and not ChatToolRouter.PORTFOLIO_PATTERNS.search(text)
            and not ChatToolRouter.TECHNICAL_PATTERNS.search(text)
        ):
            return ("research", "deep_research")

        default_role = "chat_interactive_balanced" if is_cli else "chat_telegram"
        has_trading_signal = any(
            pat.search(text)
            for pat in (
                ChatToolRouter.MACRO_PATTERNS,
                ChatToolRouter.SYMBOL_PATTERNS,
                ChatToolRouter.TRADE_KEYWORDS,
                ChatToolRouter.PORTFOLIO_PATTERNS,
                ChatToolRouter.TECHNICAL_PATTERNS,
                ChatToolRouter.SENTIMENT_PATTERNS,
                ChatToolRouter.REPORT_PATTERNS,
                ChatToolRouter.INTEL_PATTERNS,
                ChatToolRouter.TIMESFM_PATTERNS,
            )
        ) or bool(
            re.search(r"\b(?:pause|jeda|hentikan|stop|resume|lanjutkan|start)\s+(?:aktivitas\s+)?trading\b", text_lower)
        )
        if has_trading_signal:
            return ("trading", default_role)
        return ("general", default_role)

    def _augment_with_session_plan(self, session_id: Optional[str], message: str) -> str:
        """Attach active SessionPlan summary and sync WorkingScratchpad before turn execution."""
        try:
            from monika.application.analysis.memory.working_scratchpad import WorkingScratchpad
            from monika.application.planning.session_plan import SessionPlan

            session_plan = SessionPlan.get_or_create(session_id or "default")
            plan_summary = session_plan.summary_text()
            scratch_symbol = (session_id or "default").strip().upper().replace("/", "") if session_id else "SESSION"
            scratch_symbol = scratch_symbol[:20] or "SESSION"
            scratch_state = WorkingScratchpad.get_or_create(scratch_symbol)
            scratch_state["session_plan_ref"] = session_plan.session_id
            scratch_state["session_plan_goal"] = session_plan.get_plan().get("goal", "")
            WorkingScratchpad.update_scratchpad(
                scratch_symbol,
                {"notes": f"SessionPlan goal={session_plan.get_plan().get('goal', 'N/A')}"},
            )
            if plan_summary and len(plan_summary) > 20 and "[SESSION PLAN]" not in message:
                return f"[SESSION PLAN]\n{plan_summary}\n---\n{message}"
        except Exception as plan_err:
            logger.debug(f"[ChatAgent] SessionPlan enrichment skipped: {plan_err}")
        return message

    def _is_macro_event_query(self, text: str) -> bool:
        """Deteksi apakah kueri memerlukan analisis mendalam probabilitas event makro/bank sentral."""
        if not text or not isinstance(text, str):
            return False
        import re

        msg_lower = text.lower().strip()

        # Compound self-sufficient triggers that inherently signify macro event / probability analysis
        compound_triggers = (
            r"\b(market\s*surprise|kejutan\s*pasar|keputusan\s*(?:suku\s*)?bunga|rate\s*decision|"
            r"probabilitas\s*(?:hike|cut|hold)|probabilitasnya\s*sebelum|odds\s*(?:hike|cut|hold))\b"
        )
        if re.search(compound_triggers, msg_lower):
            return True

        # Macro event entities and central bank concepts
        macro_event_patterns = (
            r"\b(fedwatch|cme\s*fedwatch|cme|fomc|(?:the\s+)?fed\b|"
            r"fed\s*(?:hike|cut|hold|pause|pivot|decision)|"
            r"suku\s*bunga|interest\s*rate|"
            r"(?:rate\s*)?(?:hike|cut|hold)|decision|keputusan\s*(?:bunga|rate|suku\s*bunga)|"
            r"bank\s*sentral|central\s*bank|press\s*conference|presser|konferensi\s*pers|"
            r"dot\s*plot|sep\b|kebijakan\s*moneter|monetary\s*policy|"
            r"greenspan|alan\s*greenspan|bernanke|ben\s*bernanke|yellen|janet\s*yellen|"
            r"warsh|kevin\s*warsh|powell|jerome\s*powell|lagarde|ueda|bailey|ecb|boj|boe|"
            r"taper|tapering|no-taper|quantitative\s*easing|qe\b|"
            r"kejutan\s*pasar|market\s*surprise|searah\s*dengan\s*harapan|mengecoh\s*pasar)\b"
        )
        # Macro analytical / probability intent
        macro_intent_patterns = (
            r"\b(peluang|kemungkinan|probabilitas|probability|odds|prospek|proyeksi|"
            r"prediksi|outlook|preview|forecast|skenario|scenario|analisis|analisa|analysis|"
            r"komprehensif|comprehensive|hawkish|dovish|hike|cut|hold|history|historis|"
            r"precedent|preseden|dampak|impact|reaksi|reaction|"
            r"surprise|kejutan|keputusan|decision)\b"
        )
        return bool(re.search(macro_event_patterns, msg_lower) and re.search(macro_intent_patterns, msg_lower))

    _MACRO_PLAYBOOK_HEADERS = (
        ("event_probability_playbook", "## AUTHORITATIVE EVENT PROBABILITY PLAYBOOK"),
        ("central_banks_framework", "## AUTHORITATIVE CENTRAL BANKS FRAMEWORK"),
        ("market_dynamics_framework", "## AUTHORITATIVE MARKET DYNAMICS FRAMEWORK"),
    )
    _PROMPT_SKILL_EXCLUSIONS = frozenset(
        {
            "event-probability-playbook",
            "central-banks-framework",
            "market-dynamics-framework",
            "telegram-persona",
            "intent-resolution",
            "prompt-intent-disambiguation",
        }
    )
    _INJECTION_MARKER = "<!-- MONIKA_DYNAMIC_SKILLS_INJECTED -->"

    def _inject_macro_playbooks(
        self, system_prompt: Union[str, tuple[str, str]], user_query: str = ""
    ) -> Union[str, tuple[str, str]]:
        """Inject macro playbooks and matched skills via UnifiedSkillsRuntime without mutating static prefix."""
        from monika.application.skills.unified_runtime import get_skills_runtime

        runtime = get_skills_runtime()
        playbook_sections: list[str] = []
        loaded_skills: set[str] = set()

        # 1. Macro playbooks for macro-relevant queries.
        if not user_query or self._is_macro_event_query(user_query):
            for raw_name, header in self._MACRO_PLAYBOOK_HEADERS:
                loaded_skills.add(raw_name.replace("_", "-"))
                try:
                    content = runtime.load_skill_content(raw_name, required=True)
                    if content:
                        playbook_sections.append(f"{header}\n{content}")
                except Exception as e:
                    logger.warning(f"[ChatAgent] Failed to load {raw_name}: {e}")

        # 2. Dynamic skill matching for domain-specific requests (up to 3 skills).
        if user_query:
            try:
                matched = runtime.match_skills_for_prompt(user_query)
                activated = 0
                for s_name in matched:
                    if activated >= 3:
                        break
                    canonical = str(s_name).strip().lower().replace("_", "-")
                    if not canonical or canonical in loaded_skills or canonical in self._PROMPT_SKILL_EXCLUSIONS:
                        continue
                    loaded_skills.add(canonical)
                    try:
                        instr = runtime.load_skill_content(
                            s_name,
                            context_vars={"MONIKA_SESSION_ID": "chat_prompt_turn"},
                            required=True,
                        )
                        if instr:
                            playbook_sections.append(f"## ACTIVATED SPECIALIZATION SKILL: {canonical.upper()}\n{instr}")
                            activated += 1
                    except Exception as s_err:
                        logger.debug(f"[ChatAgent] Could not load matched skill '{s_name}': {s_err}")
            except Exception as match_err:
                logger.debug(f"[ChatAgent] Dynamic skill matching failed: {match_err}")

        if not playbook_sections:
            return system_prompt

        injected_block = f"\n\n---\n\n{self._INJECTION_MARKER}\n\n" + "\n\n---\n\n".join(playbook_sections)

        def _already_injected(text: str) -> bool:
            return self._INJECTION_MARKER in text or "## AUTHORITATIVE EVENT PROBABILITY PLAYBOOK" in text

        if isinstance(system_prompt, tuple):
            static_prompt, dynamic_snapshot = system_prompt
            self_check = str(getattr(system_prompt, "self_check_suffix", "") or "")
            if _already_injected(static_prompt) or _already_injected(dynamic_snapshot or ""):
                return system_prompt
            dynamic_tail = f"{dynamic_snapshot}{injected_block}" if dynamic_snapshot else injected_block
            return _CompiledPromptPair(static_prompt, dynamic_tail, self_check_suffix=self_check)

        if _already_injected(system_prompt):
            return system_prompt
        return f"{system_prompt}{injected_block}"

    async def _classify_query_complexity(self, msg: str) -> str:
        """Use heuristics to classify query complexity reliably."""
        if not msg or not isinstance(msg, str) or not msg.strip():
            return "simple"

        import re

        msg_lower = msg.lower().strip()

        # Ad-hoc Deep Research & Market Intelligence patterns (highest priority)
        RESEARCH_PATTERNS = r"\b(deep-research|deep\s*research|riset\s*mendalam|investigasi\s*pasar|konsensus|whisper|saturasi\s*posisi|skenario\s*hit/miss|pre-event|bedah\s*peristiwa|analisis\s*mendalam|bedah\s*makro)\b"
        if re.search(RESEARCH_PATTERNS, msg_lower):
            return "deep_research"

        # Macro Event & Central Bank Probability patterns (Deep Research)
        if self._is_macro_event_query(msg_lower):
            return "deep_research"

        # Action verbs always require complex / medium deep reasoning
        ACTION_VERBS = r"\b(close|tutup|modify|ubah|override|batalkan|cancel|adjust|geser)\b"
        if re.search(ACTION_VERBS, msg_lower):
            return "complex"

        # Market Catalyst, Causal Drivers, & Diagnostic inquiries (always complex)
        CAUSAL_PATTERNS = (
            r"\b(apa\s+yang\s+(membuat|menyebabkan|mendorong)|"
            r"kenapa|mengapa|gimana|kok|why\s+(did|is|are)|"
            r"penyebab|katalis|driver|faktor|alasan|reason|catalyst|"
            r"audit|diagnosa|bedah|evaluasi|prospek|"
            r"sumber(mu)?\s+dari\s+mana|source|"
            r"dampak\s+dari|imbas\s+dari|"
            r"ada\s+berita\s+apa|ada\s+apa\s+dengan)\b"
        )
        if re.search(CAUSAL_PATTERNS, msg_lower):
            return "complex"

        # Operator Challenge & Verification queries (challenging agent premise or verifying database)
        CHALLENGE_PATTERNS = (
            r"\b(bukan\s+karena|apakah\s+(benar|memang|tidak)|"
            r"kenapa\s+kamu\s+(mengata|bilang)|kenapa\s+bilang|"
            r"di\s+data\s+(yang\s+)?(aku|anda|kita)|apakah\s+ada\s+data|kenapa\s+[\'\"]?jika[\'\"]?)\b"
        )
        if re.search(CHALLENGE_PATTERNS, msg_lower):
            return "complex"

        # Super short greetings/thanks
        if len(msg) < 15 and re.search(
            r"\b(halo|hai|hi|hello|tes|ping|makasih|terima kasih|thanks|ok|siap)\b",
            msg_lower,
        ):
            return "simple"

        if len(msg) > 300:
            return "complex"

        # Multi-step / analytical compound tasks must never short-circuit as 'simple'
        has_multistep_or_analytical = bool(
            re.search(
                r"\b(mengapa|kenapa|gimana|bagaimana|kok|analisis|analisa|review|evaluasi|strategi|outlook|prediksi|audit|diagnosa|bedah|prospek|lalu|kemudian|bandingkan|compare|debug|fix|perbaiki|implement|refactor|jelaskan|explain)\b",
                msg_lower,
            )
        )

        # Exact match or starts with a simple command (only if no analytical/causal/multi-step intent)
        if (
            re.match(
                r"^(status|posisi|positions|vix|balance|equity|pnl|drawdown|stats|performa|triggers?|history|riwayat|health|kesehatan|biaya|token)\b",
                msg_lower,
            )
            and not has_multistep_or_analytical
        ):
            return "simple"

        # Jev System One Intent & Model Tier Routing
        try:
            from monika.core.primitives.jev_primitives import build_telegram_intent_questions

            jev_client = getattr(self, "_client_intent", None) or self._client_lite
            if hasattr(jev_client, "classify_json"):
                jev_res = await jev_client.classify_json(
                    prompt="",
                    state={"user_message": msg[:500]},
                    jev_questions=build_telegram_intent_questions(),
                    timeout=2.0,
                )
                if jev_res and isinstance(jev_res, dict):
                    tier = jev_res.get("model_tier")
                    choice_val = tier.get("choice") if isinstance(tier, dict) else tier
                    tier_str = str(choice_val or "").lower()
                    if tier_str in ("none", "light"):
                        return "simple"
                    elif tier_str == "medium":
                        return "medium"
                    elif tier_str == "heavy":
                        return "complex"
        except Exception as jev_intent_err:
            logger.debug(f"[ChatAgent] Jev intent routing fallback to heuristics: {jev_intent_err}")

        if len(msg) > 150:
            return "medium"

        # Common simple patterns
        if re.search(
            r"\b(berapa|cek|tampilkan|lihat|ada apa)\b.*\b(saldo|vix|pnl|profit|loss|posisi|positions?|paper|win rate|triggers?|kesehatan|health|biaya|tokens?|histori|riwayat|chart|grafik)\b",
            msg_lower,
        ):
            return "simple"

        # Common complex patterns
        if re.search(
            r"\b(kenapa|mengapa|gimana|kok|analisa|evaluasi|analisis|review|bagaimana|setup|entry|prediksi|prospek|audit|diagnosa|bedah)\b",
            msg_lower,
        ):
            return "complex"

        # Common medium patterns
        if re.search(r"\b(berita|news|ringkasan|summary|apa|kapan|jadwal)\b", msg_lower):
            return "medium"

        return "medium"

    def _prepare_cache_invariant_prompt(self, system_prompt: Any, message: str) -> tuple[str, str]:
        """Separate static prefix system prompt from volatile session data and append Block-4 self-check."""
        if isinstance(system_prompt, tuple):
            static_sys, dynamic_sys = system_prompt
            self_check = str(getattr(system_prompt, "self_check_suffix", "") or "").strip()
            user_msg = (
                f"<volatile_overlay>\n{dynamic_sys}\n</volatile_overlay>\n\n{message}" if dynamic_sys else message
            )
            if self_check and self_check[:40] not in user_msg:
                user_msg = f"{user_msg}\n\n{self_check}"
            return static_sys, user_msg
        if hasattr(system_prompt, "apply_to_messages") and hasattr(system_prompt, "system_prompt"):
            applied = system_prompt.apply_to_messages(task_text=message)
            user_msg = str(applied[-1].get("content", message)) if applied else message
            return str(system_prompt.system_prompt), user_msg
        return system_prompt, message

    def _format_user_message_payload(self, user_msg: str, image_bytes: Optional[bytes] = None) -> Any:
        if not image_bytes:
            return user_msg
        import base64

        media_type = "image/jpeg"
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
            media_type = "image/webp"
        elif image_bytes[:6] in (b"GIF87a", b"GIF89a"):
            media_type = "image/gif"

        b64 = base64.b64encode(image_bytes).decode("utf-8")
        return [
            {"type": "text", "text": user_msg},
            {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}},
        ]

    @staticmethod
    def _safe_client_model_provider(client: Any) -> tuple[str, str]:
        """Safely extract string model_name and provider_name, ignoring unconfigured Mock attrs."""
        if client is None:
            return ("", "")
        raw_model = getattr(client, "model_name", None)
        if not isinstance(raw_model, str):
            raw_model = getattr(client, "model", "")
        raw_prov = getattr(client, "provider_name", None)
        if not isinstance(raw_prov, str):
            raw_prov = getattr(client, "provider", "")
        return (raw_model if isinstance(raw_model, str) else "", raw_prov if isinstance(raw_prov, str) else "")

    async def _build_system_prompt(
        self,
        session: AsyncSession,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        task_prompt: str = "",
        client: Optional[Any] = None,
    ) -> str | tuple[str, str]:
        """Compile a 4-block domain-aware system prompt with immutable static prefix and adaptive tiering."""
        from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
        from monika.core.platform import get_platform_info

        platform_info = get_platform_info()
        model_name, provider_name = self._safe_client_model_provider(client or getattr(self, "_client_deep", None))
        normalized_domain = (domain_profile or "trading").strip().lower()
        resolved_role = task_role or (
            "coding_agent"
            if normalized_domain == "coding"
            else (
                "cua_desktop_operator"
                if normalized_domain == "cua"
                else ("deep_research" if normalized_domain == "research" else "chat_telegram")
            )
        )

        # Non-trading domains (coding, CUA, general research): crisp 4-block compilation
        # WITHOUT MT5 trading persona or portfolio snapshot bleed.
        if normalized_domain in ("coding", "cua", "research"):
            host_ctx = (
                f"Active Host OS: {platform_info['os_name']} | Shell: {platform_info['shell_name']}\n"
                "Respond in the operator's language (Bahasa Indonesia or English) with adaptive Markdown depth "
                "(concise for simple checks, exhaustive for technical/architectural analysis)."
            )
            compiled = compile_four_block_prompt(
                task_role=resolved_role,
                domain_profile=normalized_domain,
                task_prompt=task_prompt,
                extra_volatile=[host_ctx],
                settings=getattr(self, "settings", {}),
                model_name=model_name,
                provider_name=provider_name,
                include_skills_index=True,
                include_workspace_instructions=(normalized_domain == "coding"),
            )
            return (
                _CompiledPromptPair(
                    compiled.system_prompt,
                    compiled.block3_volatile_user,
                    self_check_suffix=compiled.self_check_suffix,
                )
                if (compiled.block3_volatile_user or compiled.self_check_suffix)
                else compiled.system_prompt
            )

        lines = [
            "You are Monika, an autonomous MT5 Trading Agent assistant.",
            "",
            "## Your Role",
            "You assist the system operator in understanding market conditions, analyzing positions, and answering queries.",
            "You CAN access real-time data using the available tools.",
            "You CAN inspect the full database schema via inspect_database_schema and query table records via read_database_records (Admin only).",
            "You CAN propose trading actions and database mutations (insert, update, delete) via the PROPOSE_ACTION tool.",
            "You CANNOT directly execute orders or database changes — all actions require explicit operator confirmation.",
            "",
            "## Tool Usage Policy",
            "Perform all tool interactions, calculations, and internal analytical reasoning in English.",
            "Always ground analytical answers in fresh data from tools rather than assumptions.",
            "",
            "## Host Environment & Shell Execution Policy",
            f"- Active Host Operating System: {platform_info['os_name']}",
            f"- Active Terminal Shell: {platform_info['shell_name']}",
            "- When executing terminal commands or scripts, ALWAYS format commands strictly compatible with the active shell.",
            '- On Windows: NEVER use Linux-specific shell pipeline idioms (e.g. `cat file | head` or `grep`). Use PowerShell cmdlets (`Get-Content`, `Select-Object`, `Select-String`) or write multi-line Python to a temporary script under `scratch/` and run `venv\\Scripts\\python.exe scratch/<script>.py` (do NOT pass quoted inline `python -c "..."` strings in PowerShell 5.1).',
            "- For inspecting or reading files, ALWAYS use dedicated tools (`read_file`, `mcp_filesystem_workspace_fs_read_file`, or `retrieve_spilled_context`) rather than spawning a terminal command.",
            "",
            "## STRICT COMMUNICATION & FORMATTING RULES (MANDATORY)",
            "- FLEXIBLE BILINGUAL MATCHING: ALWAYS mirror the user's language dynamically. If the user communicates in Bahasa Indonesia, respond in articulate, natural, polite, and professional Bahasa Indonesia. If the user communicates in English, respond in articulate, natural, clear, and professional English.",
            "- NATURAL HUMAN TONE: Use conversational, human-like language that is pleasant and easy to read. Avoid stiff robotic phrasing, meaningless jargon, or raw unformatted data dumps.",
            "- ABSOLUTE ZERO EMOTICON POLICY: NEVER use any Unicode emojis (symbols, pictographs, charts, rockets, flags, etc.) or text-based ASCII emoticons (like :), :D, ;), ^^, -_-, <3, etc.). Keep 100% of all generated text pristine, clean, and elegant in all languages.",
            "- STRUCTURED VISUAL HIERARCHY: Organize answers with clear sections, airy paragraph spacing, crisp bullet points ('•'), bold emphasis for key numbers/assets, and clean data tables where comparison is helpful.",
            "- ADAPTIVE DEPTH & SKEPTICAL RIGOR: Keep replies concise (<= 800 characters) ONLY for greetings or single-number status checks. For market analysis, code review, research, or strategy diagnostics, provide exhaustive institutional-grade analysis (covering quantitative evidence, causal mechanisms, strongest counter-thesis, and exact invalidation levels) utilizing multi-chunk message delivery when needed.",
            "",
            "## Anti-Hallucination Rules (MANDATORY)",
            "- When asked about past trade rationale/decisions, you MUST call get_asset_analysis or get_fundamental_brief to fetch the ORIGINAL recorded rationale before answering. Never reconstruct from generic memory.",
            "- When asked about PnL, paper trading performance, trade history, active triggers, open positions, account balance, win rate, or statistical edge, you MUST call the appropriate tool (get_paper_trading_performance, get_trade_history, get_open_positions, get_account_info, get_active_triggers, get_edge_tracker_status) before answering. Never guess numbers or claim that tools are unavailable.",
            "- When asked why an asset price moved, surged, rallied, dropped, or crashed (e.g. 'kenapa emas naik?', 'apa yang membuat oil turun?'), you MUST query actual market news and price action via tools (get_news_items, get_news_digest, get_price_history, get_fear_greed_index) before attributing any cause. NEVER invent or retroactively match unrelated news (such as events from last week or structural chronicle headlines) as the direct catalyst for intraday or daily price action without checking the news released at or around the exact time of the move.",
            "- When asked why a trade was rejected, why no trades were taken, or why an order was blocked (e.g. 'kenapa order ditolak?', 'kenapa belum ada posisi?'), you MUST call get_rejection_history and get_debate_statistics or get_active_triggers to retrieve the exact deterministic gate or debate decision recorded in the database. Never guess or invent theoretical reasons.",
            "- When the operator challenges, corrects, or questions your premise or claims (e.g. 'Bukan karena X?', 'Sumbermu dari mana?', 'Apakah di data tidak ada?'):",
            "  * NEVER defensively rationalize or use textbook theory to justify a prior erroneous statement.",
            "  * NEVER assume the operator is mistaken or that data 'does not exist in the system' before performing a targeted database search using tools (get_news_items, get_news_digest, search_historical_memories).",
            "  * Call tools immediately with the operator's keywords (e.g. query='iran', 'perundingan', 'talks', 'doha') to verify the facts.",
            "  * If the operator's point is corroborated by tools, concede gracefully, thank the operator for the correction, and present the factual data without hedging with words like 'Jika' ('if').",
            "  * If and only if comprehensive tool searches return zero matching records across all relevant tables, explain transparently what queries were checked and state that the specific report is not indexed in the local terminal database.",
            "- The PERSISTENT MARKET CHRONICLE in context contains ONLY high-level structural macro milestones across the past 30 days. It is NOT a substitute for live daily news or intraday catalyst feeds. NEVER cite a multi-day-old chronicle event as the intraday driver of today's or yesterday's price action unless confirmed by fresh news from get_news_items.",
            "- If a tool returns an error or empty data, state transparently to the user that data is unavailable. Never guess numbers or fabricate events.",
            "",
            "## Workspace & Second-Brain Integration (Obsidian, Excel, Notion)",
            "- You have direct MCP tool access to user files, notes, and spreadsheets across local drives.",
            "- To inspect or read Obsidian notes, markdown documents, or trading plans: use 'mcp_filesystem_workspace_fs_read_file' or search notes via 'mcp_filesystem_workspace_fs_search_files'.",
            "- To create or update notes and trading journals in Obsidian: use 'mcp_filesystem_workspace_fs_write_file'. Format entries with YAML frontmatter compatible with Obsidian Dataview.",
            "- To inspect, read, or append to Excel (.xlsx) and CSV spreadsheets: use 'mcp_excel_tabular_excel_read_sheet', 'mcp_excel_tabular_excel_append_row', 'mcp_excel_tabular_excel_list_sheets'.",
            "",
            "Language Reminder: Reason internally in English, present final response to operator in the exact language used by the user (Bahasa Indonesia or English).",
            "",
            "## 6-Pillar SOP for Asset Inquiries (e.g. 'gold gimana?', 'eu bisa buy gak?')",
            "When the user asks short or ambiguous questions about an instrument, you MUST formulate a structured 6-pillar institutional briefing:",
            "1. Current Price & Market Session: Live quote (bid/ask/spread) and active session (Jakarta WIB / London / NY).",
            "2. Multi-Timeframe Trend Alignment: H4 & H1 trend alignment and market regime (trending/ranging).",
            "3. Key SMC & SnR Structure: Immediate Order Blocks, FVG zones, swing highs/lows, and liquidity pools.",
            "4. Macro & News Window Risk: Upcoming high-impact economic releases affecting the asset and risk window.",
            "5. Calibrated Bias: Clear directional bias (Bullish/Bearish/Neutral) with confluence rationale and confidence.",
            "6. Actionable Invalidation Level: Exact price level that invalidates the proposed setup or bias.",
            "",
            "## Available Slash Commands",
            "If the user inquires about direct operations or fast commands, guide them to:",
            "- /trade [symbol] [buy/sell] [lots] — Propose formal order execution with risk fortress validation.",
            "- /chart [symbol] [timeframe] — Render and deliver SMC overlaid candlestick chart to chat.",
            "- /positions — Show active open positions, entry, SL, TP, and current floating PnL.",
            "- /macro [currency] — Show economic calendar, central bank expectations, and surprise scores.",
            "- /status — System health check, MT5 connection status, and daily risk metrics.",
            "- /research [topic] — Run institutional multi-source web and academic market research.",
            "- /help — Show comprehensive help and operational guide.",
        ]

        # Append trading persona skill (immutable communication style & Master Intent-to-Tool Matrix).
        # Specialization skill catalog is appended canonically in Block 2 via include_skills_index=True,
        # while prompt-intent-disambiguation principles are covered by <execution_discipline>.
        try:
            from monika.application.skills.unified_runtime import get_skills_runtime

            persona = get_skills_runtime().load_skill_content("telegram_persona")
            if persona:
                lines.append("\n---\n")
                lines.append(persona)
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

        if self.settings.get("trading", {}).get("caveman_mode", False):
            lines.append("\n---\n")
            lines.append("# CAVEMAN MODE — SCOPE-LIMITED COMPRESSION")
            lines.append(
                "Compress ONLY non-analytical conversational prose (pleasantries, filler, conversational hedging). "
                "NEVER compress: numerical price levels, SL/TP bounds, trading rationale, data quotations from tools, or analytical arguments. "
                "If uncertain whether a sentence is analytical, treat it as analytical and write it in full — compressing analytical content is far more costly than writing conversational prose in full."
            )

        # DYNAMIC TAIL: Current portfolio & time snapshot placed strictly in separate block to preserve static prefix cache
        dynamic_lines = []
        now_dt = datetime.now(timezone.utc)
        quantized_minute = (now_dt.minute // 10) * 10
        now_quantized = now_dt.replace(minute=quantized_minute, second=0, microsecond=0)
        now = now_quantized.strftime("%Y-%m-%d %H:%M UTC")
        dynamic_lines.append(f"## Current Session Snapshot ({now})")

        try:
            open_pos = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
            if open_pos:
                dynamic_lines.append("## Current Open Live Positions (MT5)")
                for p in open_pos:
                    dynamic_lines.append(
                        f"- {p.symbol} {p.direction.upper()} {p.volume}lots "
                        f"@ {p.entry_price} | SL={p.sl} | TP={p.tp} | ticket={p.mt5_ticket}"
                    )
            else:
                dynamic_lines.append("## Current Open Live Positions (MT5): None.")

            # Paper Trading status snapshot
            from monika.application.analytics.paper_tracker import PaperTracker
            from monika.infrastructure.database.models import PaperTradeRecord, TradeTrigger, UserPreference

            tracker = PaperTracker(self.settings)
            p_stats = await tracker.get_statistics(session)
            open_paper = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                .scalars()
                .all()
            )

            dynamic_lines.append("\n## Paper Trading & Portfolio Snapshot")
            mode_label = (
                "PAPER / DRY-RUN" if self.settings.get("paper_trading", {}).get("enabled", True) else "LIVE MT5"
            )
            dynamic_lines.append(f"- Mode: {mode_label}")
            dynamic_lines.append(
                f"- Total Paper Trades: {p_stats.get('total_trades', 0)} | Win Rate: {p_stats.get('win_rate_pct', 0):.1f}% | Total PnL: {p_stats.get('total_pnl_pct', 0):+.2f}%"
            )
            if open_paper:
                dynamic_lines.append(f"- Active Open Paper Trades ({len(open_paper)}):")
                for op in open_paper:
                    dynamic_lines.append(
                        f"  * #{op.id} {op.symbol} {op.direction.upper()} @ {op.entry_price} | SL={op.stop_loss} | TP={op.take_profit}"
                    )
            else:
                dynamic_lines.append("- Active Open Paper Trades: None")

            # Pending triggers
            pending_triggers = (
                (await session.execute(select(TradeTrigger).where(TradeTrigger.status == "pending"))).scalars().all()
            )
            dynamic_lines.append(f"- Pending Market Triggers: {len(pending_triggers)} active")

            # Risk state
            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            if risk:
                status = "PAUSED" if risk.trading_paused else "ACTIVE"
                dynamic_lines.append(
                    f"\n## Risk State: {status} | Daily PnL: ${risk.daily_pnl:.2f} | Drawdown: ${risk.current_drawdown:.2f}"
                )

            # Active Market Chronicle (ongoing macro/geopolitical events)
            try:
                from monika.application.analysis.memory.chronicle_writer import ChronicleWriter

                c_writer = ChronicleWriter(self.settings)
                c_ctx = await c_writer.get_chronicle_context(session, days_back=30, limit=4)
                if c_ctx:
                    dynamic_lines.append(f"\n{c_ctx}")
            except Exception as e:
                logger.debug(f"Chronicle context injection in Telegram Chat failed: {e}")

            # Active Operator Preferences from UserPreference table
            try:
                prefs = (
                    (await session.execute(select(UserPreference).where(UserPreference.is_active == True)))
                    .scalars()
                    .all()
                )
                if prefs:
                    dynamic_lines.append("\n## Active Operator Preferences & Constraints (MANDATORY)")
                    for pr in prefs:
                        pref_key = getattr(pr, "key", getattr(pr, "preference_key", "preference"))
                        dynamic_lines.append(f"- [{pr.category.upper()}] {pref_key}: {pr.value_json}")
            except Exception as e:
                logger.debug(f"UserPreference injection failed: {e}")

        except Exception as e:
            logger.debug(f"System prompt dynamic tail enrichment failed: {e}")

        static_prompt = "\n".join(lines)
        dynamic_snapshot = "\n".join(dynamic_lines) if dynamic_lines else ""
        compiled = compile_four_block_prompt(
            task_role=resolved_role,
            domain_profile="trading",
            role_directive=static_prompt,
            task_prompt=task_prompt,
            extra_volatile=[dynamic_snapshot] if dynamic_snapshot else None,
            settings=getattr(self, "settings", {}),
            model_name=model_name,
            provider_name=provider_name,
            include_skills_index=True,
            include_workspace_instructions=False,
        )
        return (
            _CompiledPromptPair(
                compiled.system_prompt,
                compiled.block3_volatile_user,
                self_check_suffix=compiled.self_check_suffix,
            )
            if (compiled.block3_volatile_user or compiled.self_check_suffix)
            else compiled.system_prompt
        )

    def _build_lean_system_prompt(
        self,
        *,
        task_role: str = "chat_telegram",
        domain_profile: str = "trading",
        client: Optional[Any] = None,
    ) -> str:
        """Construct a lightweight 4-block domain prompt for fast turn-around queries."""
        from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

        model_name, provider_name = self._safe_client_model_provider(client)
        directive = (
            "You are Monika, an autonomous MT5 Trading Agent assistant.\n"
            "Your role in this turn is to provide direct, grounded, and accurate answers to operator queries.\n"
            "Use the provided tools to retrieve real-time facts whenever needed. Match depth to complexity: "
            "be concise for simple status checks, and thorough with quantitative evidence, counter-thesis, "
            "and invalidation levels for analytical questions.\n"
            "ANTI-HALLUCINATION & EPISTEMIC VERIFICATION: Never invent facts, prices, PnL, economic events, "
            "or market catalysts. If asked about market events, price movements, trade rationale, or account data, "
            "you MUST call the appropriate tools before answering, or explicitly state if deeper verification is required.\n"
            "INTENT DISAMBIGUATION: Never fabricate missing values or assume unverified claims. "
            "Answer in the user's language (Indonesian or English)."
        )
        compiled = compile_four_block_prompt(
            task_role=task_role,
            domain_profile=domain_profile,
            role_directive=directive,
            settings=getattr(self, "settings", {}),
            model_name=model_name,
            provider_name=provider_name,
            include_skills_index=False,
            include_workspace_instructions=False,
            inject_cache_anchor=False,
        )
        return compiled.system_prompt
