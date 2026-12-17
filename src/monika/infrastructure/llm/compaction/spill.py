"""Tool spill persistence, single-pass middle pruning, and tool-boundary helpers."""

import hashlib
import json
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional

from monika.core.paths import get_data_dir

logger = logging.getLogger("TradingAgent.ContextCompaction")

COMPACTION_SYSTEM_PROMPT = """You are Monika's Context Compaction Engine.
Condense intermediate conversation history, market observations, and tool observations into dense, structured XML sections preserving:
1. <active_orders_levels>: Active orders, tickets, open positions, entry/SL/TP levels.
2. <smc_structure>: Market structure (BOS, ChoCH, unmitigated order blocks, unfilled FVGs).
3. <indicators_state>: Decisive indicator readings (ATR14, RSI, DXY, VIX, key support/resistance).
4. <macro_news_catalysts>: High-impact economic releases, Fed/central bank sentiment, geopolitical catalysts.
5. <specialist_consensus_dissents>: Divergence or consensus between technical, macro, sentiment, and quant analysts.
6. <rejected_setups_lessons>: Invalidated setups, veto reasons, and lessons learned.
7. <risk_gate_drawdown>: Risk gate status, daily drawdown consumption, portfolio exposure limits.
8. <pending_triggers>: Active alerts and pending breakout/retest triggers.
Output ONLY structured content enclosed in <compacted-summary>...</compacted-summary>.
If the conversation already contains a <compacted-summary> block, merge newer information into a single consolidated summary."""

CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT = """You are Monika's Engineering & Deep-Research Context Compaction Engine.
Condense intermediate conversation turns and tool observations into dense, structured XML sections preserving:
1. <task_goal_and_plan>: Original task objective, active PlanMode state, and TodoState tasks.
2. <read_files>: Exact file paths that have been read or inspected.
3. <modified_files>: Exact file paths that were edited, written, or patched.
4. <commands_and_exit_codes>: Commands executed and their exit codes / return statuses.
5. <test_lint_failures>: Failing test names, ruff/pyright errors, and exception tracebacks.
6. <research_citations_urls>: Verified URLs, DOIs, arXiv IDs, and retrieved documentation sources.
7. <key_findings_decisions>: Established root causes, architecture constraints, and decisions.
8. <next_steps_pending>: Pending verification checks and remaining action items.
Output ONLY structured content enclosed in <compacted-summary>...</compacted-summary>.
If the conversation already contains a <compacted-summary> block, merge newer information into a single consolidated summary."""

PRUNE_THRESHOLD_CHARS = 8192
PRUNE_HEAD_CHARS = 4096
PRUNE_TAIL_CHARS = 1024
PRUNE_MARKER = "\n\n[... tool result middle pruned ...]\n\n"


def spill_tool_output(
    tool_output: str, tool_name: str = "tool", threshold_chars: int = 5000, spill_dir: Optional[str] = None
) -> str:
    """Spill oversized tool outputs to disk, replacing with a preview and file reference (I6)."""
    if not tool_output or not isinstance(tool_output, str) or len(tool_output) <= threshold_chars:
        return tool_output or ""
    head_probe = tool_output[:600]
    if '"_spill_status": "truncated"' in head_probe or '"status": "spilled_to_disk"' in head_probe:
        return tool_output

    resolved_spill_dir = spill_dir or str(get_data_dir() / "tool_spill")
    try:
        os.makedirs(resolved_spill_dir, exist_ok=True)
        content_hash = hashlib.sha256(tool_output.encode("utf-8")).hexdigest()[:12]
        clean_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", tool_name or "tool")
        filename = f"{clean_name}_{content_hash}.json"
        filepath = os.path.join(resolved_spill_dir, filename)

        if not os.path.exists(filepath):
            tmp_path = f"{filepath}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.write(tool_output)
                os.replace(tmp_path, filepath)
            except OSError:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError as exc:
                        logger.debug("Failed cleaning temporary spill file %s: %s", tmp_path, exc)
                if not os.path.exists(filepath):
                    raise

        is_json = False
        parsed_json = None
        try:
            parsed_json = json.loads(tool_output)
            is_json = True
        except Exception as exc:
            logger.debug("Spill payload not parsed as JSON (%s); treating as raw text.", exc)

        if is_json:
            preview_data: Any = {}
            total_items: Optional[int] = None
            omitted_items: Optional[int] = None
            if isinstance(parsed_json, dict):
                for k, v in list(parsed_json.items())[:6]:
                    if isinstance(v, list):
                        if total_items is None:
                            total_items = len(v)
                            omitted_items = max(0, len(v) - 3)
                        preview_data[k] = v[:3]
                    elif isinstance(v, dict):
                        preview_data[k] = {sk: sv for sk, sv in list(v.items())[:3]}
                    elif isinstance(v, str) and len(v) > 200:
                        preview_data[k] = v[:200] + "... [truncated]"
                    else:
                        preview_data[k] = v
            elif isinstance(parsed_json, list):
                total_items = len(parsed_json)
                omitted_items = max(0, len(parsed_json) - 3)
                preview_data = parsed_json[:3]
            else:
                preview_data = str(parsed_json)[:500]

            payload = {
                "_spill_status": "truncated",
                "status": "spilled_to_disk",
                "tool_name": clean_name,
                "blob_id": filepath,
                "file_path": filepath,
                "preview": preview_data,
                "full_output_file": filepath,
                "total_characters": len(tool_output),
                "total_items": total_items,
                "omitted_items": omitted_items,
                "notice": (
                    f"Tool output exceeded {threshold_chars} characters and was spilled to disk. Full data: {filepath}. "
                    f"To inspect the complete content, use tool 'read_file(path=\"{filepath}\", offset=1, limit=200)' "
                    f"or 'retrieve_spilled_context(blob_id=\"{filepath}\")'. Do NOT use terminal shell commands."
                ),
            }
            return json.dumps(payload)

        preview = tool_output[:1000]
        return (
            f"{preview}\n\n"
            f"[... Tool output truncated: {len(tool_output)} characters total. "
            f"Full raw output spilled to disk: {filepath}. "
            f"Use tool 'read_file(path=\"{filepath}\")' or 'retrieve_spilled_context(blob_id=\"{filepath}\")' to inspect full content. "
            f"Do NOT use terminal shell commands. ...]"
        )
    except Exception as e:
        logger.warning(f"Failed to spill tool output to {spill_dir}: {e}")
        return tool_output


