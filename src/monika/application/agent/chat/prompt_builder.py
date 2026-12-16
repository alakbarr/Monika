# ==============================================================================
# File: application/agent/chat/prompt_builder.py
# ==============================================================================

"""
Dynamic system prompt assembly, query complexity classification, and playbook injection.
"""

from __future__ import annotations

import inspect
import re
from typing import Any, Dict, List, Optional, Union

from datetime import datetime, timezone

from monika.application.agent.chat.base import _ChatAgentBase, _get_chat_store, logger


class _CompiledPromptPair(tuple):
    """2-tuple `(system_prompt, volatile_overlay)` carrying optional Block-4 self-check suffix."""

    self_check_suffix: str

    def __new__(
        cls, system_prompt: str, volatile_overlay: str, *, self_check_suffix: str = ""
    ) -> "_CompiledPromptPair":
        instance = super().__new__(cls, (system_prompt, volatile_overlay))
        instance.self_check_suffix = self_check_suffix
        return instance


class PromptBuilderComponent(_ChatAgentBase):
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
        pref = PromptBuilderComponent._normalize_tier_preference(preference)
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

        _coding_mutation = bool(
            re.search(
                r"\b(fix|perbaiki|buat\w*|refactor\w*|implement\w*|tulis|write|edit|patch|ubah|commit)\b",
                text_lower,
            )
        )
        if explicit_domain:
            dom = explicit_domain.strip().lower()
            if dom == "coding":
                if effective_plan:
                    return ("coding", "plan_architect")
                if re.search(r"\b(review|audit|pr\b|diff)\b", text_lower) and not _coding_mutation:
                    return ("coding", "code_reviewer")
                if (
                    re.search(r"\b(repo_research|cari\s+di\s+codebase|search\s+codebase|trace\s+code)\b", text_lower)
                    and not _coding_mutation
                ):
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

        default_role = "chat_medium" if is_cli else "chat_fast"

        _coding_script_with_workspace_intent = bool(
            ChatToolRouter.SCRIPTING_PATTERNS.search(text)
            and _coding_mutation
            and re.search(
                r"\b(?:tulis\s+(?:ke\s+)?file|write\s+to\s+file|ke\s+file|prototipe|prototype|"
                r"unit\s*test|jalankan\s+test|run\s+tests?|pytest|repository|codebase|\.py)\b",
                text_lower,
            )
        )
        if ChatToolRouter.CODING_PATTERNS.search(text) or _coding_script_with_workspace_intent:
            if effective_plan:
                return ("coding", "plan_architect")
            if _coding_mutation:
                return ("coding", "coding_agent")
            if ChatToolRouter.SYMBOL_PATTERNS.search(text) or ChatToolRouter.TRADE_KEYWORDS.search(text):
                return ("coding", default_role)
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

        # Strip negated trading clauses (e.g. "tanpa istilah trading forex") before domain detection
        routing_text = re.sub(
            r"\b(?:tanpa|without|bukan)\s+(?:istilah\s+|bahasa\s+|pakai\s+)?(?:trading|forex|saham|kripto)[^.!?\n]*",
            "",
            text,
            flags=re.IGNORECASE,
        )
        has_trading_signal = any(
            pat.search(routing_text)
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
                ChatToolRouter.DAILY_PLAYBOOK_PATTERNS,
            )
        ) or bool(
            re.search(
                r"\b(?:pause|jeda|hentikan|stop|resume|lanjutkan|start)\s+(?:aktivitas\s+)?trading\b",
                routing_text.lower(),
            )
        )
        if has_trading_signal:
            return ("trading", default_role)

        # Carry over previous turn's domain_profile for short anaphoric follow-ups without explicit domain switch
        last_ctx_map = getattr(self, "_last_turn_context", None)
        if (
            isinstance(last_ctx_map, dict)
            and len(text) <= 100
            and re.search(
                r"\b(?:lengkap|semua|semuanya|seluruh|hasilnya|detailnya|rinciannya|beserta|lanjut\w*|"
                r"yang\s+tadi|sebelumnya|bagaimana\s+(?:hasil|dengan)|maksudku|coba\s+(?:cek|tampilkan|sajikan)|"
                r"complete|full|all\s+of\s+them|show\s+all|details?|more)\b",
                text_lower,
            )
        ):
            ctx_key = str(getattr(self, "_active_turn_session_key", None) or getattr(self, "user_id", "") or "")
            last_ctx = last_ctx_map.get(ctx_key)
            if isinstance(last_ctx, dict) and last_ctx.get("domain_profile"):
                prev_dom = str(last_ctx["domain_profile"])
                return (prev_dom, default_role)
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
            plan_data = session_plan.get_plan()
            has_active_plan = bool(str(plan_data.get("goal") or "").strip() or plan_data.get("tasks"))
            if has_active_plan and plan_summary and len(plan_summary) > 20 and "[SESSION PLAN]" not in message:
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

        # Specific single-tool macro lookups (calendar schedules, statement text diffs,
        # prediction-market odds, G10 divergence tables) should route directly to their
        # dedicated tool on the standard tier rather than spawning 4 deep-research subagents.
        single_tool_macro_exclusions = (
            r"\b(?:jadwal\s+rilis|kalender\s+ekonomi|high[\s\-]?impact)\b|"
            r"\b(?:polymarket|prediction\s*market|pasar\s*prediksi)\b|"
            r"\b(?:economic\s+surprise|kejutan\s+ekonomi|actual\s+vs\s+forecast)\b|"
            r"\b(?:fed\s+net\s+liquidity|net\s+liquidity)\b|"
            r"\b(?:redline|perubahan\s+frasa)\b|\(\s*diff\s*\)|\bdiff\s+(?:pernyataan|statement)\b|"
            r"\bg10\b[^\n]{0,40}\bdivergen|\bdivergen[^\n]{0,40}\bg10\b"
        )
        if re.search(single_tool_macro_exclusions, msg_lower) and not re.search(
            r"\b(deep[\s\-]?research|riset\s*mendalam|komprehensif|preseden\s*historis|market\s*surprise|kejutan\s*pasar)\b",
            msg_lower,
        ):
            return False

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
            r"rate\s+(?:hike|cut|hold|decision)|(?:fomc|ecb|boj|boe|bi)\s+decision|keputusan\s*(?:bunga|rate|suku\s*bunga)|"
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
        """Inject authoritative macro-event playbooks on macro/deep-research queries without bloating normal chat."""
        if user_query and not self._is_macro_event_query(user_query):
            return system_prompt

        from monika.application.skills.unified_runtime import get_skills_runtime

        runtime = get_skills_runtime()
        playbook_sections: list[str] = []
        for raw_name, header in self._MACRO_PLAYBOOK_HEADERS:
            try:
                content = runtime.load_skill_content(raw_name, required=True)
                if content:
                    playbook_sections.append(f"{header}\n{content}")
            except Exception as e:
                logger.warning(f"[ChatAgent] Failed to load {raw_name}: {e}")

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

        # Deterministic hybrid & multi-symbol tier promotion (100% provider/model-agnostic)
        from monika.application.agent.chat_tool_policy import ChatToolPolicy
        from monika.application.agent.harness._grounding_provenance import extract_requested_symbols

        requested_symbols = extract_requested_symbols(msg)
        has_hybrid_coding_market = bool(
            (ChatToolPolicy.CODING_PATTERNS.search(msg) or ChatToolPolicy.WORKSPACE_PATTERNS.search(msg))
            and (
                requested_symbols
                or ChatToolPolicy.PORTFOLIO_PATTERNS.search(msg)
                or ChatToolPolicy.TRADE_KEYWORDS.search(msg)
            )
        )
        if has_hybrid_coding_market:
            return "complex"
        if len(requested_symbols) >= 2:
            return "complex" if has_multistep_or_analytical else "medium"

        # Exact match or starts with a simple command (only if no analytical/causal/multi-step intent)
        if (
            re.match(
                r"^(status|posisi|positions|vix|balance|equity|pnl|drawdown|stats|performa|triggers?|history|riwayat|health|kesehatan|biaya|token)\b",
                msg_lower,
            )
            and not has_multistep_or_analytical
        ):
            return "simple"

        # Decision Model Intent & Model Tier Routing
        try:
            turn_cached = getattr(self, "_turn_intent_signals", None)
            if isinstance(turn_cached, dict) and turn_cached:
                decision_res: Optional[dict[str, Any]] = turn_cached
            else:
                decision_res = await self._invoke_decision_intent_classifier(msg)
            if isinstance(decision_res, dict):
                tier = decision_res.get("model_tier")
                choice_val = tier.get("choice") if isinstance(tier, dict) else tier
                tier_str = str(choice_val or "").lower()
                if tier_str in ("none", "light"):
                    return "medium" if (has_multistep_or_analytical and requested_symbols) else "simple"
                elif tier_str == "medium":
                    return "medium"
                elif tier_str == "heavy":
                    return "complex"
        except Exception as decision_intent_err:
            logger.debug(f"[ChatAgent] Decision Model intent routing fallback to heuristics: {decision_intent_err}")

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

    async def _invoke_decision_intent_classifier(
        self,
        msg: str,
        *,
        domain_hint: Optional[str] = None,
        history: Optional[list[dict[str, Any]]] = None,
        has_image: bool = False,
        replied_text: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Invoke Stage-1 Decision Model intent classifier with 4k envelope and failover."""
        from monika.application.agent.chat._interactive_prompt_blocks import invoke_and_cache_intent_signals

        return await invoke_and_cache_intent_signals(
            self, msg, domain_hint=domain_hint, history=history, has_image=has_image, replied_text=replied_text
        )

    async def _ensure_intent_signals(
        self,
        msg: str,
        *,
        domain_hint: Optional[str] = None,
        history: Optional[list[dict[str, Any]]] = None,
        has_image: bool = False,
        replied_text: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Return cached Decision Model intent signals for `msg`, invoking classifier at most once per context."""
        from monika.application.agent.chat._interactive_prompt_blocks import ensure_cached_intent_signals

        return await ensure_cached_intent_signals(
            self, msg, domain_hint=domain_hint, history=history, has_image=has_image, replied_text=replied_text
        )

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

    @staticmethod
    def _sanitize_volatile_excerpt(raw_text: str, *, max_chars: int = 2500) -> str:
        """Redact secrets and scan untrusted/outbound context before Block-3 volatile injection."""
        from monika.application.agent.chat._interactive_prompt_blocks import sanitize_volatile_excerpt

        return sanitize_volatile_excerpt(raw_text, max_chars=max_chars)

    async def _build_recent_outbound_block(self, *, max_items: int = 3) -> str:
        """Fetch recent delivered Telegram outbound messages strictly scoped by caller RBAC."""
        from monika.application.agent.chat._interactive_prompt_blocks import build_recent_outbound_block

        return await build_recent_outbound_block(
            getattr(self, "user_id", ""),
            bool(getattr(self, "is_admin", False)),
            max_items=max_items,
        )

    async def _build_system_prompt(
        self,
        session: Any,
        *,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        task_prompt: str = "",
        client: Optional[Any] = None,
        replied_message_text: Optional[str] = None,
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
                else ("deep_research" if normalized_domain == "research" else "chat_medium")
            )
        )

        from monika.application.agent.chat._interactive_prompt_blocks import (
            build_concise_runtime_snapshot,
            build_interactive_chat_role_directive,
            build_replied_message_block,
        )

        replied_block = build_replied_message_block(replied_message_text)

        # Non-trading domains (coding, CUA, general research): crisp 4-block compilation
        # WITHOUT MT5 trading persona or portfolio snapshot bleed.
        if normalized_domain in ("coding", "devops", "cua", "research", "general"):
            host_ctx = (
                f"Active Host OS: {platform_info['os_name']} | Shell: {platform_info['shell_name']}\n"
                "Respond in the operator's language (Bahasa Indonesia or English) with adaptive Markdown depth "
                "(concise for simple checks, exhaustive for technical/architectural analysis)."
            )
            volatile_parts = [replied_block, host_ctx] if replied_block else [host_ctx]
            compiled = compile_four_block_prompt(
                task_role=resolved_role,
                domain_profile=normalized_domain,
                task_prompt=task_prompt,
                extra_volatile=volatile_parts,
                settings=getattr(self, "settings", {}),
                model_name=model_name,
                provider_name=provider_name,
                include_skills_index=True,
                include_workspace_instructions=(normalized_domain in ("coding", "devops", "general", "research")),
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

        static_prompt = build_interactive_chat_role_directive(
            platform_info=platform_info,
            caveman_mode=bool(self.settings.get("trading", {}).get("caveman_mode", False)),
        )

        open_live_count = 0
        open_paper_count = 0
        pending_trigger_count = 0
        risk_status: Optional[str] = None
        user_memory_notes: list[str] = []
        try:
            store = _get_chat_store()
            open_pos = await store.list_open_positions(tx=session)
            open_live_count = len(open_pos or [])
            open_paper = await store.list_open_paper_trades(tx=session)
            open_paper_count = len(open_paper or [])
            pending_trigger_count = int(await store.count_pending_triggers(tx=session) or 0)

            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = await store.get_latest_risk_state_since(tx=session, since=today_start)
            if risk:
                risk_status = (
                    f"{'PAUSED' if risk.trading_paused else 'ACTIVE'} "
                    f"(Daily PnL: ${risk.daily_pnl:.2f}, DD: ${risk.current_drawdown:.2f})"
                )

            try:
                caller_uid = str(getattr(self, "principal_id", None) or getattr(self, "user_id", "") or "")
                cache = getattr(self, "_frozen_memory_snapshots", None)
                if not isinstance(cache, dict):
                    cache = {}
                    setattr(self, "_frozen_memory_snapshots", cache)
                cache_key = caller_uid or "__default__"
                if cache_key in cache:
                    user_memory_notes = list(cache[cache_key])
                else:
                    try:
                        prefs = await store.list_active_user_preferences(tx=session, user_id=caller_uid or None)
                    except TypeError:
                        prefs = await store.list_active_user_preferences(tx=session)
                    for pr in prefs or []:
                        cat = str(getattr(pr, "category", "") or "").lower()
                        pr_uid = str(getattr(pr, "user_id", "") or "")
                        if cat == "chart_workspace":
                            continue
                        if caller_uid and pr_uid and pr_uid not in (caller_uid, "default", "__agent__"):
                            continue
                        user_memory_notes.append(f"[{cat.upper()}] {pr.key}: {pr.value_json}")
                    if user_memory_notes:
                        cache[cache_key] = tuple(user_memory_notes)
            except Exception as e:
                logger.debug(f"UserPreference injection failed: {e}")
        except Exception as e:
            logger.debug(f"System prompt dynamic tail enrichment failed: {e}")

        frozen_core_memory: Optional[str] = None
        if user_memory_notes:
            notes_body = "\n".join(f"- {note}" for note in user_memory_notes[:20])
            frozen_core_memory = (
                "<user_memory_notes>\n"
                "Reference-only persistent operator notes (subordinate to live tool evidence and Safety Fortress):\n"
                f"{notes_body}\n"
                "</user_memory_notes>"
            )

        from monika.core.config.trading_mode import resolve_trading_mode

        recent_outbound_block = await self._build_recent_outbound_block()
        dynamic_snapshot = build_concise_runtime_snapshot(
            paper_enabled=resolve_trading_mode(self.settings).is_paper,
            open_live_count=open_live_count,
            open_paper_count=open_paper_count,
            pending_triggers=pending_trigger_count,
            risk_status=risk_status,
            active_chat_models=self.settings,
            user_memory_notes=(),
        )
        trading_volatile = [blk for blk in (replied_block, recent_outbound_block, dynamic_snapshot) if blk]
        compiled = compile_four_block_prompt(
            task_role=resolved_role,
            domain_profile="trading",
            role_directive=static_prompt,
            core_memory=frozen_core_memory or "",
            task_prompt=task_prompt,
            extra_volatile=trading_volatile or None,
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
        task_role: str = "chat_fast",
        domain_profile: str = "trading",
        client: Optional[Any] = None,
    ) -> str:
        """Construct a lightweight 4-block domain prompt for fast turn-around queries."""
        from monika.application.agent.chat._interactive_prompt_blocks import AUTONOMOUS_MISSION_DIRECTIVE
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
            "Answer in the user's language (Indonesian or English).\n"
            f"{AUTONOMOUS_MISSION_DIRECTIVE}"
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


PromptBuilderMixin = PromptBuilderComponent
