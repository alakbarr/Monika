# ==============================================================================
# File: analysis/tools/domain/doc_index_tool.py
# ==============================================================================

"""
Indexed System & UI Documentation Navigation Tool (`search_system_docs`).

Replaces multi-100KB raw reads on PRD.md / STRUCTURE.md / INDEX.md / openapi.json
with BM25-like heading-weighted section search, ID/EN stopword filtering, and
round-robin source diversity.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.paths import get_repo_root

logger = logging.getLogger("TradingAgent.Tools.DocIndex")

_DOC_SEARCH_STOPWORDS: frozenset[str] = frozenset(
    {
        # Indonesian
        "apa",
        "apakah",
        "ada",
        "adalah",
        "atau",
        "bagaimana",
        "bisa",
        "cara",
        "cari",
        "coba",
        "dan",
        "dari",
        "dengan",
        "di",
        "fitur",
        "ini",
        "itu",
        "jika",
        "kalau",
        "kami",
        "kamu",
        "ke",
        "kita",
        "mohon",
        "monika",
        "pada",
        "panel",
        "saja",
        "saya",
        "secara",
        "semua",
        "tolong",
        "untuk",
        "yang",
        # English
        "a",
        "an",
        "and",
        "are",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "of",
        "on",
        "or",
        "show",
        "tell",
        "that",
        "the",
        "this",
        "to",
        "what",
        "where",
        "which",
        "with",
    }
)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_./:-]{2,}")


class SearchSystemDocsInput(BaseModel):
    """Input schema for searching Monika's indexed architecture, API, and UI documentation."""

    query: str = Field(
        ..., description="Keywords or topic to locate (e.g. 'RiskGate drawdown', '/api/v1/config', 'theme')."
    )
    doc: Literal["all", "prd", "designs", "index", "structure", "openapi", "frontend"] = Field(
        "all",
        description="Target doc corpus: 'all', 'prd', 'designs', 'index', 'structure', 'openapi', or 'frontend'.",
    )
    max_sections: int = Field(5, ge=1, le=20, description="Maximum number of ranked sections to return.")


