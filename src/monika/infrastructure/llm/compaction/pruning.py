"""Layer-1 deterministic rule-based micro-pruning helpers for raw tool outputs."""

import json

from monika.infrastructure.llm.compaction.spill import spill_tool_output
from monika.infrastructure.llm.prompt_compressor import (
    estimate_tokens,
    lfsp_condense_indicators,
    lfsp_condense_news,
    lfsp_condense_ohlcv,
    truncate_to_budget,
)


def prune_order_response(text: str) -> str:
    """Extract decisive fields from order/position JSON response."""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            if any(k in data for k in ("positions", "orders", "trades", "history", "records")):
                return text
            compact = {}
            for k in (
                "ticket",
                "order",
                "status",
                "retcode",
                "price",
                "price_open",
                "sl",
                "tp",
                "volume",
                "profit",
                "comment",
                "symbol",
            ):
                if k in data:
                    compact[k] = data[k]
            if compact:
                return json.dumps(compact)
        elif isinstance(data, list):
            compact_list = []
            for item in data[:10]:
                if isinstance(item, dict):
                    compact_list.append(
                        {
                            k: item[k]
                            for k in ("ticket", "symbol", "type", "volume", "price_open", "sl", "tp", "profit")
                            if k in item
                        }
                    )
            return json.dumps(compact_list)
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return text


def prune_ohlcv_output(text: str) -> str:
    """Lossless Structural Pruning (LSP) for OHLCV price series."""
    try:
        data = json.loads(text)
        condensed = lfsp_condense_ohlcv(
            data,
            min_bars=16,
            recent_count=10,
            extrema_prefix="",
            span_key="total_bars_available",
            note_key="summary_note",
            note_text=(
                f"Lossless Structural Pruning active: preserved extrema across all "
                f"{len(data if isinstance(data, list) else (data.get('bars') or data.get('candles') or data.get('history') or []))} "
                f"bars; showing last 10 bars in full detail."
                if isinstance(data, (list, dict))
                else None
            ),
            require_close_key=False,
            default_symbol=None,
        )
        if condensed is not None:
            return condensed
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return text


def prune_indicator_output(text: str) -> str:
    """Filter noisy indicator series, preserving active signals and extremes."""
    try:
        data = json.loads(text)
        pruned = lfsp_condense_indicators(data, last_n=5, recurse_dicts=False)
        if pruned is not None:
            return json.dumps(pruned)
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return text


def prune_news_output(text: str) -> str:
    """Truncate long news item bodies to 200 chars headline/summary."""
    try:
        data = json.loads(text)
        condensed = lfsp_condense_news(data, limit=8, summary_chars=200, include_impact=False, wrap_envelope=False)
        if condensed is not None:
            return condensed
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return text


def prune_traceback(text: str) -> str:
    """Extract only final decisive lines from stack trace."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last_lines = lines[-4:] if len(lines) >= 4 else lines
    return "[Error Traceback Summary]:\n" + "\n".join(last_lines)


_ORDER_RECEIPT_TOOLS = frozenset(
    {
        "place_order",
        "submit_order",
        "modify_order",
        "cancel_order",
        "execute_order",
        "close_position",
        "close_open_positions",
        "open_order",
        "get_open_positions",
    }
)


def _extract_spill_blob_id(raw_spilled: str) -> str | None:
    """Return blob_id from a serialized spill envelope if present."""
    try:
        parsed = json.loads(raw_spilled)
    except Exception:
        return None
    if isinstance(parsed, dict):
        blob_id = parsed.get("blob_id")
        return str(blob_id) if isinstance(blob_id, str) and blob_id else None
    return None


def micro_prune_output(tool_output: str, tool_name: str = "") -> str:
    """Apply deterministic micro-compaction to raw tool output and persist full raw payload before pruning."""
    if not tool_output or not isinstance(tool_output, str):
        return tool_output or ""

    head_probe = tool_output[:600]
    if '"_spill_status": "truncated"' in head_probe or '"status": "spilled_to_disk"' in head_probe:
        return tool_output

    # Spill raw payload FIRST so disk copy always holds 100% of raw un-pruned data.
    raw_spilled = spill_tool_output(tool_output, tool_name=tool_name)
    raw_blob_id = _extract_spill_blob_id(raw_spilled) if raw_spilled != tool_output else None

    tool_lower = (tool_name or "").lower()

    if tool_lower in _ORDER_RECEIPT_TOOLS or tool_lower.startswith(
        ("place_order", "submit_order", "modify_order", "cancel_order", "execute_order")
    ):
        res = prune_order_response(tool_output)
    elif "price_history" in tool_lower or "ohlcv" in tool_lower or "candles" in tool_lower:
        res = prune_ohlcv_output(tool_output)
    elif "indicator" in tool_lower or "structure_break" in tool_lower or "smc" in tool_lower:
        res = prune_indicator_output(tool_output)
    elif "news" in tool_lower or "sentiment" in tool_lower:
        res = prune_news_output(tool_output)
    elif "Traceback (most recent call last)" in tool_output:
        res = prune_traceback(tool_output)
    else:
        tokens = estimate_tokens(tool_output)
        res = tool_output
        if tokens > 2500:
            condensed_json = False
            try:
                data = json.loads(tool_output)
                if isinstance(data, list) and len(data) > 10:
                    sentinel: dict[str, object] = {"_omitted_items_count": len(data) - 10}
                    if raw_blob_id:
                        sentinel["_spill_blob_id"] = raw_blob_id
                    compact_list = data[:5] + [sentinel] + data[-5:]
                    res = json.dumps(compact_list, default=str)
                    condensed_json = True
                elif isinstance(data, dict):
                    compact_dict: dict[str, object] = {}
                    had_omission = False
                    for k, v in data.items():
                        if isinstance(v, list) and len(v) > 10:
                            had_omission = True
                            compact_dict[k] = v[:5] + [{"_omitted_items_count": len(v) - 10}] + v[-5:]
                        else:
                            compact_dict[k] = v
                    if had_omission and raw_blob_id:
                        compact_dict["_spill_blob_id"] = raw_blob_id
                    res = json.dumps(compact_dict, default=str)
                    condensed_json = True
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
            if not condensed_json:
                res = truncate_to_budget(tool_output, max_tokens=1800)

    if len(res) > 5000:
        if raw_spilled != tool_output:
            return raw_spilled
        return spill_tool_output(res, tool_name=tool_name)
    return res


__all__ = [
    "micro_prune_output",
    "prune_indicator_output",
    "prune_news_output",
    "prune_ohlcv_output",
    "prune_order_response",
    "prune_traceback",
]
