# ==============================================================================
# Package: monika.core.config
# File: env_file_manager.py
# ==============================================================================

"""
Atomic .env file manager.
Safely reads and updates key-value pairs in environment configuration files
while preserving existing comments, whitespace, and ordering without corrupting formatting.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

from monika.core.paths import get_profiles_dir, get_repo_root

logger = logging.getLogger("TradingAgent.Utils.EnvFileManager")


class EnvFileManager:
    """Atomic updater and validator for environment configuration files."""

    @staticmethod
    def get_default_env_path() -> str:
        """Returns the canonical root .env file path."""
        return str(get_repo_root() / ".env")

    @classmethod
    def get_active_env_path(cls) -> str:
        """Resolve .env path respecting active ProfileManager profile before root .env."""
        marker_candidates = [Path("profiles/active_profile"), get_profiles_dir() / "active_profile"]
        for marker in marker_candidates:
            if marker.is_file():
                try:
                    profile_name = marker.read_text(encoding="utf-8").strip()
                    if profile_name and profile_name != "default":
                        profile_env = marker.parent / profile_name / ".env"
                        if profile_env.exists() or (marker.parent / profile_name).is_dir():
                            return str(profile_env)
                except OSError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
        return cls.get_default_env_path()

    @staticmethod
    def _format_env_value(val: str) -> str:
        """Quote and escape .env values safely for python-dotenv."""
        if any(c in val for c in (" ", "#", '"', "'", "\n", "\\", "$", "=")) or val != val.strip():
            escaped_val = val.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
            return f'"{escaped_val}"'
        return val

    @classmethod
    def update_env_values(
        cls,
        updates: Dict[str, str],
        env_path: Optional[str] = None,
        *,
        allow_bootstrap_vars: bool = False,
    ) -> bool:
        """
        Atomically updates or inserts key-value pairs into the target .env file.
        Preserves existing comments, blank lines, and line ordering.
        """
        from monika.core.config.security import validate_env_mutation

        for key, val in updates.items():
            if not isinstance(val, str):
                val = str(val)
            validate_env_mutation(key, value=val, allow_bootstrap_vars=allow_bootstrap_vars)
            if "\n" in val or "\r" in val:
                raise ValueError(f"Environment variable value for '{key}' cannot contain literal newline characters.")

        target_path = env_path or cls.get_default_env_path()
        target_dir = os.path.dirname(os.path.abspath(target_path))
        os.makedirs(target_dir, exist_ok=True)

        import threading

        _env_lock = getattr(cls, "_write_lock", None)
        if _env_lock is None:
            _env_lock = threading.RLock()
            setattr(cls, "_write_lock", _env_lock)

        try:
            from monika.core.security.credential_vault import _EncryptedFileVault
        except Exception:
            _EncryptedFileVault = None  # type: ignore[assignment]

        with _env_lock:
            lines: List[str] = []
            if os.path.exists(target_path):
                try:
                    with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                        lines = f.readlines()
                except Exception as e:
                    logger.error(f"Failed to read existing env file {target_path}: {e}")
                    return False

            remaining_updates = {k: (v if isinstance(v, str) else str(v)) for k, v in updates.items()}
            new_lines: List[str] = []
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")

            for line in lines:
                match = key_pattern.match(line.strip())
                if match:
                    key = match.group(1)
                    if key in remaining_updates:
                        val = remaining_updates.pop(key)
                        new_lines.append(f"{key}={cls._format_env_value(val)}\n")
                        continue
                new_lines.append(line if line.endswith("\n") else f"{line}\n")

            # Append remaining keys at the end
            if remaining_updates:
                if new_lines and not new_lines[-1].strip() == "":
                    new_lines.append("\n")
                new_lines.append("# Added by Setup Wizard\n")
                for key, val in remaining_updates.items():
                    new_lines.append(f"{key}={cls._format_env_value(val)}\n")

            # Write to temporary file in same directory for atomic replace
            tmp_path: Optional[str] = None
            try:
                fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=".env_tmp_", text=True)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.writelines(new_lines)
                if _EncryptedFileVault is not None:
                    try:
                        from pathlib import Path

                        _EncryptedFileVault._restrict_file_permissions(Path(tmp_path))
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                import time

                for attempt in range(4):
                    try:
                        os.replace(tmp_path, target_path)
                        break
                    except OSError:
                        time.sleep(0.02 * (2**attempt))
                else:
                    os.replace(tmp_path, target_path)
                logger.info(f"Successfully updated {len(updates)} key(s) in {target_path}")
                return True
            except Exception as e:
                logger.error(f"Atomic update failed for {target_path}: {e}")
                if tmp_path is not None and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                return False

    @classmethod
    def is_configured(cls, env_path: Optional[str] = None) -> bool:
        """
        Checks if essential runtime credentials are present.
        If env_path is explicitly passed, inspects that file.
        Otherwise checks os.environ and falls back to default .env path.
        """
        if env_path is None:
            # First check active process os.environ
            has_mt5 = (
                bool(os.environ.get("MT5_ACCOUNT"))
                or bool(os.environ.get("PAPER_TRADING_MODE"))
                or bool(os.environ.get("EXECUTION_ADAPTER"))
            )
            has_db = bool(os.environ.get("DATABASE_URL"))
            has_llm = any(
                bool(os.environ.get(k))
                for k in [
                    "GEMINI_API_KEY",
                    "GEMINI_API_KEYS",
                    "ANTHROPIC_API_KEY",
                    "OPENAI_API_KEY",
                    "GROQ_API_KEY",
                    "DEEPSEEK_API_KEY",
                ]
            )
            if has_mt5 and has_db and has_llm:
                return True

        target_path = env_path or cls.get_default_env_path()
        if not os.path.exists(target_path):
            return False

        found_keys = set()
        try:
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$")
            with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = key_pattern.match(line.strip())
                    if m:
                        val = m.group(2).strip().strip('"').strip("'")
                        if val:
                            found_keys.add(m.group(1))
        except Exception:
            return False

        file_has_mt5 = (
            "MT5_ACCOUNT" in found_keys or "PAPER_TRADING_MODE" in found_keys or "EXECUTION_ADAPTER" in found_keys
        )
        file_has_db = "DATABASE_URL" in found_keys
        file_has_llm = any(
            k in found_keys
            for k in [
                "GEMINI_API_KEY",
                "GEMINI_API_KEYS",
                "ANTHROPIC_API_KEY",
                "OPENAI_API_KEY",
                "GROQ_API_KEY",
                "DEEPSEEK_API_KEY",
            ]
        )
        return file_has_mt5 and file_has_db and file_has_llm


__all__ = ["EnvFileManager"]
