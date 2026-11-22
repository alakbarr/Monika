# ==============================================================================
# Package: monika
# Description: Monika Algorithmic Trading Platform & General-Purpose Agent Harness
# ==============================================================================

"""
Monika: Autonomous SOTA Algorithmic Trading Platform and General-Purpose Agent Harness.
Institutional Clean Architecture package layout.
"""

import logging as _logging
import os as _os

_suppressed_logger = _logging.getLogger("monika.suppressed")
_suppressed_logger.propagate = False
if not _suppressed_logger.handlers:
    _suppressed_logger.addHandler(_logging.NullHandler())
if _os.environ.get("MONIKA_TRACE_SUPPRESSED") != "1":
    _suppressed_logger.setLevel(_logging.CRITICAL)

__version__ = "1.0.0"
__author__ = "Saiful Akbar"

__all__ = [
    "__version__",
    "__author__",
]
