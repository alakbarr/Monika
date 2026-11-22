"""Resilient JSON extraction and progressive repair from raw LLM responses."""

import json
import re
from typing import Optional


def _py_literal_safe(s: str) -> str:
    s = re.sub(r",\s*(?=[\}\]])", "", s)
    out, in_str, escape = [], False, False
    i = 0
    while i < len(s):
        ch = s[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        for lit, repl in (("True", "true"), ("False", "false"), ("None", "null")):
            if s.startswith(lit, i):
                before = s[i - 1] if i > 0 else ""
                after = s[i + len(lit)] if i + len(lit) < len(s) else ""
                if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                    out.append(repl)
                    i += len(lit)
                    break
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _repair_containers(s: str) -> Optional[dict]:
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch in ("{", "["):
                stack.append(ch)
            elif ch in ("}", "]"):
                if stack:
                    top = stack[-1]
                    if (ch == "}" and top == "{") or (ch == "]" and top == "["):
                        stack.pop()

    rep = s.rstrip()
    if in_str:
        rep += '"'
    rep = re.sub(r",\s*$", "", rep)
    if re.search(r":\s*$", rep):
        rep += "null"
    for d in reversed(stack):
        rep += "}" if d == "{" else "]"
    try:
        r = json.loads(rep, strict=False)
        if isinstance(r, dict):
            if not r and len(s) > 100:
                return None
            return r
        if isinstance(r, list):
            return {"items": r}
    except Exception:
        return None
    return None


def extract_and_parse_json(text: str) -> Optional[dict]:
    """
    Robust extraction and parsing of JSON from LLM responses.
    Handles raw JSON dicts/arrays, markdown fences, thought blocks, and truncated containers.
    """
    if not text or not isinstance(text, str):
        return None

    clean = text.strip()
    clean = re.sub(r"<(?:think|thought)>[\s\S]*?</(?:think|thought)>", "", clean, flags=re.IGNORECASE).strip()

    try:
        res = json.loads(clean, strict=False)
        if isinstance(res, dict):
            return res
        if isinstance(res, list):
            return {"items": res}
    except json.JSONDecodeError, ValueError:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")

    md_matches = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", clean, flags=re.IGNORECASE)
    for block in md_matches:
        try:
            res = json.loads(block.strip(), strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            b_clean = block.strip()
            sb = b_clean.find("{")
            if sb != -1:
                try:
                    obj, _ = json.JSONDecoder(strict=False).raw_decode(b_clean[sb:])
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            continue

    decoder = json.JSONDecoder(strict=False)

    start_brace = clean.find("{")
    if start_brace != -1:
        try:
            obj, _ = decoder.raw_decode(clean[start_brace:])
            if isinstance(obj, dict):
                return obj
            if isinstance(obj, list):
                return {"items": obj}
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

    start_bracket = clean.find("[")
    if start_bracket != -1:
        try:
            obj, _ = decoder.raw_decode(clean[start_bracket:])
            if isinstance(obj, list):
                return {"items": obj}
            if isinstance(obj, dict):
                return obj
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

    for candidate in (clean, _py_literal_safe(clean)):
        try:
            res = json.loads(candidate, strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
        for opener, wrap in (("{", "dict"), ("[", "list")):
            idx = candidate.find(opener)
            if idx == -1:
                continue
            try:
                obj, _ = decoder.raw_decode(candidate[idx:])
                if wrap == "dict" and isinstance(obj, dict):
                    return obj
                if wrap == "list" and isinstance(obj, list):
                    return {"items": obj}
                if isinstance(obj, dict):
                    return obj
                if isinstance(obj, list):
                    return {"items": obj}
            except Exception:
                continue

    end_brace = clean.rfind("}")
    if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
        try:
            res = json.loads(clean[start_brace : end_brace + 1], strict=False)
            if isinstance(res, dict):
                return res
        except json.JSONDecodeError, ValueError:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")
    end_bracket = clean.rfind("]")
    if start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
        try:
            res = json.loads(clean[start_bracket : end_bracket + 1], strict=False)
            if isinstance(res, list):
                return {"items": res}
        except json.JSONDecodeError, ValueError:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

    try:
        repaired = re.sub(r':\s*""', r': "', clean)
        repaired = re.sub(r'""(\s*[,\]\}])', r'"\1', repaired)
        repaired = re.sub(r'""+', r"\"", repaired)

        try:
            res = json.loads(repaired, strict=False)
            if isinstance(res, dict):
                return res
            if isinstance(res, list):
                return {"items": res}
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

        sb = repaired.find("{")
        if sb != -1:
            try:
                obj, _ = decoder.raw_decode(repaired[sb:])
                if isinstance(obj, dict):
                    return obj
                if isinstance(obj, list):
                    return {"items": obj}
            except Exception:
                import logging as _logging

                _logging.getLogger("monika.suppressed").debug("suppressed")
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")

    try:
        clean_stripped = re.sub(r"^```(?:json)?\s*", "", clean, flags=re.IGNORECASE).strip()
        clean_stripped = re.sub(r"\s*```$", "", clean_stripped, flags=re.IGNORECASE).strip()

        sb = clean_stripped.find("{")
        sbr = clean_stripped.find("[")
        start_idx = -1
        if sb != -1 and sbr != -1:
            start_idx = min(sb, sbr)
        elif sb != -1:
            start_idx = sb
        elif sbr != -1:
            start_idx = sbr

        if start_idx != -1:
            candidate = clean_stripped[start_idx:]
            repaired_candidate = _repair_containers(candidate)
            if repaired_candidate is not None:
                return repaired_candidate

            lines = candidate.splitlines()
            if len(lines) > 1:
                trim_limit = min(15, len(lines) - 1)
                for _ in range(trim_limit):
                    lines.pop()
                    trimmed = "\n".join(lines)
                    r = _repair_containers(trimmed)
                    if r is not None:
                        return r
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")

    return None


__all__ = ["extract_and_parse_json"]