def _extract_query_terms(query: str) -> List[str]:
    raw_tokens = [tok.lower() for tok in _TOKEN_RE.findall(query or "")]
    filtered = [tok for tok in raw_tokens if tok not in _DOC_SEARCH_STOPWORDS]
    terms = filtered or raw_tokens
    seen: set[str] = set()
    unique: List[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def _score_markdown_sections(rel_path: str, text: str, terms: List[str]) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    raw_sections: List[tuple[str, int, int, str]] = []
    cur_heading = Path(rel_path).name
    cur_start = 1
    buf: List[str] = []

    def _flush(end_line: int) -> None:
        body = "\n".join(buf).strip()
        if not body and cur_heading == Path(rel_path).name:
            return
        raw_sections.append((cur_heading, cur_start, end_line, body))

    for idx, line in enumerate(lines, start=1):
        if line.lstrip().startswith(("#", "##", "###")) and buf:
            _flush(idx - 1)
            cur_heading = line.lstrip("# ").strip() or cur_heading
            cur_start = idx
            buf = [line]
        else:
            if line.lstrip().startswith(("#", "##", "###")) and not buf:
                cur_heading = line.lstrip("# ").strip() or cur_heading
                cur_start = idx
            buf.append(line)
    _flush(len(lines))

    if not raw_sections:
        return []
    path_low = rel_path.lower()
    heads_low = [h.lower() for h, _, _, _ in raw_sections]
    bodies_low = [b.lower() for _, _, _, b in raw_sections]
    from monika.core.native.rust_bridge import score_sections_utf8

    scores = score_sections_utf8(path_low, heads_low, bodies_low, terms)
    if scores is None:
        scores = []
        for head_low, body_low in zip(heads_low, bodies_low, strict=True):
            sc = 0.0
            for term in terms:
                if term in head_low:
                    sc += 3.0
                if term in path_low:
                    sc += 2.0
                hits = body_low.count(term)
                if hits > 0:
                    sc += min(3.0, 1.0 + 0.5 * hits)
            scores.append(round(sc, 2))
    sections: List[Dict[str, Any]] = []
    for (heading, start_l, end_l, body), sc in zip(raw_sections, scores, strict=True):
        if sc > 0.0:
            snippet = body[:900] + ("..." if len(body) > 900 else "")
            sections.append(
                {
                    "source": rel_path,
                    "heading": heading,
                    "start_line": start_l,
                    "end_line": end_l,
                    "score": round(sc, 2),
                    "snippet": snippet,
                }
            )
    return sections


def _score_flat_lines(rel_path: str, text: str, terms: List[str], *, chunk_size: int = 40) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    hits: List[Dict[str, Any]] = []
    for start_idx in range(0, len(lines), chunk_size):
        chunk = lines[start_idx : start_idx + chunk_size]
        block = "\n".join(chunk)
        block_low = block.lower()
        score = 0.0
        for term in terms:
            occ = block_low.count(term)
            if occ > 0:
                score += 1.5 + min(2.0, 0.4 * occ)
        if score > 0.0:
            hits.append(
                {
                    "source": rel_path,
                    "heading": f"{Path(rel_path).name} (lines {start_idx + 1}-{start_idx + len(chunk)})",
                    "start_line": start_idx + 1,
                    "end_line": start_idx + len(chunk),
                    "score": round(score, 2),
                    "snippet": block[:900] + ("..." if len(block) > 900 else ""),
                }
            )
    return hits


def _score_openapi(rel_path: str, raw_json: str, terms: List[str]) -> List[Dict[str, Any]]:
    try:
        spec = json.loads(raw_json)
    except Exception:
        return []
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict):
        return []
    hits: List[Dict[str, Any]] = []
    for api_path, ops in paths.items():
        if not isinstance(ops, dict):
            continue
        path_low = str(api_path).lower()
        for method, op in ops.items():
            if not isinstance(op, dict):
                continue
            summary = str(op.get("summary") or "")
            op_id = str(op.get("operationId") or "")
            tags = " ".join(str(t) for t in (op.get("tags") or []))
            haystack = f"{method} {api_path} {summary} {op_id} {tags}".lower()
            score = 0.0
            for term in terms:
                if term in path_low:
                    score += 3.0
                if term in summary.lower() or term in op_id.lower():
                    score += 2.5
                elif term in haystack:
                    score += 1.0
            if score > 0.0:
                hits.append(
                    {
                        "source": rel_path,
                        "heading": f"{str(method).upper()} {api_path}",
                        "start_line": 1,
                        "end_line": 1,
                        "score": round(score, 2),
                        "snippet": f"{summary} (operationId={op_id}, tags={tags})".strip(),
                    }
                )
    return hits


def _round_robin_diversify(by_source: Dict[str, List[Dict[str, Any]]], max_sections: int) -> List[Dict[str, Any]]:
    ordered_buckets: List[List[Dict[str, Any]]] = []
    for src_hits in by_source.values():
        sorted_hits = sorted(src_hits, key=lambda h: (-float(h["score"]), int(h["start_line"])))
        if sorted_hits:
            ordered_buckets.append(sorted_hits)
    ordered_buckets.sort(key=lambda b: -float(b[0]["score"]))

    picked: List[Dict[str, Any]] = []
    idx = 0
    while len(picked) < max_sections:
        added_any = False
        for bucket in ordered_buckets:
            if idx < len(bucket):
                picked.append(bucket[idx])
                added_any = True
                if len(picked) >= max_sections:
                    break
        if not added_any:
            break
        idx += 1
    return picked