def prune_tool_result_text(
    text: str,
    threshold_chars: int = PRUNE_THRESHOLD_CHARS,
    head_chars: int = PRUNE_HEAD_CHARS,
    tail_chars: int = PRUNE_TAIL_CHARS,
) -> tuple[str, bool]:
    """Prune the middle of an oversized tool result string with 1-pass idempotence."""
    if not isinstance(text, str) or len(text) <= threshold_chars:
        return text, False

    pruned = text[:head_chars] + PRUNE_MARKER + text[-tail_chars:]
    return pruned, True


def prune_session_tool_results(
    messages: list[dict[str, Any]],
    threshold_chars: int = PRUNE_THRESHOLD_CHARS,
    head_chars: int = PRUNE_HEAD_CHARS,
    tail_chars: int = PRUNE_TAIL_CHARS,
) -> tuple[list[dict[str, Any]], int]:
    """Prune oversized tool results across a session in a single batch pass without mutating input."""
    if not messages:
        return [], 0

    new_messages: list[dict[str, Any]] = []
    prune_count = 0

    for m in messages:
        if not isinstance(m, dict):
            new_messages.append(m)
            continue

        role = m.get("role")
        content = m.get("content")

        if role == "tool":
            if isinstance(content, str):
                pruned_text, did_prune = prune_tool_result_text(content, threshold_chars, head_chars, tail_chars)
                if did_prune:
                    prune_count += 1
                    new_messages.append(dict(m, content=pruned_text))
                    continue
            new_messages.append(dict(m))
        elif isinstance(content, list):
            new_content = []
            msg_modified = False
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    b_content = block.get("content")
                    if isinstance(b_content, str):
                        pruned_text, did_prune = prune_tool_result_text(
                            b_content, threshold_chars, head_chars, tail_chars
                        )
                        if did_prune:
                            prune_count += 1
                            msg_modified = True
                            new_content.append(dict(block, content=pruned_text))
                            continue
                new_content.append(block)
            if msg_modified:
                new_messages.append(dict(m, content=new_content))
            else:
                new_messages.append(dict(m))
        else:
            new_messages.append(dict(m))

    return new_messages, prune_count


def find_tool_pairing_balanced_cut(
    messages: list[dict[str, Any]], target_keep_from_idx: int, min_first_idx: int = 1
) -> int:
    """Find a cut point where no tool call is orphaned from its tool result."""
    if not messages:
        return 0

    n = len(messages)
    clamped_target = max(min_first_idx, min(target_keep_from_idx, n))

    def _is_tool_result(msg: Any) -> bool:
        if not isinstance(msg, dict):
            return False
        if msg.get("role") == "tool":
            return True
        c = msg.get("content")
        if isinstance(c, list):
            return any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c)
        return False

    in_progress = [0] * (n + 1)
    running_balance = 0
    for i, m in enumerate(messages):
        in_progress[i] = running_balance
        if isinstance(m, dict):
            role = m.get("role")
            if role == "assistant":
                tc_count = len(m.get("tool_calls") or [])
                c = m.get("content")
                if isinstance(c, list):
                    tc_count += sum(1 for b in c if isinstance(b, dict) and b.get("type") == "tool_use")
                running_balance += tc_count
            elif role == "tool":
                running_balance = max(0, running_balance - 1)
            else:
                c = m.get("content")
                if isinstance(c, list):
                    tr_count = sum(1 for b in c if isinstance(b, dict) and b.get("type") == "tool_result")
                    running_balance = max(0, running_balance - tr_count)
    in_progress[n] = running_balance

    cut_idx = clamped_target
    while cut_idx > min_first_idx:
        if in_progress[cut_idx] == 0:
            if cut_idx < n and _is_tool_result(messages[cut_idx]):
                cut_idx -= 1
                continue
            return cut_idx
        cut_idx -= 1

    return min_first_idx


def _estimate_image_block_tokens(block: Dict[str, Any]) -> int:
    """Estimate token footprint for vision/image blocks so charts/screenshots are never 0 tokens."""
    width = block.get("width")
    height = block.get("height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return max(256, min(4096, (width * height) // 750 + 85))
    img_url = block.get("image_url")
    if isinstance(img_url, dict):
        url_str = str(img_url.get("url") or "")
        if url_str.startswith("data:image/"):
            return max(512, min(2048, len(url_str) // 512))
    source = block.get("source")
    if isinstance(source, dict):
        data_str = str(source.get("data") or "")
        if data_str:
            return max(512, min(2048, len(data_str) // 512))
    return 1024


__all__ = [
    "CODING_RESEARCH_COMPACTION_SYSTEM_PROMPT",
    "COMPACTION_SYSTEM_PROMPT",
    "PRUNE_HEAD_CHARS",
    "PRUNE_MARKER",
    "PRUNE_TAIL_CHARS",
    "PRUNE_THRESHOLD_CHARS",
    "_estimate_image_block_tokens",
    "find_tool_pairing_balanced_cut",
    "prune_session_tool_results",
    "prune_tool_result_text",
    "spill_tool_output",
]
