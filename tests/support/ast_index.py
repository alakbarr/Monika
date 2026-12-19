"""Shared manifest-validated JSON AST index for architecture tests (zero pickle, multi-worker safe)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / ".pytest_cache" / "monika_ast"
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")


def compute_dir_manifest(
    root: Path,
    pattern: str = "*.py",
    *,
    extra_salts: tuple[Path, ...] = (),
) -> tuple[str, list[Path]]:
    """Return (sha256_manifest, sorted_files) based on (rel_posix, mtime_ns, size) for every matching file."""
    files = sorted(root.rglob(pattern))
    hasher = hashlib.sha256()
    for path in extra_salts:
        try:
            raw = path.read_bytes()
            hasher.update(path.name.encode("utf-8"))
            hasher.update(hashlib.sha256(raw).digest())
        except OSError:
            hasher.update(f"missing:{path.name}".encode("utf-8"))
    for fp in files:
        try:
            st = fp.stat()
        except OSError:
            continue
        rel = fp.relative_to(root).as_posix()
        hasher.update(f"{rel}:{st.st_mtime_ns}:{st.st_size}\n".encode("utf-8"))
    return hasher.hexdigest(), files


def load_json_cache(cache_name: str, manifest_sha: str) -> Any | None:
    """Return cached JSON payload only when manifest SHA matches exactly; otherwise None."""
    target = CACHE_DIR / f"{cache_name}.json"
    if not target.is_file():
        return None
    try:
        envelope = json.loads(target.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(envelope, dict) or envelope.get("manifest") != manifest_sha:
        return None
    return envelope.get("payload")


def save_json_cache(cache_name: str, manifest_sha: str, payload: Any) -> None:
    """Atomically write a manifest-stamped JSON cache file (safe across concurrent workers)."""
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        target = CACHE_DIR / f"{cache_name}.json"
        tmp = CACHE_DIR / f"{cache_name}.{os.getpid()}.tmp"
        blob = json.dumps({"manifest": manifest_sha, "payload": payload}, separators=(",", ":"))
        tmp.write_text(blob, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        # Non-fatal cache write failure (e.g., concurrent reader lock on Windows)
        return


def _extract_env_vars_from_py(py_path: Path) -> list[str]:
    text = py_path.read_text(encoding="utf-8", errors="ignore")
    found: set[str] = set()
    try:
        tree = ast.parse(text, filename=str(py_path))
    except SyntaxError:
        return []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            parent = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
            full = f"{parent}.{node.func.attr}"
            if full in {"os.getenv", "environ.get", "vault.get_secret"} and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and _ENV_KEY_RE.match(arg0.value):
                    found.add(arg0.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "_resolve_cred" and len(node.args) >= 2:
                arg1 = node.args[1]
                if isinstance(arg1, ast.Constant) and isinstance(arg1.value, str) and _ENV_KEY_RE.match(arg1.value):
                    found.add(arg1.value)
        elif isinstance(node, ast.Subscript):
            is_env = (isinstance(node.value, ast.Attribute) and node.value.attr == "environ") or (
                isinstance(node.value, ast.Name) and node.value.id == "environ"
            )
            if is_env and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                if _ENV_KEY_RE.match(node.slice.value):
                    found.add(node.slice.value)
    return sorted(found)


def extract_src_env_vars_cached(src_root: Path) -> set[str]:
    """Extract all env var keys referenced in src/monika/**/*.py with manifest-validated JSON caching."""
    manifest, files = compute_dir_manifest(src_root, "*.py", extra_salts=(Path(__file__),))
    cached = load_json_cache("src_env_vars", manifest)
    if isinstance(cached, list):
        return set(cached)
    found: set[str] = set()
    for fp in files:
        found.update(_extract_env_vars_from_py(fp))
    ordered = sorted(found)
    save_json_cache("src_env_vars", manifest, ordered)
    return found
