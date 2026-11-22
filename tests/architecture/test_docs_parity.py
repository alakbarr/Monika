"""
Architecture tests verifying synchronization between code, documentation, and metadata.
"""

import subprocess
import sys
from pathlib import Path


def test_index_toc_synchronization():
    """Verify that generated AST documentation (INDEX.md & STRUCTURE.md) is strictly synchronized."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    script_path = repo_root / "scripts" / "generate_ast_docs.py"

    result = subprocess.run(
        [sys.executable, str(script_path), "--check"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"AST docs (INDEX.md/STRUCTURE.md) out of date:\n{result.stdout}\n{result.stderr}"
