"""Decisive state extraction, tool family quotas, token counting, and boundary snapping."""

import json
import logging
from typing import Any, Dict, List, Optional

from monika.core.security.tool_classification import format_scoped_tool_call
from monika.infrastructure.llm.compaction.spill import _estimate_image_block_tokens
from monika.infrastructure.llm.prompt_compressor import estimate_tokens

logger = logging.getLogger("TradingAgent.ContextCompaction")

TOOL_FAMILIES = {
    "price_history": [
        "get_price_history",
        "get_technical_indicators",
        "get_atr",
        "get_swing_points",
        "get_structure_breaks",
        "get_smc_zones",
        "get_fibonacci_levels",
        "get_optimal_intraday_levels",
        "get_daily_range_context",
        "get_market_context",
        "get_price_data",
        "get_technical_analysis",
    ],
    "news": ["get_news_items", "get_news_digest"],
    "sentiment": [
        "get_retail_sentiment",
        "get_funding_rate",
        "get_fear_greed_index",
        "get_forex_sentiment",
        "get_fxssi_sentiment",
        "get_structured_sentiment",
        "get_institutional_data",
    ],
    "macro": [
        "get_dxy",
        "get_vix",
        "get_fedwatch_probabilities",
        "get_yield_data",
        "get_cot_report",
        "get_economic_calendar",
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "get_crypto_context",
    ],
}
FAMILY_QUOTAS = {
    "price_history": 6,
    "news": 5,
    "sentiment": 6,
    "macro": 12,
}
DEFAULT_FAMILY_QUOTA = 4


def check_tool_family_quota(
    tool_name: str,
    session_calls: List[str],
    max_quota: Optional[int] = None,
    tool_args: Optional[Dict[str, Any]] = None,
) -> tuple[bool, Optional[str]]:
    """Guard against parameter-variant oscillation loops while isolating quotas per symbol."""
    normalized_name = (tool_name or "").strip().lower()
    target_family = None
    for fam_name, members in TOOL_FAMILIES.items():
        if any(m.lower() == normalized_name for m in members):
            target_family = fam_name
            break

    if not target_family:
        return True, None

    limit = max_quota if max_quota is not None else FAMILY_QUOTAS.get(target_family, DEFAULT_FAMILY_QUOTA)
    scoped_key = format_scoped_tool_call(tool_name, tool_args).lower()
    is_scoped = "::" in scoped_key
    primary_sym = scoped_key.split("::", 1)[1].split(":", 1)[0] if is_scoped else ""

    same_tool_count = sum(
        1
        for c in session_calls
        if ((c or "").strip().lower() == scoped_key if is_scoped else (c or "").strip().lower() == normalized_name)
    )
    if same_tool_count >= 2:
        return False, (
            f"Tool repetition limit reached for '{tool_name}' ({same_tool_count} calls). "
            "Data for this specific tool has already been retrieved. "
            "Do not repeat queries with varied parameters. Conclude analysis and proceed."
        )

    family_members = set(m.lower() for m in TOOL_FAMILIES[target_family])
    call_count = 0
    for c in session_calls:
        c_norm = (c or "").strip().lower()
        c_base = c_norm.split("::", 1)[0]
        if c_base not in family_members:
            continue
        if is_scoped and "::" in c_norm:
            c_sym = c_norm.split("::", 1)[1].split(":", 1)[0]
            if c_sym != primary_sym:
                continue
        call_count += 1

    if call_count >= limit:
        return False, (
            f"Tool family quota reached for '{target_family}' ({call_count}/{limit} calls). "
            "Data for this domain is already present in your conversation history. "
            "Do not repeat queries with varied parameters. Conclude analysis and proceed."
        )
    return True, None