def search_system_docs_impl(
    *,
    query: str,
    doc: str = "all",
    max_sections: int = 5,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Search indexed documentation and UI panels with heading weights and round-robin diversity."""
    terms = _extract_query_terms(query)
    if not terms:
        return {"status": "ERROR", "error": "Query must contain at least one searchable keyword.", "results": []}

    root = repo_root or get_repo_root()
    scope = (doc or "all").strip().lower()
    by_source: Dict[str, List[Dict[str, Any]]] = {}

    if scope in ("all", "prd"):
        prd = root / "PRD.md"
        if prd.is_file():
            by_source["PRD.md"] = _score_markdown_sections(
                "PRD.md", prd.read_text(encoding="utf-8", errors="replace"), terms
            )

    if scope in ("all", "designs"):
        sitemap = root / "docs" / "designs" / "SITEMAP.md"
        if sitemap.is_file():
            by_source["docs/designs/SITEMAP.md"] = _score_markdown_sections(
                "docs/designs/SITEMAP.md",
                sitemap.read_text(encoding="utf-8", errors="replace"),
                terms,
            )

    if scope in ("all", "structure"):
        struct = root / "STRUCTURE.md"
        if struct.is_file():
            by_source["STRUCTURE.md"] = _score_flat_lines(
                "STRUCTURE.md",
                struct.read_text(encoding="utf-8", errors="replace"),
                terms,
            )

    if scope in ("all", "index"):
        index_md = root / "INDEX.md"
        if index_md.is_file():
            by_source["INDEX.md"] = _score_flat_lines(
                "INDEX.md",
                index_md.read_text(encoding="utf-8", errors="replace"),
                terms,
                chunk_size=50,
            )

    if scope in ("all", "openapi"):
        openapi_path = root / "frontend" / "src" / "types" / "openapi.json"
        if openapi_path.is_file():
            by_source["frontend/src/types/openapi.json"] = _score_openapi(
                "frontend/src/types/openapi.json",
                openapi_path.read_text(encoding="utf-8", errors="replace"),
                terms,
            )

    if scope in ("all", "frontend"):
        panels_dir = root / "frontend" / "src" / "components" / "panels"
        if panels_dir.is_dir():
            fe_hits: List[Dict[str, Any]] = []
            for p_file in sorted(panels_dir.iterdir()):
                if not p_file.is_file() or p_file.suffix not in (".tsx", ".ts"):
                    continue
                rel = f"frontend/src/components/panels/{p_file.name}"
                text = p_file.read_text(encoding="utf-8", errors="replace")
                name_low = p_file.name.lower()
                text_low = text.lower()
                score = 0.0
                for term in terms:
                    if term in name_low:
                        score += 3.0
                    elif term in text_low:
                        score += 1.0 + min(1.5, 0.2 * text_low.count(term))
                if score > 0.0:
                    preview = "\n".join(text.splitlines()[:20])[:600]
                    fe_hits.append(
                        {
                            "source": rel,
                            "heading": f"UI Panel: {p_file.stem}",
                            "start_line": 1,
                            "end_line": min(20, len(text.splitlines())),
                            "score": round(score, 2),
                            "snippet": preview,
                        }
                    )
            by_source["frontend/src/components/panels"] = fe_hits

    ranked = _round_robin_diversify(by_source, max_sections=max_sections)
    return {
        "status": "SUCCESS",
        "query": query,
        "terms": terms,
        "doc_scope": scope,
        "count": len(ranked),
        "results": ranked,
        "tip": "Call read_file(path=hit['source'], offset=hit['start_line'], limit=80) to inspect full details.",
    }


@unified_tool_registry.register(
    name="search_system_docs",
    category="SEARCH",
    input_model=SearchSystemDocsInput,
    parallel_safe=True,
)
async def handle_search_system_docs(
    params: SearchSystemDocsInput,
    context: Optional[Any] = None,
) -> str:
    """Search Monika architecture docs, design sitemap, AST index, OpenAPI spec, and UI panels."""
    res = search_system_docs_impl(
        query=params.query,
        doc=params.doc,
        max_sections=params.max_sections,
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


__all__ = [
    "SearchSystemDocsInput",
    "handle_search_system_docs",
    "search_system_docs_impl",
]
