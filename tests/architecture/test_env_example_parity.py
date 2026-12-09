"""
Bidirectional parity tests between `.env.example` and the codebase (`src/monika`,
`deploy/`, `docker-compose.yml`, `Dockerfile`, `config/settings.example.yaml`).
Prevents undocumented runtime knobs, dead keys, duplicate keys, unsafe active
placeholders, and format drift.
"""

from __future__ import annotations

import ast
from collections import Counter
import os
from pathlib import Path
import re

from monika.core.config.settings import is_placeholder_secret
from monika.core.paths import REPO_ROOT

# System, build-time, and internal test/subprocess flags that do not belong in `.env.example`
IGNORED_SYSTEM_ENV_VARS = {
    "ALL_PROXY",
    "APPDATA",
    "CARGO_CFG_TARGET_ENV",
    "CARGO_CFG_TARGET_OS",
    "COLORTERM",
    "COMSPEC",
    "ConEmuPID",
    "DEBIAN_FRONTEND",
    "DISPLAY",
    "EDITOR",
    "FORCE_COLOR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "LANG",
    "LC_ALL",
    "LIB",
    "LOCALAPPDATA",
    "MONIKA_ALLOW_PROD_DB_IN_TEST",
    "MONIKA_KERNEL_SENTINEL",
    "MONIKA_PARENT_DEATH_FD",
    "MONIKA_PARENT_HANDLE",
    "MONIKA_PARENT_PID",
    "MONIKA_RPC_PORT",
    "MONIKA_RPC_TOKEN",
    "MPLCONFIGDIR",
    "NO_COLOR",
    "PTB_TIMEDELTA",
    "PYTEST_CURRENT_TEST",
    "PYTHONIOENCODING",
    "PYTHONPATH",
    "PYTHONUNBUFFERED",
    "PYTHONUTF8",
    "PYTHON_WIN_SHA256",
    "TERM",
    "TERM_PROGRAM",
    "TRADEAGENT_API_URL",
    "USER",
    "USERDOMAIN",
    "USERNAME",
    "WINEDEBUG",
    "WINEPREFIX",
    "WINEARCH",
    "WT_SESSION",
    "XDG_DATA_HOME",
}

# Intentional backward-compatibility aliases supported in code but intentionally omitted
# from `.env.example` to keep one canonical key name per setting.
LEGACY_COMPAT_ALIASES = {
    "MT5_LOGIN",
    "MT5_RPYC_ALLOW_REMOTE",
    "OPENCODE_CLAUDE_PATH",
    "TRAVILY_API_KEYS",
}

_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")


def _parse_env_example_entries() -> list[tuple[str, str, bool]]:
    """Return list of (key, value, is_active) for top-level entries in `.env.example`."""
    env_example = REPO_ROOT / ".env.example"
    assert env_example.exists(), ".env.example must exist at repository root"
    entries: list[tuple[str, str, bool]] = []
    for raw_line in env_example.read_text(encoding="utf-8").splitlines():
        m_act = re.match(r"^([A-Z][A-Z0-9_]+)=(.*)$", raw_line)
        if m_act:
            entries.append((m_act.group(1), m_act.group(2), True))
            continue
        m_com = re.match(r"^#\s([A-Z][A-Z0-9_]+)=(.*)$", raw_line)
        if m_com:
            entries.append((m_com.group(1), m_com.group(2), False))
    return entries


def _collect_documented_vars() -> dict[str, str]:
    return {k: v for k, v, _ in _parse_env_example_entries()}


def _extract_python_env_vars(py_path: Path) -> set[str]:
    text = py_path.read_text(encoding="utf-8", errors="ignore")
    found: set[str] = set()
    try:
        tree = ast.parse(text, filename=str(py_path))
    except SyntaxError:
        return found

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
    return found


