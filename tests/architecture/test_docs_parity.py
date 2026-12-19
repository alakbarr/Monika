"""
Architecture tests verifying synchronization between code, documentation, and metadata.
"""

import sys
from unittest.mock import patch

from scripts.generate_ast_docs import main as generate_ast_docs_main


def test_index_toc_synchronization():
    """Verify that generated AST documentation (INDEX.md & STRUCTURE.md) is strictly synchronized."""
    with patch.object(sys, "argv", ["generate_ast_docs.py", "--check"]):
        assert generate_ast_docs_main() == 0, "AST docs (INDEX.md/STRUCTURE.md) out of date"