def calculate_history_tokens(
    messages: List[Dict[str, Any]],
    last_usage_tokens: Optional[int] = None,
    trailing_delta_count: Optional[int] = None,
) -> int:
    """Calculate total token load of a message list with full block-type coverage and delta support."""
    if last_usage_tokens is not None and last_usage_tokens > 0:
        if trailing_delta_count is not None and trailing_delta_count > 0:
            trailing_msgs = messages[-trailing_delta_count:]
            return last_usage_tokens + calculate_history_tokens(trailing_msgs)
        return last_usage_tokens

    total = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    if "text" in block and block["text"]:
                        total += estimate_tokens(str(block["text"]))
                    b_type = block.get("type")
                    if b_type == "tool_result" or "tool_use_id" in block:
                        res_content = block.get("content")
                        if res_content is not None and res_content != block.get("text"):
                            total += estimate_tokens(
                                json.dumps(res_content) if isinstance(res_content, (dict, list)) else str(res_content)
                            )
                    elif b_type == "tool_use" or ("name" in block and "input" in block):
                        t_name = str(block.get("name", ""))
                        t_input = block.get("input", {})
                        total += estimate_tokens(t_name)
                        total += estimate_tokens(
                            json.dumps(t_input) if isinstance(t_input, (dict, list)) else str(t_input)
                        )
                    elif b_type in ("thinking", "redacted_thinking") or "thinking" in block:
                        th = block.get("thinking") or block.get("data") or ""
                        total += estimate_tokens(str(th))
                    elif b_type in ("image", "image_url", "input_image") or "image_url" in block:
                        total += _estimate_image_block_tokens(block)
                else:
                    txt = getattr(block, "text", None)
                    if txt:
                        total += estimate_tokens(str(txt))
                    cnt = getattr(block, "content", None)
                    if cnt and cnt != txt:
                        total += estimate_tokens(json.dumps(cnt) if isinstance(cnt, (dict, list)) else str(cnt))
                    th = getattr(block, "thinking", None)
                    if th:
                        total += estimate_tokens(str(th))
                    nm = getattr(block, "name", None)
                    inp = getattr(block, "input", None)
                    if nm and inp is not None:
                        total += estimate_tokens(str(nm)) + estimate_tokens(
                            json.dumps(inp) if isinstance(inp, (dict, list)) else str(inp)
                        )

        tool_calls = m.get("tool_calls")
        if tool_calls and isinstance(tool_calls, list):
            for tc in tool_calls:
                if isinstance(tc, dict):
                    fn = tc.get("function", {})
                    if isinstance(fn, dict):
                        total += estimate_tokens(str(fn.get("name", "")))
                        total += estimate_tokens(str(fn.get("arguments", "")))
                else:
                    fn = getattr(tc, "function", None)
                    if fn:
                        total += estimate_tokens(str(getattr(fn, "name", "")))
                        total += estimate_tokens(str(getattr(fn, "arguments", "")))

        reasoning = m.get("reasoning_content") or m.get("thinking")
        if reasoning:
            total += estimate_tokens(str(reasoning))

    return total


