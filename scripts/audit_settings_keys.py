#!/usr/bin/env python3
"""
Audit queried settings keys in codebase against config/settings.yaml (or settings.example.yaml).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from monika.core.paths import get_repo_root


def flatten_dict(d: dict[str, Any], parent_key: str = "", sep: str = ".") -> dict[str, Any]:
    items: list[tuple[str, Any]] = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key, sep=sep).items())
        else:
            items.append((new_key, v))
    return dict(items)


def audit_keys(settings_path: str | Path | None = None) -> dict[str, Any]:
    base_dir = str(get_repo_root())
    if settings_path is None:
        primary = os.path.join(base_dir, "config", "settings.yaml")
        fallback = os.path.join(base_dir, "config", "settings.example.yaml")
        resolved_path = primary if os.path.exists(primary) else fallback
    else:
        resolved_path = str(settings_path)

    if not os.path.exists(resolved_path):
        print(f"settings.yaml not found at {resolved_path}")
        return {
            "settings_path": resolved_path,
            "root_keys": set(),
            "valid_keys": set(),
            "code_keys": set(),
            "missing_root": [],
        }

    with open(resolved_path, encoding="utf-8") as f:
        settings = yaml.safe_load(f) or {}

    root_keys = set(settings.keys())
    flat_settings = flatten_dict(settings)
    valid_keys = set(flat_settings.keys())
    print(
        f"Loaded {len(valid_keys)} flattened keys ({len(root_keys)} root sections) from {os.path.basename(resolved_path)}"
    )

    code_keys: set[str] = set()
    ignored_dirs = {".git", "__pycache__", "venv", ".venv", ".pytest_cache", "node_modules", "target"}
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d not in ignored_dirs]
        for file in files:
            if file.endswith(".py"):
                filepath = os.path.join(root, file)
                try:
                    with open(filepath, encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                        matches = re.findall(
                            r'settings(?:\.get\([\'"]([a-zA-Z0-9_]+)[\'"]|\[[\'"]([a-zA-Z0-9_]+)[\'"])', content
                        )
                        for m1, m2 in matches:
                            key = m1 or m2
                            if key:
                                code_keys.add(key)
                except OSError as exc:
                    print(f"[Notice] Skipped unreadable file {filepath}: {exc}")

    missing_root = [k for k in sorted(code_keys) if k not in root_keys]
    print(f"Found {len(code_keys)} unique root keys queried in python files.")
    if missing_root:
        print(
            f"Notice: {len(missing_root)} keys queried that are not top-level sections in {os.path.basename(resolved_path)}: {missing_root[:10]}..."
        )
    else:
        print(f"All queried root settings keys found in {os.path.basename(resolved_path)}.")

    return {
        "settings_path": resolved_path,
        "root_keys": root_keys,
        "valid_keys": valid_keys,
        "code_keys": code_keys,
        "missing_root": missing_root,
    }


__all__ = ["audit_keys", "flatten_dict"]

if __name__ == "__main__":
    audit_keys()
