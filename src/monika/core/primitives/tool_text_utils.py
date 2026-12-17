"""Pure stateless XML parameter parser and unknown-tool error formatter utilities."""

from __future__ import annotations

import difflib
import json
import re
from typing import Any, Dict, Iterable, List, Optional


def parse_xml_parameters(text: str) -> Optional[Dict[str, Any]]:
    """Parse XML parameter tags into a dictionary."""
    if not isinstance(text, str):
        return None
    lower_text = text.lower()
    if "<parameter" not in lower_text and "<arg" not in lower_text:
        return None

    pattern = re.compile(
        r'<(?:parameter|arg)(?:\s+name=["\']?([^"\'\s>]+)["\']?|=\s*["\']?([^"\'\s>]+)["\']?)\s*>(.*?)(?:</(?:parameter|arg)>|(?=<(?:parameter|arg))|$)',
        re.DOTALL | re.IGNORECASE,
    )
    matches = pattern.findall(text)
    if not matches:
        return None
    res: Dict[str, Any] = {}
    for k1, k2, val in matches:
        key = (k1 or k2).strip()
        v_str = val.strip()
        try:
            res[key] = json.loads(v_str)
        except Exception:
            if v_str.lower() == "true":
                res[key] = True
            elif v_str.lower() == "false":
                res[key] = False
            elif v_str.lower() in ("null", "none"):
                res[key] = None
            else:
                res[key] = v_str
    return res


def format_unknown_tool_error(tool_name: str, registered_names: Iterable[str]) -> Dict[str, Any]:
    """Build actionable UnknownToolError payload with top-3 fuzzy suggestions."""
    clean_req = (tool_name or "").strip().lower()
    candidates = sorted({str(n).strip() for n in registered_names if str(n).strip()})
    matches: List[str] = difflib.get_close_matches(clean_req, candidates, n=3, cutoff=0.45)
    hint_sugg = f" Closest tools: {matches}." if matches else ""
    directive = (
        "[SELF-DIAGNOSIS | Class=UNKNOWN_OR_UNMOUNTED_TOOL] "
        f"Tool '{tool_name}' is not mounted or unknown.{hint_sugg} "
        "Call 'tool_search' or 'describe_tool' to load deferred tools, or 'monika_api(action=\"discover\")' "
        "for REST endpoints."
    )
    return {
        "error": f"Unknown tool: '{tool_name}'. Please call one of the valid registered tools.{hint_sugg}",
        "tool": tool_name,
        "error_type": "UnknownToolError",
        "suggestions": matches,
        "suggested_action": "Call tool_search / describe_tool / monika_api(action='discover').",
        "diagnostic_directive": directive,
    }


__all__ = ["format_unknown_tool_error", "parse_xml_parameters"]