def test_env_example_documents_codebase_env_vars() -> None:
    """Verify all production env vars in src/, deploy/, and settings.example.yaml are in .env.example."""
    documented_vars = set(_collect_documented_vars().keys())
    found_vars: set[str] = set()

    for py_path in (REPO_ROOT / "src" / "monika").rglob("*.py"):
        found_vars.update(_extract_python_env_vars(py_path))

    # Also capture credential pool env lists
    cred_pool_text = (REPO_ROOT / "src" / "monika" / "infrastructure" / "credentials" / "credential_pool.py").read_text(
        encoding="utf-8"
    )
    for m in re.findall(r'"([A-Z0-9_]+_(?:API_KEY|API_KEYS|PAID_API_KEY|GLM_API_KEY))"', cred_pool_text):
        found_vars.add(m)
    found_vars.add("GLM_API_KEY")

    # Capture deploy/ compose YAML brace interpolations and config/settings.example.yaml
    deploy_files = [
        REPO_ROOT / "docker-compose.yml",
        *(REPO_ROOT / "deploy").glob("*.yml"),
        REPO_ROOT / "config" / "settings.example.yaml",
    ]
    for path in deploy_files:
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            found_vars.update(re.findall(r"\$\{([A-Z][A-Z0-9_]{2,})(?:[:\-?][^}]*)?\}", text))

    # Capture explicit env vars read by deploy/entrypoint_mt5.sh
    entrypoint_sh = REPO_ROOT / "deploy" / "entrypoint_mt5.sh"
    if entrypoint_sh.is_file():
        ep_text = entrypoint_sh.read_text(encoding="utf-8", errors="ignore")
        found_vars.update(
            re.findall(
                r"\$\{(MT5_RPC_[A-Z0-9_]+|MT5_LINUX_[A-Z0-9_]+|AUTO_INSTALL_MT5|MT5SETUP_SHA256)(?:[:\-?][^}]*)?\}",
                ep_text,
            )
        )

    undocumented = found_vars - documented_vars - IGNORED_SYSTEM_ENV_VARS - LEGACY_COMPAT_ALIASES
    assert not undocumented, (
        f"The following environment variables are read in production but missing from .env.example: {sorted(undocumented)}"
    )


def test_env_example_has_no_duplicate_keys() -> None:
    """Every env var key in .env.example must be declared at most once."""
    counts = Counter(k for k, _, _ in _parse_env_example_entries())
    dups = sorted(k for k, c in counts.items() if c > 1)
    assert not dups, f"Duplicate keys found in .env.example: {dups}"


def test_env_example_has_no_active_placeholder_secrets() -> None:
    """Active (uncommented) entries in .env.example must never contain placeholder or secret values."""
    active_entries = [(k, v) for k, v, active in _parse_env_example_entries() if active]
    bad = [
        f"{k}={v}"
        for k, v in active_entries
        if is_placeholder_secret(v)
        or any(tok in k for tok in ("SECRET", "PASSWORD", "TOKEN", "API_KEY", "API_KEYS", "VAULT_KEY"))
    ]
    assert not bad, f"Unsafe active keys in .env.example: {bad}"


def test_env_example_has_no_dead_keys() -> None:
    """Every key in .env.example must have at least one production consumer in src/, deploy/, config/, or frontend/."""
    documented = set(_collect_documented_vars().keys())
    search_roots = [
        REPO_ROOT / "src" / "monika",
        REPO_ROOT / "deploy",
        REPO_ROOT / "config" / "settings.example.yaml",
        REPO_ROOT / "docker-compose.yml",
        REPO_ROOT / "Dockerfile",
        REPO_ROOT / "frontend" / "src",
    ]
    corpus_parts: list[str] = []
    for target in search_roots:
        if target.is_file():
            corpus_parts.append(target.read_text(encoding="utf-8", errors="ignore"))
        elif target.is_dir():
            for root, _, files in os.walk(target):
                for fn in files:
                    p = Path(root) / fn
                    if p.name.startswith("Dockerfile") or p.suffix in {
                        ".py",
                        ".yml",
                        ".yaml",
                        ".sh",
                        ".ps1",
                        ".ts",
                        ".tsx",
                        ".js",
                        ".rs",
                    }:
                        corpus_parts.append(p.read_text(encoding="utf-8", errors="ignore"))
    corpus = "\n".join(corpus_parts)
    tokens = set(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", corpus))
    dead = sorted(documented - tokens)
    assert not dead, f"Dead keys in .env.example with zero production usage: {dead}"


def test_env_example_critical_format_invariants() -> None:
    """Verify critical format/default invariants in .env.example never regress."""
    docs = _collect_documented_vars()
    assert "DASHBOARD_API_KEY" in docs, "DASHBOARD_API_KEY must be documented in .env.example"
    assert "DASHBOARD_API_KEYS" not in docs
    assert "DASHBOARD_ELEVATE_PIN" not in docs
    assert "MONIKA_ALLOW_LOCALHOST_VIEWER" not in docs
    assert docs.get("MONIKA_MAINTENANCE_MODE") in {"0", "1"}, "MONIKA_MAINTENANCE_MODE must use 0/1"
    assert docs.get("GEMINI_EMBEDDING_MODEL") == "gemini-embedding-2"
    raw = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "D:/Monika" not in raw
