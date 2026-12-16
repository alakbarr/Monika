# ==============================================================================
# File: analysis/tools/domain/file_tools.py
# ==============================================================================

"""
Universal Filesystem Domain Tools.
Institutional-grade precision file inspection, safe writing, and fuzzy patching.

Tools registered:
  - read_file: Reads file content with 1-indexed line numbers and records read hash.
  - write_file: Writes file under stale-overwrite protection and AST/syntax validation.
  - patch: Applies targeted replacement using 9-stage fuzzy matching and syntax linting.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
import threading
from typing import Any, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.file_patch_engine import FilePatchEngine
from monika.application.analysis.tools.session_scope import (
    DEFAULT_TOOL_SESSION_ID,
    get_or_create_session_slot,
    resolve_tool_session_id,
    resolve_workspace_path,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.FileTools")

# Default singleton engine instance preserved for backward compatibility
_FILE_PATCH_ENGINE = FilePatchEngine()
_SESSION_FILE_PATCH_ENGINES: OrderedDict[str, FilePatchEngine] = OrderedDict(
    [(DEFAULT_TOOL_SESSION_ID, _FILE_PATCH_ENGINE)]
)
_FILE_PATCH_ENGINE_LOCK = threading.Lock()


def get_file_patch_engine(session_id: Optional[str] = None, context: Any = None) -> FilePatchEngine:
    """Return the FilePatchEngine scoped to the active or explicit session."""
    sid = resolve_tool_session_id(context=context, session_id=session_id)
    return get_or_create_session_slot(
        _SESSION_FILE_PATCH_ENGINES,
        _FILE_PATCH_ENGINE,
        FilePatchEngine,
        session_id=sid,
        lock=_FILE_PATCH_ENGINE_LOCK,
    )


class ReadFileInput(BaseModel):
    """Input parameters for reading file content."""

    path: str = Field(..., description="Path to the file to read (relative to workspace or absolute).")
    offset: int = Field(1, ge=1, description="1-indexed line number to start reading from (default 1).")
    limit: int = Field(2000, ge=1, le=10000, description="Maximum number of lines to return (default 2000).")
    max_chars: int = Field(
        12000,
        ge=200,
        le=100000,
        description="Maximum character budget before paginated truncation (default 12000).",
    )


class WriteFileInput(BaseModel):
    """Input parameters for writing or creating a file."""

    path: str = Field(
        ..., description="Path to the file to write. Will be created along with parent directories if not existing."
    )
    content: str = Field(..., description="Full text content to write into the file.")
    allow_overwrite: bool = Field(
        False, description="Must be set to True if intentionally overwriting an existing file larger than 100 lines."
    )


class PatchFileInput(BaseModel):
    """Input parameters for fuzzy patching a file."""

    path: str = Field(..., description="Path to the file to patch.")
    old_string: str = Field(..., description="The exact or near-exact string/block to be replaced in the target file.")
    new_string: str = Field(..., description="The replacement string/block to insert.")
    replace_all: bool = Field(
        False, description="If True, replaces all occurrences of old_string. If False, replaces only the first match."
    )


@unified_tool_registry.register(
    name="read_file",
    category="FILESYSTEM",
    input_model=ReadFileInput,
    parallel_safe=True,
)
async def handle_read_file(
    params: ReadFileInput,
    context: Optional[Any] = None,
) -> str:
    """Read file content with line numbers under stale-overwrite tracking."""
    engine = get_file_patch_engine(context=context)
    target_path = resolve_workspace_path(params.path, context=context)
    success, result = await asyncio.to_thread(
        engine.read_file,
        path=target_path,
        offset=params.offset,
        limit=params.limit,
        max_chars=params.max_chars,
    )
    return result


@unified_tool_registry.register(
    name="write_file",
    category="FILESYSTEM",
    input_model=WriteFileInput,
)
async def handle_write_file(
    params: WriteFileInput,
    context: Optional[Any] = None,
) -> str:
    """Write file under stale-overwrite protection and post-write syntax linting."""
    engine = get_file_patch_engine(context=context)
    target_path = resolve_workspace_path(params.path, context=context)
    success, result = await asyncio.to_thread(
        engine.write_file,
        path=target_path,
        content=params.content,
        allow_overwrite=params.allow_overwrite,
    )
    status_tag = "[SUCCESS]" if success else "[REJECTED/ERROR]"
    return f"{status_tag} {result}"


@unified_tool_registry.register(
    name="patch",
    category="FILESYSTEM",
    input_model=PatchFileInput,
)
async def handle_patch(
    params: PatchFileInput,
    context: Optional[Any] = None,
) -> str:
    """Apply targeted replacement via 9-stage fuzzy matching with automatic syntax validation."""
    engine = get_file_patch_engine(context=context)
    target_path = resolve_workspace_path(params.path, context=context)
    success, result = await asyncio.to_thread(
        engine.patch_file,
        path=target_path,
        old_string=params.old_string,
        new_string=params.new_string,
        replace_all=params.replace_all,
    )
    status_tag = "[SUCCESS]" if success else "[REJECTED/ERROR]"
    return f"{status_tag} {result}"


class ApplyFilePatchInput(BaseModel):
    """Input parameters for V4A multi-file atomic patch application."""

    patch_text: str = Field(..., description="Structured multi-file V4A patch payload.")
    dry_run: bool = Field(False, description="If True, validates patch and syntax without writing to disk.")


@unified_tool_registry.register(
    name="apply_file_patch",
    category="FILESYSTEM",
    input_model=ApplyFilePatchInput,
    input_examples=[
        {
            "patch_text": (
                "*** Begin Patch\n*** Update File: src/app.py\n@@ -1,3 +1,3 @@\n"
                "-return False\n+return True\n*** End Patch"
            ),
            "dry_run": True,
        },
        {
            "patch_text": "*** Begin Patch\n*** Add File: tests/test_ok.py\n+def test_ok():\n+    assert True\n*** End Patch",
            "dry_run": False,
        },
    ],
)
async def handle_apply_file_patch(
    params: ApplyFilePatchInput,
    context: Optional[Any] = None,
) -> str:
    """Apply multi-file V4A patch atomically with CRLF/Unicode fuzzy matching and syntax linting."""
    engine = get_file_patch_engine(context=context)
    workspace_root = resolve_workspace_path(".", context=context)
    success, message, summaries = await asyncio.to_thread(
        engine.apply_multi_patch,
        patch_text=params.patch_text,
        dry_run=params.dry_run,
        workspace_root=workspace_root,
    )
    status_tag = "[SUCCESS]" if success else "[REJECTED/ERROR]"
    return f"{status_tag} {message} (ops={len(summaries)})"
