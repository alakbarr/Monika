"""Deterministic surgical JSON-patch reconciliation helpers for NewsDigest."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import difflib
import json
import re
from typing import Optional

from monika.application.analysis.prefetch.news_digest.helpers import (
    _flag_ungrounded_numbers,
    _sanitize_ungrounded_tokens,
)

_PROTECTED_FENCE_RE = re.compile(r"```(?:digest_metadata|digest_delta)\b.*?```", re.DOTALL)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.DOTALL | re.IGNORECASE)
_HEADING_PREFIXES = ("###", "**[", "[PRICED-IN SUMMARY]")


@dataclass(frozen=True)
class PatchApplicationResult:
    """Outcome of applying surgical JSON patches or legacy full-digest reconciliation."""

    patched_body: Optional[str]
    reconciled_text: Optional[str]
    applied_count: int
    total_edits: int
    resolved_contradiction_indices: tuple[int, ...]
    applied_sections: tuple[str, ...]
    has_json_payload: bool
    used_legacy_full_text: bool
    summary: str
    reason: str


def protected_line_indices(lines: Sequence[str]) -> set[int]:
    """Return 0-based line indices inside immutable ``digest_metadata`` / ``digest_delta`` fences."""
    protected: set[int] = set()
    in_protected = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not in_protected and stripped.startswith(("```digest_metadata", "```digest_delta")):
            in_protected = True
            protected.add(idx)
        elif in_protected:
            protected.add(idx)
            if stripped == "```":
                in_protected = False
    return protected


def normalize_with_span_map(text: str) -> tuple[str, list[int]]:
    """Normalize markdown emphasis/whitespace while mapping normalized chars to original indices."""
    norm_chars: list[str] = []
    orig_indices: list[int] = []
    in_ws = False
    for idx, ch in enumerate(text):
        if ch in ("*", "_", "`"):
            continue
        if ch.isspace():
            if norm_chars and not in_ws:
                norm_chars.append(" ")
                orig_indices.append(idx)
                in_ws = True
            continue
        in_ws = False
        norm_chars.append(ch.lower())
        orig_indices.append(idx)
    if norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        orig_indices.pop()
    return "".join(norm_chars), orig_indices


def replace_normalized_span(target_line: str, find_str: str, replace_str: str) -> Optional[str]:
    """Replace only the unique matching sentence/span inside ``target_line``, preserving neighbors."""
    exact_count = target_line.count(find_str) if find_str else 0
    if not find_str or exact_count > 1:
        return None
    norm_line, orig_map = normalize_with_span_map(target_line)
    norm_find, _ = normalize_with_span_map(find_str)
    if not norm_find:
        return None
    pos = norm_line.find(norm_find)
    if pos == -1 or norm_line.find(norm_find, pos + 1) != -1:
        return None
    if exact_count == 1:
        return target_line.replace(find_str, replace_str, 1)
    if len(norm_find) < 8:
        return None
    orig_start = orig_map[pos]
    orig_end = orig_map[pos + len(norm_find) - 1] + 1
    while orig_start > 0 and target_line[orig_start - 1] in ("*", "_", "`"):
        orig_start -= 1
    while orig_end < len(target_line) and target_line[orig_end] in ("*", "_", "`"):
        orig_end += 1
    return target_line[:orig_start] + replace_str + target_line[orig_end:]


def extract_json_payload(raw: str) -> Optional[dict[str, object]]:
    """Extract the first valid JSON object from fenced or raw LLM output."""
    text = raw.strip()
    candidates: list[str] = [m.group(1) for m in _JSON_FENCE_RE.finditer(text)]
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch == "{":
            try:
                _, end_idx = decoder.raw_decode(text, idx)
                candidates.append(text[idx:end_idx])
            except ValueError:
                continue
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    return None


def find_section_line_range(lines: Sequence[str], section_hint: str) -> tuple[int, int]:
    """Locate 0-based ``[start, end)`` line slice matching a digest section heading."""
    hint_norm, _ = normalize_with_span_map(section_hint)
    if not hint_norm:
        return 0, len(lines)
    headings: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(_HEADING_PREFIXES):
            h_norm, _ = normalize_with_span_map(stripped.lstrip("#").strip())
            headings.append((idx, h_norm))

    best_pos = -1
    best_score = 0.0
    for pos, (_, h_norm) in enumerate(headings):
        score = (
            1.0
            if (hint_norm in h_norm or h_norm in hint_norm)
            else difflib.SequenceMatcher(None, hint_norm, h_norm).ratio()
        )
        if score > best_score and score >= 0.55:
            best_score = score
            best_pos = pos
    if best_pos == -1:
        return 0, len(lines)
    start_line = headings[best_pos][0]
    end_line = headings[best_pos + 1][0] if best_pos + 1 < len(headings) else len(lines)
    return start_line, end_line


def build_numbered_editable_digest(
    digest_text: str,
    *,
    section_hints: Sequence[str] = (),
) -> str:
    """Format editable digest lines with ``[L###]`` markers, omitting immutable metadata blocks."""
    lines = digest_text.splitlines()
    protected = protected_line_indices(lines)
    allowed_indices: Optional[set[int]] = None
    if section_hints:
        scoped: set[int] = set()
        for hint in section_hints:
            s_start, s_end = find_section_line_range(lines, hint)
            if (s_start, s_end) != (0, len(lines)):
                scoped.update(range(s_start, s_end))
        if scoped:
            allowed_indices = scoped

    out: list[str] = []
    emitted_prot_note = False
    for idx, line in enumerate(lines):
        if idx in protected:
            if not emitted_prot_note and allowed_indices is None:
                out.append("[PROTECTED METADATA BLOCK OMITTED — DO NOT EDIT]")
                emitted_prot_note = True
            continue
        emitted_prot_note = False
        if allowed_indices is not None and idx not in allowed_indices:
            continue
        if line.strip():
            out.append(f"[L{idx + 1:03d}] {line}")
    return "\n".join(out)


def _parse_line_index(raw_line_id: object, total_lines: int) -> Optional[int]:
    if isinstance(raw_line_id, int) and not isinstance(raw_line_id, bool):
        idx = raw_line_id - 1
        return idx if 0 <= idx < total_lines else None
    if isinstance(raw_line_id, str):
        match = re.search(r"(\d+)", raw_line_id)
        if match:
            idx = int(match.group(1)) - 1
            return idx if 0 <= idx < total_lines else None
    return None


def _apply_single_line_edit(
    *,
    orig_lines: Sequence[str],
    line_slots: dict[int, str],
    protected: set[int],
    line_idx: Optional[int],
    section_hint: str,
    find_str: str,
    replace_str: str,
) -> tuple[bool, str]:
    """Attempt line-ID (Tier 1) then section-scoped span replacement (Tier 2)."""
    total = len(orig_lines)
    if line_idx is not None:
        if line_idx in protected:
            return False, f"protected_line_L{line_idx + 1}"
        if find_str:
            for probe in (line_idx, line_idx - 1, line_idx + 1, line_idx - 2, line_idx + 2):
                if 0 <= probe < total and probe not in protected:
                    cand = line_slots[probe]
                    replaced = replace_normalized_span(cand, find_str, replace_str)
                    if (
                        replaced is not None
                        and len(replace_str) >= 0.35 * len(find_str)
                        and len(replaced) >= 0.45 * len(cand)
                    ):
                        line_slots[probe] = replaced
                        return True, "ok"
            target_line = line_slots[line_idx]
            nf, _ = normalize_with_span_map(find_str)
            nt, _ = normalize_with_span_map(target_line)
            sim = difflib.SequenceMatcher(None, nf, nt).ratio()
            if sim >= 0.80 and len(nf) >= 0.75 * len(nt) and len(replace_str) >= 0.45 * len(target_line):
                line_slots[line_idx] = replace_str
                return True, "ok"
        else:
            target_line = line_slots[line_idx]
            if target_line.strip() and len(replace_str) >= 0.50 * len(target_line):
                line_slots[line_idx] = replace_str
                return True, "ok"

    if find_str and len(find_str) >= 12:
        sec_start, sec_end = find_section_line_range(orig_lines, section_hint)
        search_ranges = [(sec_start, sec_end)]
        if (sec_start, sec_end) != (0, total):
            search_ranges.append((0, total))
        for r_start, r_end in search_ranges:
            hits: list[tuple[int, str]] = []
            for idx in range(r_start, r_end):
                if idx in protected:
                    continue
                replaced = replace_normalized_span(line_slots[idx], find_str, replace_str)
                if replaced is not None:
                    hits.append((idx, replaced))
            if len(hits) == 1:
                hit_i, new_line = hits[0]
                if len(replace_str) >= 0.35 * len(find_str) and len(new_line) >= 0.45 * len(line_slots[hit_i]):
                    line_slots[hit_i] = new_line
                    return True, "ok"
            elif len(hits) > 1:
                return False, "ambiguous_match"
    return False, f"unmatched({section_hint or 'doc'})"


def apply_surgical_digest_patches(
    digest_text: str,
    raw_llm_output: object,
    *,
    material_count: int = 1,
) -> PatchApplicationResult:
    """Apply structured JSON patch edits or accept legacy full-digest ``[RECONCILED: ...]`` output."""
    if not raw_llm_output or not isinstance(raw_llm_output, str):
        return PatchApplicationResult(None, None, 0, 0, (), (), False, False, "", "empty_or_non_string")

    payload = extract_json_payload(raw_llm_output)
    if payload is not None and isinstance(raw_edits := payload.get("edits"), list):
        if not raw_edits:
            return PatchApplicationResult(None, None, 0, 0, (), (), True, False, "", "json_patch_empty_edits")

        orig_lines = digest_text.splitlines()
        line_slots: dict[int, str] = dict(enumerate(orig_lines))
        protected = protected_line_indices(orig_lines)
        applied_count = 0
        resolved_indices: list[int] = []
        applied_sections: list[str] = []
        rejected: list[str] = []
        deferred_ml: list[tuple[str, str, Optional[int], str]] = []

        for edit in raw_edits:
            if not isinstance(edit, dict):
                rejected.append("non_dict_edit")
                continue
            find_str = str(edit.get("find") or "").strip()
            replace_str = str(edit.get("replace") or "").strip()
            section_hint = str(edit.get("section") or "").strip()
            c_idx_raw = edit.get("contradiction_index")
            c_idx = (
                c_idx_raw if isinstance(c_idx_raw, int) and not isinstance(c_idx_raw, bool) and c_idx_raw >= 1 else None
            )
            if not replace_str or (find_str and find_str == replace_str):
                rejected.append("empty_or_noop")
                continue

            ungrounded = _flag_ungrounded_numbers(replace_str, digest_text)
            if ungrounded:
                replace_str = _sanitize_ungrounded_tokens(replace_str, ungrounded)

            if "\n" in find_str and len(find_str) >= 20:
                deferred_ml.append((find_str, replace_str, c_idx, section_hint))
                continue

            ok, note = _apply_single_line_edit(
                orig_lines=orig_lines,
                line_slots=line_slots,
                protected=protected,
                line_idx=_parse_line_index(edit.get("line_id"), len(orig_lines)),
                section_hint=section_hint,
                find_str=find_str,
                replace_str=replace_str,
            )
            if ok:
                applied_count += 1
                if c_idx is not None:
                    resolved_indices.append(c_idx)
                if section_hint:
                    applied_sections.append(section_hint)
            else:
                rejected.append(note)

        patched = "\n".join(line_slots[i] for i in range(len(orig_lines)))
        for find_ml, repl_ml, c_idx, section_hint in deferred_ml:
            in_prot = any(find_ml in m.group(0) for m in _PROTECTED_FENCE_RE.finditer(patched))
            if not in_prot and patched.count(find_ml) == 1 and len(repl_ml) >= 0.35 * len(find_ml):
                patched = patched.replace(find_ml, repl_ml, 1)
                applied_count += 1
                if c_idx is not None:
                    resolved_indices.append(c_idx)
                if section_hint:
                    applied_sections.append(section_hint)
            else:
                rejected.append("unmatched_multiline")

        if applied_count == 0:
            return PatchApplicationResult(
                None,
                None,
                0,
                len(raw_edits),
                (),
                (),
                True,
                False,
                "",
                f"json_patch_zero_applied({','.join(rejected[:4])})",
            )

        orig_prot = [m.group(0) for m in _PROTECTED_FENCE_RE.finditer(digest_text)]
        new_prot = [m.group(0) for m in _PROTECTED_FENCE_RE.finditer(patched)]
        if orig_prot != new_prot:
            return PatchApplicationResult(
                None, None, 0, len(raw_edits), (), (), True, False, "", "protected_metadata_mutated"
            )
        if len(patched) < 0.85 * len(digest_text) or len(patched) > 1.35 * len(digest_text):
            return PatchApplicationResult(
                None,
                None,
                0,
                len(raw_edits),
                (),
                (),
                True,
                False,
                "",
                f"patched_length_out_of_bounds({len(patched)}/{len(digest_text)})",
            )

        summary = str(payload.get("summary") or "").strip()
        suffix = f" — {summary}" if summary else ""
        resolved_count = max(applied_count, len(set(resolved_indices))) if resolved_indices else applied_count
        marker = f"[RECONCILED: {resolved_count} material contradictions resolved{suffix}]"
        return PatchApplicationResult(
            patched_body=patched,
            reconciled_text=f"{patched}\n\n{marker}",
            applied_count=applied_count,
            total_edits=len(raw_edits),
            resolved_contradiction_indices=tuple(sorted(set(resolved_indices))),
            applied_sections=tuple(applied_sections),
            has_json_payload=True,
            used_legacy_full_text=False,
            summary=summary,
            reason=f"json_patch_applied({applied_count}/{len(raw_edits)})",
        )

    has_marker = "[RECONCILED:" in raw_llm_output
    min_len = int(0.85 * len(digest_text))
    if has_marker and len(raw_llm_output) >= min_len:
        return PatchApplicationResult(
            raw_llm_output,
            raw_llm_output,
            max(1, material_count),
            1,
            tuple(range(1, max(1, material_count) + 1)),
            (),
            False,
            True,
            "",
            "legacy_full_digest_ok",
        )

    reasons: list[str] = []
    if not has_marker:
        reasons.append("missing_marker")
    if len(raw_llm_output) < min_len:
        pct = (len(raw_llm_output) / max(1, len(digest_text))) * 100.0
        reasons.append(f"truncated_len({len(raw_llm_output)}/{len(digest_text)}={pct:.1f}%<85%)")
    return PatchApplicationResult(None, None, 0, 0, (), (), False, False, "", "+".join(reasons))


def select_unresolved_contradictions(
    indexed_material: Sequence[tuple[int, dict[str, str]]],
    result: PatchApplicationResult,
) -> list[tuple[int, dict[str, str]]]:
    """Identify 1-based material contradictions not yet resolved by a patch pass."""
    if result.applied_count == 0:
        return list(indexed_material)
    if result.resolved_contradiction_indices:
        resolved_set = set(result.resolved_contradiction_indices)
        return [(idx, item) for idx, item in indexed_material if idx not in resolved_set]
    applied_sec_norms = [s.strip().lower() for s in result.applied_sections if s.strip()]
    unresolved: list[tuple[int, dict[str, str]]] = []
    for idx, item in indexed_material:
        sec_a = str(item.get("section_a") or "").strip().lower()
        sec_b = str(item.get("section_b") or "").strip().lower()
        matched = any(
            (s in sec_a or sec_a in s) or (s in sec_b or sec_b in s) for s in applied_sec_norms if sec_a or sec_b
        )
        if not matched:
            unresolved.append((idx, item))
    return unresolved


def format_currency_signal_anchor(currency: str, currency_signals: str) -> str:
    """Format the quantitative signal anchor snippet for ``currency`` when present in ``currency_signals``."""
    anchor_row = next(
        (ln.strip() for ln in currency_signals.splitlines() if ln.strip().startswith(f"| {currency} |")),
        "",
    )
    if not anchor_row:
        return ""
    return (
        f"Quantitative Signal Anchor: {anchor_row} "
        "(Align Current Bias with this table, or explicitly explain why dominant "
        "high-conviction catalysts outweigh mixed aggregate counts.)\n"
    )
