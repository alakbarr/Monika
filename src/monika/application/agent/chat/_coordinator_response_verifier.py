"""
Trading command interception, unfounded-claim grounded retry verification, and pending-action
finalization for ChatAgent.
Extracted from coordinator.py to keep each module below 680 physical lines.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable, Optional

from monika.application.agent.chat.base import _get_chat_store, logger
from monika.application.agent.chat.constants import _sanitize_chat_format
from monika.application.agent.chat.pending_actions import PendingAction


async def try_intercept_trading_command(
    agent: Any,
    clean_message: str,
    status_callback: Optional[Any],
    session_id: Optional[str],
    get_session_fn: Callable[[], Any],
) -> Optional[tuple[str, Optional[PendingAction]]]:
    """Intercept direct conversational pause/resume or ad-hoc LangGraph pipeline triggers."""
    is_question_msg = "?" in clean_message or bool(
        re.match(r"^\s*(?:apakah|kenapa|mengapa|gimana|bagaimana|kapan|apa)\b", clean_message, re.I)
    )
    pause_match = (
        None
        if is_question_msg
        else re.search(
            r"\b(?:pause\s+trading|jeda\s+trading|hentikan\s+trading|stop\s+trading)\b",
            clean_message,
            re.IGNORECASE,
        )
    )
    resume_match = (
        None
        if is_question_msg
        else re.search(
            r"\b(?:resume\s+trading|lanjutkan\s+trading|start\s+trading)\b",
            clean_message,
            re.IGNORECASE,
        )
    )
    if pause_match:
        pending = agent._create_pending_action(
            {
                "action_type": "pause_trading",
                "params": {"reason": "User requested pause via Telegram chat"},
                "description": "Jeda (Pause) seluruh aktivitas trading dan order baru",
            }
        )
        reply_text = "[PERINGATAN] *Konfirmasi Jeda Trading*\n\nApakah Anda yakin ingin menjeda (pause) seluruh aktivitas trading dan eksekusi order otomatis?"
        return reply_text, pending
    if resume_match:
        pending = agent._create_pending_action(
            {
                "action_type": "resume_trading",
                "params": {},
                "description": "Lanjutkan (Resume) aktivitas trading dan eksekusi order",
            }
        )
        reply_text = "▶ *Konfirmasi Lanjutkan Trading*\n\nApakah Anda ingin melanjutkan (resume) aktivitas trading?"
        return reply_text, pending

    is_inquiry = bool(
        re.search(
            r"\b(bagaimana|gimana|apa|apakah|menurutmu|ceritakan|pandanganmu|kenapa|tolong\s+jelaskan|adakah|review)\b",
            clean_message,
            re.IGNORECASE,
        )
        or clean_message.strip().endswith("?")
    )

    adhoc_match = None
    if not is_inquiry:
        adhoc_match = re.search(
            r"\b(?:jalankan\s+pipeline|run\s+pipeline|eksekusi\s+pipeline|trigger\s+pipeline|"
            r"analisis\s+ad-?hoc|analisa\s+ad-?hoc|debat\s*ulang|ulangi\s+debat|re-?debate|"
            r"evaluasi\s*ulang\s+debat|bull\s*vs\s*bear)\s+([A-Za-z0-9,/_\s]{3,100})\b",
            clean_message,
            re.IGNORECASE,
        )
    if adhoc_match:
        candidate_str = adhoc_match.group(1).strip()
        raw_syms = [re.sub(r"[^A-Z0-9]", "", s.upper()) for s in re.split(r"[,;\s]+", candidate_str) if s.strip()]
        configured_syms = set(s.upper().replace("/", "") for s in agent.settings.get("trading", {}).get("symbols", []))
        known_assets = {
            "XAUUSD",
            "XAGUSD",
            "EURUSD",
            "GBPUSD",
            "USDJPY",
            "AUDUSD",
            "USDCAD",
            "USDCHF",
            "NZDUSD",
            "BTCUSD",
            "ETHUSD",
            "XTIUSD",
            "XBRUSD",
            "USOIL",
            "US500",
            "SPX500",
            "US100",
            "NAS100",
            "US30",
            "GER40",
            "UK100",
            "SOLUSD",
        } | configured_syms
        valid_syms = [s for s in raw_syms if s in known_assets]
        if valid_syms:
            is_debate_rerun = bool(
                re.search(
                    r"\b(debat\s*ulang|ulangi\s*debat|re-?debate|evaluasi\s*ulang\s*debat|bull\s*vs\s*bear)\b",
                    clean_message,
                    re.IGNORECASE,
                )
            )
            from monika.application.agent.agent_loop import SystemAgentLoop

            agent_loop = SystemAgentLoop(settings=agent.settings)
            action_desc = "Evaluasi debat ulang" if is_debate_rerun else "Ad-hoc LangGraph pipeline"
            syms_label = ", ".join(valid_syms)
            if status_callback:
                try:
                    res = status_callback(f" Menjalankan {action_desc} untuk *{syms_label}*...")
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as exc:
                    logger.debug("Chat verifier ad-hoc analysis status callback skipped: %s", exc)
            adhoc_res = await agent_loop.execute_ad_hoc_analysis(
                valid_syms if len(valid_syms) > 1 else valid_syms[0],
                progress_callback=status_callback,
                custom_context=f"DEBATE_RE_EVALUATION: {clean_message}" if is_debate_rerun else clean_message,
            )
            reply_text = adhoc_res.get("formatted_summary") or f"Analisis ad-hoc untuk {syms_label} selesai."
            try:
                async with get_session_fn() as session:
                    await agent._save_message(session, "user", clean_message, session_id=session_id)
                    await agent._save_message(session, "assistant", reply_text, session_id=session_id)
            except Exception as save_err:
                logger.debug(f"[ChatAgent] Failed to save ad-hoc message to DB: {save_err}")
            return f"{reply_text}\n\n_[SystemAgentLoop | LangGraph Isolated Pipeline]_", None
    return None


def _reply_makes_unfounded_price_claim(reply_text: str, tool_calls_made: int) -> bool:
    if tool_calls_made > 0:
        return False
    edu_pattern = (
        r"\b(contoh|misal|misalkan|ilustrasi|definisi|kontrak standar|rumus|cara hitung|"
        r"pengertian|maksudnya|sebagai acuan|standard lot|micro lot|cent)\b"
    )
    if re.search(edu_pattern, reply_text, re.IGNORECASE) and not re.search(
        r"\b(live|posisi terbuka|posisi berjalan|saat ini|terkini|sekarang|running pnl|floating|real account|diperdagangkan)\b",
        reply_text,
        re.IGNORECASE,
    ):
        return False

    symbol_pattern = (
        r"\b(XAUUSD|XAGUSD|EURUSD|GBPUSD|USDJPY|BTCUSD|ETHUSD|SOLUSD|AUDUSD|USDCAD|USDCHF|NZDUSD|"
        r"XTIUSD|XBRUSD|USOIL|UKOIL|US500|SPX500|US100|NAS100|USTEC|US30|GER40|DE40|UK100|JP225|DXY|VIX)\b"
    )
    has_symbol = bool(re.search(symbol_pattern, reply_text, re.IGNORECASE))

    live_claim_pattern = (
        r"\b(saldo|equity|balance|floating|current price|harga sekarang|harga saat ini|harga terkini|"
        r"kutipan harga|posisi saya|posisi berjalan|open position|diperdagangkan di)\b"
    )
    has_live_claim = bool(re.search(live_claim_pattern, reply_text, re.IGNORECASE))

    if not (has_symbol or has_live_claim):
        return False

    price_pattern = r"\b(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,5})?|\d{4,6}(?:\.\d{1,5})?|\d{1,3}\.\d{2,5})\b"
    keyword_pattern = (
        r"\b(SL|TP|entry|stop\s*loss|take\s*profit|harga|price|kutipan|kisaran|resistance|support|"
        r"supply|demand|invalidasi|invalidation|pnl|p&l|profit|loss|lot|balance|equity|saldo|untung|rugi|margin)\b"
    )
    matches = re.findall(price_pattern, reply_text)
    has_meaningful_number = any(
        len(m.replace(",", "").replace(".", "")) >= 3 and not (m.isdigit() and 1900 <= int(m) <= 2099) for m in matches
    )
    return has_meaningful_number and bool(re.search(keyword_pattern, reply_text, re.IGNORECASE))


def _reply_makes_unfounded_market_driver_claim(clean_msg: str, reply: str, tool_calls_made: int) -> bool:
    if tool_calls_made > 0:
        return False

    driver_query_pattern = (
        r"\b(apa\s+yang\s+(membuat|menyebabkan|mendorong)|"
        r"kenapa|mengapa|why\s+(did|is|are)|"
        r"penyebab|katalis|driver|faktor|alasan|reason|catalyst|"
        r"sumber(mu)?\s+dari\s+mana|source|"
        r"bukan\s+karena|di\s+data\s+(yang\s+)?(aku|anda|kita)|"
        r"kenapa\s+kamu\s+(mengata|bilang)|"
        r"kenapa\s+(order|posisi|trade)?\s*(ditolak|rejection|loss|kalah))\b"
    )
    if not bool(re.search(driver_query_pattern, clean_msg, re.IGNORECASE)):
        return False

    edu_pattern = r"\b(definisi|pengertian|maksudnya|rumus|cara hitung)\b"
    if re.search(edu_pattern, reply, re.IGNORECASE) and not re.search(
        r"\b(kemarin|senin|hari ini|minggu lalu|waktu|saat ini|terkini|jam|pukul)\b", reply, re.IGNORECASE
    ):
        return False

    driver_claim_pattern = (
        r"\b(dipicu\s+oleh|disebabkan\s+oleh|akibat|mendorong|lonjakan|penurunan|anjlok|rally|"
        r"eskalasi|krisis|perundingan|kesepakatan|laporan|berita|katalis|rebound|short-covering|"
        r"ditolak\s+karena|gate|alasan\s+penolakan)\b"
    )
    return bool(re.search(driver_claim_pattern, reply, re.IGNORECASE))


async def verify_and_finalize_chat_response(
    agent: Any,
    *,
    clean_message: str,
    response: dict,
    preference: str,
    domain_profile: str,
    resolved_task_role: str,
    model_label: str,
    system_prompt: Any,
    history: Any,
    session_id: Optional[str],
    get_session_fn: Callable[[], Any],
    tool_executor_cls: Any,
) -> tuple[str, Optional[PendingAction]]:
    active_interface = str(getattr(agent, "interface", "telegram") or "telegram").lower()
    reply_text = response.get("reply", "Maaf, saya tidak dapat memproses permintaan ini.")
    reply_text = _sanitize_chat_format(reply_text, interface=active_interface)
    pending: Optional[PendingAction] = None
    proposed_call = response.get("proposed_action")

    from monika.application.agent.harness._grounding_provenance import reply_grounded_in_outbound_anchors

    already_verified_inner = bool(response.get("grounding_verified", False))
    tool_calls_made = int(response.get("tool_calls_made", 0) or 0)
    sys_volatile = system_prompt[1] if isinstance(system_prompt, tuple) and len(system_prompt) > 1 else ""
    outer_outbound_grounded = reply_grounded_in_outbound_anchors(reply_text, f"{sys_volatile}\n{clean_message}")
    is_unfounded_price = (
        not already_verified_inner
        and not outer_outbound_grounded
        and _reply_makes_unfounded_price_claim(reply_text, tool_calls_made)
    )
    is_unfounded_driver = not already_verified_inner and _reply_makes_unfounded_market_driver_claim(
        clean_message, reply_text, tool_calls_made
    )

    if is_unfounded_price or is_unfounded_driver:
        is_english_query = bool(
            re.search(
                r"\b(what|why|how|when|where|which|explain|price|balance|position|orders?|today|yesterday)\b",
                clean_message,
                re.I,
            )
        ) and not bool(
            re.search(
                r"\b(apa|kenapa|mengapa|bagaimana|kapan|harga|posisi|saldo|tolong|cek|hari ini|kemarin)\b",
                clean_message,
                re.I,
            )
        )
        lang_directive = "in English" if is_english_query else "in Bahasa Indonesia"
        if is_unfounded_driver:
            logger.warning(
                "[ChatAgent] Unfounded market driver/catalyst claim terdeteksi dengan 0 tool calls — memaksa retry grounded."
            )
            forced_prompt = (
                f"{clean_message}\n\n"
                "[SYSTEM MANDATE]: Your previous response attempted to explain market price movements, news catalysts, "
                "or trade rejection reasons WITHOUT calling any data tools. You are STRICTLY REQUIRED to call data tools "
                "(e.g. get_news_items, get_news_digest, get_price_history, get_rejection_history, get_debate_statistics, "
                "or search_historical_memories) before asserting any causal driver, catalyst, or rejection reason. "
                f"Re-answer completely grounded in verified database tool data, {lang_directive}. "
                "Do NOT speculate, guess, or attribute movements to unrelated old chronicle news."
            )
        else:
            logger.warning(
                "[ChatAgent] Unfounded price/PnL/status claim terdeteksi dengan 0 tool calls — memaksa retry grounded."
            )
            forced_prompt = (
                f"{clean_message}\n\n"
                "[SYSTEM MANDATE]: Your previous response cited specific numbers, prices, PnL, win rates, triggers, "
                "or account balances WITHOUT calling any data tools. You are STRICTLY REQUIRED to call the appropriate tool "
                "(e.g. get_paper_trading_performance, get_open_positions, get_trade_history, get_active_triggers, "
                "get_system_health, get_price_history, get_smc_zones, get_account_info, get_edge_tracker_status, get_chart, etc.) "
                f"before citing any numbers. Re-answer completely grounded in fresh tool data, {lang_directive}. "
                "Do NOT include previous unrelated topics. Answer ONLY the specific question asked."
            )
        async with get_session_fn() as retry_session:
            retry_executor = tool_executor_cls(retry_session, settings=agent.settings)
            retry_executor.user_id = str(getattr(agent, "user_id", "") or "") or None
            retry_executor.session_id = str(session_id) if session_id else None
            retry_executor.is_admin = getattr(agent, "is_admin", False)
            agent._instrument_executor(retry_executor)
            if preference == "deep_research":
                retry_response = await agent._run_tier_deep_research(
                    system_prompt,
                    history,
                    forced_prompt,
                    tool_executor=retry_executor,
                    domain_profile=domain_profile,
                    task_role=resolved_task_role,
                    session=retry_session,
                )
            elif preference == "tier_lite":
                retry_response = await agent._run_tier_lite(
                    system_prompt,
                    history,
                    forced_prompt,
                    tool_executor=retry_executor,
                    domain_profile=domain_profile,
                    task_role=resolved_task_role,
                    session=retry_session,
                )
            elif preference == "tier_medium":
                retry_response = await agent._run_tier_medium(
                    system_prompt,
                    history,
                    forced_prompt,
                    tool_executor=retry_executor,
                    domain_profile=domain_profile,
                    task_role=resolved_task_role,
                    session=retry_session,
                )
            else:
                retry_response = await agent._run_tier_deep(
                    system_prompt,
                    history,
                    forced_prompt,
                    tool_executor=retry_executor,
                    domain_profile=domain_profile,
                    task_role=resolved_task_role,
                    session=retry_session,
                )

            if getattr(retry_executor, "_pending_charts", None):
                agent._pending_charts.extend(retry_executor._pending_charts.values())
                retry_executor._pending_charts.clear()
            if hasattr(retry_executor, "pop_pending_files"):
                agent._pending_files.extend(retry_executor.pop_pending_files())

        if retry_response.get("tool_calls_made", 0) > 0:
            response = retry_response
            reply_text = _sanitize_chat_format(response.get("reply", reply_text), interface=active_interface)
            proposed_call = response.get("proposed_action")
        else:
            if is_unfounded_driver:
                reply_text = (
                    "Saya tidak dapat memastikan penyebab pergerakan harga atau keputusan tersebut tanpa memverifikasi "
                    "data riil dan rilis berita dari database sistem. Silakan periksa rilis berita atau gunakan /calendar atau /macro_weekly untuk jadwal data ekonomi."
                )
            else:
                reply_text = (
                    "[Peringatan] Saya tidak dapat memberikan angka, PnL, harga, atau status spesifik tanpa memverifikasi "
                    "data real-time dari sistem. Silakan ulangi pertanyaan atau gunakan perintah langsung seperti /stats, /positions, atau /report."
                )
            proposed_call = None

    async with get_session_fn() as session:
        await agent._save_message(session, "assistant", reply_text, session_id=session_id)

    model_label = response.get("model_used") or model_label
    inp = response.get("input_tokens", 0)
    outp = response.get("output_tokens", 0)
    if inp > 0 or outp > 0:
        display_text = f"{reply_text}\n\n_[{model_label} | {inp} in, {outp} out]_"
    else:
        display_text = f"{reply_text}\n\n_[{model_label}]_"

    collected_pendings: list[Any] = []
    consume_fn = getattr(agent, "consume_turn_pending_actions", None)
    if callable(consume_fn):
        consumed = consume_fn()
        if isinstance(consumed, (list, tuple)):
            collected_pendings.extend(consumed)
    elif getattr(agent, "_last_intercepted_pending", None):
        collected_pendings.append(agent._last_intercepted_pending)
        agent._last_intercepted_pending = None

    if proposed_call:
        created_pending = agent._create_pending_action(proposed_call)
        if created_pending is not None and not any(
            getattr(existing, "action_id", None) == created_pending.action_id for existing in collected_pendings
        ):
            collected_pendings.append(created_pending)

    # Fail-closed explicit allowlist: ONLY safe non-capital note/alert actions may auto-execute
    # under active symbol session approval; every capital, shell, file, GUI, MCP, cron, or unknown action requires HITL.
    session_auto_execute_allowlist = frozenset(
        {
            "save_market_intelligence",
            "create_price_alert",
            "add_watchlist_symbol",
        }
    )
    interactive_pendings: list[Any] = []
    for item in collected_pendings:
        action_sym = str(item.params.get("symbol") or "")
        can_auto_execute = (
            bool(action_sym)
            and agent.is_symbol_session_approved(action_sym)
            and item.action_type in session_auto_execute_allowlist
        )
        if can_auto_execute:
            logger.info(f"[ChatAgent] Auto-executing session-approved action #{item.action_id} for {action_sym}")
            try:
                auto_res = await agent._execute_action(item)
                display_text += (
                    f"\n\n[BERHASIL] *Auto-Executed (Session Approval Active for {action_sym.upper()})*:\n{auto_res}"
                )
                try:
                    async with get_session_fn() as session:
                        await _get_chat_store().log_activity(
                            tx=session,
                            category="trading",
                            description=f"Telegram user {agent.user_id} AUTO-EXECUTED (Session Approved): {item.description} → {auto_res}",
                            actor="telegram_chat_agent",
                        )
                except Exception as log_err:
                    logger.debug(f"[ChatAgent] Failed to log auto-execution to ActivityLog: {log_err}")
            except Exception as exec_err:
                logger.error(f"[ChatAgent] Auto-execution failed for #{item.action_id}: {exec_err}")
                display_text += f"\n\n[GAGAL] *Auto-Execution Failed (Session Approval Active)*: {exec_err}"
        else:
            agent._pending_actions[item.action_id] = item
            try:
                task = asyncio.create_task(agent._persist_pending_action(item))
                agent._background_tasks.add(task)

                def _on_persist_done(done_task: asyncio.Task[Any]) -> None:
                    agent._background_tasks.discard(done_task)
                    if not done_task.cancelled():
                        exc = done_task.exception()
                        if exc is not None:
                            logger.warning(f"[ChatAgent] Background pending action persistence failed: {exc}")

                task.add_done_callback(_on_persist_done)
            except Exception as bg_err:
                logger.warning(f"[ChatAgent] Failed to schedule pending action persistence: {bg_err}")
            interactive_pendings.append(item)

    if interactive_pendings:
        pending = interactive_pendings[0]
        agent._last_turn_extra_pendings = interactive_pendings[1:]
    else:
        pending = None
        if hasattr(agent, "_last_turn_extra_pendings"):
            agent._last_turn_extra_pendings = []

    return display_text, pending