def extract_decisive_state(tool_name: str, raw_content: Any) -> str:
    """Extract decisive numerical anchors from old tool outputs for anti-hallucination retention."""
    t_lower = (tool_name or "").lower()
    try:
        data = json.loads(raw_content) if isinstance(raw_content, str) else raw_content
        if isinstance(data, dict):
            parts = []
            if "daily_range" in t_lower or "adr" in t_lower or "target_tp_min_distance" in data or "optimal" in t_lower:
                for k in (
                    "adr",
                    "target_tp_min_distance",
                    "target_tp_max_distance",
                    "target_sl_max_distance",
                    "optimal_entry",
                    "optimal_sl",
                    "optimal_tp",
                    "rr_ratio",
                ):
                    if k in data and data[k] is not None:
                        parts.append(f"{k}={data[k]}")
            elif "atr" in t_lower or "atr_14" in data:
                val = data.get("atr_14") or data.get("atr")
                if val is not None:
                    parts.append(f"ATR_14={val}")
            elif "indicator" in t_lower or "technical" in t_lower or "indicators" in data:
                raw_inds = data.get("indicators")
                inds = raw_inds if isinstance(raw_inds, dict) else data
                for k in ("rsi_14", "rsi", "adx_14", "adx", "ema_20", "ema_50", "ema_200"):
                    if k in inds and inds[k] is not None:
                        val = inds[k].get("value") if isinstance(inds[k], dict) else inds[k]
                        parts.append(f"{k}={val}")
                macd_data = inds.get("macd")
                if isinstance(macd_data, dict):
                    hist = macd_data.get("histogram") or macd_data.get("hist")
                    if hist is not None:
                        parts.append(f"macd_hist={hist}")
            elif (
                "smc" in t_lower
                or "order_block" in t_lower
                or "fvg" in t_lower
                or "order_blocks" in data
                or "fvg_zones" in data
                or "sweep" in t_lower
            ):
                obs = data.get("order_blocks") or []
                if isinstance(obs, list) and obs:
                    parts.append(f"unmitigated_OBs={len(obs)}")
                    last_ob = obs[-1] if isinstance(obs[-1], dict) else {}
                    if last_ob.get("price_high") and last_ob.get("price_low"):
                        parts.append(f"nearest_OB=[{last_ob.get('price_low')}-{last_ob.get('price_high')}]")
                fvgs = data.get("fvg_zones") or []
                if isinstance(fvgs, list) and fvgs:
                    parts.append(f"unfilled_FVGs={len(fvgs)}")
                liq = data.get("liquidity_zones") or []
                if isinstance(liq, list) and liq:
                    parts.append(f"liquidity_zones={len(liq)}")
                if data.get("sweep_detected"):
                    parts.append(f"sweep={data.get('direction')}@{data.get('price')}")
            elif "structure" in t_lower or "breaks" in data or "structure_breaks" in data:
                breaks = data.get("breaks") or data.get("structure_breaks") or []
                if isinstance(breaks, list) and breaks:
                    last_b = breaks[-1] if isinstance(breaks[-1], dict) else {}
                    b_type = last_b.get("type") or last_b.get("event") or "break"
                    b_lvl = last_b.get("level") or last_b.get("price")
                    parts.append(f"last_break={b_type}@{b_lvl}" if b_lvl else f"last_break={b_type}")
            elif "fibonacci" in t_lower or "fib" in t_lower or "0.618" in str(data) or "0.5" in data:
                for fib_k in ("0.5", "0.618", "0.786", "0.382"):
                    if fib_k in data:
                        parts.append(f"fib_{fib_k}={data[fib_k]}")
            elif "cot" in t_lower or "retail" in t_lower or "sentiment" in t_lower:
                if "net_position" in data:
                    parts.append(f"cot_net={data['net_position']}")
                if "commercial_bias" in data:
                    parts.append(f"cot_bias={data['commercial_bias']}")
                if "long_pct" in data:
                    parts.append(f"retail_long_pct={data['long_pct']}")
            elif "fundamental" in t_lower or "brief" in t_lower or "currency_bias" in data or "macro_bias" in data:
                if "currency_bias" in data and isinstance(data["currency_bias"], dict):
                    bias_strs = []
                    for curr, b_val in data["currency_bias"].items():
                        if isinstance(b_val, dict):
                            b_text = b_val.get("bias", "neutral")
                            conf = b_val.get("confidence")
                            if conf is not None:
                                bias_strs.append(f"{curr}:{b_text}({conf})")
                            else:
                                bias_strs.append(f"{curr}:{b_text}")
                        elif isinstance(b_val, str):
                            bias_strs.append(f"{curr}:{b_val}")
                    if bias_strs:
                        parts.append(f"currencies=[{', '.join(bias_strs)}]")
                if "overall_risk_regime" in data and data["overall_risk_regime"]:
                    parts.append(f"risk_regime={data['overall_risk_regime']}")
                elif "risk_sentiment" in data and data["risk_sentiment"]:
                    parts.append(f"risk_sentiment={data['risk_sentiment']}")
                if "dxy_trend" in data and data["dxy_trend"]:
                    parts.append(f"dxy_trend={data['dxy_trend']}")
                elif "dxy_bias" in data and data["dxy_bias"]:
                    parts.append(f"dxy_bias={data['dxy_bias']}")
                if "confidence" in data and data["confidence"] is not None:
                    parts.append(f"confidence={data['confidence']}")
                if "age_hours" in data and data["age_hours"] is not None:
                    parts.append(f"age_hours={data['age_hours']}")
                if "top_themes" in data and isinstance(data["top_themes"], list) and data["top_themes"]:
                    themes_summary = "; ".join(str(t)[:40] for t in data["top_themes"][:3])
                    parts.append(f"themes=[{themes_summary}]")
            elif "dxy" in t_lower or "vix" in t_lower or "calendar" in t_lower:
                if "close" in data:
                    parts.append(f"latest_close={data['close']}")
                elif "latest" in data and isinstance(data["latest"], dict):
                    parts.append(f"latest={data['latest'].get('close')}")
                if "events" in data and isinstance(data["events"], list):
                    parts.append(f"events_count={len(data['events'])}")
            elif "price_history" in t_lower or "ohlcv" in t_lower or "recent_bars" in data:
                bars = data.get("recent_bars") or data.get("bars") or []
                if bars and isinstance(bars, list):
                    last_c = bars[-1].get("close") if isinstance(bars[-1], dict) else None
                    if last_c is not None:
                        parts.append(f"last_close={last_c}")
                total = data.get("total_bars_available") or len(bars)
                parts.append(f"total_bars={total}")
            elif "positions" in t_lower or "trades" in t_lower:
                if "ticket" in data:
                    parts.append(f"ticket={data.get('ticket')}")
                if "price_open" in data:
                    parts.append(f"open={data.get('price_open')}")

            if parts:
                return f"verified [{', '.join(parts)}] and incorporated into working analysis"
        elif isinstance(data, list) and data:
            return f"verified array({len(data)} items) and incorporated into working analysis"
    except Exception as exc:
        logger.debug("Result digest JSON summary fallback: %s", exc)
    return "data verified and incorporated into working analysis"


