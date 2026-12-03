"""Layer-2 summary model offload, observation masking, and Layer-3 emergency compaction."""

import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from monika.infrastructure.llm.compaction.spill import (
    CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT,
    COMPACTION_SYSTEM_PROMPT,
)
from monika.infrastructure.llm.compaction.state_anchors import extract_decisive_state

logger = logging.getLogger("TradingAgent.ContextCompaction")


def run_mask_aged_observations(
    messages: List[Dict[str, Any]], keep_recent_turns: int = 2, turns_to_keep: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Replace older verbose tool outputs with state-preserving structured receipts."""
    effective_turns = turns_to_keep if turns_to_keep is not None else keep_recent_turns
    if not messages or len(messages) <= (effective_turns * 2):
        return messages

    immutable_tools = {
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "calculate_position_size",
        "propose_action",
        "update_scratchpad",
        "read_scratchpad",
        "get_central_bank_expectations",
        "get_economic_calendar",
        "get_economic_surprise",
        "get_fedwatch_probabilities",
        "get_cot_report",
        "get_treasury_yields",
        "get_bond_yield_spreads",
    }

    tool_id_to_name: Dict[str, str] = {}
    for m in messages:
        if m.get("role") == "assistant":
            content = m.get("content")
            if isinstance(content, list):
                for b in content:
                    b_type = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
                    if b_type == "tool_use":
                        tid = b.get("id") if isinstance(b, dict) else getattr(b, "id", None)
                        tname = b.get("name") if isinstance(b, dict) else getattr(b, "name", None)
                        if tid and tname:
                            tool_id_to_name[str(tid)] = str(tname)
            elif m.get("tool_calls"):
                for tc in m.get("tool_calls", []):
                    tid = tc.get("id")
                    fn = tc.get("function", {})
                    tname = fn.get("name")
                    if tid and tname:
                        tool_id_to_name[str(tid)] = str(tname)

    updated: List[Dict[str, Any]] = []
    cutoff_idx = max(0, len(messages) - (effective_turns * 2))

    for i, msg in enumerate(messages):
        if i >= cutoff_idx:
            updated.append(msg)
            continue

        role = msg.get("role")

        if role == "tool":
            content = msg.get("content", "")
            tool_name = msg.get("name") or tool_id_to_name.get(str(msg.get("tool_call_id")), "tool")
            if tool_name not in immutable_tools and isinstance(content, str) and len(content) > 250:
                pruned_msg = dict(msg)
                state_summary = extract_decisive_state(tool_name, content)
                pruned_msg["content"] = json.dumps(
                    {"status": "completed", "summary": f"[Observation: {tool_name} {state_summary}]"}
                )
                updated.append(pruned_msg)
                continue

        elif role == "user" and isinstance(msg.get("content"), list):
            raw_blocks = msg.get("content")
            blocks: list[Any] = raw_blocks if isinstance(raw_blocks, list) else []
            has_old_tool_result = any(
                (b.get("type") if isinstance(b, dict) else getattr(b, "type", None)) == "tool_result" for b in blocks
            )
            if has_old_tool_result:
                new_blocks = []
                for block in blocks:
                    b_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
                    if b_type == "tool_result":
                        tool_id = (
                            block.get("tool_use_id") if isinstance(block, dict) else getattr(block, "tool_use_id", "")
                        )
                        raw_content = block.get("content") if isinstance(block, dict) else getattr(block, "content", "")
                        resolved_tool_name = tool_id_to_name.get(str(tool_id), "")

                        is_immutable = resolved_tool_name in immutable_tools or any(
                            im in str(raw_content).lower() for im in ("decision", "stop_loss", "confluence_score")
                        )
                        if not is_immutable and len(str(raw_content)) > 250:
                            state_summary = extract_decisive_state(resolved_tool_name, raw_content)
                            receipt = json.dumps(
                                {"status": "completed", "summary": f"[Prior tool output observed: {state_summary}]"}
                            )
                            new_blocks.append({"type": "tool_result", "tool_use_id": tool_id, "content": receipt})
                            continue
                    new_blocks.append(block)
                updated.append({"role": "user", "content": new_blocks})
                continue

        updated.append(msg)

    return updated


def run_emergency_guard(
    messages: List[Dict[str, Any]],
    *,
    resolved_profile: str,
    snap_boundary_fn: Callable[[List[Dict[str, Any]], int, int, int], int],
    extract_anchors_fn: Callable[[List[Dict[str, Any]], str], List[str]],
) -> List[Dict[str, Any]]:
    """Layer 3 hard deterministic truncation preserving system prompt, first turn, and recent turns."""
    if len(messages) <= 4:
        return messages

    logger.warning("ContextCompaction: Emergency guard triggered. Pruning historical turns.")

    system_msgs = [m for m in messages if m.get("role") in ("system", "developer")]
    non_system_msgs = [m for m in messages if m.get("role") not in ("system", "developer")]

    if len(non_system_msgs) <= 3:
        return messages

    first_turn = non_system_msgs[0]
    target_split = max(1, len(non_system_msgs) - 3)
    split_idx = snap_boundary_fn(non_system_msgs, target_split, 1, len(non_system_msgs) - 1)

    middle_turns = non_system_msgs[1:split_idx]
    recent_turns = non_system_msgs[split_idx:]

    anchors = extract_anchors_fn(middle_turns, resolved_profile)
    anchor_suffix = ""
    if anchors:
        anchor_suffix = "\nPreserved engineering/research anchors:\n" + "\n".join(f"- {a}" for a in anchors[:15])

    summarized_placeholder = {
        "role": "user",
        "content": (
            f"[SYSTEM NOTE: {len(middle_turns)} intermediate reasoning/tool turns compacted to prevent context overflow. "
            f"Active focus: current state and recent turns.]{anchor_suffix}"
        ),
    }
    return system_msgs + [first_turn, summarized_placeholder] + recent_turns


def run_emergency_compact(
    messages: List[Dict[str, Any]],
    *,
    target_reduction: float,
    resolved_profile: str,
    snap_boundary_fn: Callable[[List[Dict[str, Any]], int, int, int], int],
    extract_anchors_fn: Callable[[List[Dict[str, Any]], str], List[str]],
) -> List[Dict[str, Any]]:
    """Emergency compaction for context overflow recovery."""
    if len(messages) <= 4:
        return messages

    raw_tail_count = max(4, int(len(messages) * (1.0 - target_reduction)))
    raw_tail_count = min(raw_tail_count, len(messages) - 1)

    tail_start_idx = snap_boundary_fn(messages, len(messages) - raw_tail_count, 1, len(messages) - 1)
    keep_tail_count = max(1, len(messages) - tail_start_idx)

    first_msg = messages[:1]
    tail_msgs = messages[-keep_tail_count:]
    trimmed_msgs = messages[1:-keep_tail_count] if keep_tail_count < len(messages) - 1 else []

    if not trimmed_msgs:
        return messages

    extracted_facts: List[str] = []
    if resolved_profile == "general_coding_research":
        extracted_facts.extend(extract_anchors_fn(trimmed_msgs, resolved_profile))

    for msg in trimmed_msgs:
        content = msg.get("content", "")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    tool_name = block.get("name", "")
                    tool_content = block.get("content", block.get("text", ""))
                    if tool_name and tool_content:
                        state = extract_decisive_state(tool_name, str(tool_content))
                        extracted_facts.append(f"[{tool_name}] {state}")
        elif resolved_profile == "trading" and isinstance(content, str) and len(content) > 15:
            for pattern_name, pattern in [
                ("ATR_14", r"ATR[_\s]*14[:\s]*([0-9.]+)"),
                ("Close", r"(?:latest|last|current)[_\s]*close[:\s]*([0-9.]+)"),
                ("RSI", r"RSI[_\s]*14?[:\s]*([0-9.]+)"),
                ("SL", r"(?:stop.?loss|SL)[:\s]*([0-9.]+)"),
                ("TP", r"(?:take.?profit|TP)[:\s]*([0-9.]+)"),
            ]:
                match = re.search(pattern, content, re.IGNORECASE)
                if match:
                    extracted_facts.append(f"{pattern_name}: {match.group(1)}")

    seen = set()
    unique_facts = []
    for f in extracted_facts:
        if f not in seen:
            seen.add(f)
            unique_facts.append(f)

    facts_text = "\n".join(f"  • {f}" for f in unique_facts[:35])
    bridge_msg = {
        "role": "user",
        "content": (
            f"<compacted-summary>\n"
            f"Emergency context recovery: {len(trimmed_msgs)} earlier turns compacted.\n"
            f"Critical facts preserved from compacted turns:\n"
            f"{facts_text}\n"
            f"</compacted-summary>"
        ),
    }

    preserved_latest_user: List[Dict[str, Any]] = []
    tail_has_user = any(
        isinstance(m, dict)
        and m.get("role") == "user"
        and isinstance(m.get("content"), str)
        and "<compacted-summary>" not in str(m.get("content"))
        for m in tail_msgs
    )
    if not tail_has_user:
        for m in reversed(trimmed_msgs):
            if (
                isinstance(m, dict)
                and m.get("role") == "user"
                and isinstance(m.get("content"), str)
                and m.get("content", "").strip()
                and "<compacted-summary>" not in m.get("content", "")
            ):
                preserved_latest_user = [{"role": "user", "content": str(m["content"])[:2000]}]
                break

    result = first_msg + [bridge_msg] + preserved_latest_user + tail_msgs
    logger.info(
        f"Emergency compaction: {len(messages)} -> {len(result)} messages "
        f"({len(unique_facts)} facts preserved, {len(trimmed_msgs)} turns compacted)"
    )
    return result


async def run_compact_with_summary_model(
    messages: List[Dict[str, Any]],
    *,
    resolved_profile: str,
    cfg: dict,
    system_prompt: Optional[Any],
    tools: Optional[List[Dict[str, Any]]],
    active_client: Optional[Any],
) -> List[Dict[str, Any]]:
    """Layer 2 synthesis using lightweight model with warm-prefix replay."""
    try:
        from monika.infrastructure.providers.llm_factory import get_client_for_task

        client = active_client or get_client_for_task("context_compaction", cfg)
        if client:
            system_msgs = [m for m in messages if m.get("role") in ("system", "developer")]
            non_sys = [m for m in messages if m.get("role") not in ("system", "developer")]
            if len(non_sys) > 4:
                first_turn = non_sys[0]
                recent_turns = non_sys[-3:]
                turns_to_compact = non_sys[1:-3]

                base_compaction_prompt = (
                    CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT
                    if resolved_profile == "general_coding_research"
                    else COMPACTION_SYSTEM_PROMPT
                )
                from monika.domain.ports.llm_hooks import get_prompt_role_compiler

                comp_domain = "coding" if resolved_profile == "general_coding_research" else "trading"
                compiler = get_prompt_role_compiler()
                if compiler is not None:
                    compaction_sys = compiler(
                        base_compaction_prompt,
                        task_role="context_compaction",
                        client=client,
                        settings=cfg,
                        domain_profile=comp_domain,
                        force_anchor_for_capable=True,
                    )
                else:
                    compaction_sys = base_compaction_prompt
                effective_system_prompt = system_prompt if system_prompt is not None else compaction_sys

                turns_text = "\n\n".join(
                    f"[{m.get('role', 'user').upper()}]:\n{str(m.get('content', ''))}"
                    for m in turns_to_compact
                    if m.get("content")
                )
                compaction_user_msg = (
                    "Condense the following intermediate analysis and tool observations into dense, structured XML sections:\n\n"
                    f"{turns_text}\n\n"
                    "Output ONLY structured content enclosed in <compacted-summary>...</compacted-summary>."
                )
                compaction_messages = [{"role": "user", "content": compaction_user_msg}]

                summary = None
                if hasattr(client, "run_tool_agent"):
                    try:
                        resp = await client.run_tool_agent(
                            messages=compaction_messages,
                            tools=tools if tools is not None else [],
                            system_prompt=effective_system_prompt,
                        )
                        if resp:
                            if hasattr(resp, "choices") and resp.choices:
                                summary = getattr(resp.choices[0].message, "content", None)
                            elif hasattr(resp, "content"):
                                c = resp.content
                                if isinstance(c, list):
                                    summary = "".join(b.get("text", "") for b in c if isinstance(b, dict))
                                else:
                                    summary = str(c)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

                if not summary and hasattr(client, "generate_content"):
                    try:
                        resp = await client.generate_content(
                            system_prompt=effective_system_prompt,
                            user_message=compaction_user_msg,
                        )
                        if isinstance(resp, dict):
                            summary = resp.get("content") or resp.get("text")
                        elif isinstance(resp, str):
                            summary = resp
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

                if not summary and hasattr(client, "generate"):
                    try:
                        summary = await client.generate(prompt=f"{effective_system_prompt}\n\n{compaction_user_msg}")
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

                if summary and len(summary.strip()) > 10:
                    clean_summary = summary.strip()
                    if "<compacted-summary>" not in clean_summary:
                        clean_summary = f"<compacted-summary>\n{clean_summary}\n</compacted-summary>"
                    summary_msg = {"role": "user", "content": clean_summary}
                    return system_msgs + [first_turn, summary_msg] + recent_turns
    except Exception as e:
        logger.debug(f"Context compaction offload non-fatal error: {e}")

    return messages


__all__ = [
    "run_compact_with_summary_model",
    "run_emergency_compact",
    "run_emergency_guard",
    "run_mask_aged_observations",
]
