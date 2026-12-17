"""
Model-Free Deterministic Tool Result Pruner.
Reclaims 30-70% of context window tokens at zero LLM cost across multi-turn reasoning loops
by deterministically pruning massive terminal, shell, file, and raw JSON outputs.
Maintains critical initiation metadata at the head and decisive exit codes/errors at the tail.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger("TradingAgent.Harness.GeneralToolPruner")

DEFAULT_MAX_CHARS = 2500  # ~600 tokens per tool output threshold


class GeneralToolPruner:
    """
    Deterministic Zero-Cost Tool Output Pruner.
    Splits long textual and JSON payloads into a 40% Head / 60% Tail representation,
    preserving execution commands at the top and stack traces / exit codes at the bottom.
    """

    @staticmethod
    def safe_unicode_slice(text: str, start: Optional[int] = None, end: Optional[int] = None) -> str:
        """Slices string safely without splitting surrogate pairs or multibyte characters."""
        if not text:
            return ""
        return text[start:end]

    @classmethod
    def prune_text(
        cls,
        text: str,
        max_chars: int = DEFAULT_MAX_CHARS,
        tool_name: str = "tool",
        head_ratio: float = 0.40,
    ) -> str:
        """
        Prunes arbitrary plain-text output (e.g. bash stdout/stderr, file reads, logs)
        to within max_chars. Preserves head and tail, removing the noisy middle.
        """
        if not text or len(text) <= max_chars:
            return text or ""

        head_len = int(max_chars * head_ratio)
        tail_len = max_chars - head_len

        head_part = cls.safe_unicode_slice(text, 0, head_len)
        tail_part = cls.safe_unicode_slice(text, -tail_len, None)

        omitted_chars = len(text) - (len(head_part) + len(tail_part))
        omitted_lines = text[len(head_part) : -len(tail_part)].count("\n")

        marker = (
            f"\n\n[... {omitted_chars} characters ({omitted_lines} lines) omitted by "
            f"GeneralToolPruner from tool '{tool_name}' ...]\n\n"
        )
        return f"{head_part}{marker}{tail_part}"

    @classmethod
    def prune_json(
        cls,
        data: Union[Dict[str, Any], List[Any], str],
        max_chars: int = DEFAULT_MAX_CHARS,
        tool_name: str = "tool",
    ) -> str:
        """
        Prunes JSON structures. If the payload is JSON-serializable and exceeds max_chars,
        structures a valid JSON preview with head/tail items to prevent breaking upstream LLM parsers.
        """
        raw_str = json.dumps(data, default=str) if not isinstance(data, str) else data
        if len(raw_str) <= max_chars:
            return raw_str

        # Attempt to parse into structured preview if valid JSON
        try:
            parsed = json.loads(raw_str) if isinstance(data, str) else data
            if isinstance(parsed, list):
                if len(parsed) > 8:
                    head_items = parsed[:4]
                    tail_items = parsed[-3:]
                    preview_payload: Dict[str, Any] = {
                        "_pruned_status": "truncated_list",
                        "tool_name": tool_name,
                        "total_items": len(parsed),
                        "head_items": head_items,
                        "tail_items": tail_items,
                        "notice": f"List truncated by GeneralToolPruner: showing first 4 and last 3 of {len(parsed)} items.",
                    }
                    res_str = json.dumps(preview_payload, indent=2, default=str)
                    if len(res_str) <= max_chars:
                        return res_str
                    # Fallback to compact JSON
                    compact_str = json.dumps(preview_payload, default=str)
                    if len(compact_str) <= max_chars:
                        return compact_str
                    # Ultra-compact list preview
                    preview_payload["head_items"] = parsed[:2]
                    preview_payload["tail_items"] = parsed[-1:]
                    ultra_compact = json.dumps(preview_payload, default=str)
                    if len(ultra_compact) <= max_chars:
                        return ultra_compact

            elif isinstance(parsed, dict):
                if parsed.get("_spill_status") == "truncated" or parsed.get("status") == "spilled_to_disk":
                    spill_envelope = dict(parsed)
                    if isinstance(spill_envelope.get("preview"), str) and len(spill_envelope["preview"]) > 600:
                        spill_envelope["preview"] = spill_envelope["preview"][:600] + "... [truncated]"
                    compact_spill = json.dumps(spill_envelope, default=str)
                    if len(compact_spill) <= max_chars:
                        return compact_spill
                keys = list(parsed.keys())
                priority_keys = (
                    "_spill_status",
                    "status",
                    "blob_id",
                    "file_path",
                    "full_output_file",
                    "total_characters",
                    "total_items",
                    "omitted_items",
                    "notice",
                    "query",
                    "answer",
                    "results",
                    "digest",
                    "digest_text",
                    "events",
                    "items",
                    "news_items",
                    "symbol",
                    "timeframe",
                    "bid",
                    "ask",
                    "price",
                    "last",
                    "close",
                    "timestamp",
                    "error",
                    "equity",
                    "balance",
                    "positions",
                    "indicators",
                    "summary",
                )
                ordered_keys = [k for k in priority_keys if k in parsed] + [k for k in keys if k not in priority_keys]
                compact_dict: Dict[str, Any] = {}
                omitted_notes: List[str] = []
                for k in ordered_keys:
                    v = parsed[k]
                    if isinstance(v, list) and len(v) > 4:
                        compact_dict[k] = [v[0], {"_omitted_items_count": len(v) - 3}, *v[-2:]]
                        omitted_notes.append(f"{k}: showing 3 of {len(v)} items")
                    elif isinstance(v, dict):
                        compact_dict[k] = {
                            sk: (
                                [sv[0], {"_omitted_items_count": len(sv) - 3}, *sv[-2:]]
                                if isinstance(sv, list) and len(sv) > 4
                                else sv
                            )
                            for sk, sv in v.items()
                            if sk not in ("series", "history")
                        }
                    else:
                        compact_dict[k] = v
                if omitted_notes:
                    compact_dict["_pruned_notice"] = "; ".join(omitted_notes)
                compact_dict_str = json.dumps(compact_dict, default=str)
                if len(compact_dict_str) <= max_chars:
                    return compact_dict_str

                # Progressively trim long nested string fields before shedding keys (preserves answer + results structure)
                for str_cap in (600, 300, 150):
                    shrunk = cls._shrink_nested_strings(compact_dict, str_cap)
                    shrunk_str = json.dumps(shrunk, default=str)
                    if len(shrunk_str) <= max_chars:
                        return shrunk_str

                if len(ordered_keys) > 6:
                    subset: Dict[str, Any] = {}
                    for k in ordered_keys[:6]:
                        v = compact_dict[k]
                        subset[k] = (
                            (v[:3] if isinstance(v, list) else v)
                            if not isinstance(v, dict)
                            else {sk: v[sk] for sk in list(v.keys())[:4]}
                        )
                    for k in ordered_keys[-2:]:
                        subset.setdefault(k, compact_dict[k])
                    subset["_pruned_notice"] = (
                        f"Dictionary truncated: showing key subset of {len(keys)} total keys."
                        + (f" ({'; '.join(omitted_notes)})" if omitted_notes else "")
                    )
                    res_str = json.dumps(subset, indent=2, default=str)
                    if len(res_str) <= max_chars:
                        return res_str
                    compact_str = json.dumps(subset, default=str)
                    if len(compact_str) <= max_chars:
                        return compact_str
                    # Ultra-compact dict preview
                    minimal_subset = {k: compact_dict[k] for k in ordered_keys[:2]}
                    minimal_subset["_pruned_notice"] = f"Dictionary truncated to 2 of {len(keys)} keys."
                    ultra_compact = json.dumps(minimal_subset, default=str)
                    if len(ultra_compact) <= max_chars:
                        return ultra_compact
        except Exception as exc:
            logger.debug("GeneralToolPruner ultra-compact serialization skipped: %s", exc)

        # Safe valid JSON envelope fallback guaranteed <= max_chars
        empty_envelope = json.dumps({"_pruned_status": "truncated_json", "tool_name": tool_name, "raw_snippet": ""})
        snippet_budget = max(max_chars - len(empty_envelope), 16)
        snippet_limit = min(max_chars, snippet_budget)
        raw_snippet = raw_str if len(raw_str) <= snippet_limit else raw_str[: max(snippet_limit - 3, 1)] + "..."
        fallback_payload = {
            "_pruned_status": "truncated_json",
            "tool_name": tool_name,
            "raw_snippet": raw_snippet,
        }
        out_json = json.dumps(fallback_payload, default=str)
        if len(out_json) <= max_chars:
            return out_json
        return json.dumps({"_pruned_status": "truncated_json"})

    @classmethod
    def truncate_line(cls, line: str, max_chars: int = 500) -> str:
        """Truncate single line to avoid minified files or massive lines bloating context."""
        if len(line) <= max_chars:
            return line
        half = (max_chars - 30) // 2
        return f"{line[:half]}...[line truncated]...{line[-half:]}"

    @classmethod
    def truncate_head(
        cls,
        text: str,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_lines: int = 120,
        tool_name: str = "file_read",
    ) -> str:
        """
        Truncate file content keeping head lines (headers, imports, declarations).
        Omits trailing lines beyond budget.
        """
        if not text:
            return ""
        lines = [cls.truncate_line(line) for line in text.splitlines()]
        if len(text) <= max_chars and len(lines) <= max_lines:
            return "\n".join(lines)

        kept: List[str] = []
        char_count = 0
        for line in lines[:max_lines]:
            if char_count + len(line) + 1 > max_chars:
                break
            kept.append(line)
            char_count += len(line) + 1

        omitted_lines = len(lines) - len(kept)
        omitted_chars = len(text) - char_count
        notice = f"\n\n[... {omitted_lines} remaining lines ({omitted_chars} chars) omitted from '{tool_name}' ...]"
        return "\n".join(kept) + notice

    @classmethod
    def truncate_tail(
        cls,
        text: str,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_lines: int = 120,
        tool_name: str = "execution_log",
    ) -> str:
        """
        Truncate shell/terminal/build logs keeping tail lines (exit code, stack trace, error message).
        Omits early lines beyond budget.
        """
        if not text:
            return ""
        lines = [cls.truncate_line(line) for line in text.splitlines()]
        if len(text) <= max_chars and len(lines) <= max_lines:
            return "\n".join(lines)

        kept: List[str] = []
        char_count = 0
        for line in reversed(lines[-max_lines:]):
            if char_count + len(line) + 1 > max_chars:
                break
            kept.append(line)
            char_count += len(line) + 1

        kept.reverse()
        omitted_lines = len(lines) - len(kept)
        omitted_chars = len(text) - char_count
        notice = f"[... {omitted_lines} earlier lines ({omitted_chars} chars) omitted from '{tool_name}' ...]\n\n"
        return notice + "\n".join(kept)

    @classmethod
    def _shrink_nested_strings(cls, value: Any, str_cap: int, depth: int = 0) -> Any:
        if depth > 3:
            return value
        if isinstance(value, str):
            return value if len(value) <= str_cap else f"{value[:str_cap]}... [truncated]"
        if isinstance(value, list):
            return [cls._shrink_nested_strings(item, str_cap, depth + 1) for item in value]
        if isinstance(value, dict):
            return {k: cls._shrink_nested_strings(v, str_cap, depth + 1) for k, v in value.items()}
        return value

    @classmethod
    def prune_by_tool_type(
        cls,
        tool_name: str,
        content: Union[str, Dict[str, Any], List[Any]],
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> str:
        """
        Routes tool result content to the optimal pruning strategy:
        - JSON structures -> prune_json
        - File reads -> truncate_head
        - Terminal/logs/commands -> truncate_tail
        - Search/grep -> line-by-line truncation + prune_text
        - Generic text -> prune_text (40/60)
        """
        t_lower = tool_name.lower()
        if isinstance(content, (dict, list)):
            return cls.prune_json(content, max_chars=max_chars, tool_name=tool_name)

        text_str = str(content)
        # Check if text is valid JSON regardless of size so compact single-line JSON is never shredded
        if text_str.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(text_str)
                if len(text_str) <= max_chars:
                    return text_str
                return cls.prune_json(parsed, max_chars=max_chars, tool_name=tool_name)
            except Exception as exc:
                logger.debug("GeneralToolPruner JSON parse fallback for %s: %s", tool_name, exc)

        tokens = {tok for tok in re.split(r"[^a-z0-9]+", t_lower) if tok}
        if tokens & {"read", "view", "source", "inspect", "file"}:
            return cls.truncate_head(text_str, max_chars=max_chars, tool_name=tool_name)

        if tokens & {"terminal", "command", "exec", "execute", "shell", "test", "run", "log", "broker"}:
            return cls.truncate_tail(text_str, max_chars=max_chars, tool_name=tool_name)

        if tokens & {"grep", "search", "find"}:
            pruned_lines = [cls.truncate_line(line) for line in text_str.splitlines()]
            joined = "\n".join(pruned_lines)
            return cls.prune_text(joined, max_chars=max_chars, tool_name=tool_name)

        return cls.prune_text(text_str, max_chars=max_chars, tool_name=tool_name)


truncate_line = GeneralToolPruner.truncate_line
truncate_head = GeneralToolPruner.truncate_head
truncate_tail = GeneralToolPruner.truncate_tail