def is_clean_boundary(messages: List[Dict[str, Any]], i: int) -> bool:
    """Return True if index i does not separate an assistant tool call from its matching tool result."""
    if i <= 0 or i >= len(messages):
        return True
    msg = messages[i]
    if msg.get("role") == "tool":
        return False
    content = msg.get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return False

    emitted_ids = set()
    resolved_ids = set()
    has_generic_tool_calls = 0
    generic_tool_results = 0

    for m in messages[:i]:
        if m.get("role") == "assistant":
            tc_list = m.get("tool_calls")
            if tc_list and isinstance(tc_list, list):
                for tc in tc_list:
                    tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                    if tc_id:
                        emitted_ids.add(str(tc_id))
                    else:
                        has_generic_tool_calls += 1
            c = m.get("content")
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        b_id = b.get("id")
                        if b_id:
                            emitted_ids.add(str(b_id))
                        else:
                            has_generic_tool_calls += 1
        elif m.get("role") == "tool":
            tid = m.get("tool_call_id")
            if tid:
                resolved_ids.add(str(tid))
            else:
                generic_tool_results += 1
        else:
            c = m.get("content")
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        b_id = b.get("tool_use_id")
                        if b_id:
                            resolved_ids.add(str(b_id))
                        else:
                            generic_tool_results += 1

    unresolved = emitted_ids - resolved_ids
    if unresolved or (has_generic_tool_calls > generic_tool_results):
        return False

    return True


def snap_tool_boundary(messages: List[Dict[str, Any]], target_idx: int, min_idx: int, max_idx: int) -> int:
    """Snap cut point forward past orphan tool results or tool call pairs."""
    target_idx = max(min_idx, min(target_idx, max_idx))

    forward = target_idx
    while forward < max_idx and not is_clean_boundary(messages, forward):
        forward += 1
    if is_clean_boundary(messages, forward):
        return forward

    backward = target_idx
    while backward > min_idx and not is_clean_boundary(messages, backward):
        backward -= 1
    return backward


__all__ = [
    "DEFAULT_FAMILY_QUOTA",
    "FAMILY_QUOTAS",
    "TOOL_FAMILIES",
    "calculate_history_tokens",
    "check_tool_family_quota",
    "extract_decisive_state",
    "format_scoped_tool_call",
    "is_clean_boundary",
    "snap_tool_boundary",
]
