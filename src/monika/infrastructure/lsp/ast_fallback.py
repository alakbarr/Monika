# ==============================================================================
# File: infrastructure/lsp/ast_fallback.py
# ==============================================================================

"""Pure Python AST fallback and bounded workspace symbol search for LSP queries."""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any, Dict, List

from monika.infrastructure.lsp.models import (
    LspQueryResult,
    _PRUNE_DIRS,
    path_to_uri,
    read_bounded_text,
    validate_workspace_file,
)


def search_workspace_for_symbol(
    workspace_root: Path,
    symbol_name: str,
    max_results: int = 5,
) -> List[Dict[str, Any]]:
    """Fast file search across workspace src/ for symbol definition without following symlinks."""
    results: List[Dict[str, Any]] = []
    src_dir = workspace_root / "src"
    if not src_dir.is_dir() or src_dir.is_symlink():
        return results

    pattern_fn = f"def {symbol_name}("
    pattern_cls = f"class {symbol_name}"

    for root, dirs, files in os.walk(src_dir, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _PRUNE_DIRS and not (Path(root) / d).is_symlink()]
        for f in files:
            if not f.endswith(".py"):
                continue
            file_p = Path(root) / f
            if file_p.is_symlink():
                continue
            try:
                safe_p = validate_workspace_file(file_p, workspace_root)
                txt = read_bounded_text(safe_p)
                if pattern_fn in txt or pattern_cls in txt:
                    for l_num, line_str in enumerate(txt.splitlines(), start=1):
                        if pattern_fn in line_str or pattern_cls in line_str:
                            results.append(
                                {
                                    "uri": path_to_uri(safe_p),
                                    "path": str(safe_p),
                                    "start_line": l_num,
                                    "start_character": 1,
                                    "end_line": l_num,
                                    "end_character": len(line_str),
                                }
                            )
                            if len(results) >= max_results:
                                return results
            except Exception:
                continue
    return results


def query_python_ast_fallback(
    workspace_root: Path,
    allow_temp_dir: bool,
    operation: str,
    file_path: Path,
    line: int,
    character: int,
) -> LspQueryResult:
    """Pure Python AST fallback for code intelligence."""
    try:
        safe_path = validate_workspace_file(file_path, workspace_root, allow_temp_dir=allow_temp_dir)
        content = read_bounded_text(safe_path)
        tree = ast.parse(content, filename=str(safe_path))
        lines = content.splitlines()
    except Exception as e:
        return LspQueryResult(
            status="error",
            operation=operation,
            server="python-ast-fallback",
            error=f"Failed to parse Python AST: {e}",
        )

    target_symbol = ""
    if 1 <= line <= len(lines):
        line_str = lines[line - 1]
        col = max(0, min(character - 1, len(line_str)))
        start = col
        while start > 0 and (line_str[start - 1].isalnum() or line_str[start - 1] == "_"):
            start -= 1
        end = col
        while end < len(line_str) and (line_str[end].isalnum() or line_str[end] == "_"):
            end += 1
        target_symbol = line_str[start:end]

    if operation == "hover":
        hover_info = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name == target_symbol or getattr(node, "lineno", 0) == line:
                    doc = ast.get_docstring(node) or "No docstring provided."
                    kind = (
                        "class"
                        if isinstance(node, ast.ClassDef)
                        else ("async def" if isinstance(node, ast.AsyncFunctionDef) else "def")
                    )
                    sig = f"{kind} {node.name}(...)"
                    hover_info.append(f"```python\n{sig}\n```\n{doc}")

        text = "\n\n---\n\n".join(hover_info) if hover_info else f"Symbol: `{target_symbol}`"
        return LspQueryResult(
            status="ok",
            operation=operation,
            server="python-ast-fallback",
            hover_text=text,
            details={"symbol": target_symbol, "mode": "ast"},
        )

    if operation in ("goToDefinition", "goToImplementation"):
        locations = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name == target_symbol:
                    locations.append(
                        {
                            "uri": path_to_uri(safe_path),
                            "path": str(safe_path),
                            "start_line": node.lineno,
                            "start_character": node.col_offset + 1,
                            "end_line": getattr(node, "end_lineno", node.lineno),
                            "end_character": getattr(node, "end_col_offset", node.col_offset) + 1,
                        }
                    )

        if not locations and target_symbol:
            locations.extend(search_workspace_for_symbol(workspace_root, target_symbol))

        return LspQueryResult(
            status="ok",
            operation=operation,
            server="python-ast-fallback",
            locations=locations,
            details={"symbol": target_symbol, "found": len(locations)},
        )

    if operation == "findReferences":
        locations = []
        if target_symbol:
            for idx, ln in enumerate(lines, start=1):
                col_idx = 0
                while True:
                    found_col = ln.find(target_symbol, col_idx)
                    if found_col == -1:
                        break
                    before_ok = found_col == 0 or not (ln[found_col - 1].isalnum() or ln[found_col - 1] == "_")
                    after_idx = found_col + len(target_symbol)
                    after_ok = after_idx == len(ln) or not (ln[after_idx].isalnum() or ln[after_idx] == "_")
                    if before_ok and after_ok:
                        locations.append(
                            {
                                "uri": path_to_uri(safe_path),
                                "path": str(safe_path),
                                "start_line": idx,
                                "start_character": found_col + 1,
                                "end_line": idx,
                                "end_character": after_idx + 1,
                            }
                        )
                    col_idx = after_idx

        return LspQueryResult(
            status="ok",
            operation=operation,
            server="python-ast-fallback",
            locations=locations,
            details={"symbol": target_symbol, "found": len(locations)},
        )

    return LspQueryResult(
        status="error",
        operation=operation,
        server="python-ast-fallback",
        error=f"Operation '{operation}' not supported by AST fallback.",
    )


__all__ = ["query_python_ast_fallback", "search_workspace_for_symbol"]
