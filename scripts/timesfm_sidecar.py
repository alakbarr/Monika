#!/usr/bin/env python3
"""Thin CLI entrypoint forwarding to `monika.infrastructure.ml.timesfm.server`."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if _SRC_ROOT.is_dir() and str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))
from monika.infrastructure.ml.timesfm.server import main

if __name__ == "__main__":
    raise SystemExit(main())
